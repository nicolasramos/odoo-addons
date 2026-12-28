# Copyright 2026 Nicolás Ramos
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""NRA-6780: the Odoo mirror of the gateway's sessions.

Sessions live inside the web client now — native list/form under Discuss,
like the scheduled tasks (NRA-6603): the gateway is the source of truth, the
mirror is refreshed when the menu opens and when Synchronize is pressed, and
the transcript, the proposed skills and the applied changes are read live
when a record is opened (D5). These tests drive the model with a scripted
gateway client; the HTTP contract itself lives in ``test_sessions_gateway.py``
(a real local server).

The standalone QWeb page is gone (D7): ``TestSessionsStandaloneRoutes`` pins
that ``/odooclaw/sessions`` answers 404 and that no ``act_url`` nor QWeb
template of the section survives (C22).
"""

from unittest import mock

from lxml import etree

from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.mail_bot_odooclaw.models.odooclaw_session import (
    SessionGatewayClient,
    SessionGatewayError,
)

# The list view tag of this Odoo line: 16.0/17.0 say "tree", 18.0+ "list".
LIST = "list"


def session_json(
    sid="a1b2c3d4e5f60718",
    user_id="",
    subject="Presupuesto S00042",
    channel="odoo",
    document="",
    state="active",
    last_message="Revisa el presupuesto",
    created="2026-12-22T10:00:00Z",
    updated="2026-12-22T10:05:00Z",
    **extra,
):
    """One session record in the gateway's wire shape (spec §4 example)."""
    data = {
        "id": sid,
        "user_id": str(user_id),
        "subject": subject,
        "channel": channel,
        "document": document,
        "state": state,
        "last_message": last_message,
        "created": created,
        "updated": updated,
    }
    data.update(extra)
    return data


def detail_json(session, transcript=None, skills=None, changes=None):
    """The gateway's detail answer: session + live transcript (+ omitempty)."""
    session = dict(session)
    if skills is not None:
        session["skills_proposed"] = skills
    if changes is not None:
        session["changes_applied"] = changes
    return {
        "ok": True,
        "session": session,
        "transcript": transcript if transcript is not None else [],
    }


class SessionsFixture(TransactionCase):
    """Companies, users and the gateway parameters every section test needs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env["res.company"].create({"name": "Sessions Co A"})
        cls.company_b = cls.env["res.company"].create({"name": "Sessions Co B"})
        cls.user_a = cls.env["res.users"].create(
            {
                "name": "Sessions User A",
                "login": "sessions_a@example.com",
                "company_id": cls.company_a.id,
                "company_ids": [(4, cls.company_a.id)],
                "password": "SessionsA6780",
            }
        )
        cls.user_b = cls.env["res.users"].create(
            {
                "name": "Sessions User B",
                "login": "sessions_b@example.com",
                "company_id": cls.company_b.id,
                "company_ids": [(4, cls.company_b.id)],
                "password": "SessionsB6780",
            }
        )
        # An internal user with base.group_system but only company A: the
        # administrator of C13 (sees company A's sessions, never B's).
        cls.admin_a = cls.env["res.users"].create(
            {
                "name": "Sessions Admin A",
                "login": "sessions_admin_a@example.com",
                "company_id": cls.company_a.id,
                "company_ids": [(4, cls.company_a.id)],
                # Odoo 19+/20: res.users renamed groups_id to group_ids.
                "group_ids": [(6, 0, [cls.env.ref("base.group_system").id])],
                "password": "SessionsAdmin6780",
            }
        )
        cls.env["ir.config_parameter"].sudo().set_param(
            "odooclaw.webhook_token", "sessions-test-token"
        )
        # A partner both the document link and the isolation tests point at:
        # readable by user A in one test, of company B in another.
        # Odoo 19+/20: res.partner creation belongs to group_partner_manager
        # (ir.access.csv), so the fixture is built as admin — the tests only
        # need the record to exist and be readable by its owners (group_user
        # reads partners), which is all _document_href requires.
        cls.partner = (
            cls.env["res.partner"]
            .with_company(cls.company_a)
            .create({"name": "Sessions Doc Partner"})
        )

    def setUp(self):
        super().setUp()
        self.Session = self.env["odooclaw.session"].with_user(self.user_a)

    def _sync_as(self, user, sessions):
        """Sync ``user``'s mirror against a scripted listing."""
        with mock.patch.object(
            SessionGatewayClient,
            "list_sessions",
            return_value=(200, {"ok": True, "sessions": list(sessions)}),
        ):
            self.env["odooclaw.session"].with_user(user)._sync_from_gateway()

    def _mirror_rows(self, user):
        return self.env["odooclaw.session"].with_user(user).search([])


