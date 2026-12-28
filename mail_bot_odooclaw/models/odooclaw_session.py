# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""OdooClaw sessions, mirrored in Odoo (NRA-6780).

The gateway owns the sessions: it keeps the transcript, the proposed skills
and the applied changes. This model is a read-only mirror of the listing —
refreshed when the menu opens and when Synchronize is pressed, like the
scheduled tasks (NRA-6603) — so sessions live inside the web client instead
of a standalone QWeb page. The transcript is NOT mirrored: it is read live
from ``GET /sessions/<id>`` when a record is opened (D5), escaped as text and
never stored.

Isolation follows the artifacts: own rows for their user, everything within
the company for administrators, a global company rule on top, and a session
whose owner does not resolve to a ``res.users`` is mirrored for nobody
(C14). The gateway is always called with the server-side user — never with
an id coming from the browser.

The mirror is read-only at every route a user has (D8): create, write and
unlink raise unless the call comes from ``env.su`` (the synchronization and
tooling). A view-level ``readonly`` would still leave the XML-RPC open; this
guard is the invariant, and the test tries to salt it.
"""

import html
import logging
import re
from datetime import datetime, timezone
from urllib.parse import quote

import requests

from lxml import etree

from markupsafe import escape

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..utils.markdown_html import markdown_to_safe_html

_logger = logging.getLogger(__name__)

_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


def gateway_text_html(text):
    """Gateway text as formatted, safe HTML.

    The gateway mirrors what Odoo sent: old turns carry HTML line breaks and
    the assistant writes Markdown. Escape first (the Markdown renderer does),
    turn legacy <br> into real line breaks, then style the rest. Markup in a
    turn is text and never runs (C6).
    """
    raw = html.unescape(str(text or ""))
    raw = _BR_TAG_RE.sub("\n", raw)
    return markdown_to_safe_html(raw)



# Where the gateway's sessions API lives: the webhook URL this module already
# shares with the gateway (the sessions endpoints hang off it), overridable
# per installation like every other OdooClaw parameter (C21 adds no key).
DEFAULT_WEBHOOK_URL = "http://odooclaw:18790/webhook/odoo"

# The gateway pages the listing at 200 rows (spec §4: limit 1..200). The walk
# stops on a short page; MAX_PAGES is a safety cap against a gateway that
# never runs out (200 x 100 = 20k sessions, far beyond any real workspace).
PAGE_LIMIT = 200
MAX_PAGES = 100

# The detail answers with the last turns of the transcript (limit 1..500,
# gateway default 200). D5: the transcript is not paginated — what the detail
# returns is what the form shows.
DETAIL_LIMIT = 200

# C21: bounded on purpose — a hung gateway resolves in a visible error, never
# in a page that hangs. The old standalone controller used the same 5 s.
GATEWAY_TIMEOUT_SECONDS = 5

# The mirrored dimensions the dynamic search filters cover (C4).
FILTERED_FIELDS = ("channel", "state")


class SessionGatewayError(Exception):
    """The gateway refused, failed or could not be reached.

    ``message`` is what the user gets to see (the gateway's own error code
    when it answered); ``status_code`` is the HTTP status, when there was one.
    """

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class SessionGatewayClient:
    """Thin HTTP client for ``/sessions`` and ``/sessions/<id>`` (spec §4).

    Authentication is the ``X-OdooClaw-Token`` secret Odoo already shares
    with the gateway (``odooclaw.webhook_token``). An error answer is always
    ``{"ok": false, "error": "<code>"}``; the code becomes the message.
    """

    def __init__(self, env):
        icp = env["ir.config_parameter"].sudo()
        self.base_url = (
            icp.get_param("odooclaw.webhook_url", DEFAULT_WEBHOOK_URL) or ""
        ).rstrip("/")
        self.token = icp.get_param("odooclaw.webhook_token", "")

    # -- verbs ----------------------------------------------------------------

    def list_sessions(self, user_id=None, limit=PAGE_LIMIT, offset=0):
        """One page of the listing; answers ``(status_code, decoded_body)``.

        ``user_id`` is the owner assertion: omit it (administrators) and the
        gateway answers with the whole workspace (D3).
        """
        params = {"limit": limit, "offset": offset}
        if user_id:
            params["user_id"] = user_id
        status, data = self._request("GET", path="/sessions", params=params)
        if not isinstance((data or {}).get("sessions"), list):
            # Deletion-safety: an answer without the listing key must never be
            # read as "no sessions" — the sync would delete the mirror.
            raise SessionGatewayError(
                _("gateway error %s") % status, status_code=status
            )
        return status, data

    def get_session(self, session_id, user_id=None):
        """The detail of one session: ``{"session": {...}, "transcript": [...]}``.

        Answers the detail dict directly (the form compute consumes it) and
        raises :class:`SessionGatewayError` otherwise — a 404 carries the
        gateway's ``session_not_found`` code, which the form turns into "not
        available" (C19) rather than a crash.
        """
        params = {"limit": DETAIL_LIMIT}
        if user_id:
            params["user_id"] = user_id
        # safe="": the id travels as ONE path segment, never injected.
        status, data = self._request(
            "GET", path="/sessions/%s" % quote(str(session_id), safe=""), params=params
        )
        if not isinstance((data or {}).get("session"), dict):
            raise SessionGatewayError(
                _("gateway error %s") % status, status_code=status
            )
        return data

    # -- plumbing ---------------------------------------------------------------

    def _request(self, method, path="", params=None):
        if not self.base_url:
            raise SessionGatewayError(
                _("No gateway URL configured (odooclaw.webhook_url).")
            )
        url = self.base_url + path
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-OdooClaw-Token"] = self.token
        try:
            response = requests.request(
                method,
                url,
                params=params,
                headers=headers,
                timeout=GATEWAY_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            # This branch's convention (cron review r1, NRA-6710): the raw
            # connection detail goes to the log; the user only sees the
            # readable sentence.
            _logger.warning("OdooClaw gateway unreachable at %s: %r", url, exc)
            raise SessionGatewayError(
                _("Could not reach the OdooClaw gateway (%s)") % url
            ) from exc

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.status_code >= 400:
            reason = None
            if isinstance(data, dict):
                error = data.get("error")
                if isinstance(error, str) and error:
                    reason = error
            if response.status_code == 401:
                reason = _(
                    "The gateway rejected the credentials (401). Check "
                    "odooclaw.webhook_token on both sides."
                )
            raise SessionGatewayError(
                reason or _("gateway error %s") % response.status_code,
                status_code=response.status_code,
            )
        if not isinstance(data, dict) or data.get("ok") is False:
            # Deletion-safety again: a 200 that is not an ok answer must not
            # reach the reconciliation as "no sessions" (C16).
            code = data.get("error") if isinstance(data, dict) else None
            raise SessionGatewayError(
                (code if isinstance(code, str) and code else "")
                or _("gateway error %s") % response.status_code,
                status_code=response.status_code,
            )
        return response.status_code, data


class OdooclawSession(models.Model):
    _name = "odooclaw.session"
    _description = "OdooClaw Session"
    _order = "updated desc, id desc"

    gateway_id = fields.Char(
        string="Gateway ID",
        required=True,
        readonly=True,
        index=True,
        copy=False,
        help="Id of the session in the gateway. The mirror is keyed by it; "
        "the gateway stays the source of truth.",
    )
    subject = fields.Char(
        readonly=True,
        help="What the conversation is about, in the gateway's words.",
    )
    user_id = fields.Many2one(
        "res.users",
        string="User",
        required=True,
        index=True,
        default=lambda self: self.env.user,
        ondelete="cascade",
        help="Owner of the session. Only they and administrators of their "
        "companies see it.",
    )
    channel = fields.Char(
        readonly=True,
        index=True,
        help="Where the conversation happened (odoo, telegram, ...). The "
        "gateway's vocabulary: mirrored as it comes, never translated here.",
    )
    document = fields.Char(
        readonly=True,
        help="The record the session works on, as 'model/<id>' — linked on "
        "the form when the reader can see that record (C9).",
    )
    state = fields.Char(
        readonly=True,
        index=True,
        help="Gateway state (active, archived, ...): a vocabulary, not an "
        "Odoo selection, so it never ages against the gateway.",
    )
    last_message = fields.Text(
        string="Last message",
        readonly=True,
        help="The last thing said in the conversation.",
    )
    created = fields.Datetime(
        string="Created",
        readonly=True,
        help="When the session started (gateway time, RFC3339 UTC).",
    )
    updated = fields.Datetime(
        string="Updated",
        readonly=True,
        index=True,
        help="When the gateway last saw activity — the list orders by it.",
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        index=True,
        default=lambda self: self.env.company,
        required=True,
        help="Company the mirror row belongs to. Fixed at synchronization: "
        "changing the active company does not move a session.",
    )
    synced_date = fields.Datetime(
        string="Synchronized",
        readonly=True,
        help="When this row last heard from the gateway.",
    )

    # -- live detail (never stored: D5) -----------------------------------------

    document_display = fields.Html(
        string="Document",
        compute="_compute_document_display",
        sanitize=True,
        help="The document as a link when its record is readable, plain text "
        "otherwise — never an error (C9).",
    )
    transcript_display = fields.Html(
        string="Transcript",
        compute="_compute_gateway_detail",
        sanitize=True,
        help="The turns of the session, read live from the gateway when the "
        "record is opened, formatted safely (C5, C6).",
    )
    last_message_display = fields.Html(
        string="Last message",
        compute="_compute_last_message_display",
        sanitize=True,
        help="The last message as formatted, safe HTML: legacy line breaks "
        "and Markdown from the gateway, with markup escaped.",
    )
    skills_display = fields.Char(
        string="Skills proposed",
        compute="_compute_gateway_detail",
        help="Skills the session proposed, when the gateway's detail carries "
        "them.",
    )
    changes_display = fields.Char(
        string="Changes applied",
        compute="_compute_gateway_detail",
        help="Changes the session applied, when the gateway's detail carries "
        "them.",
    )
    artifacts_display = fields.Html(
        string="Artifacts of this session",
        compute="_compute_artifacts_display",
        sanitize=True,
        help="The local artifacts of the session and its owner, newest first "
        "(C8). Listed without sudo: the record rules apply.",
    )

    # -- read-only at every user route (D8/C15) -----------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        """The mirror is born only from the synchronization (``env.su``).

        No UI action and no RPC write may touch a row: the gateway is the
        source of truth, and a mirror anybody can edit is not a mirror.
        """
        if not self.env.su:
            raise AccessError(
                _(
                    "Sessions are a read-only mirror of the OdooClaw gateway: "
                    "they cannot be created, edited or deleted in Odoo."
                )
            )
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            raise AccessError(
                _(
                    "Sessions are a read-only mirror of the OdooClaw gateway: "
                    "they cannot be created, edited or deleted in Odoo."
                )
            )
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            raise AccessError(
                _(
                    "Sessions are a read-only mirror of the OdooClaw gateway: "
                    "they cannot be created, edited or deleted in Odoo."
                )
            )
        return super().unlink()

    @api.model
    def _drop_legacy_sessions_page(self):
        """Remove the pre-mirror standalone Sessions page leftovers (NRA-6780).

        A database installed from a build older than the mirror keeps the
        retired ``ir.actions.act_url`` (the menu used to open
        ``/odooclaw/sessions`` outside the web client) and its five QWeb
        templates: the module no longer defines them, so updating leaves them
        orphaned. The menu is re-pointed to the mirror action by the data
        files; this drops the leftovers and their external ids. Best effort:
        a cleanup never blocks the upgrade. Returns how many were removed.
        """
        legacy = (
            "sessions_layout",
            "sessions_list",
            "sessions_detail",
            "sessions_error",
            "sessions_denied",
            "action_odooclaw_sessions",
        )
        data_model = self.env["ir.model.data"].sudo()
        removed = 0
        for data in data_model.search(
            [("module", "=", "mail_bot_odooclaw"), ("name", "in", list(legacy))]
        ):
            record = self.env[data.model].sudo().browse(data.res_id).exists()
            if record:
                try:
                    record.unlink()
                except Exception:  # noqa: BLE001 - best effort, never block upgrade
                    _logger.warning(
                        "odooclaw: could not remove legacy %s", data.name
                    )
                    continue
            data.unlink()
            removed += 1
        return removed

    # -- presentation ------------------------------------------------------------

    @api.depends("document")
    def _compute_document_display(self):
        for row in self:
            href = self._document_href(row.document)
            if href:
                row.document_display = (
                    '<a href="%s" target="_blank" rel="noopener">%s</a>'
                    % (escape(href), escape(row.document or ""))
                )
            else:
                # C9: an unknown model, a missing id or an unreadable record
                # degrades to text — never an error.
                row.document_display = escape(row.document or "")

    def _document_href(self, document):
        """The /web# URL of a ``model/<id>`` document when it is readable.

        The search runs in the reader's environment: record rules and the
        company isolation decide readability, so a document of somebody else's
        company stays text (C9/C12). Odoo 20's ``browse().exists()`` does not
        apply ACLs or rules — the ``search()`` here is the readable check on
        every supported version.
        """
        model_name, _, raw_id = (document or "").partition("/")
        if not model_name or not raw_id.strip().isdigit():
            return ""
        try:
            record = self.env[model_name].search(
                [("id", "=", int(raw_id))], limit=1
            )
        except Exception:  # noqa: BLE001 — an unknown model is text, not a crash
            _logger.debug("Unresolvable document: %r", document)
            return ""
        if not record:
            return ""
        return "/web#id=%d&model=%s&view_type=form" % (record.id, model_name)

    @api.depends("gateway_id")
    def _compute_gateway_detail(self):
        """The live detail: ONE gateway call per record, on form open (D5).

        Nothing is stored: the transcript, the proposed skills and the applied
        changes live in the gateway. A failure is a visible warning inside the
        transcript area (C18) — never "No transcript", and never a crash that
        takes the rest of the form down.
        """
        user = self.env.user
        is_admin = user.has_group("base.group_system")
        # The owner assertion is the server-side user for a regular reader;
        # administrators read without it (the gateway would 404 it as "not
        # theirs", D3).
        owner_assertion = None if is_admin else str(user.id)
        client = SessionGatewayClient(self.env)
        for row in self:
            if not row.gateway_id:
                row.transcript_display = ""
                row.skills_display = ""
                row.changes_display = ""
                continue
            try:
                detail = client.get_session(row.gateway_id, user_id=owner_assertion)
            except SessionGatewayError as exc:
                row.transcript_display = self._transcript_error_html(exc)
                row.skills_display = ""
                row.changes_display = ""
                continue
            session = detail.get("session") or {}
            row.transcript_display = self._transcript_html(
                detail.get("transcript") or []
            )
            row.skills_display = self._display_list(session.get("skills_proposed"))
            row.changes_display = self._display_list(session.get("changes_applied"))

    @api.depends("last_message")
    def _compute_last_message_display(self):
        for row in self:
            row.last_message_display = gateway_text_html(row.last_message or "")

    def _transcript_html(self, turns):
        """The turns as formatted, safe HTML (C6: markup never runs)."""
        if not turns:
            # C7: an actually empty answer is the empty state, never an error.
            return "<p>%s</p>" % escape(_("No transcript"))
        parts = []
        for turn in turns:
            if not isinstance(turn, dict):
                continue
            role = str(turn.get("role") or "")
            label = {"user": _("User"), "assistant": _("Assistant")}.get(role, role)
            content = gateway_text_html(turn.get("content") or "")
            parts.append(
                '<div class="o_odooclaw_turn"><strong>%s</strong>%s</div>'
                % (escape(label), content)
            )
        return "".join(parts)

    def _transcript_error_html(self, exc):
        """C18/C19: the detail's failure is a visible warning, never silence."""
        if getattr(exc, "status_code", None) == 404:
            return (
                '<div class="alert alert-warning" role="alert">'
                "<strong>%s</strong><div>%s</div></div>"
                % (
                    escape(_("Session not available")),
                    escape(
                        _(
                            "This session does not exist, or you do not have "
                            "access to it."
                        )
                    ),
                )
            )
        return (
            '<div class="alert alert-danger" role="alert"><strong>%s</strong></div>'
            % escape(
                _("Could not load the session transcript from OdooClaw: %s") % exc
            )
        )

    def _display_list(self, value):
        """A gateway list of strings as one readable line ("" when absent)."""
        if isinstance(value, str):
            return value
        if not isinstance(value, (list, tuple)):
            return ""
        return ", ".join(str(entry) for entry in value if str(entry))

    @api.depends("gateway_id", "user_id")
    def _compute_artifacts_display(self):
        """The session's local artifacts, without sudo (D6/C8).

        The domain names the session and its owner; the record rules add the
        company isolation on top. No ``sudo()``: what the reader may not see
        must not leak through a link farm.
        """
        labels = self.env["odooclaw.artifact"].fields_get(["artifact_type", "state"])
        type_labels = dict(labels["artifact_type"]["selection"])
        state_labels = dict(labels["state"]["selection"])
        for row in self:
            if not row.gateway_id:
                row.artifacts_display = (
                    "<p>%s</p>" % escape(_("No artifacts in this session"))
                )
                continue
            artifacts = self.env["odooclaw.artifact"].search(
                [
                    ("session_id", "=", row.gateway_id),
                    ("user_id", "=", row.user_id.id),
                    ("active", "=", True),
                ],
                order="create_date desc, id desc",
            )
            parts = []
            for artifact in artifacts:
                href = "/web#id=%d&model=odooclaw.artifact&view_type=form" % artifact.id
                parts.append(
                    '<div><a href="%s" target="_blank" rel="noopener">%s</a>'
                    " — %s, %s</div>"
                    % (
                        escape(href),
                        escape(artifact.name or ""),
                        escape(
                            type_labels.get(
                                artifact.artifact_type, artifact.artifact_type
                            )
                        ),
                        escape(state_labels.get(artifact.state, artifact.state)),
                    )
                )
            if not parts:
                row.artifacts_display = (
                    "<p>%s</p>" % escape(_("No artifacts in this session"))
                )
            else:
                row.artifacts_display = "".join(parts)

    # -- synchronization (D2, D3, D4) ---------------------------------------------

    @api.model
    def _resolve_owner(self, raw_user_id):
        """The ``res.users`` a session's user_id string names, or nobody.

        The gateway keys sessions by the channel sender id, which for Odoo is
        the ``res.users.id`` — but a session from another channel, or one whose
        user was deleted, does not resolve. Those are mirrored for nobody,
        administrators included (C14), never guessed.
        """
        try:
            owner_id = int(str(raw_user_id).strip())
        except (TypeError, ValueError):
            return self.env["res.users"].browse()
        if owner_id <= 0:
            return self.env["res.users"].browse()
        return self.env["res.users"].sudo().browse(owner_id).exists()

    @api.model
    def _row_vals_from_gateway(self, session_data, owner):
        """The mirror row a gateway session answers: only what it says."""
        return {
            "gateway_id": session_data.get("id"),
            "subject": session_data.get("subject") or "",
            "channel": session_data.get("channel") or "",
            "document": session_data.get("document") or "",
            "state": session_data.get("state") or "",
            "last_message": session_data.get("last_message") or "",
            "created": self._parse_gateway_dt(session_data.get("created")),
            "updated": self._parse_gateway_dt(session_data.get("updated")),
            "user_id": owner.id,
            "company_id": self._company_for(owner.id),
            "synced_date": fields.Datetime.now(),
        }

    @api.model
    def _parse_gateway_dt(self, value):
        """RFC3339 string or epoch-ms int -> naive UTC datetime (Odoo's convention)."""
        if value in (None, ""):
            return False
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(
                value / 1000.0, tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M:%S")
        text = str(value).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            _logger.warning("Unparseable gateway datetime: %r", value)
            return False
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed.strftime("%Y-%m-%d %H:%M:%S")

    def _company_for(self, user_id):
        """The company the row belongs to (same resolution as artifacts).

        The active company wins whenever the owner is a member of it; the
        owner's own company is the fallback, for the path where the row is
        written for somebody else.
        """
        if user_id:
            user = self.env["res.users"].sudo().browse(int(user_id)).exists()
            if user:
                if user.company_ids and self.env.company in user.company_ids:
                    return self.env.company.id
                if user.company_id:
                    return user.company_id.id
        return self.env.company.id

    @api.model
    def _fetch_all_sessions(self, client, user_id):
        """The whole listing: limit=200 pages until a short one ends it (D4)."""
        sessions = []
        offset = 0
        for _page in range(MAX_PAGES):
            _status, data = client.list_sessions(
                user_id=user_id, limit=PAGE_LIMIT, offset=offset
            )
            page = data.get("sessions") or []
            sessions.extend(page)
            if len(page) < PAGE_LIMIT:
                return sessions
            offset += PAGE_LIMIT
        _logger.warning(
            "Sessions pagination stopped at %s pages (%s rows); the gateway "
            "may hold more.",
            MAX_PAGES,
            len(sessions),
        )
        return sessions

    @api.model
    def _sync_from_gateway(self):
        """Refresh the mirror. Raises UserError on failure (C16).

        The gateway is asked for the sessions of ``env.user.id`` — always the
        server-side user, never an id from the browser — or of the whole
        workspace for an administrator (D3). The listing is walked page by
        page (D4) BEFORE anything is written, so a gateway that fails deletes
        nothing. Rows the gateway no longer returns are deleted; owner and
        company stay what they were at creation (D2).
        """
        user = self.env.user
        is_admin = user.has_group("base.group_system")
        client = SessionGatewayClient(self.env)
        try:
            fetched = self._fetch_all_sessions(
                client, None if is_admin else str(user.id)
            )
        except SessionGatewayError as exc:
            raise UserError(
                _("Could not synchronize sessions with OdooClaw: %s") % exc
            ) from exc

        incoming = {}
        for session in fetched:
            if not isinstance(session, dict):
                continue
            gateway_id = session.get("id")
            if not gateway_id or gateway_id in incoming:
                continue
            owner = self._resolve_owner(session.get("user_id"))
            if not owner:
                continue  # C14: mirrored for nobody, administrators included
            if not is_admin and owner.id != user.id:
                # The gateway promised the user's own sessions; a (buggy)
                # answer with somebody else's must not land in the mirror.
                continue
            incoming[gateway_id] = self._row_vals_from_gateway(session, owner)

        # The reconciliation keys on gateway_id GLOBALLY (sudo): an
        # administrator mirrors rows owned by others, and a plain sync must
        # not mistake them for new.
        sudo_self = self.sudo()
        existing = (
            sudo_self.search([("gateway_id", "in", list(incoming))])
            if incoming
            else sudo_self.browse()
        )
        by_gateway_id = {row.gateway_id: row for row in existing}

        to_create = [
            vals
            for gateway_id, vals in incoming.items()
            if gateway_id not in by_gateway_id
        ]
        if to_create:
            sudo_self.create(to_create)

        for gateway_id, row in by_gateway_id.items():
            vals = dict(incoming[gateway_id])
            # Ownership and company are fixed at creation (D2).
            vals.pop("user_id", None)
            vals.pop("company_id", None)
            row.write(vals)

        # Vanished rows: only what the gateway dropped. An administrator's
        # fetch is the whole workspace, so every row outside it is stale; a
        # plain user's scope stops at their own rows, never touching what the
        # gateway owes somebody else.
        stale_domain = [("gateway_id", "not in", list(incoming))]
        if not is_admin:
            stale_domain.append(("user_id", "=", user.id))
        sudo_self.search(stale_domain).unlink()

    @api.model
    def _open_action(self):
        """The list action every entry point returns (the Scheduled Tasks pattern).

        It carries the XML action's help and search view: without them a menu
        opened with 0 sessions renders a bare table (NRA-6603 review note).
        """
        return {
            "type": "ir.actions.act_window",
            "name": _("Sessions"),
            "res_model": "odooclaw.session",
            "view_mode": "list,form",
            # clean_action enriches only the FIRST-level dict (utils.py generates
            # views from view_mode); a toast's nested params.next never passes
            # through it (NRA-6603 review r2). Carry them explicitly.
            "views": [[False, "list"], [False, "form"]],
            "target": "current",
            # sudo: plain users may not read ir.actions.act_window, and the
            # help is static copy shared with the XML action (single source).
            "help": self.env.ref(
                "mail_bot_odooclaw.action_odooclaw_session"
            ).sudo().help,
            "search_view_id": self.env.ref(
                "mail_bot_odooclaw.view_odooclaw_session_search"
            ).id,
        }

    @api.model
    def _sync_and_open(self):
        """Menu entry point: synchronize, then open the list (D2).

        A gateway that does not answer is a user error, never an empty list
        (C16).
        """
        self._sync_from_gateway()
        return self._open_action()

    def action_sync(self):
        """Synchronize button: refresh and reload the list."""
        self._sync_from_gateway()
        return self._open_action()

    def get_view(self, view_id=None, view_type="form", **options):
        """NRA-6780 (C4): dynamic channel/state search filters.

        A fixed list of channels and states would age against the gateway's
        vocabulary, so one ``<filter>`` per distinct value the rows the reader
        can see actually carry is injected here — and dropped when the value
        disappears from the mirror. The values come from ``read_group`` on this
        model: record rules apply, so an administrator of company A never sees
        company B's channels (C13). Any failure degrades to the filter-less
        view — a slightly poorer search beats a crashed screen.

        The web client loads views through ``get_views`` on the res model
        (``view_service.js``), which delegates to ``get_view``; overriding it
        here covers every entry point on Odoo 16 to 20, where ``ir.ui.view``
        no longer exposes ``fields_view_get`` (removed in 17+, and never the
        entry point of the modern client).
        """
        res = super().get_view(view_id=view_id, view_type=view_type, **options)
        if view_type != "search":
            return res
        try:
            arch = etree.fromstring(res["arch"].encode("utf-8"))
            if not self._inject_dynamic_filters(arch):
                return res
            # A fresh dict: the caller may hand the result to caches, and the
            # stored arch must never grow injected filters.
            return {**res, "arch": etree.tostring(arch, encoding="unicode")}
        except Exception:  # noqa: BLE001 — a filter-less view beats a crash
            _logger.warning("Could not inject dynamic session filters", exc_info=True)
            return res

    def _inject_dynamic_filters(self, arch):
        """Add the present-value filters; True when at least one was added."""
        root = arch  # the <search> element
        labels = {"channel": _("Channel"), "state": _("State")}

        # The filters go before the first grouping (or contextual filter), so
        # they read as one block above "Group by" — the position the static
        # arch already reserves for them.
        insert_at = None
        for index, child in enumerate(root):
            if child.tag == "group" or (
                child.tag == "filter" and child.get("context")
            ):
                insert_at = index
                break

        nodes = []
        for field_name in FILTERED_FIELDS:
            label = labels[field_name]
            # Odoo 20 made the aggregate method mandatory in read_group
            # specs ("Aggregate method is mandatory for 'channel'"): the
            # bare-field aggregate the 16-18 branches accept raises here,
            # so ask for the explicit __count instead (valid everywhere).
            groups = self.read_group([], [field_name], ["__count"])
            for group in groups:
                # Odoo 20 returns flattened tuples (groupby values first,
                # then the aggregates); Odoo 16-18 return dicts keyed by
                # field/aggregate name. Accept both shapes.
                value = group[0] if isinstance(group, tuple) else group.get(field_name)
                if not value:
                    continue  # empty channel/state is not a filterable value
                node = etree.Element("filter")
                node.set("string", "%s: %s" % (label, value))
                node.set("name", "dyn_%s_%d" % (field_name, len(nodes)))
                node.set("domain", repr([(field_name, "=", value)]))
                nodes.append(node)

        if not nodes:
            return False
        for node in nodes:
            root.insert(insert_at if insert_at is not None else len(root), node)
        return True