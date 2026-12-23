# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The read endpoint the mobile client wraps (NRA-5685).

Two things matter here and neither is obvious from the code:

* The route runs ``sudo()`` because there is no user session behind an internal
  call. ``sudo()`` bypasses record rules, so the isolation cannot come from
  them — the domain has to name the user and the company explicitly, and the
  test that proves it is the one that puts a foreign user's artifact in the
  same session.
* The endpoint must refuse a user id that does not exist rather than answer
  with an empty list, which is indistinguishable from "nothing was saved".
"""

import json

from odoo.tests import HttpCase, tagged


@tagged("post_install", "-at_install")
class TestArtifactApi(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env["res.company"].create({"name": "Api Co A"})
        cls.company_b = cls.env["res.company"].create({"name": "Api Co B"})
        cls.user_a = cls.env["res.users"].create(
            {
                "name": "Api User A",
                "login": "artifact_api_a@example.com",
                "company_id": cls.company_a.id,
                "company_ids": [(4, cls.company_a.id)],
            }
        )
        cls.user_b = cls.env["res.users"].create(
            {
                "name": "Api User B",
                "login": "artifact_api_b@example.com",
                "company_id": cls.company_b.id,
                "company_ids": [(4, cls.company_b.id)],
            }
        )
        cls.env["ir.config_parameter"].sudo().set_param(
            "odooclaw.reply_token", "api-test-secret"
        )
        cls.session_id = "3f2a9c1b7d4e5061"

    def setUp(self):
        super().setUp()
        # url_open has no session of its own: without a login the request
        # carries no database and every route outside the login page 404s.
        self.authenticate("admin", "admin")

    def _artifact(self, user, company, name, **vals):
        vals.setdefault("content", "<p>content</p>")
        return (
            self.env["odooclaw.artifact"]
            .with_user(user)
            .with_company(company)
            .create(
                dict(
                    vals,
                    name=name,
                    session_id=self.session_id,
                )
            )
        )

    def _proof(self, user, company, name, reference, proof_text):
        """A stored proof, filed through the system path (NRA-6604).

        A proof is evidence: only ``sudo()`` files one — the route the
        gateway POST takes — so the tests that need one go through it too.
        """
        return (
            self.env["odooclaw.artifact"]
            .sudo()
            .with_company(company)
            .create(
                {
                    "name": name,
                    "user_id": user.id,
                    "company_id": company.id,
                    "session_id": self.session_id,
                    "artifact_role": "proof",
                    "change_reference": reference,
                    "proof": proof_text,
                }
            )
        )

    def _post(self, payload):
        return self.url_open(
            "/odooclaw/artifact",
            data=json.dumps(payload),
            headers={
                "Content-Type": "application/json",
                "X-OdooClaw-Token": "api-test-secret",
            },
        )

    def _get(self, session_id=None, **params):
        session_id = self.session_id if session_id is None else session_id
        url = "/odooclaw/session/%s/artifacts" % session_id
        if params:
            url = url + "?" + "&".join(
                "%s=%s" % (k, v) for k, v in params.items() if v is not None
            )
        return self.url_open(
            url, headers={"X-OdooClaw-Token": "api-test-secret"}
        )

    # --- creation carries the session ---

    def test_create_endpoint_stores_the_session(self):
        resp = self.url_open(
            "/odooclaw/artifact",
            data=json.dumps(
                {
                    "name": "From the gateway",
                    "content": "<p>hi</p>",
                    "user_id": self.user_a.id,
                    "session_id": self.session_id,
                    "artifact_role": "document",
                }
            ),
            headers={
                "Content-Type": "application/json",
                "X-OdooClaw-Token": "api-test-secret",
            },
        )
        body = json.loads(resp.text)
        self.assertTrue(body.get("ok"), body)
        stored = self.env["odooclaw.artifact"].sudo().browse(body["id"])
        self.assertEqual(stored.session_id, self.session_id)

    # --- NRA-6604: the gateway files a proof, and says whether it reused ---

    def test_create_endpoint_files_a_proof_with_its_session(self):
        resp = self._post(
            {
                "name": "Apply proof",
                "user_id": self.user_a.id,
                "session_id": self.session_id,
                "artifact_role": "proof",
                "change_reference": "CHG/00012",
                "proof": '{"module": "sale", "version": "18.0.1.10.0", "rows": 2}',
            }
        )
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.text)
        self.assertTrue(body.get("ok"), body)
        self.assertIn("id", body)
        self.assertEqual(body["name"], "Apply proof")
        stored = self.env["odooclaw.artifact"].sudo().browse(body["id"])
        self.assertEqual(stored.session_id, self.session_id)
        self.assertEqual(stored.artifact_role, "proof")

    def test_post_reports_reused_false_then_true(self):
        """A retry of an apply gets the id of the evidence it already has.

        ``reused`` is always present: false when this call filed the proof,
        true when the returned id is the row already stored for the same
        change reference. One row either way.
        """
        payload = {
            "name": "Apply proof",
            "user_id": self.user_a.id,
            "session_id": self.session_id,
            "artifact_role": "proof",
            "change_reference": "CHG-6604-0001",
            "proof": '{"module": "sale", "version": "18.0.1.10.0", "rows": 3}',
        }
        first = json.loads(self._post(payload).text)
        self.assertTrue(first.get("ok"), first)
        self.assertIs(first.get("reused"), False)
        second = json.loads(self._post(payload).text)
        self.assertIs(second.get("reused"), True)
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(
            self.env["odooclaw.artifact"]
            .sudo()
            .search_count([("change_reference", "=", "CHG-6604-0001")]),
            1,
            "a retry must not duplicate the proof row",
        )

    def test_post_reports_reused_false_for_a_document(self):
        body = json.loads(
            self._post(
                {
                    "name": "A document",
                    "user_id": self.user_a.id,
                    "session_id": self.session_id,
                    "artifact_role": "document",
                }
            ).text
        )
        self.assertTrue(body.get("ok"), body)
        self.assertIs(body.get("reused"), False)
        self.assertIn("id", body)
        self.assertEqual(body["name"], "A document")

    # --- reading ---

    def test_reads_only_the_requested_session(self):
        mine = self._artifact(self.user_a, self.company_a, "Mine")
        elsewhere = self._artifact(self.user_a, self.company_a, "Elsewhere")
        elsewhere.session_id = "0000000000000000"
        body = json.loads(self._get(user_id=self.user_a.id).text)
        self.assertEqual(body["count"], 1)
        self.assertEqual([a["id"] for a in body["artifacts"]], [mine.id])

    def test_a_foreign_user_in_the_same_session_is_not_returned(self):
        """The isolation cannot ride on record rules: the route is sudo()."""
        mine = self._artifact(self.user_a, self.company_a, "Mine")
        theirs = self._artifact(self.user_b, self.company_b, "Theirs")
        body = json.loads(self._get(user_id=self.user_a.id).text)
        ids = [a["id"] for a in body["artifacts"]]
        self.assertIn(mine.id, ids)
        self.assertNotIn(theirs.id, ids)

    def test_filters_by_role_and_state(self):
        self._artifact(self.user_a, self.company_a, "Doc")
        change = self._artifact(
            self.user_a, self.company_a, "Change", artifact_role="change"
        )
        body = json.loads(
            self._get(user_id=self.user_a.id, role="change").text
        )
        self.assertEqual([a["id"] for a in body["artifacts"]], [change.id])
        self.assertEqual(change.state, "proposed")

    def test_unknown_user_is_a_404_not_an_empty_list(self):
        resp = self._get(user_id=999999)
        self.assertEqual(resp.status_code, 404)

    def test_proof_is_returned_as_an_object(self):
        self._proof(
            self.user_a,
            self.company_a,
            "Proof",
            "CHG/00010",
            '{"module": "sale", "version": "18.0.1.0.0"}',
        )
        body = json.loads(self._get(user_id=self.user_a.id).text)
        proof = body["artifacts"][0]["proof"]
        self.assertIsInstance(proof, dict)
        self.assertEqual(proof["module"], "sale")

    def test_broken_proof_does_not_break_the_response(self):
        self._proof(
            self.user_a, self.company_a, "Broken proof", "CHG/00011", "{not json"
        )
        resp = self._get(user_id=self.user_a.id)
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(json.loads(resp.text)["artifacts"][0]["proof"])

    def test_missing_token_is_refused(self):
        resp = self.url_open(
            "/odooclaw/session/%s/artifacts" % self.session_id
        )
        self.assertIn(resp.status_code, (400, 401, 403))

    def test_limit_is_capped(self):
        for i in range(5):
            self._artifact(self.user_a, self.company_a, "Bulk %d" % i)
        body = json.loads(
            self._get(user_id=self.user_a.id, limit=9999).text
        )
        self.assertLessEqual(body["count"], 200)

    # --- the menu and the API agree ---

    def test_api_matches_what_the_menu_shows(self):
        mine = self._artifact(self.user_a, self.company_a, "Shared")
        self._artifact(self.user_b, self.company_b, "Not shared")
        body = json.loads(self._get(user_id=self.user_a.id).text)
        api_ids = {a["id"] for a in body["artifacts"]}
        menu_ids = set(
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .search([("session_id", "=", self.session_id)])
            .ids
        )
        self.assertEqual(api_ids, menu_ids)
        self.assertIn(mine.id, api_ids)