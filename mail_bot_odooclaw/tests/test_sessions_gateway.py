# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""NRA-6780: the Odoo side of the sessions gateway contract, on real sockets.

``test_sessions.py`` scripts the client; these tests run a throwaway HTTP
server that implements ``GET /sessions`` and ``GET /sessions/<id>`` (the
gateway contract, spec §4 — ``pkg/channels/odoo/sessions_api.go``) and drive
the mirror over real sockets: the URL and the ``X-OdooClaw-Token`` header,
the pagination walk (limit=200, growing offset), the owner assertion on the
detail and the ``{"ok": false, "error": "<code>"}`` error bodies (C16, C21).
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mail_bot_odooclaw.models.odooclaw_session import (
    SessionGatewayClient,
    SessionGatewayError,
)

PREFIX = "/webhook/odoo/sessions"


def session_row(sid, user_id="", **extra):
    """One listing row in the gateway's wire shape (spec §4)."""
    row = {
        "id": sid,
        "user_id": str(user_id),
        "subject": "Sesion %s" % sid,
        "channel": "odoo",
        "document": "",
        "state": "active",
        "last_message": "hola",
        "created": "2026-12-22T10:00:00Z",
        "updated": "2026-12-22T10:05:00Z",
    }
    row.update(extra)
    return row


class _SessionsGatewayHandler(BaseHTTPRequestHandler):
    """Minimal sessions API server. State lives on the class."""

    token = "sessions-gw-token"
    # listing rows and per-session transcripts
    sessions = []
    transcripts = {}
    requests_log = []
    # failure switches for the bounded-error tests
    hang_seconds = 0.0
    fail_with = None  # (status, code) served instead of the data

    def log_message(self, *args):  # silence the test output
        pass

    # -- helpers -----------------------------------------------------------

    def _record(self):
        parsed = urlsplit(self.path)
        _SessionsGatewayHandler.requests_log.append(
            {
                "method": self.command,
                "path": parsed.path,
                "query": parse_qs(parsed.query),
                "token": self.headers.get("X-OdooClaw-Token"),
            }
        )
        return parsed

    def _send(self, status, payload=None):
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _fail(self, status, code):
        # The sessions contract: an error body is {"ok": false, "error": code}.
        self._send(status, {"ok": False, "error": code})

    # -- routes --------------------------------------------------------------

    def do_GET(self):
        try:
            self._dispatch()
        except (BrokenPipeError, ConnectionResetError):
            # the hung-gateway test abandons the request after its timeout
            self.close_connection = True

    def _dispatch(self):
        parsed = self._record()
        if _SessionsGatewayHandler.hang_seconds:
            time.sleep(_SessionsGatewayHandler.hang_seconds)
        # Default-deny (spec §4): anything but the configured token is 401.
        if self.headers.get("X-OdooClaw-Token") != _SessionsGatewayHandler.token:
            return self._fail(401, "unauthorized")
        if _SessionsGatewayHandler.fail_with:
            status, code = _SessionsGatewayHandler.fail_with
            return self._fail(status, code)
        if parsed.path in (PREFIX, PREFIX + "/"):
            return self._list(parsed)
        if parsed.path.startswith(PREFIX + "/"):
            return self._detail(unquote(parsed.path[len(PREFIX) + 1:]), parsed)
        return self._fail(404, "not_found")

    def _list(self, parsed):
        query = parse_qs(parsed.query)
        limit = int((query.get("limit") or ["50"])[0])
        offset = int((query.get("offset") or ["0"])[0])
        if not 1 <= limit <= 200 or offset < 0:
            return self._fail(400, "invalid_request")
        rows = sorted(
            _SessionsGatewayHandler.sessions, key=lambda row: row["id"]
        )
        user_id = (query.get("user_id") or [""])[0]
        if user_id:
            rows = [row for row in rows if row["user_id"] == user_id]
        return self._send(200, {"ok": True, "sessions": rows[offset : offset + limit]})

    def _detail(self, session_id, parsed):
        query = parse_qs(parsed.query)
        row = next(
            (item for item in _SessionsGatewayHandler.sessions if item["id"] == session_id),
            None,
        )
        if row is None:
            return self._fail(404, "session_not_found")
        # The owner assertion: a user_id that does not match is a 404, no data.
        wanted = (query.get("user_id") or [""])[0]
        if wanted and wanted != row["user_id"]:
            return self._fail(404, "session_not_found")
        limit = int((query.get("limit") or ["200"])[0])
        if not 1 <= limit <= 500:
            return self._fail(400, "invalid_request")
        turns = _SessionsGatewayHandler.transcripts.get(session_id, [])
        detail = dict(row)
        detail.setdefault("skills_proposed", ["odoo"])
        detail.setdefault("changes_applied", [])
        return self._send(
            200,
            {"ok": True, "session": detail, "transcript": turns[-limit:]},
        )


