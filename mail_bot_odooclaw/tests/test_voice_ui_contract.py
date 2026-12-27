# Contract tests for the browser voice call UI lifecycle (NRA-6794 round 2).
#
# These are pure-python structural checks (no Odoo runtime, no browser): they
# pin the agreements the Go/review chain depends on so a regression fails the
# suite instead of shipping silently. The real end-to-end behavior is covered
# by the staging/browser verification step.
#
# Review blockers pinned here (NRA-6813 B3/B4, NRA-6814):
#   - the ChatWindow patch must BIND the `thread` prop, otherwise
#     isBotChat(undefined) is always false and the call button never shows;
#   - hangup() must close AND detach the socket, and every socket handler
#     must check socket identity, so an old call cannot kill a new one and
#     no audio plays after hanging up;
#   - startCall() must carry a synchronous reentrancy guard (`_starting`),
#     because the startup window keeps the state IDLE and a double click
#     would start two calls and leak the first MediaStream;
#   - playback must refuse to (re)create an AudioContext after the call ended.

import pathlib
import re

from odoo.tests import BaseCase, tagged

MODULE_DIR = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = MODULE_DIR / "static" / "src"
XML_PATH = SRC_DIR / "xml" / "voice_call.xml"
SERVICE_PATH = SRC_DIR / "js" / "voice_call_service.js"


def _read(path):
    return path.read_text(encoding="utf-8")


def _method_body(source, signature):
    """Return the body of a 4-space-indented class method, or ""."""
    match = re.search(
        r"\n    (?:async )?" + re.escape(signature) + r" \{(.*?)\n    \}",
        source,
        re.S,
    )
    return match.group(1) if match else ""


@tagged("post_install", "-at_install")
class TestVoiceCallXmlThreadProp(BaseCase):
    """NRA-6814 blocker: components must receive the thread prop."""

    def setUp(self):
        self.xml = _read(XML_PATH)

    def test_button_binds_thread_prop(self):
        pattern = r'<OdooClawCallButton\b[^>]*\bthread="thread"'
        self.assertRegex(
            self.xml,
            pattern,
            "the call button is inserted without thread=\"thread\": "
            "isBotChat(undefined) hides it forever (CA1)",
        )

    def test_panel_binds_thread_prop(self):
        pattern = r'<OdooClawCallPanel\b[^>]*\bthread="thread"'
        self.assertRegex(
            self.xml,
            pattern,
            "the call panel is inserted without thread=\"thread\"",
        )


