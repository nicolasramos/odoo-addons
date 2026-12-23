# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Artifacts: what the assistant made, kept and findable.

A chat where the assistant builds something (a summary, a table, a snippet, a
small chart) loses it the moment the conversation scrolls. An artifact is that
thing stored on its own: named, typed, owned by the person who asked, linked to
the conversation it came from, and searchable later.

Storage is deliberately plain (HTML plus its plain-text twin) so an artifact
survives changes to whatever rendered it: it is a record in the database, not a
pointer to a screen.
"""

import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import html2plaintext

_logger = logging.getLogger(__name__)

ARTIFACT_TYPES = [
    ("document", "Document"),
    ("table", "Table"),
    ("code", "Code"),
    ("chart", "Chart"),
    ("other", "Other"),
]

# What the artifact means in the agent's flow, kept separate from artifact_type
# (what it is made of). A table can be the proof of an applied change: folding
# both into one selection would break the type filters to express that.
ARTIFACT_ROLES = [
    ("document", "Document"),
    ("change", "Proposed change"),
    ("check", "Check"),
    ("proof", "Apply proof"),
]

ARTIFACT_STATES = [
    ("proposed", "Proposed"),
    ("applied", "Applied"),
    ("rejected", "Rejected"),
    ("expired", "Expired"),
]

# The state a role starts in when the caller does not name one. A proposal waits
# for a decision; a document or a check has nothing to wait for.
DEFAULT_STATE_BY_ROLE = {
    "change": "proposed",
    "document": "applied",
    "check": "applied",
    "proof": "applied",
}

RETENTION_PARAM = "odooclaw.artifact_retention_days"
RETENTION_DEFAULT_DAYS = 90


class OdooClawArtifact(models.Model):
    _name = "odooclaw.artifact"
    _description = "OdooClaw Artifact"
    _order = "create_date desc, id desc"

    name = fields.Char(
        required=True,
        help="What the artifact is, in the words of whoever asked for it.",
    )
    artifact_type = fields.Selection(
        ARTIFACT_TYPES,
        default="document",
        required=True,
        help="Kind of artifact. Used to group and filter; it does not change how "
        "the content is stored.",
    )
    content = fields.Html(
        sanitize=True,
        help="The artifact itself, as HTML. Sanitized on write: an artifact is "
        "data, never code that runs.",
    )
    plain_text = fields.Text(
        compute="_compute_plain_text",
        store=True,
        help="Searchable text version of the content, kept in sync automatically.",
    )
    user_id = fields.Many2one(
        "res.users",
        string="Owner",
        default=lambda self: self.env.user,
        required=True,
        index=True,
        help="Person the artifact belongs to. Only they and administrators see "
        "it.",
    )
    channel_id = fields.Many2one(
        "mail.channel",
        string="Conversation",
        ondelete="set null",
        help="Chat where the artifact was created, when it came from one.",
    )
    message_id = fields.Many2one(
        "mail.message",
        string="Message",
        ondelete="set null",
        help="Message the artifact replies to, when it came from one.",
    )
    tag_list = fields.Char(
        string="Tags",
        help="Comma-separated tags to find the artifact later: customer, "
        "invoice, q3...",
    )
    active = fields.Boolean(
        default=True,
        help="Uncheck to archive the artifact without deleting it.",
    )
    session_id = fields.Char(
        string="Session",
        index=True,
        copy=False,
        help="Engine session this artifact belongs to. The session lives in the "
        "gateway, not here, so this is a reference and not a link: Odoo neither "
        "creates nor closes sessions.",
    )
    document = fields.Char(
        index=True,
        copy=False,
        help="Record the session was working on, when there is one "
        "(for example sale.order_21).",
    )
    artifact_role = fields.Selection(
        ARTIFACT_ROLES,
        string="Role",
        default="document",
        required=True,
        help="What the artifact means in the flow: a document, a change still "
        "to be approved, a check that ran, or the proof of what was applied. "
        "Independent of the artifact type.",
    )
    state = fields.Selection(
        ARTIFACT_STATES,
        string="State",
        default="applied",
        required=True,
        index=True,
        copy=False,
        help="Where the artifact stands. Set from the role when not given: a "
        "proposal waits for a decision, a document is already delivered.",
    )
    state_changed_at = fields.Datetime(
        string="State changed at",
        readonly=True,
        copy=False,
        help="When the state last changed. The retention cron reads this.",
    )
    change_reference = fields.Char(
        string="Change",
        index=True,
        copy=False,
        help="Ledger change this artifact came from, when it did.",
    )
    proof = fields.Text(
        string="Proof",
        readonly=True,
        help="JSON evidence of what was applied (module, version, and rows when "
        "the ledger records them). This module stores it and passes it on; it "
        "does not interpret it.",
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        index=True,
        default=lambda self: self._default_company_id(),
        help="Company the artifact belongs to. Artifacts never cross companies.",
    )

    @api.depends("content")
    def _compute_plain_text(self):
        for artifact in self:
            artifact.plain_text = html2plaintext(artifact.content or "")

    @api.model
    def _default_company_id(self):
        """The company the artifact is being written in.

        ``env.company`` and not the owner's main company: the active company is
        what the caller chose for this operation, and honouring it is what makes
        ``with_company()`` work. Reading the owner's company here would file
        every artifact under their main company no matter where it was created.
        """
        return self.env.company

    @api.constrains("company_id")
    def _check_company_required(self):
        """Company is mandatory, but the column stays nullable.

        Adding a NOT NULL column to a table that already has rows is the
        upgrade failure this avoids. The constraint is what enforces the rule
        from now on, and the migration backfills the existing rows.
        """
        for artifact in self:
            if not artifact.company_id:
                raise ValidationError(_("An artifact must belong to a company."))

    @api.model_create_multi
    def create(self, vals_list):
        """Create the artifacts, reusing a proof that is already stored.

        Every incoming row is answered, in the order it arrived: a reused proof
        comes back as the row that already exists, so a caller that retries an
        apply gets the id of the evidence it already has instead of a second
        copy of it, or an empty recordset.
        """
        to_create = []
        reused = {}
        for index, vals in enumerate(vals_list):
            if not vals.get("user_id"):
                vals["user_id"] = self.env.uid
            if not vals.get("company_id"):
                vals["company_id"] = self._company_for(vals.get("user_id"))
            self._apply_role_defaults(vals)
            existing = self._find_reusable_proof(vals)
            if existing:
                reused[index] = existing
            else:
                to_create.append((index, vals))

        created = super().create([vals for _, vals in to_create])
        result = self.env["odooclaw.artifact"]
        position = 0
        for index in range(len(vals_list)):
            if index in reused:
                result += reused[index]
            else:
                result += created[position : position + 1]
                position += 1
        return result

    def write(self, vals):
        """Keep role and state coherent on the write path too.

        A rule that only ``create`` enforces is not a rule: anybody can bypass
        it with a plain ``write()``. Clearing the change reference is the case
        that matters most — it is how a proof would quietly stop naming the
        change it proves — so the check runs whenever any of the three fields it
        reads is touched, not only when the state moves.

        The proof itself is evidence, so it is immutable outside the system
        path: spec 4.4 asks it read-only, and a view-level ``readonly`` would
        still leave the XML-RPC ``write()`` open. Only ``env.su`` (migrations,
        admin tooling) may file one after the fact; the normal path creates it.
        """
        if "proof" in vals and not self.env.su:
            raise ValidationError(
                _("The proof of an applied change is evidence: it cannot be "
                  "rewritten or erased.")
            )
        touched = {"state", "artifact_role", "change_reference"} & set(vals)
        if touched:
            for artifact in self:
                merged = {
                    "artifact_role": vals.get("artifact_role", artifact.artifact_role),
                    "state": vals.get("state", artifact.state),
                    "change_reference": vals.get(
                        "change_reference", artifact.change_reference
                    ),
                }
                self._validate_role_state(merged)
        if "state" in vals and not vals.get("state_changed_at"):
            vals = dict(vals, state_changed_at=fields.Datetime.now())
        return super().write(vals)

    def _company_for(self, user_id):
        """The company the artifact belongs to.

        The active company wins whenever the owner is a member of it: that is
        the company the caller chose for the operation, and it is what makes
        ``with_company()`` work. The owner's own company is the fallback, for
        the path where the artifact is written for somebody else and the active
        company is not theirs (the gateway posts on behalf of the person in the
        conversation, so ``env.company`` there is the service's, not theirs).
        """
        if user_id:
            user = self.env["res.users"].sudo().browse(int(user_id)).exists()
            if user:
                if user.company_ids and self.env.company in user.company_ids:
                    return self.env.company.id
                if user.company_id:
                    return user.company_id.id
        return self.env.company.id

    def _apply_role_defaults(self, vals):
        """Fill in the state the role implies, then check the pair is coherent."""
        role = vals.get("artifact_role") or "document"
        vals["artifact_role"] = role
        if not vals.get("state"):
            vals["state"] = DEFAULT_STATE_BY_ROLE.get(role, "applied")
        self._validate_role_state(vals)
        return vals

    @api.onchange("artifact_role")
    def _onchange_artifact_role(self):
        """A proposal made by hand on the screen is born waiting for a decision.

        The statusbar sends the field default ("applied") on create, which
        would file a hand-made change as already applied — the opposite of
        what choosing the role meant, and with no Reject button to fix it.
        On a NEW record the role decides the state, the same rule
        ``_apply_role_defaults`` applies on the API path. A stored artifact
        is left alone: re-editing its role must not reopen evidence that was
        already applied or decided.

        ``self.id`` is the new-record test: on an unsaved record it is a
        ``NewId``, whose ``__bool__`` is False (odoo/models.py); on a stored
        record it is the int id. ``_id`` does not exist on Odoo 18 models.
        """
        if not self.id:
            self.state = DEFAULT_STATE_BY_ROLE.get(
                self.artifact_role, "applied"
            )

    def _validate_role_state(self, vals):
        """What a ``proof`` is, and what it may not stop being.

        The proof is the only role with a hard rule, because it is the one that
        carries evidence: it must name the change it proves and it is always
        applied. A ``change`` being born ``proposed`` is a default at creation
        (see ``DEFAULT_STATE_BY_ROLE``), not a chain it can never leave —
        approving it is exactly what moves it to ``applied``.

        Both paths go through here so a ``write()`` cannot drop the
        change reference and leave an orphan piece of evidence behind.
        """
        role = vals.get("artifact_role")
        state = vals.get("state")
        if role != "proof":
            return
        if not (vals.get("change_reference") or "").strip():
            raise ValidationError(
                _("A proof must name the change it proves "
                  "(the change reference is required).")
            )
        if state and state != "applied":
            raise ValidationError(
                _("A proof is always applied; it cannot be %s.") % state
            )

    def _find_reusable_proof(self, vals):
        """The proof row already stored for this change, when there is one.

        The engine may call the endpoint twice for a single apply. Creating a
        second artifact each time would make the ledger look as though the
        change had been applied twice.

        The search runs under ``sudo()`` because the row was filed through the
        service path, where the record rules would otherwise hide it from a bot
        acting on the owner's behalf. ``sudo()`` also bypasses those rules, so
        the search must not trust ``user_id``/``company_id`` coming from the
        vals of a caller that is not the system: an internal user (the ACL gives
        ``group_user`` create) could spoof them and be handed another company's
        proof row, reading its payload. Only a sudo caller — the controller /
        gateway, authenticated by token — is trusted to name the owner in the
        vals; for everybody else the search is pinned to their own identity, so
        a spoofed create can never return someone else's row. The idempotency
        for the legitimate owner retrying (sudo or own context) is preserved.
        """
        if vals.get("artifact_role") != "proof":
            return None
        reference = (vals.get("change_reference") or "").strip()
        if not reference:
            return None
        if self.env.su:
            # Trusted service path: the caller names the owner it acts for.
            company_id = vals.get("company_id")
            user_id = vals.get("user_id")
        else:
            # Untrusted direct caller: never trust the vals' identity, pin to
            # the caller's own so a spoofed user_id cannot reach another row.
            # Odoo 16 rejects a record in a domain leaf, so pass the id.
            company_id = self.env.company.id
            user_id = self.env.uid
        if not company_id or not user_id:
            return None
        existing = self.sudo().search(
            [
                ("change_reference", "=", reference),
                ("company_id", "=", company_id),
                ("user_id", "=", user_id),
            ],
            limit=1,
        )
        return existing[:1] if existing else None

    def action_reject(self):
        for artifact in self:
            if artifact.state != "proposed":
                raise ValidationError(
                    _("Only a proposed artifact can be rejected; this one is %s.")
                    % dict(ARTIFACT_STATES).get(artifact.state, artifact.state)
                )
        return self.write({"state": "rejected"})

    def action_expire(self):
        return self.write(
            {"state": "expired", "state_changed_at": fields.Datetime.now()}
        )

    @api.model
    def _cron_archive_expired(self):
        """Archive expired artifacts older than the retention window.

        Nothing is deleted: an artifact is evidence, and evidence is kept. The
        window is a parameter so an installation can hold on to them longer.
        """
        days = self._retention_days()
        cutoff = fields.Datetime.now() - timedelta(days=days)
        stale = (
            self.sudo()
            .with_context(active_test=False)
            .search(
                [
                    ("state", "=", "expired"),
                    ("state_changed_at", "<", cutoff),
                    ("active", "=", True),
                ]
            )
        )
        if stale:
            stale.write({"active": False})
        _logger.info(
            "odooclaw: archived %d expired artifacts older than %d days",
            len(stale),
            days,
        )
        return len(stale)

    @api.model
    def _retention_days(self):
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param(RETENTION_PARAM, "")
        )
        try:
            days = int(raw)
        except (TypeError, ValueError):
            return RETENTION_DEFAULT_DAYS
        return days if days > 0 else RETENTION_DEFAULT_DAYS

    def name_get(self):
        result = []
        for artifact in self:
            result.append((artifact.id, artifact.name or _("Untitled artifact")))
        return result