@tagged("post_install", "-at_install")
class TestSessionsMirror(SessionsFixture):
    """The synchronization: alta, actualización y baja (C10, D2, D3, D4)."""

    def test_sync_creates_rows_with_gateway_data(self):
        sessions = [
            session_json(
                user_id=self.user_a.id,
                document="res.partner/%d" % self.partner.id,
            ),
            session_json(
                sid="sess-2",
                user_id=self.user_a.id,
                subject="Plain chat",
                channel="telegram",
                state="archived",
                last_message="hello",
                updated="2026-12-22T09:00:00Z",
            ),
        ]
        self._sync_as(self.user_a, sessions)

        rows = self._mirror_rows(self.user_a)
        self.assertEqual(len(rows), 2)
        by_id = {row.gateway_id: row for row in rows}
        self.assertEqual(set(by_id), {"a1b2c3d4e5f60718", "sess-2"})
        first = by_id["a1b2c3d4e5f60718"]
        self.assertEqual(first.subject, "Presupuesto S00042")
        self.assertEqual(first.channel, "odoo")
        self.assertEqual(first.state, "active")
        self.assertEqual(first.last_message, "Revisa el presupuesto")
        # The gateway is called with the server-side user, never a browser id.
        self.assertEqual(first.user_id, self.user_a)
        # RFC3339 UTC -> naive UTC datetime, the Odoo convention (C2: the
        # native Datetime field then renders in the reader's timezone).
        self.assertEqual(str(first.created), "2026-12-22 10:00:00")
        self.assertEqual(str(first.updated), "2026-12-22 10:05:00")
        self.assertTrue(first.synced_date)
        # The company is the owner's, fixed at creation.
        self.assertEqual(first.company_id, self.company_a)

    def test_sync_updates_changed_and_removes_vanished_rows(self):
        # C10: a session the gateway changed updates; one it no longer
        # returns disappears on the next synchronization.
        self._sync_as(
            self.user_a,
            [
                session_json(sid="s1", user_id=self.user_a.id),
                session_json(sid="s2", user_id=self.user_a.id, subject="Gone"),
            ],
        )
        rows = self._mirror_rows(self.user_a)
        self.assertEqual(len(rows), 2)

        updated = session_json(
            sid="s1",
            user_id=self.user_a.id,
            subject="Presupuesto S00042 (editado)",
            last_message="Ahora con IVA",
            updated="2026-12-23T11:00:00Z",
        )
        self._sync_as(self.user_a, [updated])

        rows = self._mirror_rows(self.user_a)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.gateway_id, "s1")
        self.assertEqual(row.subject, "Presupuesto S00042 (editado)")
        self.assertEqual(row.last_message, "Ahora con IVA")
        self.assertEqual(str(row.updated), "2026-12-23 11:00:00")

    def test_sync_scope_is_the_connected_user_never_a_browser_id(self):
        # D3/C12: the gateway is asked for env.user.id — a context key cannot
        # make it ask for somebody else.
        with mock.patch.object(
            SessionGatewayClient, "list_sessions",
            return_value=(200, {"ok": True, "sessions": []}),
        ) as list_mock:
            self.env["odooclaw.session"].with_context(
                user_id=self.user_b.id
            ).with_user(self.user_a)._sync_from_gateway()
        self.assertEqual(list_mock.call_args.kwargs.get("user_id"), str(self.user_a.id))

    def test_admin_sync_fetches_the_whole_workspace(self):
        # D3: the administrator asks without user_id and keeps every session
        # whose owner resolves; the company rule hides what they may not see.
        with mock.patch.object(
            SessionGatewayClient, "list_sessions",
            return_value=(200, {"ok": True, "sessions": []}),
        ) as list_mock:
            self.env["odooclaw.session"].with_user(self.admin_a)._sync_from_gateway()
        self.assertFalse(list_mock.call_args.kwargs.get("user_id"))

    def test_sync_pages_until_the_listing_ends(self):
        # D4/C20 at the client seam: the walk stops on a short page and
        # accumulates every page before touching the mirror.
        pages = [
            (200, {"ok": True, "sessions": [session_json(sid="p1-%d" % i, user_id=self.user_a.id) for i in range(200)]}),
            (200, {"ok": True, "sessions": [session_json(sid="p2-%d" % i, user_id=self.user_a.id) for i in range(50)]}),
        ]
        with mock.patch.object(
            SessionGatewayClient, "list_sessions", side_effect=pages
        ) as list_mock:
            self.env["odooclaw.session"].with_user(self.user_a)._sync_from_gateway()
        self.assertEqual(list_mock.call_count, 2)
        offsets = [call.kwargs.get("offset") for call in list_mock.call_args_list]
        self.assertEqual(offsets, [0, 200])
        self.assertEqual(len(self._mirror_rows(self.user_a)), 250)

    def test_session_without_resolvable_owner_is_never_mirrored(self):
        # D3/C14: a user_id that is not a res.users (deleted user, or a chat
        # id of another channel) is mirrored for nobody, administrators
        # included — and never provokes a synchronization error.
        sessions = [
            session_json(sid="s-nobody", user_id="999999", subject="Nobody's"),
            session_json(sid="s-tg", user_id="tg:12345", subject="Telegram"),
            session_json(sid="s-ok", user_id=self.user_a.id, subject="Mine"),
        ]
        self._sync_as(self.user_a, sessions)
        self._sync_as(self.admin_a, sessions)
        admin_rows = self._mirror_rows(self.admin_a)
        self.assertEqual({row.gateway_id for row in admin_rows}, {"s-ok"})

    def test_non_admin_never_mirrors_another_users_session(self):
        # The gateway promised the user's own sessions; a (buggy) answer with
        # somebody else's must not land in the mirror.
        theirs = session_json(sid="s-theirs", user_id=self.user_b.id, subject="Theirs")
        self._sync_as(self.user_a, [theirs])
        self.assertFalse(self._mirror_rows(self.user_a))

    def test_gateway_failure_is_a_user_error_and_touches_nothing(self):
        # C16: a failed synchronization is an error with the reason, never an
        # empty list and never the deletion of what is already mirrored.
        self._sync_as(self.user_a, [session_json(sid="s1", user_id=self.user_a.id)])
        row = self._mirror_rows(self.user_a)
        with mock.patch.object(
            SessionGatewayClient,
            "list_sessions",
            side_effect=SessionGatewayError("registry_unavailable", status_code=503),
        ):
            with self.assertRaises(UserError) as ctx:
                self.env["odooclaw.session"].with_user(self.user_a)._sync_from_gateway()
        self.assertIn("registry_unavailable", str(ctx.exception))
        self.assertTrue(row.exists(), "a failed sync must not remove the rows")

    def test_open_action_carries_views_help_and_search(self):
        # The dict a server action returns from Python does not inherit the
        # XML action's help/search view (the .lessons.md rule): it must carry
        # them, and a plain user must be able to read the help (sudo).
        action = self.Session._open_action()
        self.assertEqual(action["type"], "ir.actions.act_window")
        self.assertEqual(action["res_model"], "odooclaw.session")
        self.assertEqual(action["view_mode"], "%s,form" % LIST)
        self.assertEqual(action["views"], [[False, LIST], [False, "form"]])
        self.assertTrue(action["help"])
        self.assertEqual(
            action["search_view_id"],
            self.env.ref("mail_bot_odooclaw.view_odooclaw_session_search").id,
        )

    def test_sync_and_open_refuses_to_open_on_a_gateway_error(self):
        # C16 at the menu level: opening with a dead gateway is an error,
        # never a list.
        with mock.patch.object(
            SessionGatewayClient,
            "list_sessions",
            side_effect=SessionGatewayError("down"),
        ):
            with self.assertRaises(UserError):
                self.Session._sync_and_open()


