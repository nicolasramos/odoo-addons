# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Artifact lifecycle, company isolation and retention (NRA-5685).

Three invariants are under test here, and each one has to survive a plain
``write()`` — a rule enforced only by a button is not a rule:

1. Role and state agree. A change is born ``proposed`` because nobody has
   approved it yet; a document or a check is born ``applied`` because there is
   nothing to approve; a proof must name the change it proves.
2. An artifact never crosses a company, not even for an administrator of
   another one. The owner-only rules already isolate by user; company is a
   second, independent axis.
3. Retention archives, it never deletes.
"""

from datetime import timedelta

from odoo import exceptions, fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestArtifactLifecycle(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env["res.company"].create({"name": "Artifact Co A"})
        cls.company_b = cls.env["res.company"].create({"name": "Artifact Co B"})
        cls.user_a = cls.env["res.users"].create(
            {
                "name": "Artifact User A",
                "login": "artifact_lifecycle_a@example.com",
                "company_id": cls.company_a.id,
                "company_ids": [(4, cls.company_a.id)],
            }
        )
        cls.user_b = cls.env["res.users"].create(
            {
                "name": "Artifact User B",
                "login": "artifact_lifecycle_b@example.com",
                "company_id": cls.company_b.id,
                "company_ids": [(4, cls.company_b.id)],
            }
        )
        cls.admin = cls.env.ref("base.user_admin")
        # The company rule reads company_ids, an explicit list: an administrator
        # who is not a member of company A sees nothing of company A. Give the
        # administrator both companies so the test exercises the rule instead of
        # an empty list, and keep a third company nobody belongs to for the
        # negative case.
        cls.company_c = cls.env["res.company"].create({"name": "Artifact Co C"})
        cls.admin.write(
            {"company_ids": [(4, cls.company_a.id), (4, cls.company_b.id)]}
        )
        # User B owns the artifact in company C too: without the membership the
        # create is refused before the rule is ever exercised.
        cls.user_b.write({"company_ids": [(4, cls.company_c.id)]})

    def _make(self, **vals):
        vals.setdefault("name", "Artifact")
        return (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create(vals)
        )

    # --- role and state must agree ---

    def test_change_is_born_proposed(self):
        artifact = self._make(artifact_role="change")
        self.assertEqual(artifact.state, "proposed")

    def test_document_and_check_are_born_applied(self):
        for role in ("document", "check"):
            with self.subTest(role=role):
                artifact = self._make(artifact_role=role)
                self.assertEqual(artifact.state, "applied")

    def test_proof_forces_applied_and_needs_a_change(self):
        artifact = self._make(
            artifact_role="proof",
            change_reference="CHG/00001",
            proof='{"module": "sale", "version": "18.0.1.0.0"}',
        )
        self.assertEqual(artifact.state, "applied")
        with self.assertRaises(exceptions.ValidationError):
            self._make(artifact_role="proof", name="Orphan proof")

    def test_write_cannot_strip_the_proof_of_its_change(self):
        """The invariant has to hold outside the create path too.

        A proof with no change reference is a claim about something that is not
        named; clearing the reference by ``write()`` would leave exactly that.
        """
        artifact = self._make(
            artifact_role="proof",
            change_reference="CHG/00005",
            proof='{"module": "sale"}',
        )
        with self.assertRaises(exceptions.ValidationError):
            artifact.write({"change_reference": False})

    def test_a_change_can_still_move_out_of_proposed(self):
        """Approving a change is the point of having one, so it must work."""
        artifact = self._make(artifact_role="change")
        artifact.write({"state": "applied"})
        self.assertEqual(artifact.state, "applied")

    def test_state_transition_records_when_it_happened(self):
        artifact = self._make(artifact_role="change")
        self.assertFalse(artifact.state_changed_at)
        artifact.action_reject()
        self.assertEqual(artifact.state, "rejected")
        self.assertTrue(artifact.state_changed_at)

    def test_reject_only_from_proposed(self):
        artifact = self._make(artifact_role="document")
        with self.assertRaises(exceptions.ValidationError):
            artifact.action_reject()

    # --- company isolation ---

    def test_other_company_is_invisible_even_to_an_administrator(self):
        """An administrator sees their companies, not every company.

        The administrator here belongs to A and B, so both are visible; company
        C is not one of theirs and its artifact must stay hidden. This is the
        reason the company rule is global: a non-global rule would be OR-ed with
        the administrator rule and would let them see everything.
        """
        mine = self._make(name="Mine")
        theirs = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_b)
            .with_company(self.company_b)
            .create({"name": "Theirs"})
        )
        stranger = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_b)
            .with_company(self.company_c)
            .create({"name": "Stranger"})
        )
        self.assertEqual(theirs.company_id, self.company_b)
        self.assertEqual(stranger.company_id, self.company_c)
        visible = self.env["odooclaw.artifact"].with_user(self.admin).search([])
        self.assertIn(mine, visible)
        self.assertIn(theirs, visible)
        self.assertNotIn(stranger, visible)

    def test_a_user_of_another_company_cannot_read_it(self):
        mine = self._make(name="Mine")
        with self.assertRaises(exceptions.AccessError):
            mine.with_user(self.user_b).read(["name"])

    def test_company_is_filled_from_the_user(self):
        artifact = self._make(name="No company given")
        self.assertEqual(artifact.company_id, self.company_a)

    # --- retention ---

    def _set_state_changed_at(self, artifact, days_ago):
        """Move the timestamp directly, to age a row without waiting.

        The flush comes first: the preceding ``write()`` is still buffered, and
        updating the column underneath it would be overwritten when that write
        reaches the database. The invalidation then drops the cached value.
        """
        artifact.flush_recordset(["state_changed_at"])
        self.env.cr.execute(
            "UPDATE odooclaw_artifact SET state_changed_at = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(days=days_ago), artifact.id),
        )
        artifact.invalidate_recordset(["state_changed_at"])

    def test_cron_archives_old_expired_and_only_those(self):
        expired = self._make(name="Expired")
        expired.write({"state": "expired"})
        self._set_state_changed_at(expired, 120)

        fresh_expired = self._make(name="Fresh expired")
        fresh_expired.write({"state": "expired"})

        applied = self._make(name="Applied stays")
        applied.action_expire()

        self.env["ir.config_parameter"].sudo().set_param(
            "odooclaw.artifact_retention_days", "90"
        )
        self.env["odooclaw.artifact"]._cron_archive_expired()

        self.assertFalse(expired.active, "old expired must be archived")
        self.assertTrue(fresh_expired.active, "recent expired must stay")
        self.assertTrue(applied.active, "applied must never be archived")
        self.assertTrue(
            self.env["odooclaw.artifact"].with_user(self.admin).search_count(
                [("id", "in", [expired.id, fresh_expired.id, applied.id])]
            ),
            "nothing may be deleted",
        )

    def test_retention_days_is_configurable(self):
        artifact = self._make(name="Edge expired")
        artifact.write({"state": "expired"})
        self._set_state_changed_at(artifact, 10)
        self.env["ir.config_parameter"].sudo().set_param(
            "odooclaw.artifact_retention_days", "5"
        )
        self.env["odooclaw.artifact"]._cron_archive_expired()
        self.assertFalse(artifact.active)

    # --- proof deduplication ---

    def test_retrying_a_proof_does_not_duplicate_it(self):
        first = self._make(
            artifact_role="proof",
            change_reference="CHG/00002",
            proof='{"module": "sale"}',
        )
        second = self._make(
            artifact_role="proof",
            change_reference="CHG/00002",
            proof='{"module": "sale"}',
        )
        self.assertEqual(first.id, second.id)

    def test_different_proofs_are_kept_apart(self):
        first = self._make(
            artifact_role="proof", change_reference="CHG/00003", proof='{"a": 1}'
        )
        other = self._make(
            artifact_role="proof", change_reference="CHG/00004", proof='{"a": 1}'
        )
        self.assertNotEqual(first.id, other.id)

    def test_a_proof_does_not_reuse_another_company_s_change(self):
        """A change reference is unique within a company, not across companies.

        The dedup search runs under ``sudo()`` because the row was filed
        through the service path (the record rules would hide it from a bot
        acting on the owner's behalf), so matching on the reference alone
        would hand one company's evidence to another. The reuse is scoped to
        the company and the owner, so a user of company A who names a change
        reference owned by company B gets their own row, never B's payload.
        """
        victim = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_b)
            .with_company(self.company_b)
            .create(
                {
                    "name": "Victim proof",
                    "artifact_role": "proof",
                    "change_reference": "CHG/SHARED-1",
                    "proof": '{"secret": "B-only"}',
                }
            )
        )
        attacker = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create(
                {
                    "name": "Attacker proof",
                    "artifact_role": "proof",
                    "change_reference": "CHG/SHARED-1",
                    "proof": '{"secret": "A-only"}',
                }
            )
        )
        self.assertNotEqual(
            attacker.id, victim.id, "company A reused company B's proof row"
        )
        self.assertEqual(attacker.company_id, self.company_a)
        self.assertNotIn("B-only", attacker.proof or "")

    def test_a_spoofed_user_id_does_not_reach_another_users_proof(self):
        """A non-sudo caller must not be able to name another user's id.

        The dedup search runs under ``sudo()``, which bypasses the record
        rules. Before the fix it trusted ``user_id``/``company_id`` from the
        vals, so an internal user (the ACL gives ``group_user`` create) could
        spoof them and have ``create()`` hand back another company's proof row
        without ever creating one — the own-only rule never fired and the
        payload was readable. The search is now pinned to the caller's own
        identity unless it is the system, so spoofed vals resolve to nothing.
        """
        self.env["odooclaw.artifact"].with_user(self.user_b).with_company(
            self.company_b
        ).create(
            {
                "name": "Victim proof",
                "artifact_role": "proof",
                "change_reference": "CHG/SPOOF-1",
                "proof": '{"secret": "B-only"}',
            }
        )
        found = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            ._find_reusable_proof(
                {
                    "artifact_role": "proof",
                    "change_reference": "CHG/SPOOF-1",
                    "user_id": self.user_b.id,
                    "company_id": self.company_b.id,
                }
            )
        )
        self.assertFalse(
            found, "the dedup resolved another user's proof row from spoofed vals"
        )

    def test_a_sudo_create_still_reuses_theOwners_proof(self):
        """The service path names the owner in the vals and must keep deduping.

        The fix branches on ``env.su``: a sudo caller (the controller /
        gateway, authenticated by token) is trusted to act for the user it
        names, so retrying an apply on someone's behalf still reuses that
        person's row instead of filing a duplicate.
        """
        victim = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_b)
            .with_company(self.company_b)
            .create(
                {
                    "name": "Victim proof",
                    "artifact_role": "proof",
                    "change_reference": "CHG/SUDO-1",
                    "proof": '{"module": "sale"}',
                }
            )
        )
        reused = (
            self.env["odooclaw.artifact"]
            .sudo()
            .with_company(self.company_b)
            .create(
                {
                    "name": "Victim proof retry",
                    "artifact_role": "proof",
                    "user_id": self.user_b.id,
                    "company_id": self.company_b.id,
                    "change_reference": "CHG/SUDO-1",
                    "proof": '{"module": "sale"}',
                }
            )
        )
        self.assertEqual(
            reused.id, victim.id, "a sudo create did not reuse the owner's row"
        )

    # --- hard delete is gone ---

    def test_internal_users_cannot_delete(self):
        artifact = self._make(name="Cannot delete me")
        with self.assertRaises(exceptions.AccessError):
            artifact.with_user(self.user_a).unlink()

@tagged("post_install", "-at_install")
class TestArtifactTranslation(TransactionCase):
    """The new labels are read in Spanish on the server, not in the file.

    The check is made through ``fields_get`` with ``lang='es_ES'`` because that
    is what the interface actually renders; a ``.po`` that looks right on disk
    can still be ignored by the loader.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.lang = cls.env["res.lang"].search([("code", "=", "es_ES")], limit=1)

    def test_new_labels_are_translated(self):
        if not self.lang:
            self.skipTest("es_ES is not installed in this database")
        self.env["res.users"].sudo().write({"lang": "es_ES"})
        fields = (
            self.env["odooclaw.artifact"]
            .with_context(lang="es_ES")
            .fields_get(["state", "artifact_role", "session_id", "proof"])
        )
        self.assertEqual(fields["state"]["string"], "Estado")
        self.assertEqual(fields["artifact_role"]["string"], "Rol")
        self.assertEqual(fields["session_id"]["string"], "Sesión")
        self.assertEqual(fields["proof"]["string"], "Prueba")

    def test_selection_values_are_translated(self):
        if not self.lang:
            self.skipTest("es_ES is not installed in this database")
        model = self.env["odooclaw.artifact"].with_context(lang="es_ES")
        labels = dict(model._fields["state"]._description_selection(model.env))
        self.assertEqual(labels.get("proposed"), "Propuesto")
        self.assertEqual(labels.get("applied"), "Aplicado")
        self.assertEqual(labels.get("rejected"), "Rechazado")
        self.assertEqual(labels.get("expired"), "Caducado")

        roles = dict(model._fields["artifact_role"]._description_selection(model.env))
        self.assertEqual(roles.get("change"), "Cambio propuesto")
        self.assertEqual(roles.get("proof"), "Prueba de apply")


@tagged("post_install", "-at_install")
class TestArtifactViews(TransactionCase):
    """The list shows the two new axes and the search offers the filters.

    Read through ``get_view`` rather than by looking at the XML: a filter
    declared on a search view that is never inherited, or shadowed by another
    search view on the same model, is dead in the running client while the XML
    still reads correctly. This asks Odoo what it would actually hand the browser.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.model = cls.env["odooclaw.artifact"]

    def _view(self, view_type):
        """Resolve the combined architecture Odoo would hand the browser.

        ``_get_view`` returns ``(arch, view_record)`` and resolves the view the
        same way the client does, including every inherited view. Reading the
        XML file directly would not catch a view that is never loaded.
        """
        arch, _ = self.model._get_view(None, view_type)
        self.assertTrue(arch, f"no {view_type} view resolved")
        return arch

    def test_list_shows_role_and_state(self):
        # 16.0 names the list view type "tree" (17+ renamed it to "list").
        arch = self._view("tree")
        listed = {node.attrib.get("name") for node in arch.iter("field")}
        for column in ("artifact_role", "state", "session_id"):
            self.assertIn(column, listed, f"the list does not show {column}")

    def test_search_offers_session_type_and_state_filters(self):
        arch = self._view("search")
        searchable = {node.attrib.get("name") for node in arch.iter("field")}
        # Search by title and by plain text, plus the session link.
        for name in ("name", "plain_text", "session_id"):
            self.assertIn(name, searchable, f"cannot search by {name}")

        filters = {
            node.attrib.get("name"): node.attrib.get("domain")
            for node in arch.iter("filter")
        }
        for name in ("proposed", "applied", "rejected", "expired"):
            self.assertIn(name, filters, f"no filter for the {name} state")
            self.assertIn("state", filters[name] or "", f"the {name} filter is not on state")
        # The role axis is filtered through the pre-existing type filters.
        for name in ("document", "table", "code"):
            self.assertIn(name, filters, f"no filter for the {name} type")

    def test_session_can_group_the_list(self):
        arch = self._view("search")
        contexts = [
            node.attrib.get("context")
            for node in arch.iter("filter")
            if (node.attrib.get("name") or "").startswith("group_")
        ]
        self.assertTrue(
            any("session_id" in (context or "") for context in contexts),
            "the list cannot be grouped by session",
        )

    def test_form_resolves_through_the_client_path(self):
        """The client path evaluates the modifiers; the raw arch does not.

        ``_get_view`` hands back the architecture as written, so a modifier in
        the 17+ syntax (``invisible="state != 'proposed'"``) survives it
        untouched and the list/search tests above stay green while the form is
        broken in front of the user. ``fields_view_get`` is the route the
        browser actually takes and it evaluates those modifiers, so a modifier
        in the wrong syntax fails here instead of on the screen.
        """
        view = self.env["odooclaw.artifact"].fields_view_get(view_type="form")
        self.assertTrue(view.get("arch"), "the form view did not resolve")
        # The statusbar and the two lifecycle buttons must reach the client.
        arch = view["arch"]
        self.assertIn('name="state"', arch, "the form has no state statusbar")
        self.assertIn("action_reject", arch, "the Reject button is missing")
        self.assertIn("action_expire", arch, "the Expire button is missing")


@tagged("post_install", "-at_install")
class TestArtifactProofIntegrity(TransactionCase):
    """The proof is evidence, not a note — spec 4.4 asks it read-only.

    Read-only in the view alone would leave the XML-RPC path open, so the
    immutability is enforced where every path goes through: ``write()``.
    The screen path gets its own rule: a hand-made change is born waiting
    for a decision, because the statusbar sends the field default on create
    and would otherwise file it as already applied.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env["res.company"].create({"name": "Proof Co A"})
        cls.user_a = cls.env["res.users"].create(
            {
                "name": "Proof User A",
                "login": "proof_integrity_a@example.com",
                "company_id": cls.company_a.id,
                "company_ids": [(4, cls.company_a.id)],
            }
        )

    def _proof(self, reference="CHG-5685-0001"):
        return (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create(
                {
                    "name": "Apply proof",
                    "artifact_role": "proof",
                    "change_reference": reference,
                    "proof": '{"module": "sale", "version": "18.0.1.0.0"}',
                }
            )
        )

    # --- the form must not offer an editable evidence box ---

    def test_proof_is_readonly_for_the_user(self):
        view = self.env["odooclaw.artifact"].fields_get(["proof"])
        self.assertTrue(
            view["proof"]["readonly"],
            "the form would let a user rewrite the evidence by hand",
        )

    def test_the_form_node_marks_the_proof_readonly(self):
        arch, _ = self.env["odooclaw.artifact"]._get_view(None, "form")
        nodes = [
            node for node in arch.iter("field")
            if node.attrib.get("name") == "proof"
        ]
        self.assertTrue(nodes, "the form does not show the proof")
        self.assertTrue(
            nodes[0].attrib.get("readonly"),
            "the proof node reaches the client without readonly",
        )

    # --- the same invariant through the API, not only the form ---

    def test_a_user_cannot_rewrite_a_stored_proof(self):
        proof = self._proof()
        with self.assertRaises(exceptions.ValidationError):
            proof.with_user(self.user_a).write({"proof": '{"module": "tampered"}'})

    def test_a_user_cannot_erase_a_stored_proof(self):
        proof = self._proof()
        with self.assertRaises(exceptions.ValidationError):
            proof.with_user(self.user_a).write({"proof": False})

    def test_the_system_path_can_still_file_a_proof(self):
        """The guard blocks people, not migrations or admin tooling."""
        proof = self._proof()
        proof.sudo().write({"proof": '{"module": "sale", "version": "next"}'})
        self.assertIn("next", proof.proof)

    # --- the screen path: a hand-made change is born waiting ---

    def test_hand_made_change_is_born_proposed(self):
        record = self.env["odooclaw.artifact"].new({"artifact_role": "change"})
        record._onchange_artifact_role()
        self.assertEqual(record.state, "proposed")

    def test_changing_the_role_of_a_stored_artifact_does_not_reopen_it(self):
        change = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create({"name": "Change", "artifact_role": "change"})
        )
        change.write({"state": "applied"})
        record = self.env["odooclaw.artifact"].browse(change.id)
        record._onchange_artifact_role()
        self.assertEqual(record.state, "applied")
