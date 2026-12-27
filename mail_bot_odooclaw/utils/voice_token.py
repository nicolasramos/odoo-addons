# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Browser call token issuer (NRA-6794 F1).

Pure-Python mirror of the gateway's ``pkg/channels/voice/token.go``
(``IssueToken``). The gateway verifies every token Odoo mints, so the wire
format is byte-identical:

    "v1." + b64url(payload JSON) + "." + b64url(HMAC-SHA256(secret, "v1." + b64url(payload)))

- payload claims in the gateway's ``TokenClaims`` struct order:
  ``v, sub, iat, exp, jti, aud`` (``aud`` omitted when empty, like Go's
  ``omitempty``);
- base64url without padding (Go's ``RawURLEncoding``);
- TTL clamped to ``MAX_TTL_SECONDS`` exactly like the gateway's
  ``MaxTokenTTL``;
- JSON string escaping matches Go's ``json.Marshal`` (``<``, ``>``, ``&``
  become ``\\u003c``, ``\\u003e``, ``\\u0026``; non-ASCII stays raw UTF-8).

No Odoo imports on purpose: ``tests/test_voice_token.py`` exercises this
module without a runtime, and the parity vector there was produced by the
real Go implementation.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time

TOKEN_VERSION = "v1"
MAX_TTL_SECONDS = 900  # mirrors the gateway's MaxTokenTTL (15 min)
MIN_SECRET_BYTES = 32  # mirrors the gateway's minSecretBytes
DEFAULT_TTL_SECONDS = 600


def _b64url(data):
    """base64url without padding, like Go's base64.RawURLEncoding."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _go_json_dumps(claims):
    """Serialize claims the way Go's json.Marshal would.

    Compact separators, raw UTF-8 for non-ASCII, and HTML-character
    escaping (``<``/``>``/``&``) that Go applies by default. The replaced
    characters cannot occur in JSON structural positions, so replacing them
    on the serialized string is safe.
    """
    raw = json.dumps(claims, separators=(",", ":"), ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def issue_call_token(secret, sub, aud, ttl_seconds=DEFAULT_TTL_SECONDS,
                     now=None, jti=None):
    """Mint a v1 call token for ``sub`` at audience ``aud``.

    Returns ``(token, expires_at_unix)``. Raises ``ValueError`` when the
    secret is shorter than 32 bytes or ``sub`` is empty — the same
    fail-closed guards as the gateway. ``ttl_seconds`` is clamped to
    ``MAX_TTL_SECONDS`` (values <= 0 or > max also clamp to max, mirroring
    the gateway). ``now`` and ``jti`` are injectable for deterministic
    tests only.
    """
    secret_bytes = secret.encode("utf-8") if isinstance(secret, str) else secret
    if len(secret_bytes) < MIN_SECRET_BYTES:
        raise ValueError(
            "token secret must be at least %d bytes" % MIN_SECRET_BYTES
        )
    sub = "" if sub is None else str(sub).strip()
    if not sub:
        raise ValueError("token sub (user id) is required")
    ttl = int(ttl_seconds)
    if ttl <= 0 or ttl > MAX_TTL_SECONDS:
        ttl = MAX_TTL_SECONDS
    if now is None:
        now = int(time.time())
    now = int(now)
    if jti is None:
        jti = _b64url(secrets.token_bytes(8))
    claims = {
        "v": 1,
        "sub": sub,
        "iat": now,
        "exp": now + ttl,
        "jti": jti,
    }
    if aud:
        claims["aud"] = aud
    payload_b64 = _b64url(_go_json_dumps(claims).encode("utf-8"))
    signature = hmac.new(
        secret_bytes,
        (TOKEN_VERSION + "." + payload_b64).encode("utf-8"),
        hashlib.sha256,
    ).digest()
    token = TOKEN_VERSION + "." + payload_b64 + "." + _b64url(signature)
    return token, now + ttl