@tagged("post_install", "-at_install")
class TestSessionsGateway(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _SessionsGatewayHandler.sessions = []
        _SessionsGatewayHandler.transcripts = {}
        _SessionsGatewayHandler.requests_log = []
        _SessionsGatewayHandler.hang_seconds = 0.0
        _SessionsGatewayHandler.fail_with = None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _SessionsGatewayHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=5)
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        _SessionsGatewayHandler.sessions = []
        _SessionsGatewayHandler.transcripts = {}
        _SessionsGatewayHandler.requests_log = []
        _SessionsGatewayHandler.hang_seconds = 0.0
        _SessionsGatewayHandler.fail_with = None
        icp = self.env["ir.config_parameter"].sudo()
        port = self.server.server_address[1]
        icp.set_param("odooclaw.webhook_url", f"http://127.0.0.1:{port}/webhook/odoo")
        icp.set_param("odooclaw.webhook_token", _SessionsGatewayHandler.token)
        self.user_a = self._make_user("sessions.gw.a@example.com")
        self.admin = self._make_user("sessions.gw.admin@example.com")
        self.admin.write(
            # Odoo 19+/20: res.users renamed groups_id to group_ids.
            {"group_ids": [(4, self.env.ref("base.group_system").id)]}
        )

    def tearDown(self):
        # a hung handler thread must not leak into the next test
        _SessionsGatewayHandler.hang_seconds = 0.0
        _SessionsGatewayHandler.fail_with = None
        super().tearDown()

    def _make_user(self, login):
        return self.env["res.users"].create(
            {
                "name": login.split("@")[0].title(),
                "login": login,
                "email": login,
            }
        )

    def _sync(self, user):
        return self.env["odooclaw.session"].with_user(user)._sync_from_gateway()

    def _list_requests(self):
        return [
            entry for entry in _SessionsGatewayHandler.requests_log
            if entry["path"] in (PREFIX, PREFIX + "/")
        ]

    # -- contract ------------------------------------------------------------

    def test_list_request_shape_and_token(self):
        # C21: <webhook_url>/sessions with user_id, limit and offset, and the
        # X-OdooClaw-Token header equal to odooclaw.webhook_token.
        _SessionsGatewayHandler.sessions.append(
            session_row("gw-1", self.user_a.id)
        )
        self._sync(self.user_a)
        requests_ = self._list_requests()
        self.assertEqual(len(requests_), 1)
        entry = requests_[0]
        self.assertEqual(entry["method"], "GET")
        self.assertEqual(entry["query"]["user_id"], [str(self.user_a.id)])
        self.assertEqual(entry["query"]["limit"], ["200"])
        self.assertEqual(entry["query"]["offset"], ["0"])
        self.assertEqual(entry["token"], _SessionsGatewayHandler.token)

    def test_admin_listing_carries_no_user_id(self):
        # D3: the administrator asks for the whole workspace — no user_id.
        _SessionsGatewayHandler.sessions.append(session_row("gw-1", self.user_a.id))
        self._sync(self.admin)
        entry = self._list_requests()[0]
        self.assertFalse(entry["query"].get("user_id"))

    def test_pagination_walks_the_listing(self):
        # C20/D4 over the real contract: 250 sessions are two pages of 200
        # and 50, and the walk accumulates them all before touching the mirror.
        for i in range(250):
            _SessionsGatewayHandler.sessions.append(session_row("gw-%03d" % i, self.user_a.id))
        self._sync(self.user_a)
        requests_ = self._list_requests()
        self.assertEqual(len(requests_), 2)
        self.assertEqual([entry["query"]["offset"] for entry in requests_], [["0"], ["200"]])
        rows = self.env["odooclaw.session"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 250)

    def test_wrong_token_is_rejected_with_the_hint(self):
        # C16: a 401 is a user error carrying the reason and the token hint.
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.webhook_token", "wrong-token")
        _SessionsGatewayHandler.sessions.append(session_row("gw-1", self.user_a.id))
        with self.assertRaises(UserError) as ctx:
            self._sync(self.user_a)
        message = str(ctx.exception)
        self.assertIn("401", message)
        self.assertIn("webhook_token", message)

    def test_blank_token_is_default_deny(self):
        # C16/C21: an empty configured token rejects every request (401) and
        # the mirror answers with the same user error, never a silent empty.
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.webhook_token", "")
        with self.assertRaises(UserError):
            self._sync(self.user_a)

    def test_unreachable_gateway_is_an_error_and_keeps_the_rows(self):
        # C16 over a closed port: the rows already mirrored stay.
        _SessionsGatewayHandler.sessions.append(session_row("gw-1", self.user_a.id))
        self._sync(self.user_a)
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.webhook_url", "http://127.0.0.1:1/webhook/odoo")
        with self.assertRaises(UserError) as ctx:
            self._sync(self.user_a)
        self.assertIn("odooclaw", str(ctx.exception).lower())
        rows = self.env["odooclaw.session"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 1)

    def test_hanging_gateway_times_out_bounded(self):
        # C21: a gateway that never answers resolves in a visible error, in
        # bounded time (the client timeout is 5 s; the hang is 30 s).
        _SessionsGatewayHandler.hang_seconds = 30.0
        started = time.monotonic()
        with self.assertRaises(UserError):
            self._sync(self.user_a)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 15.0, "the hung gateway must not hang the client")

    def test_error_body_raises_with_the_code(self):
        # C16: {"ok": false, "error": "<code>"} surfaces the code to the user
        # and deletes nothing.
        _SessionsGatewayHandler.sessions.append(session_row("gw-1", self.user_a.id))
        self._sync(self.user_a)
        _SessionsGatewayHandler.fail_with = (503, "registry_unavailable")
        with self.assertRaises(UserError) as ctx:
            self._sync(self.user_a)
        self.assertIn("registry_unavailable", str(ctx.exception))
        rows = self.env["odooclaw.session"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 1)

    def test_detail_request_shape_and_quoting(self):
        # C21: GET <webhook_url>/sessions/<id>?user_id=&limit= — and an id
        # that needs it is percent-encoded, never injected into the path.
        _SessionsGatewayHandler.sessions.append(
            session_row("gw-1", self.user_a.id, subject="Detail")
        )
        _SessionsGatewayHandler.transcripts["gw-1"] = [
            {"role": "user", "content": "hola"},
        ]
        client = SessionGatewayClient(self.env)
        # an id with a space and a slash travels as ONE encoded path segment;
        # the gateway does not know it, so the error propagates — what is
        # pinned here is the request shape
        with self.assertRaises(SessionGatewayError):
            client.get_session("gw 1/x", user_id=self.user_a.id)
        entry = _SessionsGatewayHandler.requests_log[-1]
        self.assertEqual(entry["path"], PREFIX + "/gw%201%2Fx")
        self.assertEqual(entry["query"]["user_id"], [str(self.user_a.id)])
        self.assertTrue(entry["query"].get("limit"))

    def test_detail_returns_session_and_transcript(self):
        _SessionsGatewayHandler.sessions.append(session_row("gw-2", self.user_a.id))
        _SessionsGatewayHandler.transcripts["gw-2"] = [
            {"role": "user", "content": "uno"},
            {"role": "assistant", "content": "dos"},
        ]
        client = SessionGatewayClient(self.env)
        detail = client.get_session("gw-2", user_id=self.user_a.id)
        self.assertEqual(detail["session"]["id"], "gw-2")
        self.assertEqual(
            [turn["content"] for turn in detail["transcript"]], ["uno", "dos"]
        )

    def test_detail_owner_assertion_is_a_404(self):
        # C12 at the gateway level: asking with somebody else's user_id is
        # session_not_found, without data.
        _SessionsGatewayHandler.sessions.append(session_row("gw-3", self.user_a.id))
        other = self._make_user("sessions.gw.other@example.com")
        client = SessionGatewayClient(self.env)
        with self.assertRaises(SessionGatewayError) as ctx:
            client.get_session("gw-3", user_id=other.id)
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertIn("session_not_found", str(ctx.exception))

    def test_detail_unknown_id_is_a_404(self):
        # C19 at the gateway level.
        client = SessionGatewayClient(self.env)
        with self.assertRaises(SessionGatewayError) as ctx:
            client.get_session("nope")
        self.assertEqual(ctx.exception.status_code, 404)