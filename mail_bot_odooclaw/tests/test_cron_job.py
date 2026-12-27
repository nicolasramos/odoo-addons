# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""NRA-6603: the Odoo mirror of the gateway's cron jobs.

The gateway is the source of truth; these tests drive the model with a
scripted gateway client (the HTTP contract itself lives in
``test_cron_job_gateway.py``, which talks to a real local server).
"""

from unittest import mock

from lxml import etree

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.mail_bot_odooclaw.models.odooclaw_cron_job import (
    CronGatewayClient,
    CronGatewayError,
)


def job_json(
    job_id="job-7f3a",
    name="Recordatorio presupuesto",
    message="Revisa el presupuesto S00042",
    enabled=True,
    schedule=None,
    next_run_at="2026-12-23T08:00:00Z",
    last_run_at=None,
    last_status="",
    session_id="",
):
    return {
        "id": job_id,
        "name": name,
        "message": message,
        "enabled": enabled,
        "schedule": schedule
        or {"kind": "every", "every_ms": 86400000, "tz": "Europe/Madrid"},
        "next_run_at": next_run_at,
        "last_run_at": last_run_at,
        "last_status": last_status,
        "session_id": session_id,
    }


EXPR_SCHEDULE = {"kind": "expr", "expr": "0 9 * * *", "tz": "Europe/Madrid"}


@tagged("post_install", "-at_install")
class TestCronJobMirror(TransactionCase):
    def setUp(self):
        super().setUp()
        self.user_a = self._make_user("cron.a@example.com")
        self.user_b = self._make_user("cron.b@example.com")

    def _make_user(self, login):
        return self.env["res.users"].create(
            {
                "name": login.split("@")[0].title(),
                "login": login,
                "email": login,
            }
        )

    # -- synchronization ---------------------------------------------------

    def test_sync_creates_rows_with_gateway_data(self):
        jobs = [
            job_json(),
            job_json(
                job_id="job-8c11",
                name="Informe diario",
                enabled=False,
                schedule=EXPR_SCHEDULE,
                next_run_at=None,
            ),
        ]
        with mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": jobs})
        ) as list_mock:
            self.env["odooclaw.cron.job"].with_user(self.user_a)._sync_from_gateway()

        # The gateway is called with the server-side user, never a browser id.
        list_mock.assert_called_once()
        self.assertEqual(list_mock.call_args.args[0], self.user_a.id)

        rows = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        self.assertEqual(len(rows), 2)
        by_id = {row.gateway_id: row for row in rows}
        self.assertEqual(set(by_id), {"job-7f3a", "job-8c11"})
        first = by_id["job-7f3a"]
        self.assertEqual(first.name, "Recordatorio presupuesto")
        self.assertTrue(first.enabled)
        self.assertEqual(first.user_id, self.user_a)
        # RFC3339 UTC -> naive UTC datetime, the Odoo convention.
        self.assertEqual(str(first.next_run_at), "2026-12-23 08:00:00")
        self.assertEqual(first.schedule_kind, "every")
        self.assertEqual(first.schedule_every_ms, 86400000)
        second = by_id["job-8c11"]
        self.assertFalse(second.enabled)
        self.assertFalse(second.next_run_at)
        self.assertEqual(second.schedule_kind, "expr")
        self.assertEqual(second.schedule_expr, "0 9 * * *")

    def test_sync_updates_and_removes_stale_rows(self):
        with mock.patch.object(
            CronGatewayClient,
            "list_jobs",
            return_value=(200, {"jobs": [job_json()]}),
        ):
            self.env["odooclaw.cron.job"].with_user(self.user_a)._sync_from_gateway()
        row = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])

        # The gateway moved the job and dropped another one.
        updated = job_json(
            enabled=False, next_run_at=None, last_status="ok",
            last_run_at="2026-12-22T09:00:00Z",
        )
        with mock.patch.object(
            CronGatewayClient,
            "list_jobs",
            return_value=(200, {"jobs": [updated]}),
        ):
            row.with_user(self.user_a)._sync_from_gateway()

        self.assertEqual(len(row), 1)
        self.assertFalse(row.enabled)
        self.assertFalse(row.next_run_at)
        self.assertEqual(row.last_status, "ok")

        with mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": []})
        ):
            row.with_user(self.user_a)._sync_from_gateway()
        self.assertFalse(
            self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        )

    def test_sync_gateway_down_raises_user_error(self):
        # C18: an unreachable gateway is a visible error, never an empty list.
        with mock.patch.object(
            CronGatewayClient,
            "list_jobs",
            side_effect=CronGatewayError("connection refused"),
        ):
            with self.assertRaises(UserError) as ctx:
                self.env["odooclaw.cron.job"].with_user(
                    self.user_a
                )._sync_from_gateway()
        self.assertIn("connection refused", str(ctx.exception))
        self.assertFalse(
            self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        )

    def test_sync_http_error_shows_the_gateway_reason(self):
        with mock.patch.object(
            CronGatewayClient,
            "list_jobs",
            side_effect=CronGatewayError(
                "every_ms must be at least 60000", status_code=400
            ),
        ):
            with self.assertRaises(UserError) as ctx:
                self.env["odooclaw.cron.job"].with_user(
                    self.user_a
                )._sync_from_gateway()
        self.assertIn("every_ms must be at least 60000", str(ctx.exception))

    # -- creation ----------------------------------------------------------

    def _create_vals(self, **overrides):
        vals = {
            "name": "Recordatorio",
            "message": "Revisa el presupuesto S00042",
            "schedule_kind": "every",
            "every_value": 24,
            "every_unit": "hours",
        }
        vals.update(overrides)
        return vals

    def test_create_asks_the_gateway_then_stores_its_answer(self):
        # C14: the row is born with what the gateway returns.
        created = job_json(
            job_id="job-new1",
            name="Recordatorio",
            next_run_at="2026-12-24T08:00:00Z",
        )
        with mock.patch.object(
            CronGatewayClient, "create_job", return_value=(201, {"job": created})
        ) as create_mock:
            row = self.env["odooclaw.cron.job"].with_user(self.user_a).create(
                self._create_vals()
            )

        args = create_mock.call_args.args
        # user_id comes from the server session, not from the form.
        self.assertEqual(args[0], self.user_a.id)
        self.assertEqual(args[1], "Recordatorio")
        self.assertEqual(args[3], {"kind": "every", "every_ms": 86400000, "tz": ""})

        self.assertEqual(row.gateway_id, "job-new1")
        self.assertEqual(str(row.next_run_at), "2026-12-24 08:00:00")
        self.assertTrue(row.enabled)
        self.assertEqual(row.user_id, self.user_a)

    def test_create_at_schedule_sends_epoch_ms(self):
        created = job_json(
            job_id="job-at1",
            schedule={"kind": "at", "at_ms": 1798000000000},
        )
        with mock.patch.object(
            CronGatewayClient, "create_job", return_value=(201, {"job": created})
        ) as create_mock:
            self.env["odooclaw.cron.job"].with_user(self.user_a).create(
                self._create_vals(
                    schedule_kind="at",
                    schedule_at="2026-12-23 08:00:00",
                    every_value=False,
                )
            )
        schedule = create_mock.call_args.args[3]
        self.assertEqual(schedule["kind"], "at")
        self.assertIsInstance(schedule["at_ms"], int)
        self.assertGreater(schedule["at_ms"], 0)

    def test_create_rejected_by_gateway_creates_no_row(self):
        # C15: the gateway's reason reaches the user, no row, no traceback.
        with mock.patch.object(
            CronGatewayClient,
            "create_job",
            side_effect=CronGatewayError(
                "name must be 1..80 characters", status_code=400
            ),
        ):
            with self.assertRaises(UserError) as ctx:
                self.env["odooclaw.cron.job"].with_user(self.user_a).create(
                    self._create_vals(name="x" * 81)
                )
        self.assertIn("name must be 1..80 characters", str(ctx.exception))
        self.assertFalse(
            self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        )

    # -- pause / resume / delete -------------------------------------------

    def _seed_row(self, user=None, **job_overrides):
        user = user or self.user_a
        jobs = [job_json(**job_overrides)]
        with mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": jobs})
        ):
            self.env["odooclaw.cron.job"].with_user(user)._sync_from_gateway()
        return self.env["odooclaw.cron.job"].with_user(user).search([])

    def test_pause_and_resume_round_trip(self):
        # C16: pause sends enabled=false and the row follows the answer.
        row = self._seed_row()
        paused = job_json(enabled=False, next_run_at=None)
        with mock.patch.object(
            CronGatewayClient,
            "set_enabled",
            return_value=(200, {"job": paused}),
        ) as patch_mock:
            row.action_pause()
        self.assertEqual(patch_mock.call_args.args[1], self.user_a.id)
        self.assertFalse(patch_mock.call_args.args[2])
        row.invalidate_recordset()
        self.assertFalse(row.enabled)
        self.assertFalse(row.next_run_at)

        resumed = job_json(enabled=True, next_run_at="2026-12-25T08:00:00Z")
        with mock.patch.object(
            CronGatewayClient,
            "set_enabled",
            return_value=(200, {"job": resumed}),
        ) as patch_mock:
            row.action_resume()
        self.assertTrue(patch_mock.call_args.args[2])
        row.invalidate_recordset()
        self.assertTrue(row.enabled)
        self.assertTrue(row.next_run_at)

    def test_delete_removes_the_row(self):
        # C17: delete sends DELETE and the row goes away.
        row = self._seed_row()
        gateway_id = row.gateway_id  # read before the unlink
        with mock.patch.object(
            CronGatewayClient, "delete_job", return_value=(204, None)
        ) as delete_mock:
            row.action_delete()
        self.assertEqual(delete_mock.call_args.args[0], gateway_id)
        self.assertEqual(delete_mock.call_args.args[1], self.user_a.id)
        self.assertFalse(row.exists())

    def test_delete_on_gateway_404_removes_row_and_warns(self):
        # C17: a job the gateway no longer knows is removed locally, with a
        # notice instead of a crash. The notice is a toast action, not an
        # error: an uncaught error would roll the deletion back.
        row = self._seed_row()
        task_name = row.name
        with mock.patch.object(
            CronGatewayClient,
            "delete_job",
            side_effect=CronGatewayError("job not found", status_code=404),
        ):
            action = row.action_delete()
        self.assertEqual(action.get("tag"), "display_notification")
        self.assertIn(task_name, action["params"]["message"])
        self.assertFalse(row.exists())

    # -- isolation ----------------------------------------------------------

    def test_other_user_sees_nothing_and_cannot_act(self):
        # C13: B has zero jobs and cannot touch A's rows.
        self._seed_row(user=self.user_a)
        with mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": []})
        ):
            self.env["odooclaw.cron.job"].with_user(self.user_b)._sync_from_gateway()

        rows_b = self.env["odooclaw.cron.job"].with_user(self.user_b).search([])
        self.assertEqual(len(rows_b), 0)

        row_a = self.env["odooclaw.cron.job"].with_user(self.user_a).search([])
        with self.assertRaises(AccessError):
            row_a.with_user(self.user_b).action_pause()

    # -- presentation --------------------------------------------------------

    def test_cadence_is_readable(self):
        row = self._seed_row()
        self.assertEqual(row.cadence, "Every 24 h")

        at_row = self._seed_row(
            job_id="job-at2",
            schedule={"kind": "at", "at_ms": 1798000000000},
        )
        self.assertTrue(at_row.cadence.startswith("Once: "))

        expr_row = self._seed_row(job_id="job-expr2", schedule=EXPR_SCHEDULE)
        self.assertEqual(expr_row.cadence, "Expression: 0 9 * * *")

    def test_company_follows_the_owner(self):
        row = self._seed_row()
        self.assertEqual(row.company_id, self.env.company)


@tagged("post_install", "-at_install")
class TestCronJobReviewFixes(TransactionCase):
    """Round-1 review fixes (NRA-6603): what the browser actually receives.

    The UX/UI/code lenses measured on a real Odoo 18 that the creation form
    ships ``name`` and ``message`` read-only (the model marks them
    ``readonly=True`` and the form nodes did not override it), that the
    Synchronize button only exists once a row is checked, that the empty
    state never reaches the list opened from the menu, that Pause/Resume on
    a gateway 404 crashed instead of removing the vanished row (spec §4.4:
    every row action whose 404 removes the local row and warns), and that
    the form header Delete fired on a brand-new unsaved record.
    """

    def setUp(self):
        super().setUp()
        self.user_a = self.env["res.users"].create(
            {
                "name": "Cron Review",
                "login": "cron.review@example.com",
                "email": "cron.review@example.com",
            }
        )

    def _arch(self, view_xmlid):
        # Pin the authored architecture: fields_view_get() post-processing
        # injects virtual nodes (required fields missing from the view),
        # which would blur the regressions these tests guard.
        return etree.fromstring(self.env.ref(view_xmlid).arch)

    def test_creation_form_unlocks_name_and_message(self):
        # The blocker: the model readonly reaches the client when the node
        # carries no readonly modifier of its own, so the creation form
        # showed name/message as grey text and saving never created a row.
        # The cadence fields already used the right pattern. Odoo 16 spells
        # view modifiers as attrs domains (the 17+ bare expressions are not
        # valid there).
        root = self._arch("mail_bot_odooclaw.view_odooclaw_cron_job_form")
        for field_name in ("name", "message"):
            nodes = root.xpath(f'//field[@name="{field_name}"]')
            self.assertEqual(len(nodes), 1)
            attrs = safe_eval(nodes[0].get("attrs"))
            self.assertEqual(
                attrs.get("readonly"),
                [("gateway_id", "!=", False)],
                "%s must stay editable until the row has a gateway id"
                % field_name,
            )

    def test_synchronize_button_is_always_displayed(self):
        # Odoo 16 renders every tree-header button regardless of the checked
        # rows (the display="selection" default that hid Synchronize on an
        # empty list is a 17+ mechanism), so the guarantee here is that the
        # button lives in the header and carries no visibility modifier.
        root = self._arch("mail_bot_odooclaw.view_odooclaw_cron_job_list")
        buttons = root.xpath('//header//button[@name="action_sync"]')
        self.assertEqual(len(buttons), 1)
        self.assertIsNone(buttons[0].get("attrs"))

    def test_delete_button_hidden_until_the_row_exists(self):
        # On a new unsaved record the header Delete called
        # DELETE /odooclaw/cron/jobs/False; gate it on gateway_id like
        # Pause/Resume already do.
        root = self._arch("mail_bot_odooclaw.view_odooclaw_cron_job_form")
        buttons = root.xpath('//header//button[@name="action_delete"]')
        self.assertEqual(len(buttons), 1)
        attrs = safe_eval(buttons[0].get("attrs"))
        self.assertEqual(attrs.get("invisible"), [("gateway_id", "=", False)])

    def test_list_has_no_gateway_id_column(self):
        # invisible="1" does not hide a list column (the reviewer measured
        # an empty 107px "Gateway ID" header); the field is not needed in
        # the list — the row buttons act on the record, not on the column.
        root = self._arch("mail_bot_odooclaw.view_odooclaw_cron_job_list")
        self.assertEqual(root.xpath('//field[@name="gateway_id"]'), [])

    def test_open_action_carries_help_and_search_view(self):
        # The menu opens through _sync_and_open(), whose act_window dict
        # lost the XML action's help (empty state) and search view.
        action = self.env["odooclaw.cron.job"]._open_action()
        self.assertTrue(
            action.get("help"),
            "noContentHelp comes from action.help; without it the empty "
            "list renders bare",
        )
        search_view = self.env.ref(
            "mail_bot_odooclaw.view_odooclaw_cron_job_search"
        )
        self.assertEqual(action.get("search_view_id"), search_view.id)

    def _seed_row(self, **job_overrides):
        jobs = [job_json(**job_overrides)]
        with mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": jobs})
        ):
            self.env["odooclaw.cron.job"].with_user(self.user_a)._sync_from_gateway()
        return self.env["odooclaw.cron.job"].with_user(self.user_a).search([])

    def test_pause_on_gateway_404_removes_row_and_warns(self):
        # Spec §4.4: EVERY row action that gets a 404 removes the local row
        # and warns; pause used to raise a raw UserError and leave the row
        # behind with its stale next run.
        row = self._seed_row()
        task_name = row.name
        with mock.patch.object(
            CronGatewayClient,
            "set_enabled",
            side_effect=CronGatewayError("job not found", status_code=404),
        ):
            action = row.action_pause()
        self.assertEqual(action.get("tag"), "display_notification")
        self.assertIn(task_name, action["params"]["message"])
        self.assertEqual(
            action["params"]["next"].get("views"),
            [[False, "tree"], [False, "form"]],
            "the nested next never passes the server's clean_action: without "
            "views the client crashes in _preprocessAction and the row stays "
            "on screen (review r2 §2)",
        )
        self.assertFalse(row.exists())

    def test_resume_on_gateway_404_removes_row_and_warns(self):
        row = self._seed_row(enabled=False, next_run_at=None)
        task_name = row.name
        with mock.patch.object(
            CronGatewayClient,
            "set_enabled",
            side_effect=CronGatewayError("job not found", status_code=404),
        ):
            action = row.action_resume()
        self.assertEqual(action.get("tag"), "display_notification")
        self.assertIn(task_name, action["params"]["message"])
        self.assertEqual(
            action["params"]["next"].get("views"),
            [[False, "tree"], [False, "form"]],
        )
        self.assertFalse(row.exists())


@tagged("post_install", "-at_install")
class TestCronJobReviewFixesR2(TransactionCase):
    """Round-2 review fixes (NRA-6603): the two client-side blockers measured
    on a real browser at head 09895a9 (UX NRA-6635 / UI NRA-6636).

    1. New could type name/message but Guardar never saved: the client's
       _checkValidity blocks on required fields it cannot fill and skips
       only invisible ones (record.js:366-380, :703-706 — readonly does not
       exempt), and gateway_id is required=True, readonly on the node and
       born from the gateway's answer, never typed.
    2. The 404 toast's params.next crashed the client (TypeError reading
       'map' in _preprocessAction, action_service.js:407-408): a nested
       action never passes the server's clean_action (utils.py:23-26
       enriches only the first-level dict), so _open_action() must carry its
       own views — without them the row stayed on screen behind an "Oops!".
    """

    def _form_root(self):
        return etree.fromstring(
            self.env.ref("mail_bot_odooclaw.view_odooclaw_cron_job_form").arch
        )

    def _eval_cond(self, cond, new):
        """One attrs condition (leaf tuple or nested domain) vs a New record."""
        if isinstance(cond, list):
            return self._eval_domain(cond, new)
        fname, op, value = cond
        left = getattr(new, fname)
        if op == "=":
            return left == value
        if op == "!=":
            return left != value
        raise AssertionError("unsupported attrs operator %r" % op)

    def _eval_domain(self, domain, new):
        """Evaluate an Odoo 16 attrs domain against a New record.

        Odoo 16 carries view modifiers as attrs domains; the 17+ bare
        expressions the 18.0 branch uses do not exist there.
        """
        if not domain:
            return True
        head = domain[0]
        if isinstance(head, str):
            if head == "|":
                return self._eval_cond(domain[1], new) or self._eval_cond(
                    domain[2], new
                )
            if head == "&":
                return self._eval_cond(domain[1], new) and self._eval_cond(
                    domain[2], new
                )
            if head == "!":
                return not self._eval_cond(domain[1], new)
        return all(self._eval_cond(cond, new) for cond in domain)

    def test_gateway_id_node_hides_until_the_row_has_one(self):
        nodes = self._form_root().xpath('//field[@name="gateway_id"]')
        self.assertEqual(len(nodes), 1)
        attrs = safe_eval(nodes[0].get("attrs"))
        self.assertEqual(attrs.get("invisible"), [("gateway_id", "=", False)])

    def test_new_record_passes_the_client_required_check(self):
        # Emulate record.js _checkValidity on a New record: every required
        # field must carry a value (a default), be invisible, or be
        # effectively editable (its node's readonly modifier falsy against
        # the new record). A required+readonly field with no default that
        # stays visible blocks the save before any RPC — the r2 blocker.
        # The modifiers live in attrs domains on Odoo 16.
        model = self.env["odooclaw.cron.job"]
        new = model.new()
        infos = model.fields_get()
        for node in self._form_root().iter("field"):
            fname = node.get("name")
            if not infos[fname].get("required"):
                continue
            if getattr(new, fname):
                continue  # a default fills it on New
            attrs = safe_eval(node.get("attrs")) if node.get("attrs") else {}
            invisible = attrs.get("invisible")
            if invisible and self._eval_domain(invisible, new):
                continue  # the client skips invisible fields
            if "readonly" in attrs:
                effective = self._eval_domain(attrs["readonly"], new)
            else:
                readonly = node.get("readonly")
                if readonly is None:
                    effective = bool(infos[fname].get("readonly"))
                else:
                    effective = readonly not in ("0", "false", "False")
            if effective:
                self.fail(
                    "%s is required with no default on New and stays "
                    "readonly+visible: the client blocks the save "
                    "(Invalid fields) before any RPC" % fname
                )

    def test_open_action_carries_views_for_nested_execution(self):
        action = self.env["odooclaw.cron.job"]._open_action()
        self.assertEqual(
            action.get("views"),
            [[False, "tree"], [False, "form"]],
            "clean_action enriches only the first-level dict; a toast's "
            "nested next must carry its own views or _preprocessAction "
            "throws TypeError and the row stays on screen",
        )


@tagged("post_install", "-at_install")
class TestCronJobOwnershipMigration(TransactionCase):
    """Legacy ownerless jobs are adopted from the chat they deliver to."""

    def setUp(self):
        super().setUp()
        self.bot = self.env.ref("mail_bot_odooclaw.odooclaw_bot")
        self.user_a = self.env["res.users"].create(
            {"name": "Migra A", "login": "cron.migra.a@example.com"}
        )
        self.user_b = self.env["res.users"].create(
            {"name": "Migra B", "login": "cron.migra.b@example.com"}
        )

    def _chat(self, *partners):
        try:
            channel_model = self.env["discuss.channel"]
        except KeyError:
            channel_model = self.env["mail.channel"]
        if "channel_member_ids" in channel_model._fields:
            vals = {
                "channel_member_ids": [
                    (0, 0, {"partner_id": p.id}) for p in partners
                ]
            }
        else:
            vals = {"channel_partner_ids": [(6, 0, [p.id for p in partners])]}
        vals.update({"name": "OdooClaw test chat", "channel_type": "group"})
        return channel_model.sudo().create(vals)

    def _orphan(self, to):
        return {
            "id": "job-orphan-1",
            "name": "Vieja tarea",
            "message": "msg",
            "enabled": True,
            "schedule": {"kind": "every", "every_ms": 3600000},
            "next_run_at": None,
            "last_run_at": None,
            "last_status": "",
            "session_id": "",
            "owner": "",
            "channel": "odoo",
            "to": to,
        }

    def test_owner_comes_from_private_chat_and_is_adopted(self):
        chat = self._chat(self.user_a.partner_id, self.bot.partner_id)
        orphan = self._orphan("discuss.channel_%d" % chat.id)
        with mock.patch.object(
            CronGatewayClient, "list_all_jobs", return_value=(200, {"jobs": [orphan]})
        ), mock.patch.object(
            CronGatewayClient,
            "adopt_job",
            return_value=(200, {"job": dict(orphan, owner=str(self.user_a.id))}),
        ) as adopt, mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": []})
        ):
            adopted = self.env["odooclaw.cron.job"]._adopt_orphan_jobs()
        self.assertEqual(adopted, self.user_a)
        adopt.assert_called_once_with("job-orphan-1", self.user_a.id)

    def test_ambiguous_or_foreign_chat_is_not_adopted(self):
        chat = self._chat(
            self.user_a.partner_id, self.user_b.partner_id, self.bot.partner_id
        )
        orphan = self._orphan("discuss.channel_%d" % chat.id)
        with mock.patch.object(
            CronGatewayClient, "list_all_jobs", return_value=(200, {"jobs": [orphan]})
        ), mock.patch.object(CronGatewayClient, "adopt_job") as adopt, mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": []})
        ):
            adopted = self.env["odooclaw.cron.job"]._adopt_orphan_jobs()
        self.assertFalse(adopted)
        adopt.assert_not_called()

    def test_owned_jobs_and_non_chat_targets_are_left_alone(self):
        owned = dict(self._orphan("discuss.channel_1"), owner="9")
        telegram = self._orphan("telegram:123")
        with mock.patch.object(
            CronGatewayClient,
            "list_all_jobs",
            return_value=(200, {"jobs": [owned, telegram]}),
        ), mock.patch.object(CronGatewayClient, "adopt_job") as adopt, mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": []})
        ):
            adopted = self.env["odooclaw.cron.job"]._adopt_orphan_jobs()
        self.assertFalse(adopted)
        adopt.assert_not_called()

    def test_admin_sync_runs_the_adoption_and_plain_user_does_not(self):
        admin = self.env.ref("base.user_admin")
        with mock.patch.object(
            CronGatewayClient, "list_all_jobs", return_value=(200, {"jobs": []})
        ) as all_mock, mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": []})
        ):
            self.env["odooclaw.cron.job"].with_user(admin)._sync_from_gateway()
        all_mock.assert_called_once()

        with mock.patch.object(
            CronGatewayClient, "list_all_jobs", return_value=(200, {"jobs": []})
        ) as all_mock, mock.patch.object(
            CronGatewayClient, "list_jobs", return_value=(200, {"jobs": []})
        ):
            self.env["odooclaw.cron.job"].with_user(self.user_a)._sync_from_gateway()
        all_mock.assert_not_called()

    def test_gateway_without_scope_all_is_ignored(self):
        with mock.patch.object(
            CronGatewayClient,
            "list_all_jobs",
            side_effect=CronGatewayError("gateway error 400", status_code=400),
        ), mock.patch.object(CronGatewayClient, "adopt_job") as adopt:
            adopted = self.env["odooclaw.cron.job"]._adopt_orphan_jobs()
        self.assertFalse(adopted)
        adopt.assert_not_called()