@tagged("post_install", "-at_install")
class TestVoiceCallServiceLifecycle(BaseCase):
    """NRA-6813 B3/B4 blockers: socket and startup lifecycle."""

    def setUp(self):
        self.js = _read(SERVICE_PATH)

    def test_hangup_closes_and_detaches_socket(self):
        body = _method_body(self.js, "hangup()")
        self.assertIn(
            "this._closeSocket()",
            body,
            "hangup() must close the socket: an in-flight binary frame would "
            "recreate an AudioContext and play audio after hanging up (B3a)",
        )
        closer = _method_body(self.js, "_closeSocket()")
        self.assertTrue(closer, "a _closeSocket() helper must exist")
        for handler in ("onmessage", "onclose", "onerror"):
            self.assertIn(
                f"ws.{handler} = null",
                closer,
                f"_closeSocket must detach ws.{handler}",
            )
        self.assertIn("ws.close()", closer)

    def test_socket_handlers_guarded_by_identity(self):
        open_socket = _method_body(self.js, "_openSocket(session)")
        self.assertTrue(open_socket, "_openSocket(session) must exist")
        for handler in ("ws.onmessage", "ws.onerror", "ws.onclose"):
            segment = open_socket.split(handler, 1)
            self.assertGreater(len(segment), 1, f"{handler} must exist")
            # The guard must appear before any other statement of the handler.
            head = segment[1].split("=>", 1)[-1][:200]
            self.assertIn(
                "this._ws !== ws",
                head,
                f"{handler} must ignore events from a stale socket: an old "
                "call's close would end the new call (B3b)",
            )

    def test_start_call_has_synchronous_reentrancy_guard(self):
        body = _method_body(self.js, "startCall()")
        self.assertTrue(body, "startCall() must exist")
        self.assertIn("this._starting", body)
        guard_at = body.find("this._starting")
        first_await = body.find("await ")
        self.assertGreaterEqual(
            guard_at, 0, "startCall must set/check the _starting guard"
        )
        self.assertNotEqual(
            first_await, -1, "startCall must await (sanity check on extraction)"
        )
        self.assertLess(
            guard_at,
            first_await,
            "the _starting guard must be set synchronously BEFORE the first "
            "await: the startup window keeps the state IDLE, so a double "
            "click would start two calls and leak the first MediaStream (B4)",
        )
        self.assertIn(
            "this._starting = false",
            body,
            "the _starting guard must be cleared on every exit path "
            "(finally block)",
        )

    def test_playback_refuses_after_call_ended(self):
        body = _method_body(self.js, "_enqueuePlayback(pcm)")
        self.assertTrue(body, "_enqueuePlayback(pcm) must exist")
        guard_at = body.find("this._intentionalEnd")
        ctx_at = body.find("new AudioContext")
        self.assertNotEqual(ctx_at, -1, "sanity check on extraction")
        self.assertGreaterEqual(
            guard_at, 0, "_enqueuePlayback must refuse after an intentional end"
        )
        self.assertLess(
            guard_at,
            ctx_at,
            "the ended-call guard must run BEFORE lazily creating the "
            "AudioContext, or a frame in flight replays audio after hangup (B3a)",
        )

    def test_service_never_calls_owl_hooks(self):
        """A web client service is started OUTSIDE any OWL component
        (registry category start -> _startServices -> mountComponent runs
        it before the backend has a mounted component). An OWL hook called
        there throws "No active component (a hook function should only be
        called in 'setup')" and the whole backend blanks for every user
        (verify round 5: OwlError from the service constructor packaged in
        web.assets_backend). The service must stay hook-free; reactive
        state lives in the components, which mirror the service's plain
        state through subscribe()."""
        # No import of any OWL symbol (the service must not depend on a
        # component context at all).
        owl_imports = re.findall(r'from "@odoo/owl"', self.js)
        self.assertEqual(
            owl_imports,
            [],
            "voice_call_service.js must not import from @odoo/owl: it runs "
            "outside any component context (blank backend, verify round 5)",
        )
        # No OWL hook call anywhere in the service body.
        hook_calls = re.findall(
            r"\b(?:useState|useMounted|onMounted|onWillUnmount|onUnmounted"
            r"|useObservable)\s*\(",
            self.js,
        )
        self.assertEqual(
            hook_calls,
            [],
            f"OWL hook call(s) {hook_calls} in a web client service blank the "
            "backend (verify round 5)",
        )

    def test_service_uses_core_rpc_transport(self):
        """This Odoo 18 build registers the ORM service under "orm" and has
        NO "rpc" service (web/static/src/core/orm_service.js:
        registry.category("services").add("orm", ...)); the raw JSON transport
        is the `rpc` FUNCTION exported by @web/core/network/rpc. Reading
        env.services.rpc yields undefined, so loadConfig()/startCall() threw
        "this.rpc is not a function" the first time the call button actually
        mounted (verify round 7 browser repro)."""
        self.assertNotIn(
            "env.services.rpc",
            self.js,
            "env.services.rpc does not exist in this build: the call config "
            "and token fetches would throw (verify round 7)",
        )
        self.assertIn(
            'from "@web/core/network/rpc"',
            self.js,
            "the service must import the core rpc transport",
        )
        for endpoint in ("/odooclaw/call/config", "/odooclaw/call/token"):
            self.assertRegex(
                self.js,
                r"\brpc\(\s*\"" + re.escape(endpoint),
                f"{endpoint} must be fetched through the core rpc() function",
            )

    def test_components_mirror_service_state(self):
        """The components own the reactive state (useState inside setup) and
        keep it in sync with the service's plain state through subscribe() +
        Object.assign of snapshots, releasing the subscription on unmount.

        The cleanup hook is `onWillUnmount`: the OWL build shipped with Odoo
        18 does NOT export `onUnmounted` (verified against the bundled
        owl.js: 8 `onWillUnmount` / 0 `onUnmounted`), so importing it made
        every component setup() throw a TypeError and the voice UI never
        mounted (review round 5, UX blocker NRA-6826)."""
        vc = _read(SRC_DIR / "js" / "voice_call.js")
        for needle in ("useState(", "subscribe(", "Object.assign(", "onWillUnmount("):
            self.assertTrue(
                needle in vc,
                f"voice_call.js must use {needle} to mirror the service state",
            )
        self.assertNotIn(
            "onUnmounted",
            vc,
            "OWL 2 (Odoo 18 bundle) does not export onUnmounted: importing it "
            "throws a TypeError in setup() and the voice UI never mounts "
            "(review round 5, UX blocker). Use onWillUnmount.",
        )


