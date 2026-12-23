# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The Sessions section reads the gateway live (NRA-6602, ported NRA-6672).

The gateway is the source of truth: no session is copied into Odoo (D3), so
every test mocks the outgoing call (``_gateway_get``) and asserts what the
page shows, who may see it, and what never leaves — another user's transcript,
a session whose owner is not a res.users, and HTML inside a transcript turn.
"""

from unittest import mock

import requests

from odoo.exceptions import AccessError
from odoo.tests import HttpCase, tagged


def _session(sid, user_id, subject="Subject", channel="odoo", document="",
             state="active", last_message="Last message",
             created="2026-12-22T10:00:00Z", updated="2026-12-22T10:05:00Z",
             **extra):
    """One session record in the gateway's wire shape (spec NRA-6602 §4.1)."""
    data = {
        "id": sid,
        "user_id": str(user_id),
        "subject": subject,
        "channel": channel,
        "document": document,
        "state": state,
        "last_message": last_message,
        "created": created,
        "updated": updated,
    }
    data.update(extra)
    return data


def _detail(session, transcript=None):
    return {
        "ok": True,
        "session": session,
        "transcript": transcript if transcript is not None else [],
    }


@tagged("post_install", "-at_install")
class TestSessionsSection(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env["res.company"].create({"name": "Sessions Co A"})
        cls.company_b = cls.env["res.company"].create({"name": "Sessions Co B"})
        cls.user_a = cls.env["res.users"].create(
            {
                "name": "Sessions User A",
                "login": "sessions_a@example.com",
                "company_id": cls.company_a.id,
                "company_ids": [(4, cls.company_a.id)],
                "password": "SessionsA6602",
            }
        )
        cls.user_b = cls.env["res.users"].create(
            {
                "name": "Sessions User B",
                "login": "sessions_b@example.com",
                "company_id": cls.company_b.id,
                "company_ids": [(4, cls.company_b.id)],
                "password": "SessionsB6602",
            }
        )
        # An internal user with base.group_system but only company A: the
        # administrator of CA13 (sees company A's sessions, never B's).
        cls.admin_a = cls.env["res.users"].create(
            {
                "name": "Sessions Admin A",
                "login": "sessions_admin_a@example.com",
                "company_id": cls.company_a.id,
                "company_ids": [(4, cls.company_a.id)],
                # Odoo 20 renamed res.users.groups_id to group_ids.
                "group_ids": [(6, 0, [cls.env.ref("base.group_system").id])],
                "password": "SessionsAdmin6602",
            }
        )
        cls.env["ir.config_parameter"].sudo().set_param(
            "odooclaw.webhook_token", "sessions-test-token"
        )
        # A partner both users can link to: the document of a session points
        # at a real record in one test and at a missing one in another.
        # Odoo 20 grants res.partner create only to base.group_partner_manager
        # (core ir.access), so the test env — which runs as superuser — creates
        # it, pinned to company A: internal users keep read access
        # (res_partner_rule_user) and the company restriction is satisfied.
        cls.partner = cls.env["res.partner"].create(
            {"name": "Sessions Doc Partner", "company_id": cls.company_a.id}
        )

    def setUp(self):
        super().setUp()
        self.calls = []

    # --- the seam: the outgoing gateway call -------------------------------

    def _patch_gateway(self, sessions=None, detail=None, status=200, exc=None):
        """Patch _gateway_get with a recorder; returns the mock context."""
        calls = self.calls

        def fake(suffix, params=None):
            calls.append((suffix, dict(params or {})))
            if exc is not None:
                raise exc
            if status != 200:
                return status, {"ok": False, "error": "unauthorized"}
            if suffix.startswith("/sessions/"):
                return status, detail
            return status, {"ok": True, "sessions": list(sessions or [])}

        return mock.patch(
            "odoo.addons.mail_bot_odooclaw.controllers.sessions._gateway_get",
            side_effect=fake,
        )

    def _list_page(self, url="/odooclaw/sessions", **patch_kwargs):
        with self._patch_gateway(**patch_kwargs):
            return self.url_open(url)

    # --- the menu (CA7) -----------------------------------------------------

    def test_menu_sits_next_to_artifacts_under_discuss(self):
        menu = self.env.ref("mail_bot_odooclaw.menu_odooclaw_sessions")
        artifacts_menu = self.env.ref("mail_bot_odooclaw.menu_odooclaw_artifact")
        self.assertEqual(menu.parent_id, self.env.ref("mail.menu_root_discuss"))
        self.assertGreater(
            menu.sequence, artifacts_menu.sequence,
            "Sessions must follow Artifacts in the Discuss menu",
        )
        # Odoo 20 renamed ir.ui.menu.groups_id to group_ids.
        self.assertIn(self.env.ref("base.group_user"), menu.group_ids)
        # ir.ui.menu.action is a Reference field in Odoo 20 (not action_id).
        action = menu.action
        self.assertTrue(action, "the Sessions menu must carry an action")
        self.assertEqual(action._name, "ir.actions.act_url")
        self.assertEqual(action.url, "/odooclaw/sessions")

    # --- the list (CA8, CA9) -------------------------------------------------

    def test_list_shows_the_users_gateway_sessions(self):
        with_doc = _session(
            "sess-doc", self.user_a.id, subject="Invoice help",
            document="res.partner/%d" % self.partner.id,
            last_message="please summarise", updated="2026-12-22T10:05:00Z",
        )
        no_doc = _session(
            "sess-nodoc", self.user_a.id, subject="Plain chat",
            last_message="hello", updated="2026-12-22T09:00:00Z",
        )
        self.authenticate(self.user_a.login, "SessionsA6602")
        resp = self._list_page(sessions=[with_doc, no_doc])
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("Invoice help", body)
        self.assertIn("Plain chat", body)
        self.assertIn("please summarise", body)
        # Gateway order (updated desc) is kept: Invoice help first.
        self.assertLess(body.index("Invoice help"), body.index("Plain chat"))
        # The outgoing call names the connected user, never a browser value.
        self.assertEqual(self.calls[0][1].get("user_id"), str(self.user_a.id))

    def test_list_ignores_a_user_id_from_the_browser(self):
        self.authenticate(self.user_a.login, "SessionsA6602")
        resp = self._list_page(
            url="/odooclaw/sessions?user_id=%d" % self.user_b.id,
            sessions=[_session("s1", self.user_a.id, subject="Mine")],
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Mine", resp.text)
        self.assertEqual(self.calls[0][1].get("user_id"), str(self.user_a.id))

    def test_list_search_and_filters(self):
        sessions = [
            _session("s1", self.user_a.id, subject="Invoice help",
                     channel="odoo", state="active"),
            _session("s2", self.user_a.id, subject="Telegram chat",
                     channel="telegram", state="active"),
            _session("s3", self.user_a.id, subject="Invoice old",
                     channel="odoo", state="archived"),
        ]
        self.authenticate(self.user_a.login, "SessionsA6602")

        resp = self._list_page(url="/odooclaw/sessions?q=invoice", sessions=sessions)
        body = resp.text
        self.assertIn("Invoice help", body)
        self.assertIn("Invoice old", body)
        self.assertNotIn("Telegram chat", body)

        resp = self._list_page(url="/odooclaw/sessions?channel=telegram", sessions=sessions)
        body = resp.text
        self.assertIn("Telegram chat", body)
        self.assertNotIn("Invoice help", body)

        resp = self._list_page(url="/odooclaw/sessions?state=active", sessions=sessions)
        body = resp.text
        self.assertIn("Invoice help", body)
        self.assertNotIn("Invoice old", body)

        # No match: the empty state, not an error.
        resp = self._list_page(
            url="/odooclaw/sessions?q=invoice&channel=telegram", sessions=sessions
        )
        body = resp.text
        self.assertNotIn("Invoice help", body)
        self.assertIn("No sessions", body)

    def test_document_links_to_an_existing_record_only(self):
        linked = _session(
            "sess-link", self.user_a.id, subject="Linked doc",
            document="res.partner/%d" % self.partner.id,
        )
        missing = _session(
            "sess-missing", self.user_a.id, subject="Missing doc",
            document="sale.order/999999",
        )
        self.authenticate(self.user_a.login, "SessionsA6602")
        resp = self._list_page(sessions=[linked, missing])
        body = resp.text
        # QWeb escapes & inside attribute values, so the rendered href carries
        # &amp; (the browser decodes it back to &).
        href = '/web#id=%d&amp;model=res.partner' % self.partner.id
        self.assertIn(href, body, "existing document must link to its record")
        self.assertIn("sale.order/999999", body)
        self.assertNotIn("/web#id=999999", body)

    def test_document_of_an_unreadable_record_stays_plain_text(self):
        # exists() is a raw row check in Odoo 20 (no ACL, no record rules):
        # a record can exist yet be unreadable by the viewer. The document
        # must degrade to plain text, never to a link that would raise an
        # AccessError on click (spec: "enlace solo si el visor puede leerlo;
        # si no, texto plano"). mail.odooclaw.reply.token is system-only in
        # ir.access.csv: an internal user has no read ACL on it at all.
        token = self.env["mail.odooclaw.reply.token"].create(
            {
                "token": "nra6672-unreadable",
                "model": "res.partner",
                "res_id": self.partner.id,
                "expiry": "2027-01-01 00:00:00",
            }
        )
        # The premise, measured on odoo:20.0 (NRA-6686 / NRA-6687): the row
        # is there, but the viewer may not read it.
        as_a = self.env["mail.odooclaw.reply.token"].with_user(self.user_a)
        self.assertTrue(as_a.browse(token.id).exists())
        self.assertFalse(as_a.has_access("read"))
        with self.assertRaises(AccessError):
            as_a.browse(token.id).check_access("read")

        session = _session(
            "sess-unreadable", self.user_a.id, subject="Hidden doc",
            document="mail.odooclaw.reply.token/%d" % token.id,
        )
        self.authenticate(self.user_a.login, "SessionsA6602")

        resp = self._list_page(sessions=[session])
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("mail.odooclaw.reply.token/%d" % token.id, body)
        self.assertNotIn("/web#id=%d" % token.id, body)

        resp = self._list_page(
            url="/odooclaw/sessions/sess-unreadable",
            sessions=[session],
            detail=_detail(session),
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("mail.odooclaw.reply.token/%d" % token.id, body)
        self.assertNotIn("/web#id=%d" % token.id, body)

    # --- isolation (CA12, CA13, CA14, D4, D5) --------------------------------

    def test_admin_sees_only_the_companies_it_may_see(self):
        from_a = _session("sess-a", self.user_a.id, subject="Session of A")
        from_b = _session("sess-b", self.user_b.id, subject="Session of B")
        stranger = _session("sess-x", "99999", subject="Session of nobody")
        self.authenticate(self.admin_a.login, "SessionsAdmin6602")
        resp = self._list_page(sessions=[from_a, from_b, stranger])
        body = resp.text
        self.assertIn("Session of A", body)
        self.assertNotIn("Session of B", body)
        self.assertNotIn("Session of nobody", body)
        # An administrator fetches the whole workspace: no user_id filter.
        self.assertNotIn("user_id", self.calls[0][1])

    def test_non_admin_never_sees_another_users_session(self):
        # Even if the gateway (wrongly) returns another user's session, the
        # page must not show it to a non-administrator.
        theirs = _session("sess-theirs", self.user_a.id, subject="Theirs")
        self.authenticate(self.user_b.login, "SessionsB6602")
        resp = self._list_page(sessions=[theirs])
        self.assertNotIn("Theirs", resp.text)

    # --- the detail page (CA10, CA12) ----------------------------------------

    def test_detail_shows_transcript_artifacts_and_escapes_html(self):
        artifact = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create(
                {
                    "name": "Session summary",
                    "session_id": "sess-6602",
                }
            )
        )
        session = _session(
            "sess-6602", self.user_a.id, subject="Detail session",
            document="res.partner/%d" % self.partner.id,
            skills_proposed=["invoice.followup"],
        )
        transcript = [
            {"role": "user", "content": "hola"},
            {"role": "assistant", "content": "<script>alert('xss-6602')</script>"},
        ]
        self.authenticate(self.user_a.login, "SessionsA6602")
        with self._patch_gateway(detail=_detail(session, transcript)):
            resp = self.url_open("/odooclaw/sessions/sess-6602")
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("hola", body)
        # The transcript turn is text, never code that runs (CA12).
        self.assertNotIn("<script>alert", body)
        self.assertIn("&lt;script&gt;", body)
        # The session's artifact is listed with a link to its record.
        self.assertIn("Session summary", body)
        self.assertIn(
            '/web#id=%d&amp;model=odooclaw.artifact' % artifact.id, body
        )
        # Skills proposed are shown when the record carries them.
        self.assertIn("invoice.followup", body)
        # The outgoing call names the session id.
        self.assertEqual(self.calls[0][0], "/sessions/sess-6602")

    def test_detail_without_transcript_says_so(self):
        session = _session("sess-empty", self.user_a.id, subject="No turns")
        self.authenticate(self.user_a.login, "SessionsA6602")
        with self._patch_gateway(detail=_detail(session, [])):
            resp = self.url_open("/odooclaw/sessions/sess-empty")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("No transcript", resp.text)

    def test_detail_of_another_users_session_is_denied_without_data(self):
        session = _session(
            "sess-theirs", self.user_a.id, subject="Theirs",
            last_message="private last message",
        )
        transcript = [{"role": "user", "content": "private turn"}]
        self.authenticate(self.user_b.login, "SessionsB6602")
        with self._patch_gateway(detail=_detail(session, transcript)):
            resp = self.url_open("/odooclaw/sessions/sess-theirs")
        self.assertIn(resp.status_code, (403, 404))
        body = resp.text
        self.assertNotIn("private last message", body)
        self.assertNotIn("private turn", body)

    def test_detail_of_a_session_without_resolvable_owner_is_denied(self):
        # D5: a session whose user_id is not a res.users shows to nobody,
        # administrators included.
        session = _session("sess-nobody", "99999", subject="Nobody's")
        transcript = [{"role": "user", "content": "secret turn of nobody"}]
        self.authenticate("admin", "admin")
        with self._patch_gateway(detail=_detail(session, transcript)):
            resp = self.url_open("/odooclaw/sessions/sess-nobody")
        self.assertIn(resp.status_code, (403, 404))
        body = resp.text
        self.assertNotIn("secret turn of nobody", body)
        self.assertNotIn("Nobody's", body)

    # --- error and empty states (CA15, CA16) ----------------------------------

    def test_gateway_down_shows_a_visible_error_not_an_empty_list(self):
        self.authenticate("admin", "admin")
        resp = self._list_page(exc=requests.ConnectionError("gateway down"))
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("Could not load OdooClaw sessions", body)
        # The empty state is a different message: an error must not look like
        # "you have no sessions".
        self.assertNotIn("No sessions", body)

    def test_gateway_unauthorized_shows_the_error_banner(self):
        self.authenticate("admin", "admin")
        resp = self._list_page(status=401)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Could not load OdooClaw sessions", resp.text)

    def test_gateway_ok_with_zero_sessions_shows_the_empty_state(self):
        self.authenticate("admin", "admin")
        resp = self._list_page(sessions=[])
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("No sessions", body)
        self.assertNotIn("Could not load OdooClaw sessions", body)

    # --- no local copy (CA11, D3) ---------------------------------------------

    def test_no_session_model_or_table_exists(self):
        count = self.env["ir.model"].search_count(
            [("model", "ilike", "odooclaw.session")]
        )
        self.assertEqual(count, 0, "Sessions must not be copied into Odoo")

    # --- the outgoing request shape (D2, timeout) ------------------------------

    def test_request_uses_the_module_webhook_url_and_token(self):
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.webhook_url", "http://gw.test:18790/webhook/odoo")
        icp.set_param("odooclaw.webhook_token", "tok-6602")
        fake_resp = mock.Mock(status_code=200)
        fake_resp.json.return_value = {"ok": True, "sessions": []}
        self.authenticate("admin", "admin")
        with mock.patch(
            "odoo.addons.mail_bot_odooclaw.controllers.sessions.requests.get",
            return_value=fake_resp,
        ) as mget:
            resp = self.url_open("/odooclaw/sessions")
        self.assertEqual(resp.status_code, 200)
        args, kwargs = mget.call_args
        url = args[0] if args else kwargs.get("url")
        self.assertEqual(url, "http://gw.test:18790/webhook/odoo/sessions")
        self.assertEqual(kwargs["headers"]["X-OdooClaw-Token"], "tok-6602")
        self.assertEqual(kwargs["timeout"], 5)

    def test_datetime_is_rendered_for_the_users_timezone(self):
        session = _session(
            "sess-tz", self.user_a.id, subject="Timezone",
            updated="2026-12-22T10:05:00Z",
        )
        self.user_a.write({"tz": "Europe/Madrid"})
        self.authenticate(self.user_a.login, "SessionsA6602")
        with self._patch_gateway(detail=_detail(session, [])):
            resp = self.url_open("/odooclaw/sessions/sess-tz")
        # 10:05 UTC is 11:05 in Europe/Madrid (CET, December).
        self.assertIn("11:05", resp.text)

    # --- i18n: the labels come from Python code --------------------------------

    def test_labels_render_in_spanish_for_an_es_user(self):
        # The section's strings are built with _() in the controller, so the
        # catalog entries need the `#. odoo-python` marker: Odoo 18+ ignores a
        # python string whose entry carries only model references, and the
        # page would render in English (the 18.0 fix of PR #130). Read through
        # the rendered page, like the artifact translation tests read
        # fields_get: a .po that looks right on disk can still be ignored.
        lang = self.env["res.lang"].search([("code", "=", "es_ES")], limit=1)
        if not lang:
            self.skipTest("es_ES is not installed in this database")
        self.user_a.write({"lang": "es_ES"})
        self.authenticate(self.user_a.login, "SessionsA6602")
        resp = self._list_page(sessions=[])
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Sesiones", resp.text)
        self.assertIn("Sin sesiones", resp.text)
        # The English source strings must not leak into the Spanish page.
        self.assertNotIn("No sessions", resp.text)