@tagged("post_install", "-at_install")
class TestSessionsVisibility(SessionsFixture):
    """Own / administrator / company / no-owner isolation (C11-C15)."""

    def test_each_user_sees_only_their_own_sessions(self):
        # C11.
        self._sync_as(
            self.user_a,
            [
                session_json(sid="a1", user_id=self.user_a.id),
                session_json(sid="a2", user_id=self.user_a.id, subject="Second"),
            ],
        )
        self._sync_as(self.user_b, [session_json(sid="b1", user_id=self.user_b.id)])
        self.assertEqual(len(self._mirror_rows(self.user_a)), 2)
        self.assertEqual(len(self._mirror_rows(self.user_b)), 1)

    def test_admin_sees_their_companies_and_never_other_ones(self):
        # C13 + risk 9: the administrator mirrors the whole workspace but the
        # global company rule shows them company A only — own and others'.
        self._sync_as(
            self.admin_a,
            [
                session_json(sid="own", user_id=self.admin_a.id, subject="Admin own"),
                session_json(sid="colleague", user_id=self.user_a.id, subject="Colleague"),
                session_json(sid="other-co", user_id=self.user_b.id, subject="Other company"),
            ],
        )
        visible = {row.gateway_id for row in self._mirror_rows(self.admin_a)}
        self.assertEqual(visible, {"own", "colleague"})
        # The row of the other company exists (the gateway is the truth) but
        # stays invisible to the administrator...
        self.assertTrue(
            self.env["odooclaw.session"]
            .sudo()
            .search([("gateway_id", "=", "other-co")])
        )
        # ...and belongs to its owner when they synchronize their side.
        self._sync_as(self.user_b, [session_json(sid="other-co", user_id=self.user_b.id)])
        self.assertIn("other-co", {row.gateway_id for row in self._mirror_rows(self.user_b)})

    def test_session_of_unresolvable_owner_is_visible_to_nobody(self):
        # C14: not even the administrator, through the mirror or the detail.
        self._sync_as(
            self.admin_a,
            [session_json(sid="s-nobody", user_id="999999", subject="Nobody's")],
        )
        self.assertFalse(self._mirror_rows(self.admin_a))

    def test_another_user_cannot_reach_a_session_by_id(self):
        # C12: the record rules hide the row — neither the client URL nor an
        # RPC read reach another user's session.
        self._sync_as(self.user_a, [session_json(sid="s-a", user_id=self.user_a.id)])
        row = self._mirror_rows(self.user_a)
        found = self.env["odooclaw.session"].with_user(self.user_b).search(
            [("id", "=", row.id)]
        )
        self.assertFalse(found)
        with self.assertRaises(AccessError):
            self.env["odooclaw.session"].with_user(self.user_b).browse(row.id).read(
                ["subject"]
            )

    def test_empty_listing_is_a_clean_sync_not_an_error(self):
        # C17: a 200 with zero sessions is the empty state, never an error —
        # and it takes the mirrored rows with it.
        self._sync_as(self.user_a, [session_json(sid="s1", user_id=self.user_a.id)])
        self._sync_as(self.user_a, [])
        self.assertFalse(self._mirror_rows(self.user_a))

    def test_mirror_is_read_only_for_every_user_route(self):
        # C15/D8: no UI action and no RPC write may touch the mirror; only
        # the synchronization (sudo) manages the rows.
        self._sync_as(self.user_a, [session_json(sid="s1", user_id=self.user_a.id)])
        row = self._mirror_rows(self.user_a)
        for actor in (self.user_a, self.admin_a):
            scoped = self.env["odooclaw.session"].with_user(actor)
            with self.assertRaises(AccessError):
                scoped.write({"subject": "edited"})
            with self.assertRaises(AccessError):
                scoped.create({"gateway_id": "hack", "user_id": actor.id})
            with self.assertRaises(AccessError):
                scoped.unlink()
        row.invalidate_recordset()
        self.assertEqual(row.subject, "Presupuesto S00042")

    def test_list_offers_no_create_edit_or_delete(self):
        # C3: the only button of the section is Synchronize.
        root = etree.fromstring(
            self.env.ref("mail_bot_odooclaw.view_odooclaw_session_list").arch
        )
        buttons = root.xpath("//button")
        self.assertEqual([b.get("name") for b in buttons], ["action_sync"])
        form = etree.fromstring(
            self.env.ref("mail_bot_odooclaw.view_odooclaw_session_form").arch
        )
        self.assertFalse(form.xpath("//button"), "the form must carry no buttons")


