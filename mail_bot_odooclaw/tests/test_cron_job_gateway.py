# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""NRA-6603: the Odoo side of the gateway contract, against a real server.

Where ``test_cron_job.py`` scripts the client, these tests run a throwaway
HTTP server that implements the ``/odooclaw/cron/jobs`` contract (spec §3)
and drive the model over real sockets: URL, ``X-OdooClaw-Token`` header,
payload shapes and error propagation are verified end to end.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from odoo.addons.mail_bot_odooclaw.models.odooclaw_cron_job import (
    DEFAULT_CRON_API_URL,
    CronGatewayClient,
)
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


class _GatewayHandler(BaseHTTPRequestHandler):
    """Minimal /odooclaw/cron/jobs server. State lives on the class."""

    token = "test-gw-token"
    # user_id (str) -> list of job dicts
    store = {}
    requests_log = []
    id_counter = 0

    def log_message(self, *args):  # silence the test output
        pass

    # -- helpers -----------------------------------------------------------

    def _record(self):
        parsed = urlsplit(self.path)
        body = b""
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            body = self.rfile.read(length)
        _GatewayHandler.requests_log.append(
            {
                "method": self.command,
                "path": parsed.path,
                "query": parse_qs(parsed.query),
                "token": self.headers.get("X-OdooClaw-Token"),
                "body": json.loads(body) if body else None,
            }
        )
        return parsed, body

    def _send(self, status, payload=None):
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _authorized(self):
        return self.headers.get("X-OdooClaw-Token") == _GatewayHandler.token

    def _fail(self, status, code, message):
        self._send(status, {"error": {"code": code, "message": message}})

    def _find(self, job_id, user_id):
        for job in _GatewayHandler.store.get(str(user_id), []):
            if job["id"] == job_id:
                return job
        return None

    # -- routes --------------------------------------------------------------

    def do_GET(self):
        parsed, _ = self._record()
        if not self._authorized():
            return self._fail(401, "unauthorized", "unauthorized")
        if parsed.path != "/odooclaw/cron/jobs":
            return self._fail(404, "not_found", "not found")
        user_id = (parse_qs(parsed.query).get("user_id") or [""])[0]
        if not user_id.lstrip("-").isdigit():
            return self._fail(400, "invalid_request", "user_id is required")
        jobs = _GatewayHandler.store.get(user_id, [])
        self._send(200, {"jobs": jobs})

    def do_POST(self):
        parsed, body = self._record()
        if not self._authorized():
            return self._fail(401, "unauthorized", "unauthorized")
        if parsed.path != "/odooclaw/cron/jobs":
            return self._fail(404, "not_found", "not found")
        payload = json.loads(body or b"{}")
        user_id = payload.get("user_id")
        name = payload.get("name") or ""
        message = payload.get("message") or ""
        schedule = payload.get("schedule") or {}
        if not isinstance(user_id, int):
            return self._fail(400, "invalid_request", "user_id is required")
        if not 1 <= len(name) <= 80:
            return self._fail(400, "invalid_request", "name must be 1..80 characters")
        if not 1 <= len(message) <= 4000:
            return self._fail(400, "invalid_request", "message must be 1..4000 characters")
        kind = schedule.get("kind")
        if kind == "every" and (schedule.get("every_ms") or 0) < 60000:
            return self._fail(400, "invalid_request", "every_ms must be at least 60000")
        if kind not in ("at", "every", "expr"):
            return self._fail(400, "invalid_request", "schedule.kind must be at, every or expr")
        _GatewayHandler.id_counter += 1
        job = {
            "id": "job-%04x" % _GatewayHandler.id_counter,
            "name": name,
            "message": message,
            "enabled": True,
            "schedule": schedule,
            "next_run_at": "2026-12-24T08:00:00Z",
            "last_run_at": None,
            "last_status": "",
            "session_id": "",
        }
        _GatewayHandler.store.setdefault(str(user_id), []).append(job)
        self._send(201, {"job": job})

    def do_PATCH(self):
        parsed, body = self._record()
        if not self._authorized():
            return self._fail(401, "unauthorized", "unauthorized")
        prefix = "/odooclaw/cron/jobs/"
        if not parsed.path.startswith(prefix):
            return self._fail(404, "not_found", "not found")
        job_id = parsed.path[len(prefix):]
        payload = json.loads(body or b"{}")
        job = self._find(job_id, payload.get("user_id"))
        if job is None:
            return self._fail(404, "not_found", "job not found")
        job["enabled"] = bool(payload.get("enabled"))
        job["next_run_at"] = "2026-12-25T08:00:00Z" if job["enabled"] else None
        self._send(200, {"job": job})

    def do_DELETE(self):
        parsed, _ = self._record()
        if not self._authorized():
            return self._fail(401, "unauthorized", "unauthorized")
        prefix = "/odooclaw/cron/jobs/"
        if not parsed.path.startswith(prefix):
            return self._fail(404, "not_found", "not found")
        job_id = parsed.path[len(prefix):]
        user_id = (parse_qs(parsed.query).get("user_id") or [""])[0]
        jobs = _GatewayHandler.store.get(user_id, [])
        for index, job in enumerate(jobs):
            if job["id"] == job_id:
                del jobs[index]
                return self._send(204)
        self._fail(404, "not_found", "job not found")


