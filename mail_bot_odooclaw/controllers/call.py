# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Browser voice-call endpoints (NRA-6794 F1).

The browser never talks to the gateway directly and never learns the
shared secret: it asks Odoo for a short-lived HMAC token
(``POST /odooclaw/call/token``) plus the gateway's WebSocket URL, then
opens the socket and sends the token as its first control message. The
gateway verifies the token with the same secret (``pkg/channels/voice``
in odooclaw); the token format is mirrored byte-for-byte by
``utils/voice_token.py``.

Access rules (spec NRA-6794, F1):

- internal users only (``auth="user"``);
- the voice channel must be enabled (``odooclaw.voice.enabled``), else
  403 — the same flag hides the call button in Discuss;
- the user must have a chat channel with the OdooClaw bot (the way
  everyone talks to the bot today), else 403;
- the gateway public URL and a >= 32-byte secret must be configured,
  else 503. Fail closed: a missing configuration is never read as
  "allow everyone".

Configuration keys (``ir.config_parameter``):

- ``odooclaw.voice.enabled`` — "True"/"False" (default False);
- ``odooclaw.voice.public_url`` — gateway base URL, e.g.
  ``https://gateway.example.com`` (no default: fail closed);
- ``odooclaw.voice.token_secret`` — shared HMAC secret, >= 32 bytes;
- ``odooclaw.voice.voice`` — TTS voice name (default ``Alba``);
- ``odooclaw.voice.capture_rate`` — browser capture rate in Hz
  (default 16000);
- ``odooclaw.voice.ttl_seconds`` — token TTL (default 600, clamped to
  the gateway's 900 s maximum by ``utils.voice_token``).
"""

import logging

from odoo import _, http
from odoo.http import request
from werkzeug.exceptions import HTTPException

from ..utils import voice_token

_logger = logging.getLogger(__name__)


def _deny(status, reason):
    """Reject with an exact HTTP status and a JSON reason.

    Same short-circuit the module's internal routes use
    (``security._abort``): an ``HTTPException`` wrapping an explicit
    response bubbles up to ``Application.__call__`` and keeps its status,
    instead of being flattened into a 200 JSON-RPC error envelope.
    """
    raise HTTPException(
        response=request.make_json_response(
            {"status": "error", "reason": reason}, status=status
        )
    )

ICP_ENABLED = "odooclaw.voice.enabled"
ICP_PUBLIC_URL = "odooclaw.voice.public_url"
ICP_TOKEN_SECRET = "odooclaw.voice.token_secret"
ICP_VOICE = "odooclaw.voice.voice"
ICP_CAPTURE_RATE = "odooclaw.voice.capture_rate"
ICP_TTL_SECONDS = "odooclaw.voice.ttl_seconds"

DEFAULT_VOICE = "Alba"
DEFAULT_CAPTURE_RATE = 16000
DEFAULT_TTL_SECONDS = 600
TRUTHY = ("1", "true", "yes", "on")


def _int_param(icp, key, default):
    raw = (icp.get_param(key, "") or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        _logger.warning("OdooClaw voice: %s=%r is not an integer, using default", key, raw)
        return default


def _voice_settings():
    """Read the voice-call configuration, fail closed on anything unset."""
    icp = request.env["ir.config_parameter"].sudo()
    enabled = (icp.get_param(ICP_ENABLED, "") or "").strip().lower() in TRUTHY
    return {
        "enabled": enabled,
        "public_url": (icp.get_param(ICP_PUBLIC_URL, "") or "").strip(),
        "token_secret": icp.get_param(ICP_TOKEN_SECRET, "") or "",
        "voice": (icp.get_param(ICP_VOICE, "") or "").strip() or DEFAULT_VOICE,
        "capture_rate": _int_param(icp, ICP_CAPTURE_RATE, DEFAULT_CAPTURE_RATE),
        "ttl_seconds": _int_param(icp, ICP_TTL_SECONDS, DEFAULT_TTL_SECONDS),
    }


def _bot_partner():
    """The OdooClaw bot's partner, or None when the bot record is missing."""
    bot = request.env.ref("mail_bot_odooclaw.odooclaw_bot", raise_if_not_found=False)
    return bot.partner_id if bot else None


def _has_bot_chat_access(user):
    """True when ``user`` shares a chat channel with the OdooClaw bot.

    Same membership test the bot's private replies use
    (``mail.thread._resolve_private_reply_channel``): a ``chat`` channel
    whose members include both partners.
    """
    bot_partner = _bot_partner()
    if not bot_partner or not user.partner_id:
        return False
    channel = request.env["discuss.channel"].sudo().search(
        [
            ("channel_type", "=", "chat"),
            ("channel_member_ids.partner_id", "=", user.partner_id.id),
            ("channel_member_ids.partner_id", "=", bot_partner.id),
        ],
        limit=1,
    )
    return bool(channel)


def _ws_url(public_url):
    """Gateway WebSocket URL: https -> wss, http -> ws, anything else -> ''."""
    if public_url.startswith("https://"):
        rest, scheme = public_url[len("https://"):], "wss://"
    elif public_url.startswith("http://"):
        rest, scheme = public_url[len("http://"):], "ws://"
    else:
        return ""
    return scheme + rest.rstrip("/") + "/voice/web/ws"


class OdooClawCallController(http.Controller):
    """Token and config endpoints for the Discuss call button (F1)."""

    @http.route("/odooclaw/call/config", type="json", auth="user")
    def call_config(self, **kwargs):
        """What the Discuss patch needs to decide whether to show the button.

        ``enabled`` reflects the channel flag; ``has_bot_chat`` reflects the
        membership rule. Both must be true for the call button to appear.
        """
        settings = _voice_settings()
        bot_partner = _bot_partner()
        return {
            "enabled": settings["enabled"],
            "has_bot_chat": _has_bot_chat_access(request.env.user),
            "bot_partner_id": bot_partner.id if bot_partner else False,
            "voice": settings["voice"],
            "sample_rate": settings["capture_rate"],
        }

    @http.route("/odooclaw/call/token", type="json", auth="user", methods=["POST"])
    def call_token(self, **kwargs):
        """Mint a short-lived gateway token for the current user.

        Returns ``{ws_url, token, expires_at, voice, sample_rate}`` —
        everything the browser needs to open the call WebSocket. The
        token is never placed in a URL; the client sends it as the
        gateway's first ``auth`` control message.
        """
        settings = _voice_settings()
        if not settings["enabled"]:
            _deny(403, _("Voice calls are disabled on this Odoo instance."))
        if not settings["public_url"]:
            _deny(
                503,
                _("Voice calls are not configured: set odooclaw.voice.public_url."),
            )
        if len(settings["token_secret"].encode("utf-8")) < voice_token.MIN_SECRET_BYTES:
            _deny(
                503,
                _(
                    "Voice calls are not configured: odooclaw.voice.token_secret "
                    "must be at least %d bytes."
                ) % voice_token.MIN_SECRET_BYTES,
            )
        user = request.env.user
        if not _has_bot_chat_access(user):
            _deny(403, _("No chat channel with the OdooClaw bot."))
        aud = settings["public_url"].rstrip("/")
        token, expires_at = voice_token.issue_call_token(
            settings["token_secret"],
            user.id,
            aud,
            ttl_seconds=settings["ttl_seconds"],
        )
        return {
            "ws_url": _ws_url(settings["public_url"]),
            "token": token,
            "expires_at": expires_at,
            "voice": settings["voice"],
            "sample_rate": settings["capture_rate"],
        }