@tagged("post_install", "-at_install")
class TestSessionsDetail(SessionsFixture):
    """The live detail: transcript, skills, changes, artifacts, document."""

    def _open_detail(self, user, gateway_side_effect=None, gateway_return=None):
        """Read the mirror rows of ``user`` with the detail seam scripted."""
        rows = self._mirror_rows(user)
        patch_args = (
            {"side_effect": gateway_side_effect}
            if gateway_side_effect is not None
            else {"return_value": gateway_return}
        )
        with mock.patch.object(
            SessionGatewayClient, "get_session", **patch_args
        ) as get_mock:
            rows.read(["transcript_display", "skills_display", "changes_display"])
        return rows, get_mock

    def test_transcript_shows_the_turns_in_order_with_role_labels(self):
        # C5.
        self._sync_as(
            self.user_a, [session_json(user_id=self.user_a.id, subject="Detail session")]
        )
        transcript = [
            {"role": "user", "content": "Revisa el presupuesto S00042"},
            {"role": "assistant", "content": "El presupuesto S00042 tiene 3 líneas."},
        ]
        session = session_json(user_id=self.user_a.id, subject="Detail session")
        rows, get_mock = self._open_detail(
            self.user_a, gateway_return=detail_json(session, transcript)
        )
        display = rows.transcript_display
        self.assertIn("Revisa el presupuesto S00042", display)
        self.assertIn("El presupuesto S00042 tiene 3 líneas.", display)
        self.assertLess(display.index("Revisa el presupuesto"), display.index("3 líneas"))
        self.assertIn("<strong>User</strong>", display)
        self.assertIn("<strong>Assistant</strong>", display)
        # D5: the detail is read live, with the owner assertion for a regular
        # user — never an id coming from the browser.
        self.assertEqual(
            get_mock.call_args.kwargs.get("user_id"), str(self.user_a.id)
        )

    def test_admin_reads_the_detail_without_an_owner_assertion(self):
        # D3: the administrator of the company sees the detail without the
        # user_id assertion (the gateway would 404 it as "not theirs").
        self._sync_as(
            self.admin_a, [session_json(sid="s-a", user_id=self.user_a.id)]
        )
        session = session_json(sid="s-a", user_id=self.user_a.id)
        rows, get_mock = self._open_detail(
            self.admin_a, gateway_return=detail_json(session, [])
        )
        self.assertIsNone(get_mock.call_args.kwargs.get("user_id"))
        self.assertEqual(len(rows), 1)

    def test_transcript_html_is_escaped_text(self):
        # C6: a turn with markup is literal text — it never runs.
        self._sync_as(self.user_a, [session_json(user_id=self.user_a.id)])
        session = session_json(user_id=self.user_a.id)
        transcript = [
            {"role": "user", "content": "<b>hola</b><script>alert(1)</script>"},
        ]
        rows, _ = self._open_detail(
            self.user_a, gateway_return=detail_json(session, transcript)
        )
        display = rows.transcript_display
        self.assertNotIn("<script>", display)
        self.assertIn("&lt;b&gt;hola&lt;/b&gt;", display)
        self.assertIn("&lt;script&gt;", display)

    def test_transcript_formats_markdown_and_legacy_breaks(self):
        self._sync_as(self.user_a, [session_json(user_id=self.user_a.id)])
        session = session_json(user_id=self.user_a.id)
        transcript = [
            {"role": "user", "content": "Sí<br><br>(Contexto: «aquí» es la sala «Soporte».)"},
            {
                "role": "assistant",
                "content": "Asignado [No puedo acceder](/odoo/helpdesk.ticket/3) "
                "→ **Tower Admin**, prioridad **Alta**.",
            },
        ]
        rows, _ = self._open_detail(
            self.user_a, gateway_return=detail_json(session, transcript)
        )
        display = rows.transcript_display
        self.assertNotIn("&lt;br", display)
        self.assertNotIn("<br><br>", display)
        self.assertIn("Contexto", display)
        self.assertIn('<a href="/odoo/helpdesk.ticket/3"', display)
        self.assertIn("<strong>Tower Admin</strong>", display)
        self.assertNotIn("**Tower Admin**", display)

    def test_last_message_display_formats_gateway_text(self):
        self._sync_as(
            self.user_a,
            [
                session_json(
                    user_id=self.user_a.id,
                    last_message="Hola<br><br>**Con** [enlace](/odoo/x)",
                )
            ],
        )
        row = self._mirror_rows(self.user_a)
        display = row.last_message_display
        self.assertNotIn("&lt;br", display)
        self.assertIn("<strong>Con</strong>", display)

    def test_session_without_turns_says_no_transcript(self):
        # C7: an actually empty answer is the empty state, never an error.
        self._sync_as(self.user_a, [session_json(sid="s-empty", user_id=self.user_a.id)])
        session = session_json(sid="s-empty", user_id=self.user_a.id)
        rows, _ = self._open_detail(self.user_a, gateway_return=detail_json(session, []))
        self.assertIn("No transcript", rows.transcript_display)

    def test_skills_and_changes_are_shown_when_the_gateway_has_them(self):
        # C5: "si vienen en el detalle del gateway".
        self._sync_as(self.user_a, [session_json(user_id=self.user_a.id)])
        session = session_json(user_id=self.user_a.id)
        rows, _ = self._open_detail(
            self.user_a,
            gateway_return=detail_json(session, [], skills=["odoo"], changes=[]),
        )
        self.assertEqual(rows.skills_display, "odoo")
        self.assertFalse(rows.changes_display)

    def test_gateway_down_shows_a_visible_error_not_no_transcript(self):
        # C18: the failure of the detail is a visible warning in the
        # transcript area — it must never read as "Sin transcripción", and it
        # must not crash the whole form (the other fields stay readable).
        self._sync_as(self.user_a, [session_json(sid="s1", user_id=self.user_a.id)])
        rows, _ = self._open_detail(
            self.user_a, gateway_side_effect=SessionGatewayError("gateway down")
        )
        display = rows.transcript_display
        self.assertIn("Could not load the session transcript", display)
        self.assertNotIn("No transcript", display)
        rows.read(["subject"])
        self.assertEqual(rows.subject, "Presupuesto S00042")

    def test_vanished_session_shows_not_available(self):
        # C19: the session the gateway no longer knows is "not available",
        # never "no transcript".
        self._sync_as(self.user_a, [session_json(sid="s-gone", user_id=self.user_a.id)])
        rows, _ = self._open_detail(
            self.user_a,
            gateway_side_effect=SessionGatewayError(
                "session_not_found", status_code=404
            ),
        )
        display = rows.transcript_display
        self.assertIn("Session not available", display)
        self.assertNotIn("No transcript", display)
        # ...and the next synchronization takes the row out of the list.
        self._sync_as(self.user_a, [])
        self.assertFalse(self._mirror_rows(self.user_a))

    def test_artifacts_of_the_session_are_listed_with_a_link(self):
        # C8: name (linking to the artifact), type and state; newest first.
        self._sync_as(
            self.user_a, [session_json(sid="sess-art", user_id=self.user_a.id)]
        )
        first = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create({"name": "Old artifact", "session_id": "sess-art"})
        )
        second = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create({"name": "New artifact", "session_id": "sess-art"})
        )
        rows = self._mirror_rows(self.user_a)
        display = rows.artifacts_display
        self.assertIn("New artifact", display)
        self.assertIn("Old artifact", display)
        self.assertLess(display.index("New artifact"), display.index("Old artifact"))
        self.assertIn(
            '/web#id=%d&amp;model=odooclaw.artifact' % second.id, display
        )
        self.assertIn("Document", display)  # the type label

    def test_artifacts_of_another_session_or_owner_never_appear(self):
        # C8/D6: the domain names the session and its owner; the record
        # rules add the company isolation on top (no sudo()).
        self._sync_as(
            self.user_a, [session_json(sid="sess-mine", user_id=self.user_a.id)]
        )
        (
            self.env["odooclaw.artifact"]
            .with_user(self.user_a)
            .with_company(self.company_a)
            .create({"name": "Other session", "session_id": "sess-other"})
        )
        (
            self.env["odooclaw.artifact"]
            .with_user(self.user_b)
            .with_company(self.company_b)
            .create({"name": "Other owner", "session_id": "sess-mine"})
        )
        rows = self._mirror_rows(self.user_a)
        display = rows.artifacts_display
        self.assertIn("No artifacts in this session", display)
        self.assertNotIn("Other session", display)
        self.assertNotIn("Other owner", display)

    def test_session_without_artifacts_says_so(self):
        # C7.
        self._sync_as(
            self.user_a, [session_json(sid="sess-bare", user_id=self.user_a.id)]
        )
        rows = self._mirror_rows(self.user_a)
        self.assertIn("No artifacts in this session", rows.artifacts_display)

    def test_document_links_only_when_the_record_is_readable(self):
        # C9: a readable record links; a missing model, a missing id or an
        # unreadable record degrades to text — never an error.
        # An artifact of another company is the guaranteed-unreadable record:
        # the module's own rules hide it from user A.
        hidden = (
            self.env["odooclaw.artifact"]
            .with_user(self.user_b)
            .create({"name": "Hidden doc", "session_id": "s-hidden"})
        )
        self._sync_as(
            self.user_a,
            [
                session_json(
                    sid="s-link",
                    user_id=self.user_a.id,
                    document="res.partner/%d" % self.partner.id,
                ),
                session_json(
                    sid="s-missing",
                    user_id=self.user_a.id,
                    subject="Missing doc",
                    document="sale.order/999999",
                ),
                session_json(
                    sid="s-model",
                    user_id=self.user_a.id,
                    subject="Unknown model",
                    document="modelo.inexistente/9",
                ),
                session_json(
                    sid="s-unreadable",
                    user_id=self.user_a.id,
                    subject="Unreadable doc",
                    document="odooclaw.artifact/%d" % hidden.id,
                ),
            ],
        )
        rows = self._mirror_rows(self.user_a)
        by_id = {row.gateway_id: row for row in rows}
        linked = by_id["s-link"].document_display
        self.assertIn(
            '<a href="/web#id=%d&amp;model=res.partner' % self.partner.id, linked
        )
        for sid in ("s-missing", "s-model", "s-unreadable"):
            display = by_id[sid].document_display
            self.assertNotIn("<a ", display, "%s must stay plain text" % sid)
            self.assertTrue(display.strip(), "%s must still show something" % sid)


