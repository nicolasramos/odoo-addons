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

    def test_retention_falls_back_to_ninety_days(self):
        """CA11 (NRA-6600): an absent, empty or non-numeric parameter is 90.

        A typo in the parameter must not silently widen or shrink the window:
        the fallback is the documented default, and the cron keeps archiving
        only past it.
        """
        param = self.env["ir.config_parameter"].sudo()
        stale = self._make(name="Stale expired")
        stale.write({"state": "expired"})
        self._set_state_changed_at(stale, 95)
        recent = self._make(name="Recent expired")
        recent.write({"state": "expired"})
        self._set_state_changed_at(recent, 80)

        for raw in (False, "", "abc", "0", "-5"):
            param.set_param("odooclaw.artifact_retention_days", raw)
            self.env["odooclaw.artifact"]._cron_archive_expired()
            self.assertFalse(
                stale.active, "95 days must be archived with parameter %r" % raw
            )
            self.assertTrue(
                recent.active, "80 days must stay with parameter %r" % raw
            )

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

    def test_proof_reuse_does_not_cross_companies(self):
        """CA7 (NRA-6600, BLOQUEANTE): the reuse must not leak across companies.

        The engine may post a proof naming a change reference another company
        already proved. Handing back that company's row would answer the
        caller with a record it may not read — its name, company, owner and
        proof. The reuse is only allowed inside the caller's own company.
        """
        foreign = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_b)
            .with_company(self.company_b)
            .create(
                {
                    "name": "PROOF-B-TOP-SECRET",
                    "artifact_role": "proof",
                    "change_reference": "CHG/LEAK",
                    "proof": '{"secret": "company-b"}',
                }
            )
        )
        mine = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create(
                {
                    "name": "My proof",
                    "artifact_role": "proof",
                    "change_reference": "CHG/LEAK",
                    "proof": '{"secret": "company-a"}',
                }
            )
        )
        self.assertNotEqual(
            foreign.id, mine.id, "a foreign company proof must never be reused"
        )
        self.assertEqual(mine.user_id, self.user_a)
        self.assertEqual(mine.company_id, self.company_a)
        self.assertEqual(mine.proof, '{"secret": "company-a"}')
        self.assertEqual(
            self.env["odooclaw.artifact"]
            .sudo()
            .search_count([("change_reference", "=", "CHG/LEAK")]),
            2,
            "both proofs must be stored, one per company",
        )

    def test_proof_reuse_does_not_cross_users_of_one_company(self):
        """CA7: the reuse also stops at the user, inside one company.

        "Own only" is the first isolation axis: two users of the same company
        must not end up sharing a proof row through the change reference.
        """
        user_c = self.env["res.users"].create(
            {
                "name": "Artifact User C",
                "login": "artifact_lifecycle_c@example.com",
                "company_id": self.company_a.id,
                "company_ids": [(4, self.company_a.id)],
            }
        )
        first = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create(
                {
                    "name": "Proof A",
                    "artifact_role": "proof",
                    "change_reference": "CHG/TWIN",
                    "proof": '{"owner": "a"}',
                }
            )
        )
        second = (
            self.env["odooclaw.artifact"]
            .with_user(user_c)
            .with_company(self.company_a)
            .create(
                {
                    "name": "Proof C",
                    "artifact_role": "proof",
                    "change_reference": "CHG/TWIN",
                    "proof": '{"owner": "c"}',
                }
            )
        )
        self.assertNotEqual(
            first.id, second.id, "another user's proof must never be reused"
        )
        self.assertEqual(second.user_id, user_c)
        self.assertEqual(second.proof, '{"owner": "c"}')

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

        Odoo 20 kept ``_get_view`` on ``ir.ui.view`` only (the model-level
        shortcut is gone): it picks the lowest-priority primary view of the
        model and applies every view inheriting it on top, the same way the
        client does. Reading the XML file directly would not catch a view
        that is never loaded.
        """
        ir_ui_view = self.env["ir.ui.view"].sudo()
        view_id = ir_ui_view.default_view(self.model._name, view_type)
        self.assertTrue(view_id, f"no {view_type} view resolved")
        return ir_ui_view.browse(view_id)._get_combined_arch()

    def test_list_shows_role_and_state(self):
        arch = self._view("list")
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
        ir_ui_view = self.env["ir.ui.view"].sudo()
        view_id = ir_ui_view.default_view("odooclaw.artifact", "form")
        self.assertTrue(view_id, "no form view resolved")
        arch = ir_ui_view.browse(view_id)._get_combined_arch()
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


@tagged("post_install", "-at_install")
class TestArtifactMigrationBackfill(TransactionCase):
    """CA12 (NRA-6600): the migration gives legacy rows their owner's company.

    Odoo fills a new column with the field's default *before* the migration
    script runs (``odoo/orm/fields.py::_init_column_data``), so every legacy
    row already carries the main company by the time ``post-migrate.py`` sees
    it: ``company_id IS NULL`` no longer identifies them. The script must
    still put the owner's company on the row — the default is the schema
    sync's choice, not the owner's — and a second pass must change nothing.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_b = cls.env["res.company"].create({"name": "Mig Co B"})
        cls.user_b = cls.env["res.users"].create(
            {
                "name": "Mig User B",
                "login": "mig_user_b@example.com",
                "company_id": cls.company_b.id,
                "company_ids": [(4, cls.company_b.id)],
            }
        )

    def _run_migration(self):
        """Execute the 20.0.1.10.0 post-migrate script against this cursor."""
        import importlib.util
        import os

        path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "migrations",
            "20.0.1.10.0",
            "post-migrate.py",
        )
        spec = importlib.util.spec_from_file_location(
            "post_migrate_20_0_1_10", path
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, "20.0.1.9.0")

    def test_legacy_row_gets_the_owner_company_not_the_default(self):
        row = self.env["odooclaw.artifact"].create(
            {"name": "Legacy row", "user_id": self.user_b.id}
        )
        # The ORM column backfill leaves the main company on the row: this is
        # the state post-migrate.py actually finds during an upgrade. The
        # flush puts it in the database, where the migration's raw SQL reads
        # it — a buffered write would land after the script and win.
        row.write({"company_id": self.env.company.id})
        row.flush_recordset(["company_id"])
        self.assertEqual(row.company_id.id, self.env.company.id)

        self._run_migration()
        row.invalidate_recordset(["company_id"])
        self.assertEqual(
            row.company_id.id,
            self.company_b.id,
            "the migration must give the row its owner's company",
        )

        # CA12: a second pass changes nothing.
        self._run_migration()
        row.invalidate_recordset(["company_id"])
        self.assertEqual(row.company_id.id, self.company_b.id)
