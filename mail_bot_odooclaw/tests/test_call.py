# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""HTTP surface of the browser call endpoints (NRA-6794 F1).

Covers the spec's three test axes — token, permissions, channel off —
plus the config endpoint that hides the Discuss call button. Token
byte-parity with the gateway lives in ``test_voice_token.py`` (pure
unit test, runs without Odoo); here we assert the HTTP contract:
status codes, claims, ``ws_url`` scheme mapping, TTL clamping and the
fail-closed configuration guards.
"""

import base64
import hashlib
import hmac
import json
import re

from odoo.tests import HttpCase, tagged

SECRET = "call-secret-0123456789abcdef0123"  # exactly 32 bytes
PUBLIC_URL = "https://gateway.test:18790"


def _decode_token(token):
    """Split a v1 token and return (claims, payload_b64, sig_b64)."""
    version, payload_b64, sig_b64 = token.split(".")
    assert version == "v1", version
    pad = "=" * (-len(payload_b64) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload_b64 + pad))
    return claims, payload_b64, sig_b64


@tagged("post_install", "-at_install")
class TestCallEndpoints(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bot = cls.env.ref("mail_bot_odooclaw.odooclaw_bot")
        cls.user_a = cls.env["res.users"].create(
            {
                "name": "Call User A",
                "login": "call_a@example.com",
                "password": "CallA6794",
            }
        )
        cls.user_b = cls.env["res.users"].create(
            {
                "name": "Call User B",
                "login": "call_b@example.com",
                "password": "CallB6794",
            }
        )
        # A shares a chat channel with the bot (the way everyone talks to
        # the bot today); B does not. Same membership shape the bot's
        # private replies resolve (mail.thread._resolve_private_reply_channel).
        # Created AS user_a, not as superuser: discuss.channel.create always
        # merges the CURRENT user into the members (set-deduped by partner),
        # so a superuser creator turns the two-person chat into a three-member
        # one and _constraint_partners_chat rejects it (Odoo 18
        # mail/models/discuss/discuss_channel.py). Same pattern and rationale
        # as mail_odooclaw_area.py's proactive-channel resolution.
        cls.env["discuss.channel"].with_user(cls.user_a).sudo().create(
            {
                "name": "Chat with OdooClaw A",
                "channel_type": "chat",
                "channel_member_ids": [
                    (0, 0, {"partner_id": cls.user_a.partner_id.id}),
                    (0, 0, {"partner_id": cls.bot.partner_id.id}),
                ],
            }
        )

    def _configure_voice(self, enabled=True, public_url=PUBLIC_URL,
                         secret=SECRET, ttl="600"):
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.voice.enabled", "True" if enabled else "False")
        icp.set_param("odooclaw.voice.public_url", public_url)
        icp.set_param("odooclaw.voice.token_secret", secret)
        icp.set_param("odooclaw.voice.ttl_seconds", ttl)

    def _csrf_token(self):
        """The csrf token the backend layout embeds in every page."""
        resp = self.url_open("/web")
        match = re.search(r'csrf_token:\s*"([^"]+)"', resp.text)
        self.assertTrue(match, "csrf_token not found in the backend layout")
        return match.group(1)

    def _post_config(self):
        """The UI reaches the config route through env.services.rpc, which
        POSTs a JSON body. odoo's json dispatcher parses the request body
        BEFORE dispatching (an empty GET body aborts with 400 "Invalid JSON
        data", odoo/http.py JsonRPCDispatcher.dispatch), so the test must
        speak the same protocol as the browser: POST + JSON body."""
        return self.url_open(
            "/odooclaw/call/config",
            data=json.dumps({}),
            headers={"Content-Type": "application/json"},
            allow_redirects=False,
        )

    def _post_token(self, user, password):
        self.authenticate(user.login, password)
        return self.url_open(
            "/odooclaw/call/token",
            data=json.dumps({"csrf_token": self._csrf_token()}),
            headers={"Content-Type": "application/json"},
            allow_redirects=False,
        )

    # ------------------------------------------------------------------
    # Config endpoint (button visibility)
    # ------------------------------------------------------------------

    def test_config_off_by_default(self):
        """Fail closed: no configuration means the button never shows."""
        self.authenticate(self.user_a.login, "CallA6794")
        resp = self._post_config()
        self.assertEqual(resp.status_code, 200)
        result = resp.json()["result"]
        self.assertFalse(result["enabled"])
        # Membership is reported independently of the channel flag.
        self.assertTrue(result["has_bot_chat"])
        self.assertEqual(result["bot_partner_id"], self.bot.partner_id.id)
        self.assertEqual(result["voice"], "Alba")
        self.assertEqual(result["sample_rate"], 16000)

    def test_config_button_visibility_per_user(self):
        self._configure_voice()
        self.authenticate(self.user_a.login, "CallA6794")
        result_a = self._post_config().json()["result"]
        self.assertTrue(result_a["enabled"])
        self.assertTrue(result_a["has_bot_chat"])
        self.authenticate(self.user_b.login, "CallB6794")
        result_b = self._post_config().json()["result"]
        self.assertTrue(result_b["enabled"])
        self.assertFalse(result_b["has_bot_chat"])

    def _assert_unauthenticated_denied(self, resp):
        """An unauthenticated json route is answered with an error envelope
        (HTTP 200 + {"error": ...}, odoo.http json handle_error) or a
        redirect/401 — never with data."""
        if resp.status_code == 200:
            body = resp.json()
            self.assertIn("error", body)
            self.assertNotIn("result", body)
        else:
            self.assertIn(resp.status_code, (302, 401, 403))

    def test_config_unauthenticated(self):
        resp = self._post_config()
        self._assert_unauthenticated_denied(resp)

    # ------------------------------------------------------------------
    # Token endpoint: permissions and channel off
    # ------------------------------------------------------------------

    def test_token_denied_when_channel_disabled(self):
        """CA6: with the channel off the endpoint refuses (403)."""
        self._configure_voice(enabled=False)
        resp = self._post_token(self.user_a, "CallA6794")
        self.assertEqual(resp.status_code, 403)

    def test_token_denied_without_bot_chat(self):
        """CA32: a user without access to the bot chat gets 403."""
        self._configure_voice()
        resp = self._post_token(self.user_b, "CallB6794")
        self.assertEqual(resp.status_code, 403)

    def test_token_denied_when_unauthenticated(self):
        self._configure_voice()
        resp = self.url_open(
            "/odooclaw/call/token",
            data=json.dumps({"csrf_token": "x"}),
            headers={"Content-Type": "application/json"},
            allow_redirects=False,
        )
        self._assert_unauthenticated_denied(resp)

    def test_token_fail_closed_on_misconfiguration(self):
        """A missing or short secret / public URL is a server-side 503."""
        self._configure_voice(secret=SECRET[:31])
        resp = self._post_token(self.user_a, "CallA6794")
        self.assertEqual(resp.status_code, 503)
        self._configure_voice(public_url="")
        resp = self._post_token(self.user_a, "CallA6794")
        self.assertEqual(resp.status_code, 503)

    # ------------------------------------------------------------------
    # Token endpoint: the happy path and its wire contract
    # ------------------------------------------------------------------

    def test_token_for_bot_chat_member(self):
        self._configure_voice()
        resp = self._post_token(self.user_a, "CallA6794")
        self.assertEqual(resp.status_code, 200)
        result = resp.json()["result"]
        self.assertEqual(
            result["ws_url"], "wss://gateway.test:18790/voice/web/ws"
        )
        self.assertEqual(result["voice"], "Alba")
        self.assertEqual(result["sample_rate"], 16000)

        claims, payload_b64, sig_b64 = _decode_token(result["token"])
        self.assertEqual(claims["v"], 1)
        self.assertEqual(claims["sub"], str(self.user_a.id))
        self.assertEqual(claims["aud"], PUBLIC_URL)
        self.assertEqual(claims["exp"] - claims["iat"], 600)
        self.assertEqual(len(claims["jti"]), 11)
        self.assertEqual(result["expires_at"], claims["exp"])
        # The signature is an HMAC-SHA256 over "v1."+payload, recomputed
        # here independently of the issuer (same math as the gateway).
        expected = hmac.new(
            SECRET.encode("utf-8"),
            ("v1." + payload_b64).encode("utf-8"),
            hashlib.sha256,
        ).digest()
        self.assertEqual(
            sig_b64,
            base64.urlsafe_b64encode(expected).decode("ascii").rstrip("="),
        )

    def test_token_ttl_clamped_and_recovered(self):
        """Above the gateway cap the TTL clamps to 900 s; garbage -> default."""
        self._configure_voice(ttl="9999")
        resp = self._post_token(self.user_a, "CallA6794")
        claims, _p, _s = _decode_token(resp.json()["result"]["token"])
        self.assertEqual(claims["exp"] - claims["iat"], 900)

        self._configure_voice(ttl="not-a-number")
        resp = self._post_token(self.user_a, "CallA6794")
        claims, _p, _s = _decode_token(resp.json()["result"]["token"])
        self.assertEqual(claims["exp"] - claims["iat"], 600)

    def test_token_ws_url_for_plain_http_gateway(self):
        """http:// maps to ws:// and the audience keeps no trailing slash."""
        self._configure_voice(public_url="http://gw.local:18790/")
        resp = self._post_token(self.user_a, "CallA6794")
        result = resp.json()["result"]
        self.assertEqual(result["ws_url"], "ws://gw.local:18790/voice/web/ws")
        claims, _p, _s = _decode_token(result["token"])
        self.assertEqual(claims["aud"], "http://gw.local:18790")