# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The Sessions section: the gateway's registry, read live (NRA-6602).

Ported to the 20.0 branch as NRA-6672. The engine persists every
conversation it works on (id, owner, channel, document, subject, state,
last message, transcript). Those sessions live in the gateway, not here:
this controller reads them over the module webhook on every page load
(D3 — no copy, no cron, no sync button) and renders them as a list and a
detail page under Discuss.

Isolation mirrors the artifacts (NRA-5685):

* a non-administrator only ever asks the gateway for **their own** sessions —
  the user id sent is ``env.user.id``, never anything from the browser;
* an administrator (``base.group_system``) fetches the whole workspace and
  the page keeps only the sessions whose owner belongs to a company the
  viewer may see (D4: the gateway stores no company, so the session belongs
  to its owner's companies);
* a session whose ``user_id`` does not resolve to a ``res.users`` is shown to
  nobody, administrators included (D5).

The gateway authenticates with ``odooclaw.webhook_token`` (the same secret
the chat webhook uses — D2 adds no configuration keys) and answers 401 when
that token is blank, so a misconfigured install shows the error banner
instead of an empty list that would look like "no sessions".
"""

import datetime
import logging
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from odoo import _, http
from odoo.exceptions import AccessError
from odoo.http import request

_logger = logging.getLogger(__name__)

# The spec bounds the read at 5 s: a page load must not hang on a gateway
# that is up but slow, and the error banner is the honest answer.
GATEWAY_TIMEOUT_SECONDS = 5


def _gateway_config():
    """(webhook base url, webhook token) from the system parameters (D2)."""
    icp = request.env["ir.config_parameter"].sudo()
    base_url = (
        icp.get_param(
            "odooclaw.webhook_url", "http://odooclaw:18790/webhook/odoo"
        )
        or ""
    ).rstrip("/")
    token = icp.get_param("odooclaw.webhook_token", "") or ""
    return base_url, token


def _gateway_get(suffix, params=None):
    """GET ``<webhook_url><suffix>`` with the module token.

    Returns ``(status_code, payload)`` where payload is the decoded JSON body
    when it is an object, else None. Transport failures (timeout, refused
    connection, bad url) raise ``requests.RequestException``: the callers turn
    them into the visible error state, never into a raw 500.
    """
    base_url, token = _gateway_config()
    headers = {"X-OdooClaw-Token": token, "Accept": "application/json"}
    response = requests.get(
        base_url + suffix,
        params=params,
        headers=headers,
        timeout=GATEWAY_TIMEOUT_SECONDS,
    )
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        payload = None
    return response.status_code, payload


def _resolve_owner(user_id):
    """The ``res.users`` behind a session's ``user_id``, or an empty record.

    The gateway keys sessions by the channel sender id, which for Odoo is the
    ``res.users.id`` — but a session from another channel, or one whose user
    was deleted, does not resolve. Those are hidden (D5), never guessed.
    """
    env = request.env
    try:
        uid = int(str(user_id).strip())
    except (TypeError, ValueError):
        return env["res.users"].browse()
    if uid <= 0:
        return env["res.users"].browse()
    # Explicit single-id browse: sudo() here follows the artifacts precedent
    # (controllers/artifact.py) — the filter is the id itself, and the result
    # only ever feeds the visibility checks below.
    return env["res.users"].sudo().browse(uid).exists()


def _may_see(owner, is_admin):
    """D4 + D5: the owner must resolve and share a company with the viewer."""
    if not owner:
        return False
    user = request.env.user
    if not is_admin and owner.id != user.id:
        return False
    allowed = set(request.env.companies.ids)
    return bool(set(owner.company_ids.ids) & allowed)


def _fetch_visible_sessions():
    """(sessions, error) for the current user, read live from the gateway.

    ``sessions`` is the list of gateway records the viewer may see, in the
    gateway's order (updated descending). ``error`` is None on success and a
    short code otherwise; the two are never both set.
    """
    is_admin = request.env.user.has_group("base.group_system")
    params = {}
    if not is_admin:
        # Isolation: the connected user's id, never a browser-supplied one.
        params["user_id"] = str(request.env.user.id)
    try:
        status, payload = _gateway_get("/sessions", params)
    except requests.RequestException as exc:
        _logger.warning("OdooClaw sessions gateway unreachable: %s", exc)
        return None, "unreachable"
    if status != 200 or not payload or not payload.get("ok"):
        _logger.warning(
            "OdooClaw sessions gateway answered %s", status
        )
        return None, "gateway_error"
    visible = []
    for raw in payload.get("sessions") or []:
        if not isinstance(raw, dict):
            continue
        if _may_see(_resolve_owner(raw.get("user_id")), is_admin):
            visible.append(raw)
    return visible, None


def _document_href(document):
    """``modelo/id`` → a link to the record when it exists and is readable.

    An unknown model, a malformed id or a record the viewer cannot access
    degrades to plain text (no link), never to an error.
    """
    env = request.env
    if not document or "/" not in document:
        return None
    model_name, _, raw_id = document.rpartition("/")
    try:
        record_id = int(raw_id)
    except ValueError:
        return None
    if record_id <= 0:
        return None
    try:
        model = env[model_name]
    except KeyError:
        return None
    try:
        record = model.browse(record_id)
        if not record.exists():
            return None
        # exists() is a raw row check in Odoo 20: it applies neither ACL nor
        # record rules (measured on odoo:20.0 — a row can be there while the
        # viewer may not read it). check_access covers both and raises
        # AccessError when the viewer may not read the record; the document
        # then stays plain text instead of linking to an AccessError.
        record.check_access("read")
    except AccessError:
        return None
    except Exception:  # noqa: BLE001 - a model that refuses checks stays text
        return None
    return "/web#id=%d&model=%s&view_type=form" % (record_id, model_name)


def _format_gateway_datetime(value):
    """An RFC3339 UTC stamp from the gateway, shown in the viewer's timezone."""
    if not value or not isinstance(value, str):
        return ""
    try:
        moment = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    tz_name = request.env.user.tz or "UTC"
    # Odoo 20 dropped pytz from its dependency set; zoneinfo is the stdlib
    # the core itself uses for timezones (odoo/modules/db.py and friends).
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
    return moment.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _labels():
    """Every user-visible string of the section, translated for the viewer."""
    return {
        "title": _("Sessions"),
        "subject": _("Subject"),
        "user": _("User"),
        "channel": _("Channel"),
        "document": _("Document"),
        "state": _("State"),
        "last_message": _("Last message"),
        "updated": _("Updated"),
        "created": _("Created"),
        "search": _("Search"),
        "search_placeholder": _(
            "Search subject, document or last message..."
        ),
        "all_channels": _("All channels"),
        "all_states": _("All states"),
        "error": _("Could not load OdooClaw sessions"),
        "error_hint": _(
            "The OdooClaw gateway did not answer. Check its URL and the "
            "webhook token in Settings, then reload."
        ),
        "empty": _("No sessions"),
        "empty_hint": _(
            "Sessions appear here as soon as the assistant starts one."
        ),
        "detail_of": _("Session"),
        "transcript": _("Transcript"),
        "no_transcript": _("No transcript"),
        "role_user": _("User"),
        "role_assistant": _("Assistant"),
        "artifacts": _("Artifacts of this session"),
        "no_artifacts": _("No artifacts in this session"),
        "skills": _("Skills proposed"),
        "changes": _("Changes applied"),
        "back": _("Back to sessions"),
        "denied_title": _("Session not available"),
        "denied_hint": _(
            "This session does not exist, or you do not have access to it."
        ),
    }


def _denied_response(labels, status=403):
    """The denial page: visible message, no session data, honest status.

    403 when the session exists but belongs to someone else (or to nobody
    resolvable, D5); 404 when the gateway itself does not know the id.
    """
    response = request.render(
        "mail_bot_odooclaw.sessions_denied", {"labels": labels}
    )
    response.status_code = status
    return response


class OdooClawSessionsController(http.Controller):
    """Read-only inspection of the gateway's sessions (CA7-CA16).

    ``auth="user"``: internal users only. There is no create, edit or delete
    anywhere in this section — the gateway owns the sessions (D3).
    """

    @http.route("/odooclaw/sessions", type="http", auth="user", methods=["GET"])
    def sessions_list(self, **kwargs):
        query = (kwargs.get("q") or "").strip().lower()
        channel = (kwargs.get("channel") or "").strip()
        state = (kwargs.get("state") or "").strip()

        sessions, error = _fetch_visible_sessions()
        labels = _labels()
        if error:
            return request.render(
                "mail_bot_odooclaw.sessions_list",
                {"labels": labels, "error": True, "rows": [], "channels": [],
                 "states": [], "query": query, "channel": channel,
                 "state": state},
            )

        # The filter pickers list what the fetched sessions actually carry.
        channels = sorted(
            {(s.get("channel") or "") for s in sessions} - {""}
        )
        states = sorted({(s.get("state") or "") for s in sessions} - {""})

        if query:
            sessions = [
                s
                for s in sessions
                if query
                in " ".join(
                    str(s.get(key) or "")
                    for key in ("subject", "document", "last_message")
                ).lower()
            ]
        if channel:
            sessions = [s for s in sessions if (s.get("channel") or "") == channel]
        if state:
            sessions = [s for s in sessions if (s.get("state") or "") == state]

        rows = []
        for session in sessions:
            owner = _resolve_owner(session.get("user_id"))
            document = session.get("document") or ""
            rows.append(
                {
                    "session_id": session.get("id") or "",
                    "detail_url": "/odooclaw/sessions/" + quote(
                        str(session.get("id") or ""), safe=""
                    ),
                    "subject": session.get("subject") or "",
                    "user_name": owner.display_name if owner else "",
                    "channel": session.get("channel") or "",
                    "document": document,
                    "document_href": _document_href(document),
                    "state": session.get("state") or "",
                    "last_message": session.get("last_message") or "",
                    "updated": _format_gateway_datetime(session.get("updated")),
                }
            )
        return request.render(
            "mail_bot_odooclaw.sessions_list",
            {"labels": labels, "error": False, "rows": rows,
             "channels": channels, "states": states, "query": query,
             "channel": channel, "state": state},
        )

    @http.route(
        "/odooclaw/sessions/<string:session_id>",
        type="http",
        auth="user",
        methods=["GET"],
    )
    def sessions_detail(self, session_id, **kwargs):
        labels = _labels()
        try:
            status, payload = _gateway_get(
                "/sessions/" + quote(session_id, safe="")
            )
        except requests.RequestException as exc:
            _logger.warning("OdooClaw sessions gateway unreachable: %s", exc)
            return request.render(
                "mail_bot_odooclaw.sessions_error", {"labels": labels}
            )
        if status == 404:
            return _denied_response(labels, status=404)
        if status != 200 or not payload or not payload.get("ok"):
            return request.render(
                "mail_bot_odooclaw.sessions_error", {"labels": labels}
            )

        session = payload.get("session") or {}
        owner = _resolve_owner(session.get("user_id"))
        is_admin = request.env.user.has_group("base.group_system")
        if not _may_see(owner, is_admin):
            # Another user's session (or one nobody owns): denied without
            # data — the transcript never reaches the response (CA12).
            return _denied_response(labels)

        transcript = [
            {"role": turn.get("role") or "", "content": turn.get("content") or ""}
            for turn in (payload.get("transcript") or [])
            if isinstance(turn, dict)
        ]
        document = session.get("document") or ""

        # Artifacts live in Odoo: the explicit domain names the session and
        # its owner; the ir.access restrictions add the company isolation on
        # top (no sudo).
        artifacts = request.env["odooclaw.artifact"].search(
            [
                ("session_id", "=", session_id),
                ("user_id", "=", owner.id),
                ("active", "=", True),
            ],
            order="create_date desc, id desc",
        )
        return request.render(
            "mail_bot_odooclaw.sessions_detail",
            {
                "labels": labels,
                "session_id": session.get("id") or session_id,
                "subject": session.get("subject") or "",
                "user_name": owner.display_name,
                "channel": session.get("channel") or "",
                "document": document,
                "document_href": _document_href(document),
                "state": session.get("state") or "",
                "created": _format_gateway_datetime(session.get("created")),
                "updated": _format_gateway_datetime(session.get("updated")),
                "last_message": session.get("last_message") or "",
                "skills": list(session.get("skills_proposed") or []),
                "changes": list(session.get("changes_applied") or []),
                "transcript": transcript,
                "artifacts": [
                    {
                        "name": artifact.name,
                        "href": "/web#id=%d&model=odooclaw.artifact&view_type=form"
                        % artifact.id,
                        "artifact_type": artifact.artifact_type,
                        "state": artifact.state,
                    }
                    for artifact in artifacts
                ],
            },
        )