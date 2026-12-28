# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Scheduled tasks of OdooClaw, mirrored in Odoo (NRA-6603).

The gateway owns the data: it computes schedules, next runs and statuses.
This model is a mirror of the connected user's jobs, refreshed when the menu
opens, when Synchronize is pressed and after every action. Odoo never
recalculates a schedule; it presents what the gateway answers and forwards
every mutation (create, pause, resume, delete) to it.

Isolation follows the artifacts: a user only sees and touches their own
rows (record rules), the company is resolved like an artifact's, and the
gateway is always called with ``env.user.id`` from the server — never with
an id coming from the browser.
"""

import calendar
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Where the gateway's cron-jobs API lives. Same shape as
# ``odooclaw.pipeline_url``: a full URL, overridable per installation.
DEFAULT_CRON_API_URL = "http://odooclaw:18790/odooclaw/cron/jobs"

# Cadence units offered by the creation form.
EVERY_UNITS = [
    ("minutes", "Minutes"),
    ("hours", "Hours"),
    ("days", "Days"),
]
EVERY_UNIT_MS = {"minutes": 60000, "hours": 3600000, "days": 86400000}

SCHEDULE_KINDS = [
    ("at", "Once"),
    ("every", "Every"),
    ("expr", "Cron expression"),
]


class CronGatewayError(Exception):
    """The gateway refused, failed or could not be reached.

    ``message`` is what the user gets to see (the gateway's own reason when
    it answered); ``status_code`` is the HTTP status, when there was one.
    """

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def _resolve_cron_api_url(icp):
    """Base URL of the gateway's cron-jobs API (NRA-6832).

    Resolution order: an explicit ``odooclaw.cron_api_url``; else the
    origin (scheme + host[:port]) of ``odooclaw.webhook_url`` with the
    cron path appended — Ecosystem runs the gateway as a host systemd
    unit where the Compose service name does not resolve, and only the
    webhook URL is configured; else ``DEFAULT_CRON_API_URL``. Empty or
    blank values count as unset, the same way ``get_param`` treats an
    empty stored value. The webhook's own path, query and fragment never
    leak into the derived URL; the port is kept only when declared.
    """
    explicit = (icp.get_param("odooclaw.cron_api_url", "") or "").strip()
    if explicit:
        return explicit
    webhook = (icp.get_param("odooclaw.webhook_url", "") or "").strip()
    if webhook:
        parsed = urlsplit(webhook)
        if parsed.scheme and parsed.netloc:
            return "%s://%s/odooclaw/cron/jobs" % (parsed.scheme, parsed.netloc)
    return DEFAULT_CRON_API_URL


class CronGatewayClient:
    """Thin HTTP client for ``/odooclaw/cron/jobs`` (gateway spec §3).

    Authentication is the ``X-OdooClaw-Token`` secret Odoo already shares
    with the gateway (``odooclaw.webhook_token``). Every method answers
    ``(status_code, decoded_body)`` or raises :class:`CronGatewayError`.
    """

    def __init__(self, env):
        icp = env["ir.config_parameter"].sudo()
        self.base_url = _resolve_cron_api_url(icp).rstrip("/")
        self.token = icp.get_param("odooclaw.webhook_token", "")

    # -- verbs ----------------------------------------------------------------

    def list_jobs(self, user_id):
        return self._request("GET", params={"user_id": user_id})

    def list_all_jobs(self):
        """Every job in the gateway, owned or not (ownership migration)."""
        return self._request("GET", params={"scope": "all"})

    def adopt_job(self, job_id, user_id):
        """Stamp the owner of a job that has none."""
        return self._request(
            "POST", path="/%s/adopt" % job_id, payload={"user_id": user_id}
        )

    def create_job(self, user_id, name, message, schedule):
        return self._request(
            "POST",
            payload={
                "user_id": user_id,
                "name": name,
                "message": message,
                "schedule": schedule,
            },
        )

    def set_enabled(self, job_id, user_id, enabled):
        return self._request(
            "PATCH",
            path="/%s" % job_id,
            payload={"user_id": user_id, "enabled": enabled},
        )

    def delete_job(self, job_id, user_id):
        return self._request(
            "DELETE", path="/%s" % job_id, params={"user_id": user_id}
        )

    # -- plumbing ---------------------------------------------------------------

    def _request(self, method, path="", params=None, payload=None):
        if not self.base_url:
            raise CronGatewayError(
                "No gateway URL configured (odooclaw.cron_api_url)."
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
                json=payload,
                headers=headers,
                timeout=10,
            )
        except requests.RequestException as exc:
            # Review r1 (NRA-6710): the raw connection detail goes to the
            # log; the user only sees the readable sentence.
            _logger.warning("OdooClaw gateway unreachable at %s: %r", url, exc)
            raise CronGatewayError(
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
                if isinstance(error, dict):
                    reason = error.get("message")
            if not reason:
                reason = (response.text or "")[:200].strip()
            if response.status_code == 401:
                reason = _(
                    "The gateway rejected the credentials (401). Check "
                    "odooclaw.webhook_token on both sides."
                )
            raise CronGatewayError(reason or _("gateway error %s") % response.status_code,
                                 status_code=response.status_code)
        return response.status_code, data


class OdooclawCronJob(models.Model):
    _name = "odooclaw.cron.job"
    _description = "OdooClaw Scheduled Job"
    _order = "next_run_at asc, id desc"

    gateway_id = fields.Char(
        string="Gateway ID",
        required=True,
        readonly=True,
        index=True,
        copy=False,
        help="Id of the job in the gateway. The mirror is keyed by it; the "
        "gateway stays the source of truth.",
    )
    name = fields.Char(
        required=True,
        readonly=True,
        help="What the task is called. Owned by the gateway: edit it there.",
    )
    message = fields.Text(
        readonly=True,
        help="What the bot posts when the task fires.",
    )
    enabled = fields.Boolean(
        string="Enabled",
        readonly=True,
        help="Only the Pause/Resume actions change this, through the gateway.",
    )
    schedule_kind = fields.Selection(
        SCHEDULE_KINDS,
        string="Cadence type",
        default="every",
        required=True,
        readonly=True,
    )
    schedule_at = fields.Datetime(
        string="Once at",
        readonly=True,
        help="For one-time tasks: when they fire (gateway time).",
    )
    schedule_every_ms = fields.Integer(
        string="Every (ms)",
        readonly=True,
    )
    schedule_expr = fields.Char(
        string="Cron expression",
        readonly=True,
    )
    schedule_tz = fields.Char(
        string="Timezone",
        readonly=True,
    )
    every_value = fields.Integer(
        string="Every",
        help="Creation input only: how many units between runs. The stored "
        "cadence comes from the gateway.",
    )
    every_unit = fields.Selection(
        EVERY_UNITS,
        string="Unit",
        default="hours",
        help="Creation input only: the unit of 'Every'.",
    )
    cadence = fields.Char(
        string="Cadence",
        compute="_compute_cadence",
        help="Readable cadence, exactly as the gateway's schedule describes "
        "it. Odoo never recalculates it.",
    )
    next_run_at = fields.Datetime(
        string="Next run",
        readonly=True,
        index=True,
        help="Computed by the gateway. Between synchronizations it can be "
        "stale for a task that already fired.",
    )
    last_run_at = fields.Datetime(
        string="Last run",
        readonly=True,
    )
    last_status = fields.Char(
        string="Last status",
        readonly=True,
        help="Outcome of the last attempt: 'ok', 'error', or empty when it "
        "never ran.",
    )
    session_id = fields.Char(
        string="Session",
        readonly=True,
        copy=False,
        help="Engine session the job belongs to, when it was born in one. "
        "Hidden by default: the section manages tasks per user, not per "
        "session.",
    )
    user_id = fields.Many2one(
        "res.users",
        string="User",
        required=True,
        index=True,
        default=lambda self: self.env.user,
        ondelete="cascade",
        help="Owner of the task. Only they and administrators see it.",
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        index=True,
        default=lambda self: self.env.company,
        required=True,
        help="Company the mirror row belongs to. Fixed at synchronization: "
        "changing the active company does not move a task.",
    )
    synced_date = fields.Datetime(
        string="Synchronized",
        readonly=True,
        help="When this row last heard from the gateway.",
    )

    # -- presentation -----------------------------------------------------------

    @api.depends("schedule_kind", "schedule_at", "schedule_every_ms", "schedule_expr")
    def _compute_cadence(self):
        for job in self:
            if job.schedule_kind == "at" and job.schedule_at:
                local = fields.Datetime.context_timestamp(job, job.schedule_at)
                job.cadence = _("Once: %s") % local.strftime("%d/%m/%Y %H:%M")
            elif job.schedule_kind == "every" and job.schedule_every_ms:
                ms = job.schedule_every_ms
                if ms % 3600000 == 0:
                    job.cadence = _("Every %s h") % (ms // 3600000)
                elif ms % 60000 == 0:
                    job.cadence = _("Every %s min") % (ms // 60000)
                else:
                    job.cadence = _("Every %s s") % (ms // 1000)
            elif job.schedule_kind == "expr" and job.schedule_expr:
                job.cadence = _("Expression: %s") % job.schedule_expr
            else:
                job.cadence = False

    # -- gateway translation -----------------------------------------------------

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

    @api.model
    def _row_vals_from_gateway(self, job_data, user):
        """The mirror row a gateway job answers: only what the gateway says."""
        schedule = job_data.get("schedule") or {}
        return {
            "gateway_id": job_data.get("id"),
            "name": job_data.get("name") or "",
            "message": job_data.get("message") or "",
            "enabled": bool(job_data.get("enabled")),
            "schedule_kind": schedule.get("kind") or "every",
            "schedule_at": self._parse_gateway_dt(schedule.get("at_ms")),
            "schedule_every_ms": schedule.get("every_ms") or 0,
            "schedule_expr": schedule.get("expr") or "",
            "schedule_tz": schedule.get("tz") or "",
            "next_run_at": self._parse_gateway_dt(job_data.get("next_run_at")),
            "last_run_at": self._parse_gateway_dt(job_data.get("last_run_at")),
            "last_status": job_data.get("last_status") or "",
            "session_id": job_data.get("session_id") or "",
            "user_id": user.id,
            "company_id": self._company_for(user.id),
            "synced_date": fields.Datetime.now(),
        }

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
    def _schedule_from_vals(self, vals):
        """Creation form -> gateway schedule object (spec §3.2 shapes)."""
        kind = vals.get("schedule_kind") or "every"
        tz = vals.get("schedule_tz") or ""
        if kind == "at":
            at_raw = vals.get("schedule_at")
            if not at_raw:
                raise UserError(_("A one-time task needs a date and time."))
            # The web client sends the chosen local datetime already converted
            # to UTC, which is what Odoo stores; epoch-ms is UTC-based.
            at_dt = fields.Datetime.to_datetime(at_raw)
            return {"kind": "at", "at_ms": calendar.timegm(at_dt.timetuple()) * 1000, "tz": tz}
        if kind == "every":
            value = int(vals.get("every_value") or 0)
            unit_ms = EVERY_UNIT_MS.get(vals.get("every_unit") or "hours", 3600000)
            return {"kind": "every", "every_ms": value * unit_ms, "tz": tz}
        expr = (vals.get("schedule_expr") or "").strip()
        if not expr:
            raise UserError(_("A cron expression task needs its expression."))
        return {"kind": "expr", "expr": expr, "tz": tz}

    # -- creation ------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        """Gateway-first creation (spec §4.5).

        A row is born only with what the gateway returns: id, next run,
        enabled. If the gateway refuses, nothing is created and its reason
        reaches the user. Rows written by the synchronization bypass this
        override (``gateway_sync`` context): they already carry gateway data.

        ``@api.model_create_multi`` guarantees a list of dicts, single dict
        included (Odoo 18 deprecates the per-record ``@api.model`` create).
        """
        if self.env.context.get("gateway_sync"):
            return super().create(vals_list)

        client = CronGatewayClient(self.env)
        user = self.env.user
        row_vals_list = []
        for vals in vals_list:
            schedule = self._schedule_from_vals(vals)
            try:
                _status, data = client.create_job(
                    user.id, vals.get("name"), vals.get("message"), schedule
                )
            except CronGatewayError as exc:
                raise UserError(
                    _("OdooClaw did not create the task: %s") % exc
                ) from exc
            job = (data or {}).get("job") or {}
            if not job.get("id"):
                raise UserError(
                    _("OdooClaw did not create the task: no job in the answer.")
                )
            row_vals_list.append(self._row_vals_from_gateway(job, user))
        return super().create(row_vals_list)

    # -- synchronization -------------------------------------------------------------

    @api.model
    def _sync_from_gateway(self):
        """Refresh the connected user's mirror. Raises UserError on failure.

        The gateway is asked for the jobs of ``env.user.id`` — always the
        server-side user, never an id from the browser. Rows the gateway no
        longer returns are deleted; existing ones take the new values (the
        company and owner stay: a task belongs to its user, not to the active
        company).
        """
        user = self.env.user
        if user.has_group("base.group_system") and not self.env.context.get(
            "odooclaw_skip_adopt"
        ):
            # Administrators see every row; before reading, give the legacy
            # ownerless jobs back their owner so everybody's mirror fills.
            self._adopt_orphan_jobs()
        client = CronGatewayClient(self.env)
        try:
            _status, data = client.list_jobs(user.id)
        except CronGatewayError as exc:
            raise UserError(
                _("Could not synchronize scheduled tasks with OdooClaw: %s") % exc
            ) from exc

        incoming = {}
        for job in (data or {}).get("jobs") or []:
            gateway_id = job.get("id")
            if gateway_id:
                incoming[gateway_id] = self._row_vals_from_gateway(job, user)

        existing = self.search([("user_id", "=", user.id)])
        by_gateway_id = {row.gateway_id: row for row in existing}

        to_create = [
            vals for gateway_id, vals in incoming.items() if gateway_id not in by_gateway_id
        ]
        if to_create:
            self.with_context(gateway_sync=True).create(to_create)

        for gateway_id, row in by_gateway_id.items():
            if gateway_id not in incoming:
                row.unlink()
            else:
                vals = dict(incoming[gateway_id])
                # Ownership and company are fixed at creation (spec risk 6).
                vals.pop("user_id", None)
                vals.pop("company_id", None)
                row.write(vals)

    # -- ownership migration ------------------------------------------------------

    @api.model
    def _owner_from_chat(self, job_data):
        """The single internal user of the chat a legacy job delivers to, if any.

        Jobs created before ownership existed carry the destination chat
        (``payload.to`` = ``discuss.channel_<id>``) but no owner. The private
        chat of the bot with a person has two members: the bot and that
        person; that person is the owner. Anything ambiguous (no chat, group
        chat, bot member missing, several people, non-internal users) yields
        an empty recordset and the job stays unowned.
        """
        match = re.match(r"^(?:discuss|mail)\.channel_(\d+)$", job_data.get("to") or "")
        if not match:
            return self.env["res.users"]
        channel = (
            self.env["discuss.channel"].sudo().browse(int(match.group(1))).exists()
        )
        if not channel:
            return self.env["res.users"]
        if "channel_member_ids" in channel._fields:
            partners = channel.channel_member_ids.partner_id
        else:
            partners = channel.channel_partner_ids
        users = self.env["res.users"].sudo().search(
            [("partner_id", "in", partners.ids), ("share", "=", False)]
        )
        bot = self.env.ref("mail_bot_odooclaw.odooclaw_bot", raise_if_not_found=False)
        if bot:
            users -= bot
        return users if len(users) == 1 else self.env["res.users"]

    @api.model
    def _adopt_orphan_jobs(self):
        """Give the legacy ownerless jobs their owner, then sync those users.

        For every job without ``owner`` the chat it delivers to names its
        person (see ``_owner_from_chat``). The gateway is asked to stamp that
        owner: the call is idempotent and it never takes a job away from
        another owner. A gateway too old for ``scope=all`` is ignored
        silently, so the module never blocks on an incomplete upgrade.
        """
        self = self.sudo()
        client = CronGatewayClient(self.env)
        try:
            _status, data = client.list_all_jobs()
        except CronGatewayError:
            return self.env["res.users"]
        adopted = self.env["res.users"]
        for job in (data or {}).get("jobs") or []:
            if job.get("owner"):
                continue
            job_id = job.get("id")
            owner = self._owner_from_chat(job)
            if not job_id or not owner:
                continue
            try:
                client.adopt_job(job_id, owner.id)
            except CronGatewayError as exc:
                _logger.info("Could not adopt OdooClaw cron job %s: %s", job_id, exc)
                continue
            adopted |= owner
        for user in adopted:
            self.with_context(odooclaw_skip_adopt=True).with_user(
                user.id
            )._sync_from_gateway()
        return adopted

    @api.model
    def _open_action(self):
        """The list action every entry point and mutation returns.

        It carries the XML action's help and search view: the menu opens
        through ``_sync_and_open()``, and the client maps ``action.help`` to
        the empty-list notice — without it a menu opened with 0 tasks
        renders a bare table (review round 1, UX note 2).
        """
        return {
            "type": "ir.actions.act_window",
            "name": _("Scheduled Tasks"),
            "res_model": "odooclaw.cron.job",
            "view_mode": "list,form",
            # clean_action enriches only the FIRST-level dict (utils.py:23-26
            # generates views from view_mode); a toast's nested params.next
            # never passes through it and the client maps action.views in
            # _preprocessAction — without them it throws TypeError and the
            # row stays on screen (review r2 §2). Carry them explicitly.
            "views": [[False, "list"], [False, "form"]],
            "target": "current",
            # sudo: plain users may not read ir.actions.act_window, and the
            # help is static copy shared with the XML action (single source).
            "help": self.env.ref(
                "mail_bot_odooclaw.action_odooclaw_cron_job"
            ).sudo().help,
            "search_view_id": self.env.ref(
                "mail_bot_odooclaw.view_odooclaw_cron_job_search"
            ).id,
        }

    @api.model
    def _sync_and_open(self):
        """Menu entry point: synchronize, then open the list (spec §4.2).

        A gateway that does not answer is a user error, never an empty list.
        """
        self._sync_from_gateway()
        return self._open_action()

    def action_sync(self):
        """Synchronize button: refresh and reload the list."""
        self._sync_from_gateway()
        return self._open_action()

    @api.model
    def web_search_read(self, domain, specification, offset=0, limit=None,
                        order=None, count_limit=None):
        """Sync the mirror before the list view reads it (NRA-6781).

        The list view fetches its rows through ``web_search_read`` — from
        the menu, a direct URL, F5, a filter, a page turn or back from a row
        button. Syncing here makes every one of those entry points show what
        the gateway holds; a gateway that does not answer raises the same
        UserError the Synchronize button raises, never an empty list. The
        grouped view reads through ``web_read_group`` and is out of scope.
        """
        self._sync_from_gateway()
        return super().web_search_read(
            domain, specification, offset=offset, limit=limit,
            order=order, count_limit=count_limit,
        )

    # ``web_search_read`` is @api.readonly on 18+ and the JSON-RPC controller
    # picks the first ``_readonly`` in the MRO (web/controllers/dataset.py).
    # The sync above writes, so this override declares itself read/write:
    # without the flag the request would abort and be retried on a write
    # cursor — two gateway calls per list load (spec risk 2, criterion C8).
    web_search_read._readonly = False

    # -- mutations (every one goes through the gateway) -------------------------------

    def action_pause(self):
        return self._set_enabled(False)

    def action_resume(self):
        return self._set_enabled(True)

    def _set_enabled(self, enabled):
        client = CronGatewayClient(self.env)
        user_id = self.env.user.id
        vanished = self.browse()
        for job in self:
            try:
                _status, data = client.set_enabled(job.gateway_id, user_id, enabled)
            except CronGatewayError as exc:
                if exc.status_code == 404:
                    # Spec §4.4: EVERY row action whose 404 removes the
                    # local row and warns — pause and resume included.
                    vanished |= job
                    continue
                raise UserError(
                    _("OdooClaw could not update the task: %s") % exc
                ) from exc
            self._apply_gateway_answer(job, data)
        if vanished:
            return self._remove_vanished(vanished)
        return self._open_action()

    def _remove_vanished(self, vanished):
        """Unlink rows the gateway no longer knows and build the toast.

        The notice is a toast action, not a UserError: an uncaught error
        rolls the whole transaction back, which would silently undo the
        deletion (spec C17 / §4.4).
        """
        names = ", ".join(vanished.mapped("name"))
        vanished.unlink()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("OdooClaw"),
                "message": _(
                    "These tasks no longer exist in OdooClaw and were "
                    "removed from the list: %s"
                ) % names,
                "type": "warning",
                "sticky": False,
                "next": self._open_action(),
            },
        }

    def _apply_gateway_answer(self, job, data):
        """Refresh one row with what the gateway returned for it."""
        job_data = (data or {}).get("job") or {}
        if not job_data.get("id"):
            return
        vals = self._row_vals_from_gateway(job_data, job.user_id)
        # A refresh never moves a task between users or companies.
        vals.pop("user_id", None)
        vals.pop("company_id", None)
        job.write(vals)

    def action_delete(self):
        """Delete button: the gateway job goes first, then the mirror row.

        A job the gateway no longer knows (404) is removed locally too, with
        a notice instead of a crash (spec C17).
        """
        client = CronGatewayClient(self.env)
        user_id = self.env.user.id
        vanished = self.browse()
        for job in self:
            try:
                client.delete_job(job.gateway_id, user_id)
            except CronGatewayError as exc:
                if exc.status_code == 404:
                    vanished |= job
                    continue
                raise UserError(
                    _("OdooClaw could not delete the task: %s") % exc
                ) from exc
            job.unlink()
        if vanished:
            return self._remove_vanished(vanished)
        return self._open_action()