@tagged("post_install", "-at_install")
class TestCronJobGateway(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _GatewayHandler.store = {}
        _GatewayHandler.requests_log = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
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
        _GatewayHandler.store = {}
        _GatewayHandler.requests_log = []
        _GatewayHandler.id_counter = 0
        icp = self.env["ir.config_parameter"].sudo()
        port = self.server.server_address[1]
        icp.set_param(
            "odooclaw.cron_api_url", f"http://127.0.0.1:{port}/odooclaw/cron/jobs"
        )
        icp.set_param("odooclaw.webhook_token", _GatewayHandler.token)
        self.user_a = self._make_user("cron.gw.a@example.com")
        self.user_b = self._make_user("cron.gw.b@example.com")

    def _make_user(self, login):
        return self.env["res.users"].create(
            {
                "name": login.split("@")[0].title(),
                "login": login,
                "email": login,
            }
        )

    def _seed_gateway(self, user, count=1):
        for i in range(count):
            _GatewayHandler.store.setdefault(str(user.id), []).append(
                {
                    "id": f"job-gw{user.id}-{i}",
                    "name": f"Job {i} of user {user.id}",
                    "message": "mensaje",
                    "enabled": i % 2 == 0,
                    "schedule": {"kind": "every", "every_ms": 86400000},
                    "next_run_at": "2026-12-23T08:00:00Z" if i % 2 == 0 else None,
                    "last_run_at": None,
                    "last_status": "",
                    "session_id": "",
                }
            )

    # -- contract ------------------------------------------------------------

    def test_sync_sends_user_id_and_token(self):
        self._seed_gateway(self.user_a, count=2)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()

        gets = [
            entry
            for entry in _GatewayHandler.requests_log
            if entry["method"] == "GET"
        ]
        self.assertTrue(gets)
        entry = gets[-1]
        self.assertEqual(entry["path"], "/odooclaw/cron/jobs")
        self.assertEqual(entry["query"]["user_id"], [str(self.user_a.id)])
        self.assertEqual(entry["token"], _GatewayHandler.token)

        rows = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 2)

    def test_create_posts_the_expected_body(self):
        # C14 over a real socket.
        row = self.env["odooclaw.cron.job"].with_user(self.user_a).create(
            {
                "name": "Recordatorio",
                "message": "Revisa el presupuesto S00042",
                "schedule_kind": "every",
                "every_value": 24,
                "every_unit": "hours",
            }
        )
        posts = [
            entry
            for entry in _GatewayHandler.requests_log
            if entry["method"] == "POST"
        ]
        self.assertEqual(len(posts), 1)
        body = posts[0]["body"]
        self.assertEqual(body["user_id"], self.user_a.id)
        self.assertEqual(body["name"], "Recordatorio")
        self.assertEqual(
            body["schedule"], {"kind": "every", "every_ms": 86400000, "tz": ""}
        )
        self.assertEqual(row.gateway_id, "job-0001")
        self.assertTrue(row.next_run_at)

    def test_create_rejected_shows_the_gateway_reason(self):
        # C15: the reason crosses the socket and reaches the user.
        with self.assertRaises(UserError) as ctx:
            self.env["odooclaw.cron.job"].with_user(self.user_a).create(
                {
                    "name": "x" * 81,
                    "message": "m",
                    "schedule_kind": "every",
                    "every_value": 24,
                    "every_unit": "hours",
                }
            )
        self.assertIn("name must be 1..80 characters", str(ctx.exception))
        self.assertFalse(
            self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        )

    def test_pause_resume_over_the_socket(self):
        # C16.
        self._seed_gateway(self.user_a)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        row = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        row.action_pause()
        row.invalidate_recordset()
        self.assertFalse(row.enabled)
        self.assertFalse(row.next_run_at)
        row.action_resume()
        row.invalidate_recordset()
        self.assertTrue(row.enabled)
        self.assertTrue(row.next_run_at)

    def test_delete_over_the_socket(self):
        # C17.
        self._seed_gateway(self.user_a)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        row = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        row.action_delete()
        self.assertFalse(row.exists())
        self.assertEqual(_GatewayHandler.store.get(str(self.user_a.id), []), [])

    def test_delete_of_unknown_job_removes_row_and_warns(self):
        # C17 over the real contract: gateway 404 -> row gone + toast notice.
        self._seed_gateway(self.user_a)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        row = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        _GatewayHandler.store[str(self.user_a.id)] = []  # gateway forgot it
        action = row.action_delete()
        self.assertEqual(action.get("tag"), "display_notification")
        self.assertFalse(row.exists())

    def test_unreachable_gateway_is_a_clear_error(self):
        # C18: closed port, clear error, no rows.
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.cron_api_url", "http://127.0.0.1:1/odooclaw/cron/jobs")
        with self.assertRaises(UserError) as ctx:
            self.env["odooclaw.cron.job"].with_user(self.user_a)._sync_and_open()
        message = str(ctx.exception).lower()
        self.assertIn("odooclaw", message)
        self.assertFalse(
            self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        )

    def test_unreachable_gateway_error_is_readable_and_logs_detail(self):
        # Review r1 (NRA-6710): the user message must stay a readable
        # sentence; the raw urllib3 detail belongs in the log, not the modal.
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param("odooclaw.cron_api_url", "http://127.0.0.1:1/odooclaw/cron/jobs")
        with self.assertRaises(UserError) as ctx:
            self.env["odooclaw.cron.job"].with_user(self.user_a)._sync_and_open()
        message = str(ctx.exception)
        for raw_marker in ("urllib3", "HTTPConnectionPool", "NameResolutionError"):
            self.assertNotIn(raw_marker, message)
        self.assertIn("OdooClaw", message)
        self.assertFalse(
            self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        )
        # the raw connection detail is logged for support, not shown
        with self.assertLogs(
            "odoo.addons.mail_bot_odooclaw.models.odooclaw_cron_job", level="WARNING"
        ) as logs:
            with self.assertRaises(UserError):
                self.env["odooclaw.cron.job"].with_user(self.user_a)._sync_and_open()
        self.assertTrue(
            any("127.0.0.1" in record for record in logs.output), logs.output
        )

    def test_job_created_outside_odoo_appears_after_sync(self):
        # C19.
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        self._seed_gateway(self.user_a)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        rows = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 1)

    def test_user_b_stays_isolated(self):
        # C13 over the real contract.
        self._seed_gateway(self.user_a, count=2)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        self.env["odooclaw.cron.job"].with_user(self.user_b).action_sync()

        rows_b = self.env["odooclaw.cron.job"].with_user(self.user_b).search([])
        self.assertEqual(len(rows_b), 0)
        rows_a = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        self.assertEqual(len(rows_a), 2)

    def test_list_read_syncs_before_returning_rows(self):
        # NRA-6781 C7: the list view fetches its rows through
        # ``web_search_read`` — direct URL, F5, filter, page turn, return
        # from a row button. Entering the list must sync the mirror first:
        # the job seeded outside Odoo appears in the answer, and the
        # gateway is asked exactly once for this read.
        self._seed_gateway(self.user_a, count=1)
        result = self.env["odooclaw.cron.job"].with_user(self.user_a).web_search_read(
            [], specification={"id": [], "name": [], "gateway_id": []}
        )
        rows = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.gateway_id, f"job-gw{self.user_a.id}-0")
        self.assertEqual(result["length"], 1)
        self.assertEqual(len(result["records"]), 1)
        gets = [
            entry
            for entry in _GatewayHandler.requests_log
            if entry["method"] == "GET"
        ]
        self.assertEqual(len(gets), 1)