@tagged("post_install", "-at_install")
class TestSessionsSearchView(SessionsFixture):
    """The search view: free text, dynamic channel/state filters, mine (C4)."""

    def _search_arch(self, user):
        view = self.env.ref("mail_bot_odooclaw.view_odooclaw_session_search")
        # The modern web client loads views through get_views on the res model
        # (view_service.js), which delegates to get_view — Odoo 16 to 20.
        res = self.env["odooclaw.session"].with_user(user).get_view(
            view_id=view.id, view_type="search"
        )
        return etree.fromstring(res["arch"].encode("utf-8"))

    def test_search_covers_subject_document_channel_and_state(self):
        # C4 first clause: the free-text search finds on those five columns.
        arch = self._search_arch(self.user_a)
        fields_ = {node.get("name") for node in arch.xpath("//field")}
        for name in ("subject", "document", "last_message", "channel", "state"):
            self.assertIn(name, fields_)

    def _search_bar_domain(self, arch, text):
        """The domain the web client sends for search-bar text (§4.4).

        ``search_model.js::_getFieldDomain``: the first field item of the
        search view owns the free text. Its ``filter_domain`` is evaluated
        with ``self`` = the typed text; without one the client falls back to
        ``[[fieldName, 'ilike', text]]``, which scopes the search to that
        single field — the C4 failure (Subject only).
        """
        first_field = arch.find("field")
        filter_domain = first_field.get("filter_domain")
        if filter_domain:
            return safe_eval(filter_domain, {"self": text, "uid": self.user_a.id})
        return [[first_field.get("name"), "ilike", text]]

    def test_free_text_domain_finds_on_the_five_spec_fields(self):
        # C4 / §4.4: free text finds by Subject, Document, Last message,
        # Channel and State. A term carried by only one of the five must
        # still return its row — and only that row.
        tokens = {
            "subject": "ztok-subject",
            "document": "ztok-document",
            "last_message": "ztok-lastmessage",
            "channel": "ztok-channel",
            "state": "ztok-state",
        }
        sessions = []
        for field, token in tokens.items():
            # every other field keeps a neutral value no token collides with
            session = session_json(
                sid="s-" + field,
                user_id=self.user_a.id,
                subject="asunto",
                channel="canal",
                document="doc",
                state="estado",
                last_message="mensaje",
            )
            session[field] = token
            sessions.append(session)
        self._sync_as(self.user_a, sessions)
        arch = self._search_arch(self.user_a)
        rows = self._mirror_rows(self.user_a)
        for field, token in tokens.items():
            found = rows.search(self._search_bar_domain(arch, token))
            self.assertEqual(
                {row.gateway_id for row in found},
                {"s-" + field},
                "free text %r must find only the session carrying it in %s"
                % (token, field),
            )

    def test_mine_filter_is_present(self):
        arch = self._search_arch(self.user_a)
        mine = arch.xpath('//filter[@name="mine"]')
        self.assertEqual(len(mine), 1)
        domain = safe_eval(mine[0].get("domain"), {"uid": self.user_a.id})
        self.assertEqual(domain, [("user_id", "=", self.user_a.id)])

    def test_channel_and_state_filters_carry_the_present_values(self):
        # C4 + §4: the filters list what the synchronized sessions actually
        # carry — not a fixed list that ages.
        self._sync_as(
            self.user_a,
            [
                session_json(sid="s1", user_id=self.user_a.id, channel="odoo", state="active"),
                session_json(sid="s2", user_id=self.user_a.id, channel="telegram", state="active"),
                session_json(sid="s3", user_id=self.user_a.id, channel="odoo", state="archived"),
            ],
        )
        arch = self._search_arch(self.user_a)
        filters = arch.xpath("//filter[@domain]")
        # the static "mine" filter carries uid: give safe_eval that name.
        # A domain attribute is a list of leaves; flatten to compare leaves.
        domains = [
            leaf
            for node in filters
            for leaf in safe_eval(node.get("domain"), {"uid": self.user_a.id})
        ]
        self.assertIn(("channel", "=", "odoo"), domains)
        self.assertIn(("channel", "=", "telegram"), domains)
        self.assertIn(("state", "=", "active"), domains)
        self.assertIn(("state", "=", "archived"), domains)
        # The filter labels name the dimension they belong to.
        strings = {node.get("string") for node in filters}
        self.assertIn("Channel: odoo", strings)
        self.assertIn("State: archived", strings)

    def test_injected_filters_narrow_the_list_exactly(self):
        # C4 behaviour: filtering by channel «odoo» leaves only odoo; by
        # state «active» only the active ones.
        self._sync_as(
            self.user_a,
            [
                session_json(sid="s1", user_id=self.user_a.id, channel="odoo", state="active"),
                session_json(sid="s2", user_id=self.user_a.id, channel="telegram", state="active"),
                session_json(sid="s3", user_id=self.user_a.id, channel="odoo", state="archived"),
            ],
        )
        arch = self._search_arch(self.user_a)
        by_label = {
            node.get("string"): safe_eval(node.get("domain"), {"uid": self.user_a.id})
            for node in arch.xpath("//filter[@domain]")
        }
        rows = self._mirror_rows(self.user_a)
        odoo = rows.search(by_label["Channel: odoo"])
        self.assertEqual({row.gateway_id for row in odoo}, {"s1", "s3"})
        active = rows.search(by_label["State: active"])
        self.assertEqual({row.gateway_id for row in active}, {"s1", "s2"})

    def test_a_value_that_disappears_loses_its_filter(self):
        # "no una lista fija que envejezca": the filters follow the rows.
        self._sync_as(
            self.user_a,
            [session_json(sid="s1", user_id=self.user_a.id, channel="telegram")],
        )
        arch = self._search_arch(self.user_a)
        self.assertTrue(arch.xpath('//filter[@domain and contains(@string, "telegram")]'))
        self._sync_as(
            self.user_a, [session_json(sid="s2", user_id=self.user_a.id, channel="odoo")]
        )
        arch = self._search_arch(self.user_a)
        self.assertFalse(arch.xpath('//filter[@domain and contains(@string, "telegram")]'))

    def test_filters_never_leak_values_of_another_company(self):
        # The injection queries run under the reader: an administrator sees
        # only the values their own rows carry (company rule).
        self._sync_as(
            self.admin_a,
            [
                session_json(sid="s-a", user_id=self.user_a.id, channel="canal-a"),
                session_json(sid="s-b", user_id=self.user_b.id, channel="canal-b"),
            ],
        )
        arch = self._search_arch(self.admin_a)
        strings = {node.get("string") for node in arch.xpath("//filter[@domain]")}
        self.assertIn("Channel: canal-a", strings)
        self.assertNotIn("Channel: canal-b", strings)


