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

    def _make_proof(self, reference, proof='{"module": "sale"}', name="Apply proof"):
        """A proof is evidence: only the system path files one (NRA-6604).

        The engine files proofs through ``sudo()``; the tests that need a
        stored proof go through the same route instead of the user one.
        """
        return (
            self.env["odooclaw.artifact"]
            .sudo()
            .with_company(self.company_a)
            .create(
                {
                    "name": name,
                    "user_id": self.user_a.id,
                    "company_id": self.company_a.id,
                    "artifact_role": "proof",
                    "change_reference": reference,
                    "proof": proof,
                }
            )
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
        artifact = self._make_proof(
            "CHG/00001", proof='{"module": "sale", "version": "18.0.1.0.0"}'
        )
        self.assertEqual(artifact.state, "applied")
        # The coherence rule is the system path's too: a proof still names a
        # change, even when sudo() files it.
        with self.assertRaises(exceptions.ValidationError):
            self._make_proof("", name="Orphan proof")

    def test_write_cannot_strip_the_proof_of_its_change(self):
        """The invariant has to hold outside the create path too.

        A proof with no change reference is a claim about something that is not
        named; clearing the reference by ``write()`` would leave exactly that.
        """
        artifact = self._make_proof("CHG/00005", proof='{"module": "sale"}')
        with self.assertRaises(exceptions.ValidationError):
            artifact.with_user(self.user_a).write({"change_reference": False})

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
        first = self._make_proof("CHG/00002", proof='{"module": "sale"}')
        second = self._make_proof("CHG/00002", proof='{"module": "sale"}')
        self.assertEqual(first.id, second.id)

    def test_different_proofs_are_kept_apart(self):
        first = self._make_proof("CHG/00003", proof='{"a": 1}')
        other = self._make_proof("CHG/00004", proof='{"a": 1}')
        self.assertNotEqual(first.id, other.id)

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

    def test_the_proof_card_labels_are_translated(self):
        """The readable card reads in the user's language (NRA-6604, CA13).

        The labels are code translations, loaded from the module catalogs the
        same way the interface loads them; the test activates es_ES in its own
        transaction instead of requiring a database that already has it.
        """
        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"]._load_module_terms(
            ["mail_bot_odooclaw"], ["es_ES"]
        )
        proof = (
            self.env["odooclaw.artifact"]
            .sudo()
            .create(
                {
                    "name": "Apply proof",
                    "artifact_role": "proof",
                    "change_reference": "CHG-6604-CARD",
                    "proof": '{"module": "sale", "version": "18.0.1.10.0", "rows": 3}',
                }
            )
        )
        es = proof.with_context(lang="es_ES").proof_display
        for label in ("Módulo", "Versión", "Filas"):
            self.assertIn(label, es, f"the es_ES card lacks {label}")
        proof.invalidate_recordset(["proof_display"])
        en = proof.with_context(lang="en_US").proof_display
        for label in ("Module", "Version", "Rows"):
            self.assertIn(label, en, f"the en_US card lacks {label}")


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
    NRA-6604 closes the rest of the same invariant: a user route cannot
    create a proof, cannot repoint the change a stored proof names, cannot
    change its role, and cannot turn an artifact into a proof by hand —
    while writing a value that is already stored stays a no-op. ``sudo()``
    (the gateway, migrations, admin tooling) remains the repair path.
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

    def _proof(self, reference="CHG-5685-0001", proof='{"module": "sale", "version": "18.0.1.0.0"}'):
        """A stored proof, filed through the system path (NRA-6604).

        A proof is evidence: only ``sudo()`` files one, the route the gateway
        and the migrations use. The user route is what the guards below test.
        """
        return (
            self.env["odooclaw.artifact"]
            .sudo()
            .with_company(self.company_a)
            .create(
                {
                    "name": "Apply proof",
                    "user_id": self.user_a.id,
                    "company_id": self.company_a.id,
                    "artifact_role": "proof",
                    "change_reference": reference,
                    "proof": proof,
                }
            )
        )

    def _document(self, name="Document", **vals):
        return (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create(dict(vals, name=name))
        )

    # --- the form must not offer an editable evidence box ---

    def test_proof_is_readonly_for_the_user(self):
        view = self.env["odooclaw.artifact"].fields_get(["proof"])
        self.assertTrue(
            view["proof"]["readonly"],
            "the form would let a user rewrite the evidence by hand",
        )

    def test_the_form_shows_the_readable_proof_card(self):
        """The block reads as a card, not as a line of raw JSON (NRA-6604).

        The raw field is no longer offered on the form: the card carries the
        labels, the values and the indented JSON, all as text.
        """
        arch, _ = self.env["odooclaw.artifact"]._get_view(None, "form")
        card = [
            node for node in arch.iter("field")
            if node.attrib.get("name") == "proof_display"
        ]
        self.assertTrue(card, "the form does not show the readable proof card")
        raw = [
            node for node in arch.iter("field")
            if node.attrib.get("name") == "proof"
        ]
        self.assertFalse(raw, "the form still shows the raw proof JSON line")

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

    # --- NRA-6604: the reference of a stored proof is frozen for users ---

    def test_a_user_cannot_repoint_a_stored_proof(self):
        proof = self._proof()
        with self.assertRaises(exceptions.ValidationError):
            proof.with_user(self.user_a).write({"change_reference": "CHG-OTHER"})
        self.assertEqual(proof.change_reference, "CHG-5685-0001")

    def test_a_user_can_write_the_same_change_reference(self):
        """The guard only complains when something would change (CA2)."""
        proof = self._proof()
        proof.with_user(self.user_a).write(
            {"change_reference": "CHG-5685-0001"}
        )
        self.assertEqual(proof.change_reference, "CHG-5685-0001")

    def test_a_user_cannot_change_the_role_of_a_stored_proof(self):
        proof = self._proof()
        for role in ("document", "change", "check"):
            with self.subTest(role=role):
                with self.assertRaises(exceptions.ValidationError):
                    proof.with_user(self.user_a).write({"artifact_role": role})
                self.assertEqual(proof.artifact_role, "proof")

    def test_a_user_cannot_turn_an_artifact_into_a_proof(self):
        doc = self._document()
        with self.assertRaises(exceptions.ValidationError):
            doc.with_user(self.user_a).write(
                {"artifact_role": "proof", "change_reference": "CHG-9999"}
            )
        self.assertEqual(doc.artifact_role, "document")

    # --- NRA-6604: the same value is a no-op, a different one is not ---

    def test_a_user_can_write_the_same_proof(self):
        proof = self._proof()
        proof.with_user(self.user_a).write(
            {"proof": '{"module": "sale", "version": "18.0.1.0.0"}'}
        )
        self.assertEqual(proof.proof, '{"module": "sale", "version": "18.0.1.0.0"}')

    def test_a_user_cannot_empty_a_stored_proof_with_an_empty_string(self):
        proof = self._proof()
        with self.assertRaises(exceptions.ValidationError):
            proof.with_user(self.user_a).write({"proof": ""})

    def test_a_batch_write_is_rejected_as_a_whole(self):
        first = self._proof(reference="CHG-5685-0001")
        second = self._proof(
            reference="CHG-5685-0002", proof='{"module": "purchase"}'
        )
        batch = self.env["odooclaw.artifact"].browse([first.id, second.id])
        with self.assertRaises(exceptions.ValidationError):
            batch.with_user(self.user_a).write(
                {
                    "proof": '{"module": "sale", "version": "18.0.1.0.0"}',
                    "tag_list": "x",
                }
            )
        first.invalidate_recordset(["proof", "tag_list"])
        second.invalidate_recordset(["proof", "tag_list"])
        self.assertEqual(first.proof, '{"module": "sale", "version": "18.0.1.0.0"}')
        self.assertEqual(second.proof, '{"module": "purchase"}')
        self.assertFalse(first.tag_list)
        self.assertFalse(second.tag_list)

    # --- NRA-6604: a user cannot file evidence under any role ---

    def test_a_user_cannot_create_a_proof(self):
        with self.assertRaises(exceptions.ValidationError):
            self.env["odooclaw.artifact"].with_user(self.user_a).with_company(
                self.company_a
            ).create(
                {
                    "name": "Fake proof",
                    "artifact_role": "proof",
                    "change_reference": "CHG-6604-FALSA",
                    "proof": '{"module": "sale"}',
                }
            )
        self.assertFalse(
            self.env["odooclaw.artifact"]
            .sudo()
            .search_count([("change_reference", "=", "CHG-6604-FALSA")]),
            "a fabricated proof must not leave a row behind",
        )

    def test_a_user_cannot_create_an_artifact_with_proof_content(self):
        with self.assertRaises(exceptions.ValidationError):
            self.env["odooclaw.artifact"].with_user(self.user_a).with_company(
                self.company_a
            ).create({"name": "Doc with proof", "proof": '{"module": "sale"}'})
        self.assertFalse(
            self.env["odooclaw.artifact"]
            .sudo()
            .search_count([("name", "=", "Doc with proof")]),
            "smuggled evidence must not leave a row behind",
        )

    def test_the_system_path_can_repoint_a_stored_proof(self):
        """sudo() stays the repair path for a wrong datum (CA9)."""
        proof = self._proof()
        proof.sudo().write({"change_reference": "CHG-REPAIRED"})
        self.assertEqual(proof.change_reference, "CHG-REPAIRED")

    def test_the_rule_messages_read_in_spanish(self):
        """CA7: with es_ES active the rule messages read in Spanish.

        The language is activated in the test's own transaction, so the check
        runs on any database, with or without es_ES installed.
        """
        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"]._load_module_terms(
            ["mail_bot_odooclaw"], ["es_ES"]
        )
        with self.assertRaises(exceptions.ValidationError) as caught:
            self.env["odooclaw.artifact"].with_user(self.user_a).with_company(
                self.company_a
            ).with_context(lang="es_ES").create(
                {
                    "name": "Fake proof",
                    "artifact_role": "proof",
                    "change_reference": "CHG-6604-ES",
                    "proof": '{"module": "sale"}',
                }
            )
        self.assertEqual(
            str(caught.exception),
            "Una prueba de apply es evidencia registrada por el motor: "
            "no se puede crear a mano.",
        )
        proof = self._proof()
        with self.assertRaises(exceptions.ValidationError) as caught:
            proof.with_user(self.user_a).with_context(lang="es_ES").write(
                {"change_reference": "CHG-OTRO"}
            )
        self.assertEqual(
            str(caught.exception),
            "Una prueba debe seguir nombrando el cambio que prueba: "
            "su referencia de cambio no se puede reescribir.",
        )

    # --- NRA-6604: expiring twice does not move the retention clock ---

    def _proposed(self, name):
        return self.env["odooclaw.artifact"].with_user(self.user_a).with_company(
            self.company_a
        ).create({"name": name, "artifact_role": "change"})

    def test_action_expire_keeps_the_first_clock(self):
        artifact = self._proposed("To expire")
        artifact.action_expire()
        self.assertEqual(artifact.state, "expired")
        # Read the clock back from the database: the comparison below is
        # between stored values, not between a cached one and a stored one.
        artifact.invalidate_recordset(["state_changed_at"])
        first_clock = artifact.state_changed_at
        self.assertTrue(first_clock)
        with self.assertRaises(exceptions.ValidationError):
            artifact.action_expire()
        artifact.invalidate_recordset(["state_changed_at"])
        self.assertEqual(
            artifact.state_changed_at,
            first_clock,
            "a second expiry must not move the retention clock",
        )

    def test_action_expire_works_from_proposed_applied_and_rejected(self):
        proposed = self._proposed("Expiry from proposed")
        applied = self._document(name="Expiry from applied")
        rejected = self._proposed("Expiry from rejected")
        rejected.action_reject()
        self.assertEqual(rejected.state, "rejected")
        for artifact in (proposed, applied, rejected):
            with self.subTest(before=artifact.state):
                artifact.action_expire()
                self.assertEqual(artifact.state, "expired")
                self.assertTrue(artifact.state_changed_at)

    def test_action_expire_batch_with_one_expired_expires_none(self):
        first = self._proposed("Batch first")
        second = self._proposed("Batch second")
        first.action_expire()
        first.invalidate_recordset(["state_changed_at"])
        first_clock = first.state_changed_at
        batch = self.env["odooclaw.artifact"].browse([first.id, second.id])
        with self.assertRaises(exceptions.ValidationError):
            batch.action_expire()
        first.invalidate_recordset(["state", "state_changed_at"])
        second.invalidate_recordset(["state", "state_changed_at"])
        self.assertEqual(first.state, "expired")
        self.assertEqual(first.state_changed_at, first_clock)
        self.assertEqual(second.state, "proposed")
        self.assertFalse(second.state_changed_at)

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