@tagged("post_install", "-at_install")
class TestCronApiUrlResolution(TransactionCase):
    """NRA-6832: the cron API URL resolution order.

    With no explicit ``odooclaw.cron_api_url``, the client derives the URL
    from ``odooclaw.webhook_url`` — same scheme/host[:port], path
    ``/odooclaw/cron/jobs`` — and falls back to ``DEFAULT_CRON_API_URL``
    when neither yields a usable URL. The Ecosystem incident: a systemd
    gateway on the host with only ``webhook_url`` set to
    ``http://172.18.0.1:18790/webhook/odoo``; the compose name
    ``http://odooclaw:18790/...`` does not resolve there.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _GatewayHandler.store = {}
        _GatewayHandler.requests_log = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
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
        _GatewayHandler.store = {}
        _GatewayHandler.requests_log = []
        _GatewayHandler.id_counter = 0
        self.icp = self.env["ir.config_parameter"].sudo()
        self.port = self.server.server_address[1]
        self.icp.set_param("odooclaw.webhook_token", _GatewayHandler.token)
        # Both URL parameters start ABSENT: a fresh DB only seeds
        # ``webhook_url`` (data/odooclaw_bot_data.xml), and the fallback
        # cases need the explicit deletion (spec risk 2).
        self._drop_param("odooclaw.cron_api_url")
        self._drop_param("odooclaw.webhook_url")
        self.user_a = self.env["res.users"].create(
            {
                "name": "Cron Url A",
                "login": "cron.url.a@example.com",
                "email": "cron.url.a@example.com",
            }
        )

    def _drop_param(self, key):
        self.icp.search([("key", "=", key)]).unlink()

    def _base_url(self):
        return CronGatewayClient(self.env).base_url

    def _seed_gateway(self, user, count=1):
        for i in range(count):
            _GatewayHandler.store.setdefault(str(user.id), []).append(
                {
                    "id": f"job-gw{user.id}-{i}",
                    "name": f"Job {i} of user {user.id}",
                    "message": "mensaje",
                    "enabled": True,
                    "schedule": {"kind": "every", "every_ms": 86400000},
                    "next_run_at": "2026-12-23T08:00:00Z",
                    "last_run_at": None,
                    "last_status": "",
                    "session_id": "",
                }
            )

    def _last_get(self):
        gets = [
            entry
            for entry in _GatewayHandler.requests_log
            if entry["method"] == "GET"
        ]
        self.assertTrue(gets)
        return gets[-1]

    # -- C1: derivation -------------------------------------------------------

    def test_cron_url_derived_from_webhook_url(self):
        # The real Ecosystem case: webhook_url points at the gateway's
        # host:port and cron_api_url is absent. The client must call the
        # stub's /odooclaw/cron/jobs — never the compose name.
        self.icp.set_param(
            "odooclaw.webhook_url", f"http://127.0.0.1:{self.port}/webhook/odoo"
        )
        self.assertEqual(
            self._base_url(), f"http://127.0.0.1:{self.port}/odooclaw/cron/jobs"
        )

        self._seed_gateway(self.user_a)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()

        entry = self._last_get()
        self.assertEqual(entry["path"], "/odooclaw/cron/jobs")
        self.assertEqual(entry["query"]["user_id"], [str(self.user_a.id)])
        self.assertEqual(entry["token"], _GatewayHandler.token)
        rows = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 1)

    # -- C2: origin only --------------------------------------------------------

    def test_derivation_keeps_only_webhook_origin(self):
        # The webhook's path, query and fragment never leak into the cron
        # URL, and the port is kept only when declared.
        cases = [
            (
                f"http://127.0.0.1:{self.port}/custom/hook/",
                f"http://127.0.0.1:{self.port}/odooclaw/cron/jobs",
            ),
            (
                f"http://127.0.0.1:{self.port}/webhook/odoo/",
                f"http://127.0.0.1:{self.port}/odooclaw/cron/jobs",
            ),
            (
                "https://gw.example.com/webhook/odoo",
                "https://gw.example.com/odooclaw/cron/jobs",
            ),
            (
                "http://10.0.0.5:18790/custom/hook/?x=1#frag",
                "http://10.0.0.5:18790/odooclaw/cron/jobs",
            ),
        ]
        for webhook_url, expected in cases:
            with self.subTest(webhook_url=webhook_url):
                self.icp.set_param("odooclaw.webhook_url", webhook_url)
                self.assertEqual(self._base_url(), expected)

    def test_derived_url_reaches_the_stub_despite_webhook_path(self):
        # End to end: a non-standard webhook path still lands on
        # /odooclaw/cron/jobs (the stub 404s any other path).
        self.icp.set_param(
            "odooclaw.webhook_url", f"http://127.0.0.1:{self.port}/custom/hook/"
        )
        self._seed_gateway(self.user_a)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        entry = self._last_get()
        self.assertEqual(entry["path"], "/odooclaw/cron/jobs")
        rows = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 1)

    # -- C3: the explicit parameter wins -----------------------------------------

    def test_explicit_cron_api_url_wins_over_webhook_url(self):
        self.icp.set_param(
            "odooclaw.cron_api_url", f"http://127.0.0.1:{self.port}/otra/ruta"
        )
        self.icp.set_param("odooclaw.webhook_url", "http://192.0.2.1:9999/webhook/odoo")
        self.assertEqual(self._base_url(), f"http://127.0.0.1:{self.port}/otra/ruta")

    def test_explicit_cron_api_url_is_used_end_to_end(self):
        # The stub is reached through cron_api_url even though webhook_url
        # points at a different host.
        self.icp.set_param(
            "odooclaw.cron_api_url", f"http://127.0.0.1:{self.port}/odooclaw/cron/jobs"
        )
        self.icp.set_param("odooclaw.webhook_url", "http://192.0.2.1:9999/webhook/odoo")
        self._seed_gateway(self.user_a)
        self.env["odooclaw.cron.job"].with_user(self.user_a).action_sync()
        entry = self._last_get()
        self.assertEqual(entry["path"], "/odooclaw/cron/jobs")
        self.assertEqual(entry["query"]["user_id"], [str(self.user_a.id)])

    # -- C4: default and robustness ------------------------------------------------

    def test_default_url_when_nothing_is_configured(self):
        # Both parameters absent (explicitly dropped in setUp). Building
        # the client must not raise (spec D3).
        self.assertEqual(self._base_url(), DEFAULT_CRON_API_URL)

    def test_empty_and_blank_values_count_as_unset(self):
        # get_param treats an empty stored value as absent; a blank-only
        # value must behave the same (spec D2).
        self.icp.set_param("odooclaw.cron_api_url", "")
        self.icp.set_param("odooclaw.webhook_url", "   ")
        self.assertEqual(self._base_url(), DEFAULT_CRON_API_URL)

        self.icp.set_param("odooclaw.cron_api_url", "  ")
        self.icp.set_param(
            "odooclaw.webhook_url", f"http://127.0.0.1:{self.port}/webhook/odoo"
        )
        self.assertEqual(
            self._base_url(), f"http://127.0.0.1:{self.port}/odooclaw/cron/jobs"
        )

    def test_webhook_url_without_scheme_or_host_falls_back(self):
        # "odooclaw" alone is not a derivable URL: default, no new exception.
        self.icp.set_param("odooclaw.webhook_url", "odooclaw")
        self.assertEqual(self._base_url(), DEFAULT_CRON_API_URL)

    def test_seeded_webhook_url_derives_the_default(self):
        # Fresh DB: data/odooclaw_bot_data.xml seeds webhook_url with the
        # compose name — deriving from it must give exactly the default.
        self.icp.set_param("odooclaw.webhook_url", "http://odooclaw:18790/webhook/odoo")
        self.assertEqual(self._base_url(), DEFAULT_CRON_API_URL)