@tagged("post_install", "-at_install")
class TestSessionsSectionRecords(SessionsFixture):
    """The menu, the actions and the gone standalone surface (C1, D9, C22)."""

    def test_menu_sits_after_artifacts_and_scheduled_tasks(self):
        # D9: Discuss root, sequence 62, internal users.
        menu = self.env.ref("mail_bot_odooclaw.menu_odooclaw_sessions")
        self.assertEqual(menu.parent_id, self.env.ref("mail.menu_root_discuss"))
        self.assertEqual(menu.sequence, 62)
        self.assertGreater(
            menu.sequence, self.env.ref("mail_bot_odooclaw.menu_odooclaw_artifact").sequence
        )
        self.assertGreater(
            menu.sequence, self.env.ref("mail_bot_odooclaw.menu_odooclaw_cron_job").sequence
        )
        # Odoo 19+/20: ir.ui.menu renamed groups_id to group_ids.
        self.assertIn(self.env.ref("base.group_user"), menu.group_ids)
        # Review r1 (NRA-6789 C1): on Odoo 20 the install-time administrator
        # holds base.group_system but NOT base.group_user (verified on a clean
        # 20.0 database), and menu visibility filters on all_group_ids — so
        # the menu must also carry group_system or the administrator never
        # sees it.
        self.assertIn(self.env.ref("base.group_system"), menu.group_ids)

    def test_menu_action_runs_for_an_internal_user(self):
        # D2/C1 + review r1 (NRA-6789 C1): the menu's server action must
        # actually RUN for the menu's audience. ir.actions.server.run() checks
        # write access on model_id unless the action carries groups, and the
        # mirror's ACL is read-only — so the action carries its groups, and
        # this test executes it. The previous version only read action.code
        # and passed while /web/action/run raised AccessError for every user.
        menu = self.env.ref("mail_bot_odooclaw.menu_odooclaw_sessions")
        action = menu.action  # a Reference field on every supported version
        self.assertEqual(action._name, "ir.actions.server")
        self.assertIn("_sync_and_open", action.code)
        internal = self.env["res.users"].create(
            {
                "name": "Sessions Internal",
                "login": "sessions_internal@example.com",
                "company_id": self.company_a.id,
                "company_ids": [(4, self.company_a.id)],
                "group_ids": [(6, 0, [self.env.ref("base.group_user").id])],
                "password": "SessionsInternal6780",
            }
        )
        sessions = [session_json(user_id=internal.id)]
        with mock.patch.object(
            SessionGatewayClient,
            "list_sessions",
            return_value=(200, {"ok": True, "sessions": sessions}),
        ):
            result = action.with_user(internal).run()
        self.assertEqual(result["type"], "ir.actions.act_window")
        self.assertEqual(result["res_model"], "odooclaw.session")
        self.assertEqual(len(self._mirror_rows(internal)), 1)

    def test_menu_action_runs_for_an_administrator(self):
        # Review r1 (NRA-6789 C1): the administrator reached the menu too and
        # got AccessError — the same write check, the same groups fix.
        action = self.env.ref("mail_bot_odooclaw.action_odooclaw_session_sync_open")
        sessions = [session_json(user_id=self.user_a.id)]
        with mock.patch.object(
            SessionGatewayClient,
            "list_sessions",
            return_value=(200, {"ok": True, "sessions": sessions}),
        ):
            result = action.with_user(self.admin_a).run()
        self.assertEqual(result["type"], "ir.actions.act_window")
        # D3: the administrator's sync mirrors the whole workspace.
        self.assertEqual(len(self._mirror_rows(self.admin_a)), 1)

    def test_window_action_lists_and_forms_with_help(self):
        action = self.env.ref("mail_bot_odooclaw.action_odooclaw_session")
        self.assertEqual(action.res_model, "odooclaw.session")
        self.assertEqual(action.view_mode, "%s,form" % LIST)
        self.assertTrue(action.help)
        self.assertEqual(
            action.search_view_id,
            self.env.ref("mail_bot_odooclaw.view_odooclaw_session_search"),
        )

    def test_sessions_are_a_model_of_their_own_now(self):
        # The mirror replaces the old "no session model or table" rule
        # (NRA-6602 D3, superseded by D1 of this spec).
        count = self.env["ir.model"].search_count(
            [("model", "=", "odooclaw.session")]
        )
        self.assertEqual(count, 1)


