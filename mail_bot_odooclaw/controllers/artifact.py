# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""OdooClaw artifact endpoint.

The engine's artifact tool calls this when someone asks the assistant to keep
what it just made. The artifact belongs to the person in the conversation, not
to the service user, so the payload carries the user id.
"""

import json
import logging

from odoo import http
from odoo.http import request
from werkzeug.exceptions import HTTPException

from . import security

_logger = logging.getLogger(__name__)

# The read endpoint is bounded on purpose: a client that asks for everything is
# asking for the whole history of a session, which is not something the mobile
# app renders and should not be able to pull in one request.
DEFAULT_LIMIT = 80
MAX_LIMIT = 200


def _int_or(payload, key, default=0):
    """Coerce a JSON scalar to int, tolerating float and string encodings."""
    value = payload.get(key)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class OdooClawArtifactController(http.Controller):
    @http.route(
        "/odooclaw/artifact",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
    )
    def artifact_create(self, **kwargs):
        try:
            security.authorize()

            payload = json.loads(request.httprequest.data)
            name = (payload.get("name") or "").strip()
            if not name:
                return security.error_response("Missing name")

            vals = {
                "name": name,
                "artifact_type": payload.get("artifact_type") or "document",
                "content": payload.get("content") or "",
                "tag_list": payload.get("tags") or "",
                "user_id": _int_or(payload, "user_id", request.env.uid),
                "channel_id": _int_or(payload, "channel_id") or False,
                "message_id": _int_or(payload, "message_id") or False,
            }
            for key in ("session_id", "document", "artifact_role",
                        "change_reference", "proof"):
                value = payload.get(key)
                if value not in (None, ""):
                    vals[key] = value

            model = request.env["odooclaw.artifact"].sudo()
            # ``reused`` says whether this call filed the artifact or returned
            # the proof already stored for the same change reference (the
            # dedup inside ``create``): a retry of an apply gets the id of the
            # evidence it already has, and the engine is told so.
            existing = model._find_reusable_proof(vals)
            artifact = model.create(vals)
            return request.make_json_response(
                {
                    "ok": True,
                    "id": artifact.id,
                    "name": artifact.name,
                    "reused": bool(existing) and existing.id == artifact.id,
                }
            )

        except Exception as e:  # noqa: BLE001
            if isinstance(e, (http.Response, HTTPException)):
                raise
            return security.log_exception(_logger, "odooclaw_artifact_create error")

    @http.route(
        "/odooclaw/session/<string:session_id>/artifacts",
        type="http",
        auth="public",
        methods=["GET"],
        csrf=False,
    )
    def session_artifacts(self, session_id, **kwargs):
        """Artifacts of one session, for the user the caller names.

        There is no user session behind this call, so it runs as sudo — and
        ``sudo()`` bypasses record rules. The isolation therefore cannot come
        from the rules: the domain names the user and the companies of that
        user explicitly. Never resolve the user from ``session_id``; the caller
        says whose artifacts it wants and that is the only identity trusted.
        """
        try:
            security.authorize()

            user_id = _int_or(kwargs, "user_id")
            if not user_id:
                return security.error_response("Missing user_id")

            user = (
                request.env["res.users"]
                .sudo()
                .browse(user_id)
                .exists()
            )
            if not user:
                return security.error_response(
                    "Unknown user_id %s" % user_id, status=404
                )

            domain = [
                ("session_id", "=", session_id),
                ("user_id", "=", user.id),
                ("company_id", "in", user.company_ids.ids),
                ("active", "=", True),
            ]
            for key in ("type", "role", "state"):
                value = kwargs.get(key)
                field = {"type": "artifact_type", "role": "artifact_role"}.get(
                    key, key
                )
                if value:
                    domain.append((field, "=", value))

            limit = min(max(_int_or(kwargs, "limit", DEFAULT_LIMIT), 1), MAX_LIMIT)
            offset = max(_int_or(kwargs, "offset"), 0)

            artifacts = (
                request.env["odooclaw.artifact"]
                .sudo()
                .search(domain, limit=limit, offset=offset)
            )
            return request.make_json_response(
                {
                    "ok": True,
                    "session_id": session_id,
                    "count": len(artifacts),
                    "artifacts": [
                        _serialize(artifact) for artifact in artifacts
                    ],
                }
            )

        except Exception as e:  # noqa: BLE001
            if isinstance(e, (http.Response, HTTPException)):
                raise
            return security.log_exception(
                _logger, "odooclaw_session_artifacts error"
            )


def _serialize(artifact):
    """One artifact as JSON. An unreadable proof degrades to null.

    The field is opaque text written by the engine; a caller that gets a 500
    because one row holds a stray brace would be worse off than one that gets
    ``null`` for that field alone.
    """
    proof = None
    if artifact.proof:
        try:
            proof = json.loads(artifact.proof)
        except (TypeError, ValueError):
            proof = None
    return {
        "id": artifact.id,
        "name": artifact.name,
        "artifact_type": artifact.artifact_type,
        "artifact_role": artifact.artifact_role,
        "state": artifact.state,
        "document": artifact.document or "",
        "change_reference": artifact.change_reference or "",
        "tag_list": artifact.tag_list or "",
        "content": artifact.content or "",
        "proof": proof,
        "write_date": (
            artifact.write_date.strftime("%Y-%m-%d %H:%M:%S")
            if artifact.write_date
            else None
        ),
    }
