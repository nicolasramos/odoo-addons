/** @odoo-module **/
/* Discuss call button and call panel (NRA-6794 F1).
 *
 * Two small components injected into the Discuss chat templates through the
 * same mechanism Odoo core uses for its own discuss call UI
 * (`@mail/discuss/call/common/chat_window_patch.js`): the XML extends
 * `mail.Discuss` (the template the Discuss action renders in this Odoo 18
 * build) and `mail.ChatWindow` (livechat bubbles), and the components are
 * registered on both owners' `components` map (`Discuss.components` and
 * `ChatWindow.components`).
 *
 * - The button sits above the composer and only shows in the 1:1 chat
 *   with the OdooClaw bot, when the voice channel is enabled and the
 *   user has access (spec CA1/CA6/CA32).
 * - The panel sits above the thread and shows the call state
 *   (listening/thinking/speaking/ended), the line-by-line transcript,
 *   the interrupt and hangup buttons, and the call duration (CA2-CA5).
 */
import { Component, onMounted, onWillUnmount, useState } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { ChatWindow } from "@mail/core/common/chat_window";
import { Discuss } from "@mail/core/public_web/discuss";
import {
    CALL_STATE_ENDED,
    CALL_STATE_IDLE,
    CALL_STATE_LISTENING,
    CALL_STATE_SPEAKING,
    CALL_STATE_THINKING,
    CLOSE_REASON_TEXTS,
} from "@mail_bot_odooclaw/js/voice_call_service";

export class OdooClawCallButton extends Component {
    static template = "mail_bot_odooclaw.VoiceCallButton";
    static props = {
        thread: { type: Object, optional: true },
    };

    setup() {
        this.callService = useService("odooclaw_voice_call");
        // Reactive mirror of the service's plain state. The service is a
        // web-client service (started outside any component), so it cannot
        // hold OWL reactive state; this component owns the useState and
        // keeps the mirror in sync through subscribe() (verify round 5).
        this._callState = useState({ ...this.callService.snapshot() });
        this._unsub = this.callService.subscribe(
            (snapshot) => Object.assign(this._callState, snapshot)
        );
        onMounted(() => {
            this.callService.loadConfig();
        });
        onWillUnmount(() => {
            if (this._unsub) {
                this._unsub();
            }
        });
    }

    get visible() {
        return (
            !this.callService.isActive(this._callState) &&
            this.callService.canCall(this._callState) &&
            this.callService.isBotChat(this.props.thread, this._callState)
        );
    }

    get title() {
        return _t("Call OdooClaw by voice");
    }

    get label() {
        return _t("Call");
    }

    onClick() {
        this.callService.startCall();
    }
}

export class OdooClawCallPanel extends Component {
    static template = "mail_bot_odooclaw.VoiceCallPanel";
    static props = {
        thread: { type: Object, optional: true },
    };

    setup() {
        this.callService = useService("odooclaw_voice_call");
        // Reactive mirror of the service's plain state (the service holds
        // no OWL state); kept in sync through subscribe() (verify round 5).
        this._callState = useState({ ...this.callService.snapshot() });
        this._unsub = this.callService.subscribe(
            (snapshot) => Object.assign(this._callState, snapshot)
        );
        onWillUnmount(() => {
            if (this._unsub) {
                this._unsub();
            }
        });
    }

    get state() {
        return this._callState;
    }

    get show() {
        return (
            this.state.callState !== CALL_STATE_IDLE || Boolean(this.state.error)
        );
    }

    get isActive() {
        return this.callService.isActive(this._callState);
    }

    get dismissible() {
        return this.state.callState === CALL_STATE_ENDED;
    }

    get stateLabel() {
        switch (this.state.callState) {
            case CALL_STATE_LISTENING:
                return _t("Listening");
            case CALL_STATE_THINKING:
                return _t("Thinking");
            case CALL_STATE_SPEAKING:
                return _t("Speaking");
            case CALL_STATE_ENDED:
                return _t("Ended");
            default:
                return "";
        }
    }

    /** Call duration as m:ss (CA4: the ended state keeps its duration). */
    get elapsedText() {
        if (!this.state.elapsedSeconds && this.isActive) {
            return "";
        }
        const total = this.state.elapsedSeconds;
        const minutes = Math.floor(total / 60);
        const seconds = String(total % 60).padStart(2, "0");
        return `${minutes}:${seconds}`;
    }

    get endText() {
        const builder = CLOSE_REASON_TEXTS[this.state.endReason];
        return builder ? builder() : "";
    }

    roleLabel(line) {
        return line.role === "user" ? _t("You") : "OdooClaw";
    }

    get interruptLabel() {
        return _t("Interrupt");
    }

    get hangupLabel() {
        return _t("Hang up");
    }

    get closeLabel() {
        return _t("Close");
    }

    interrupt() {
        this.callService.interrupt();
    }

    hangup() {
        this.callService.hangup();
    }

    dismiss() {
        this.callService.dismiss();
    }
}

// Same registration mechanism as Odoo core's discuss call patch: the
// components referenced by the inherited template must exist on the
// target component's `components` map. OWL resolves a tag against the
// RENDERING component, so both owners of an inherited template need the
// registration: `Discuss` renders `mail.Discuss` (the Discuss action in
// this Odoo 18 build) and `ChatWindow` renders `mail.ChatWindow` (livechat
// bubbles). Registering on only one of them makes the other blow up with
// OwlError "Cannot find the definition of component OdooClawCallPanel".
Object.assign(ChatWindow.components, {
    OdooClawCallButton,
    OdooClawCallPanel,
});
Object.assign(Discuss.components, {
    OdooClawCallButton,
    OdooClawCallPanel,
});