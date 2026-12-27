# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Byte-parity tests for the browser call token issuer (NRA-6794 F1).

The gateway (``pkg/channels/voice/token.go`` in odooclaw) verifies every
token Odoo mints, so the Python issuer must produce byte-identical tokens:
``"v1." + b64url(payload JSON) + "." + b64url(HMAC-SHA256(secret, "v1." +
b64url(payload)))`` with the claims in the gateway's struct order and no
base64 padding.

``GO_VECTOR`` below was produced by the real Go implementation
(``voicepkg.IssueToken`` with secret ``0123456789abcdef0123456789abcdef``,
sub ``42``, aud ``https://gateway.example.com``, ttl 600 s,
now 2026-01-01T00:00:00Z, jti ``bhTSImjP7hg``). If this test passes, a
token minted by Odoo verifies on the gateway.

Runs under the Odoo test loader: the class extends ``BaseCase`` and is
tagged ``post_install`` so the loader discovers it (a bare
``unittest.TestCase`` has no ``test_tags`` and Odoo's tag selector
silently skips it — a false green). No database access. The module
under test is loaded by file path so this test never triggers the
package ``__init__`` (which imports Odoo).
"""

import base64
import hashlib
import hmac
import importlib.util
import json
import pathlib

from odoo.tests import BaseCase, tagged

_MODULE_PATH = (
    pathlib.Path(__file__).resolve().parents[1] / "utils" / "voice_token.py"
)
_spec = importlib.util.spec_from_file_location("odooclaw_voice_token", _MODULE_PATH)
voice_token = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(voice_token)

GO_SECRET = "0123456789abcdef0123456789abcdef"  # 32 bytes
GO_SUB = "42"
GO_AUD = "https://gateway.example.com"
GO_TTL = 600
GO_NOW = 1767225600  # 2026-01-01T00:00:00Z
GO_JTI = "bhTSImjP7hg"
GO_TOKEN = (
    "v1.eyJ2IjoxLCJzdWIiOiI0MiIsImlhdCI6MTc2NzIyNTYwMCwiZXhwIjoxNzY3MjI2MjAw"
    "LCJqdGkiOiJiaFRTSW1qUDdoZyIsImF1ZCI6Imh0dHBzOi8vZ2F0ZXdheS5leGFt"
    "cGxlLmNvbSJ9.AlIkpZ2B-7JlgS4ZWmEaU4d_V-z_8wt031KfZhgayB0"
)


def _b64url_decode(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _decode(token):
    version, payload_b64, sig_b64 = token.split(".")
    return version, payload_b64, sig_b64, json.loads(_b64url_decode(payload_b64))


@tagged("post_install", "-at_install")
class TestVoiceTokenParity(BaseCase):
    def test_matches_go_vector_byte_for_byte(self):
        """The exact token the Go gateway mints, reproduced from Python."""
        token, expires_at = voice_token.issue_call_token(
            GO_SECRET, GO_SUB, GO_AUD, GO_TTL, now=GO_NOW, jti=GO_JTI
        )
        self.assertEqual(token, GO_TOKEN)
        self.assertEqual(expires_at, GO_NOW + GO_TTL)

    def test_payload_claims_match_gateway_struct(self):
        token, _ = voice_token.issue_call_token(
            GO_SECRET, GO_SUB, GO_AUD, GO_TTL, now=GO_NOW, jti=GO_JTI
        )
        version, payload_b64, _sig, claims = _decode(token)
        self.assertEqual(version, "v1")
        # Gateway TokenClaims field order: v, sub, iat, exp, jti, aud(, db).
        self.assertEqual(
            list(claims.keys()), ["v", "sub", "iat", "exp", "jti", "aud"]
        )
        self.assertEqual(claims["v"], 1)
        self.assertEqual(claims["sub"], "42")
        self.assertEqual(claims["iat"], GO_NOW)
        self.assertEqual(claims["exp"], GO_NOW + GO_TTL)
        self.assertEqual(claims["jti"], GO_JTI)
        self.assertEqual(claims["aud"], GO_AUD)

    def test_signature_is_hmac_sha256_over_versioned_payload(self):
        token, _ = voice_token.issue_call_token(
            GO_SECRET, GO_SUB, GO_AUD, GO_TTL, now=GO_NOW, jti=GO_JTI
        )
        _version, payload_b64, sig_b64, _claims = _decode(token)
        expected = hmac.new(
            GO_SECRET.encode("utf-8"),
            ("v1." + payload_b64).encode("utf-8"),
            hashlib.sha256,
        ).digest()
        self.assertEqual(
            sig_b64, base64.urlsafe_b64encode(expected).decode("ascii").rstrip("=")
        )

    def test_ttl_is_clamped_to_gateway_max(self):
        """Gateway clamps ttl <= 0 or > 900 s to MaxTokenTTL; mirror it."""
        for requested, expected_ttl in (
            (3600, 900),
            (901, 900),
            (0, 900),
            (-10, 900),
            (900, 900),
            (600, 600),
            (1, 1),
        ):
            with self.subTest(requested=requested):
                token, expires_at = voice_token.issue_call_token(
                    GO_SECRET, GO_SUB, GO_AUD, requested, now=GO_NOW, jti=GO_JTI
                )
                _v, _p, _s, claims = _decode(token)
                self.assertEqual(claims["exp"] - claims["iat"], expected_ttl)
                self.assertEqual(expires_at, GO_NOW + expected_ttl)

    def test_short_secret_is_rejected(self):
        with self.assertRaises(ValueError):
            voice_token.issue_call_token(
                "x" * 31, GO_SUB, GO_AUD, GO_TTL, now=GO_NOW, jti=GO_JTI
            )
        # 32 bytes is the floor and must pass.
        voice_token.issue_call_token(
            "x" * 32, GO_SUB, GO_AUD, GO_TTL, now=GO_NOW, jti=GO_JTI
        )

    def test_empty_sub_is_rejected(self):
        for sub in ("", "   ", None):
            with self.subTest(sub=sub):
                with self.assertRaises(ValueError):
                    voice_token.issue_call_token(
                        GO_SECRET, sub, GO_AUD, GO_TTL, now=GO_NOW, jti=GO_JTI
                    )

    def test_generated_jti_is_unique_urlsafe_and_unpadded(self):
        tokens = [
            voice_token.issue_call_token(GO_SECRET, GO_SUB, GO_AUD, GO_TTL, now=GO_NOW)[0]
            for _ in range(5)
        ]
        self.assertEqual(len(set(tokens)), 5)
        for token in tokens:
            _v, payload_b64, sig_b64, claims = _decode(token)
            self.assertEqual(len(claims["jti"]), 11)  # b64url(8 bytes), no padding
            for part in (payload_b64, sig_b64, claims["jti"]):
                self.assertNotIn("=", part)
                self.assertNotIn("+", part)
                self.assertNotIn("/", part)

    def test_empty_aud_is_omitted_like_go_omitempty(self):
        token, _ = voice_token.issue_call_token(
            GO_SECRET, GO_SUB, "", GO_TTL, now=GO_NOW, jti=GO_JTI
        )
        _v, _p, _s, claims = _decode(token)
        self.assertNotIn("aud", claims)

    def test_html_characters_use_go_json_escaping(self):
        """Go's json.Marshal escapes <, > and & inside strings; mirror it."""
        aud = "https://gw.example.com/a?x=1&y=<2>"
        token, _ = voice_token.issue_call_token(
            GO_SECRET, GO_SUB, aud, GO_TTL, now=GO_NOW, jti=GO_JTI
        )
        _v, payload_b64, _s, claims = _decode(token)
        self.assertEqual(claims["aud"], aud)  # decodes back to the original
        raw = _b64url_decode(payload_b64).decode("utf-8")
        self.assertIn("\\u0026", raw)
        self.assertIn("\\u003c", raw)
        self.assertIn("\\u003e", raw)