@tagged("post_install", "-at_install")
class TestSessionsStandaloneRoutes(HttpCase):
    """C22: the standalone page is gone; the artifact contract is intact."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls.env["res.users"].create(
            {
                "name": "Sessions Route User",
                "login": "sessions_routes@example.com",
                "password": "SessionsRoutes6780",
            }
        )

    def test_list_route_answers_404(self):
        resp = self.url_open("/odooclaw/sessions")
        self.assertEqual(resp.status_code, 404)

    def test_list_route_answers_404_for_an_internal_user_too(self):
        self.authenticate(self.user.login, "SessionsRoutes6780")
        resp = self.url_open("/odooclaw/sessions")
        self.assertEqual(resp.status_code, 404)

    def test_detail_route_answers_404(self):
        self.authenticate(self.user.login, "SessionsRoutes6780")
        resp = self.url_open("/odooclaw/sessions/a1b2c3d4e5f60718")
        self.assertEqual(resp.status_code, 404)

    def test_no_act_url_nor_qweb_template_of_the_section_survives(self):
        # D7: one single section — the native one.
        act_urls = self.env["ir.actions.act_url"].search_count(
            [("url", "like", "/odooclaw/sessions")]
        )
        self.assertEqual(act_urls, 0)
        templates = self.env["ir.ui.view"].search_count(
            [("type", "=", "qweb"), ("key", "like", "mail_bot_odooclaw.sessions_%")]
        )
        self.assertEqual(templates, 0)

    def test_the_artifact_contract_route_still_answers(self):
        # C23: GET /odooclaw/session/<id>/artifacts keeps working (its own
        # tests pin the shape; here only that the route survives the removal
        # of the sessions controller).
        resp = self.url_open("/odooclaw/session/sess-6780/artifacts")
        # Unauthenticated the controller answers its own error (401/403),
        # never a 404: the route is there.
        self.assertIn(resp.status_code, (401, 403))

class TestLegacySessionsPageCleanup(SessionsFixture):
    """Upgrading from the pre-mirror build drops the old standalone page."""

    def _legacy_rows(self):
        act_url = self.env["ir.actions.act_url"].create(
            {"name": "Sessions", "url": "/odooclaw/sessions", "target": "self"}
        )
        view = self.env["ir.ui.view"].create(
            {
                "name": "Legacy sessions layout",
                "type": "qweb",
                "key": "mail_bot_odooclaw.sessions_layout",
            }
        )
        data = self.env["ir.model.data"]
        data.create(
            {
                "module": "mail_bot_odooclaw",
                "name": "action_odooclaw_sessions",
                "model": "ir.actions.act_url",
                "res_id": act_url.id,
            }
        )
        data.create(
            {
                "module": "mail_bot_odooclaw",
                "name": "sessions_layout",
                "model": "ir.ui.view",
                "res_id": view.id,
            }
        )
        return act_url, view

    def test_legacy_page_leftovers_are_removed(self):
        act_url, view = self._legacy_rows()
        removed = self.env["odooclaw.session"]._drop_legacy_sessions_page()
        self.assertEqual(removed, 2)
        self.assertFalse(act_url.exists())
        self.assertFalse(view.exists())
        leftovers = self.env["ir.model.data"].search_count(
            [
                ("module", "=", "mail_bot_odooclaw"),
                ("name", "in", ["action_odooclaw_sessions", "sessions_layout"]),
            ]
        )
        self.assertEqual(leftovers, 0)

    def test_cleanup_is_a_noop_without_leftovers(self):
        self.assertEqual(
            self.env["odooclaw.session"]._drop_legacy_sessions_page(), 0
        )
