# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import ipaddress
import json
import logging
import secrets

from odoo.http import request
from werkzeug.wrappers import Response

_logger = logging.getLogger(__name__)

# Every internal route accepts the same header with either configured secret:
# ``reply_token`` is the credential the gateway uses for replies and delegated
# RPC, ``service_secret`` is the one the proactive routes use. Reading both here
# keeps a single authorization path for the whole module instead of one
# implementation per controller.
TOKEN_PARAMS = ("odooclaw.reply_token", "odooclaw.service_secret")


def authorize():
    """Authorize a request to an internal OdooClaw endpoint.

    Two independent gates, checked in this order:

    1. IP allowlist (``odooclaw.allowed_ips``), CIDR-aware and matched only
       against the peer address of the connection.
    2. Shared secret in the ``X-OdooClaw-Token`` header, accepted against any
       configured value in ``TOKEN_PARAMS``.

    Default-deny: when neither gate is configured the request is rejected, and a
    configured gate that does not match also rejects. An empty configuration is
    never read as "allow everyone".

    The peer address is never taken from ``X-Forwarded-For`` or any other
    client-controlled header. Trusting it would let any caller claim an
    allowlisted address; behind a reverse proxy, allowlist the proxy address or
    use the shared secret instead.
    """
    ip_configured = _check_ip_allowlist()
    token_configured = _check_token()
    if not ip_configured and not token_configured:
        _abort(
            401,
            "Unauthorized: no security configuration. "
            "Set odooclaw.reply_token, odooclaw.service_secret or odooclaw.allowed_ips",
        )


def _check_ip_allowlist():
    """
    Check the client IP against the allowlist.

    Returns True if the allowlist is configured (check was performed),
    False if no allowlist is configured (check was skipped).
    Raises _abort if the IP is not allowed.
    """
    raw = (
        request.env["ir.config_parameter"]
        .sudo()
        .get_param("odooclaw.allowed_ips", "")
        .strip()
    )
    if not raw:
        return False

    client_ip = request.httprequest.remote_addr
    if not client_ip:
        _abort(401, "Unauthorized: no client IP")

    allowed = [s.strip() for s in raw.split(",") if s.strip()]
    for entry in allowed:
        try:
            network = ipaddress.ip_network(entry, strict=False)
            if ipaddress.ip_address(client_ip) in network:
                return True
        except ValueError:
            _logger.warning("odooclaw: invalid IP network in allowlist: %r", entry)
            continue

    _abort(401, "Unauthorized: IP not allowed")


def _check_token():
    """
    Check the shared secret from the X-OdooClaw-Token header.

    Any secret configured in ``TOKEN_PARAMS`` is accepted, so the reply path and
    the proactive routes can share this check.

    Returns True if at least one secret is configured (check was performed),
    False if none is configured (check was skipped).
    Raises _abort if the header does not match a configured secret.
    """
    icp = request.env["ir.config_parameter"].sudo()
    expected = []
    for key in TOKEN_PARAMS:
        value = (icp.get_param(key, "") or "").strip()
        if value:
            expected.append(value)
    if not expected:
        return False

    actual = request.httprequest.headers.get("X-OdooClaw-Token", "")
    if not any(secrets.compare_digest(actual, value) for value in expected):
        _abort(401, "Unauthorized: invalid token")
    return True


class ResponseCarrier(Exception):
    """Carry a ready-made HTTP response out of an Odoo 14 JSON controller.

    Odoo 14 chooses the request class from the Content-Type before routing, so a
    body sent as ``application/json`` is always handled by ``JsonRequest``: a
    ``type="http"`` route is rejected and a ``type="json"`` route wraps any
    returned value in the JSON-RPC envelope and answers 200. Raising this
    exception lets ``ir.http`` return the response untouched, which keeps the
    same contract (flat JSON body, real status code) as the 16+ branch.
    """

    def __init__(self, response):
        super().__init__("OdooClaw response")
        self.odooclaw_response = response


def _build_response(payload, status):
    # ``JsonRequest`` in 14.0 has no ``make_response`` helper (only
    # ``HttpRequest`` does) and ``odoo.http.Response`` needs a live request, so
    # the plain werkzeug response is built here: ``Root.get_response`` accepts
    # any response object and Odoo's WSGI layer serves it as-is.
    return Response(
        json.dumps(payload),
        status=status,
        headers=[("Content-Type", "application/json")],
    )


def json_response(payload, status=200):
    """Return the carrier that delivers ``payload`` as JSON with ``status``.

    Callers ``raise`` it (or return it from a helper that raises) so the broad
    ``except`` blocks in the controllers do not swallow a finished response.
    """
    return ResponseCarrier(_build_response(payload, status))


def _abort(status, reason):
    """Send a JSON error response and raise to short-circuit the handler."""
    raise json_response({"status": "error", "reason": reason}, status=status)


def error_response(reason, status=400):
    """Raise a sanitized JSON error response (no traceback leakage).

    This raises ``ResponseCarrier``; a caller may therefore ``return`` it as a
    short-circuit, because the raise propagates like any other exception.
    """
    raise json_response({"status": "error", "reason": reason}, status=status)


def log_exception(logger, msg):
    """Log an exception with traceback, then raise a safe error response."""
    logger.exception(msg)
    raise json_response({"status": "error", "reason": "Internal error"}, status=500)