@tagged("post_install", "-at_install")
class TestVoiceCallDiscussTemplateInheritance(BaseCase):
    """NRA-6794 verify round 6 blocker: in the Odoo 18 build under test the
    Discuss action renders `mail.Discuss` (mail/static/src/core/public_web/
    discuss.xml inlines <Thread> and <Composer> inside
    `<div class="o-mail-Discuss-threadContainer">`), NOT `mail.ChatWindow` —
    which in this build is only rendered by chat_hub (livechat bubbles).

    An extension of `mail.ChatWindow` alone is therefore inert: the template
    registers fine (the bundle carries the t-inherit XML and the runtime
    applyInheritance runs) but no component ever renders it, so the call
    button never mounts and the DOM has zero odooclaw elements. The XML must
    extend `mail.Discuss` (and keep `mail.ChatWindow` for the livechat
    context, where it is the rendered template)."""

    def setUp(self):
        self.xml = _read(XML_PATH)
        self.blocks = dict(
            (name, body)
            for name, body in re.findall(
                r'<t t-inherit="([^"]+)"[^>]*>(.*?)</t>', self.xml, re.S
            )
        )

    def test_extends_mail_discuss(self):
        self.assertIn(
            "mail.Discuss",
            self.blocks,
            "voice_call.xml must extend mail.Discuss: it is the template the "
            "Discuss action renders in this Odoo 18 build; extending only "
            "mail.ChatWindow leaves the call UI unreachable (verify r6)",
        )

    def test_discuss_extension_anchors_thread_and_composer(self):
        block = self.blocks.get("mail.Discuss", "")
        self.assertTrue(block, "a mail.Discuss inherit block must exist")
        self.assertIn(
            'expr="//Thread"',
            block,
            "the mail.Discuss extension must insert before //Thread (panel)",
        )
        self.assertIn(
            'expr="//Composer"',
            block,
            "the mail.Discuss extension must insert before //Composer (button)",
        )
        self.assertEqual(
            block.count('position="before"'),
            2,
            "both mail.Discuss insertions must use position=\"before\"",
        )
        self.assertIn("<OdooClawCallPanel", block)
        self.assertIn("<OdooClawCallButton", block)

    def test_keeps_chat_window_extension(self):
        self.assertIn(
            "mail.ChatWindow",
            self.blocks,
            "keep the mail.ChatWindow extension: chat_hub (livechat) still "
            "renders that template in this build",
        )

    def test_components_registered_on_both_owners(self):
        """OWL resolves a template tag against the RENDERING component's
        `components` map. mail.Discuss is rendered by the `Discuss` component
        (mail/static/src/core/public_web/discuss.js), so registering the call
        components only on ChatWindow.components leaves the inherited tags
        unresolvable there: OwlError "Cannot find the definition of component
        OdooClawCallPanel" and the whole Discuss action blows up into the
        "Something went wrong" dialog (verify round 7 repro)."""
        vc = _read(SRC_DIR / "js" / "voice_call.js")
        self.assertIn(
            'from "@mail/core/public_web/discuss"',
            vc,
            "voice_call.js must import the Discuss component: it owns the "
            "mail.Discuss template this build renders",
        )
        self.assertRegex(
            vc,
            r"Object\.assign\(Discuss\.components",
            "the call components must be registered on Discuss.components",
        )
        self.assertRegex(
            vc,
            r"Object\.assign\(ChatWindow\.components",
            "the call components must stay registered on ChatWindow.components "
            "(livechat context)",
        )
