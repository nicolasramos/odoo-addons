/** @odoo-module **/
/* Browser voice-call engine for the Discuss call button (NRA-6794 F1).
 *
 * One service owns the whole call: token fetch, WebSocket protocol,
 * microphone capture (AudioWorklet -> PCM16 mono frames), agent playback
 * (PCM16 chunks queued on a 24 kHz AudioContext), client-side barge-in
 * (speech >= 300 ms while the agent speaks sends an `interrupt`) and the
 * panel state (listening / thinking / speaking / ended + transcript).
 *
 * Wire protocol (gateway `pkg/channels/voice`, verified against source):
 * client -> server JSON control {type: auth|start|interrupt|end} and
 * binary PCM16LE mono `capture_rate` (16 kHz) frames; server -> client
 * events ready/state/transcript/warning/error/closed and binary PCM16LE
 * mono `sample_rate` (24 kHz) chunks. The token is the FIRST control
 * message, never a URL parameter.
 */
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
// Raw JSON transport for the two Odoo json routes. This build registers the
// ORM service under "orm" and the services registry carries no "rpc" entry,
// so a registry lookup for rpc yields undefined; @web/core/network/rpc
// exports the rpc() function instead (verify round 7: "this.rpc is not a
// function" on the first mount of the call button).
import { rpc } from "@web/core/network/rpc";

export const CALL_STATE_IDLE = "idle";
export const CALL_STATE_LISTENING = "listening";
export const CALL_STATE_THINKING = "thinking";
export const CALL_STATE_SPEAKING = "speaking";
export const CALL_STATE_ENDED = "ended";

const DEFAULT_CAPTURE_RATE = 16000;
const DEFAULT_PLAYBACK_RATE = 24000;
// Uplink frames of ~32 ms at 16 kHz (spec: 20-40 ms binary frames).
const FRAME_SAMPLES = 512;
// Client barge-in: this much continuous speech while the agent speaks
// interrupts it (spec D1: >= 300 ms).
const BARGE_IN_SPEECH_MS = 300;
// Mic RMS (0..32767 scale) above which a chunk counts as speech.
const VAD_RMS_THRESHOLD = 1200;
// Give the gateway its 5 s auth window plus slack before rejecting.
const READY_TIMEOUT_MS = 8000;

// AudioWorklet processor, inlined as a Blob URL so the module needs no
// extra asset registration. Downmixes to mono and emits Int16 PCM.
const CAPTURE_PROCESSOR_SOURCE = `
class OdooClawCaptureProcessor extends AudioWorkletProcessor {
    process(inputs) {
        const input = inputs[0];
        if (input && input[0] && input[0].length) {
            const ch0 = input[0];
            const ch1 = input[1];
            const len = ch0.length;
            const pcm = new Int16Array(len);
            for (let i = 0; i < len; i++) {
                let s = ch0[i];
                if (ch1) {
                    s = (s + ch1[i]) / 2;
                }
                s = Math.max(-1, Math.min(1, s));
                pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
            }
            this.port.postMessage(pcm, [pcm.buffer]);
        }
        return true;
    }
}
registerProcessor("odooclaw-capture", OdooClawCaptureProcessor);
`;

export const WARNING_TEXTS = {
    duration_80: () =>
        _t("The call is approaching its duration limit (10 minutes)."),
    cost: () => _t("The estimated budget of this call has been reached."),
    tools: () => _t("The tool-call limit of this call has been reached."),
    silence: () =>
        _t("Silence detected: the call will end soon if you do not speak."),
};

export const ERROR_TEXTS = {
    stt_error: () =>
        _t("Speech transcription failed. The call will end."),
    tts_error: () => _t("Voice synthesis failed. The call will end."),
    auth_timeout: () => _t("Call authentication timed out."),
    auth_required: () => _t("Call authentication is missing."),
    internal_error: () => _t("Unexpected error in the voice call."),
};

export const CLOSE_REASON_TEXTS = {
    completed: () => "",
    silence_timeout: () => _t("The call ended: too much silence."),
    limit_duration: () => _t("The call ended: duration limit reached."),
    limit_tools: () => _t("The call ended: tool-call limit reached."),
    limit_cost: () => _t("The call ended: budget limit reached."),
    denied_busy: () =>
        _t("The voice gateway is busy: too many calls at the moment."),
    denied_token: () => _t("The call token is invalid or expired."),
    shutdown: () => _t("The voice gateway stopped during the call."),
};

export class OdooClawVoiceCallService {
    constructor(env) {
        this.env = env;
        // Plain (non-reactive) state with auto-notify setters. A web client
        // service is started OUTSIDE any OWL component, so an OWL hook here
        // would throw "No active component" and blank the whole backend
        // (verify round 5). Components own the reactive state and mirror a
        // snapshot through subscribe(); every assignment below notifies them.
        this._listeners = new Set();
        this.state = {};
        for (const [key, value] of Object.entries({
            config: null,
            configChecked: false,
            callState: CALL_STATE_IDLE,
            // [{role: "user"|"assistant", text}]
            transcript: [],
            warning: "",
            error: "",
            endReason: "",
            elapsedSeconds: 0,
        })) {
            let current = value;
            Object.defineProperty(this.state, key, {
                enumerable: true,
                get: () => current,
                set: (next) => {
                    current = next;
                    this._notify();
                },
            });
        }
        this._configPromise = null;
        this._ws = null;
        this._captureCtx = null;
        this._playbackCtx = null;
        this._stream = null;
        this._sourceNode = null;
        this._workletNode = null;
        this._frame = null;
        this._frameFill = 0;
        this._playSources = new Set();
        this._nextPlayTime = 0;
        this._playbackRate = DEFAULT_PLAYBACK_RATE;
        this._speechSince = 0;
        this._bargeInSent = false;
        this._startedAt = 0;
        this._timer = null;
        this._intentionalEnd = false;
        this._starting = false;
    }

    /**
     * Register a listener notified with a fresh snapshot on every state
     * change. Returns an unsubscribe function. Components use this to keep
     * their own reactive mirror in sync (the service holds no OWL state).
     */
    subscribe(listener) {
        this._listeners.add(listener);
        return () => this._listeners.delete(listener);
    }

    /**
     * Snapshot of the plain state for the reactive mirrors. The transcript
     * is copied so a component never mutates the service's array in place.
     */
    snapshot() {
        return {
            config: this.state.config,
            configChecked: this.state.configChecked,
            callState: this.state.callState,
            transcript: [...this.state.transcript],
            warning: this.state.warning,
            error: this.state.error,
            endReason: this.state.endReason,
            elapsedSeconds: this.state.elapsedSeconds,
        };
    }

    _notify() {
        const snapshot = this.snapshot();
        for (const listener of [...this._listeners]) {
            listener(snapshot);
        }
    }

    // ------------------------------------------------------------------
    // Configuration and button visibility
    // ------------------------------------------------------------------

    /** Fetch the call config once; the button shows only when allowed. */
    loadConfig() {
        if (!this._configPromise) {
            this._configPromise = rpc("/odooclaw/call/config", {})
                .then((result) => {
                    this.state.config = result;
                })
                .catch(() => {
                    // Fail closed: no config means no button.
                    this.state.config = { enabled: false, has_bot_chat: false };
                })
                .finally(() => {
                    this.state.configChecked = true;
                });
        }
        return this._configPromise;
    }

    canCall(state = this.state) {
        const config = state.config;
        return Boolean(config && config.enabled && config.has_bot_chat);
    }

    /** True for the 1:1 chat channel with the OdooClaw bot user. */
    isBotChat(thread, state = this.state) {
        const config = state.config;
        if (!config || !config.bot_partner_id || !thread) {
            return false;
        }
        return (
            thread.channel_type === "chat" &&
            thread.correspondent?.persona?.id === config.bot_partner_id
        );
    }

    isActive(state = this.state) {
        return [
            CALL_STATE_LISTENING,
            CALL_STATE_THINKING,
            CALL_STATE_SPEAKING,
        ].includes(state.callState);
    }

    // ------------------------------------------------------------------
    // Call lifecycle
    // ------------------------------------------------------------------

    async startCall() {
        if (this.isActive() || this._starting) {
            return;
        }
        // Synchronous reentrancy guard (NRA-6813 B4): the startup window
        // (RPCs + getUserMedia + socket) keeps the state IDLE, so a second
        // click must not start a parallel call and leak the first
        // MediaStream. Set before the first await, cleared on every exit.
        this._starting = true;
        try {
            await this._startCallInner();
        } finally {
            this._starting = false;
        }
    }

    async _startCallInner() {
        await this.loadConfig();
        if (!this.canCall()) {
            return;
        }
        this.state.error = "";
        this.state.warning = "";
        this.state.endReason = "";
        this.state.transcript = [];
        this.state.elapsedSeconds = 0;
        this._intentionalEnd = false;

        let session;
        try {
            session = await rpc("/odooclaw/call/token", {});
        } catch (ev) {
            this.state.error = _t("The voice call could not be started.");
            return;
        }
        // Microphone permission is asked when the button is pressed
        // (spec CA2); denial shows a notice and starts no call.
        try {
            this._stream = await navigator.mediaDevices.getUserMedia({
                audio: {
                    echoCancellation: true,
                    noiseSuppression: true,
                    autoGainControl: true,
                },
            });
        } catch (ev) {
            this.state.error = _t(
                "Microphone permission denied: the call was not started."
            );
            return;
        }
        try {
            await this._openSocket(session);
        } catch (ev) {
            // Keep a more specific message the server already sent via an
            // `error` event; otherwise show the generic failure.
            this.state.error =
                this.state.error ||
                (ev && ev.message) ||
                _t("The voice gateway could not be reached.");
            this._teardown();
            return;
        }
        this._startedAt = Date.now();
        this._startTimer();
    }

    _openSocket(session) {
        return new Promise((resolve, reject) => {
            let settled = false;
            const ws = new WebSocket(session.ws_url);
            ws.binaryType = "arraybuffer";
            this._ws = ws;
            const timeout = setTimeout(() => {
                if (!settled) {
                    settled = true;
                    try {
                        ws.close();
                    } catch (ev) {
                        /* already closed */
                    }
                    reject(new Error(_t("The voice call timed out.")));
                }
            }, READY_TIMEOUT_MS);
            ws.onopen = () => {
                // The token is the first control message, never a URL
                // parameter (spec: the WS refuses audio without it).
                ws.send(JSON.stringify({ type: "auth", token: session.token }));
            };
            ws.onmessage = (ev) => {
                if (this._ws !== ws) {
                    return; // stale socket from a previous call (B3b)
                }
                if (typeof ev.data === "string") {
                    let event;
                    try {
                        event = JSON.parse(ev.data);
                    } catch (parseError) {
                        return;
                    }
                    this._handleEvent(event);
                    if (event.type === "ready" && !settled) {
                        settled = true;
                        clearTimeout(timeout);
                        this._playbackRate =
                            event.sample_rate || DEFAULT_PLAYBACK_RATE;
                        this._startCapture(event.capture_rate).catch((captureError) => {
                            this.state.error =
                                captureError.message ||
                                _t("Unexpected error in the voice call.");
                            this.hangup();
                        });
                        ws.send(JSON.stringify({ type: "start" }));
                        resolve();
                    }
                    return;
                }
                this._enqueuePlayback(new Int16Array(ev.data));
            };
            ws.onerror = () => {
                if (this._ws !== ws) {
                    return; // stale socket from a previous call (B3b)
                }
                if (!settled) {
                    settled = true;
                    clearTimeout(timeout);
                    reject(new Error(_t("The voice gateway could not be reached.")));
                }
            };
            ws.onclose = () => {
                if (this._ws !== ws) {
                    return; // an old call closing must never end a new one (B3b)
                }
                this._ws = null;
                if (!settled) {
                    // Closed before `ready`: auth failure, gateway down or
                    // the 5 s auth window expired. The server sent an
                    // `error` event first when it could.
                    settled = true;
                    clearTimeout(timeout);
                    reject(new Error(_t("The voice call could not be started.")));
                }
                if (!this._intentionalEnd && this.state.callState !== CALL_STATE_ENDED) {
                    this.state.callState = CALL_STATE_ENDED;
                    this.state.endReason = this.state.endReason || "error";
                }
                this._stopTimer();
                this._teardownAudio();
            };
        });
    }

    _handleEvent(event) {
        switch (event.type) {
            case "state":
                this.state.callState = event.state;
                if (event.state === CALL_STATE_SPEAKING) {
                    this._speechSince = 0;
                    this._bargeInSent = false;
                }
                break;
            case "transcript":
                // Reassign (not push) so the auto-notify setter fires and
                // the components' mirrors refresh; snapshot() copies the
                // array, so the mirror never aliases the service's.
                this.state.transcript = [
                    ...this.state.transcript,
                    { role: event.role, text: event.text },
                ];
                break;
            case "warning":
                this.state.warning = this._textFor(WARNING_TEXTS, event.code);
                break;
            case "error":
                this.state.error = this._textFor(ERROR_TEXTS, event.code);
                break;
            case "closed":
                this.state.callState = CALL_STATE_ENDED;
                this.state.endReason = event.reason || "";
                this._stopTimer();
                this._teardownAudio();
                break;
            default:
                break;
        }
    }

    _textFor(table, code) {
        const builder = table[code];
        return builder ? builder() : "";
    }

    /** Hang up: tell the gateway, stop everything, keep the transcript. */
    hangup() {
        this._intentionalEnd = true;
        if (this._ws && this._ws.readyState === WebSocket.OPEN) {
            this._ws.send(JSON.stringify({ type: "end" }));
        }
        // Close AND detach the socket: an in-flight frame must never reach
        // playback after hanging up (NRA-6813 B3a).
        this._closeSocket();
        this._stopTimer();
        this._teardownAudio();
        this.state.callState = CALL_STATE_ENDED;
        if (!this.state.endReason) {
            this.state.endReason = "completed";
        }
    }

    /** Interrupt: cut the assistant voice now and let the turn continue. */
    interrupt() {
        if (this._ws && this._ws.readyState === WebSocket.OPEN) {
            this._ws.send(JSON.stringify({ type: "interrupt" }));
        }
        this._stopPlayback();
    }

    /** Dismiss an ended/errored panel. */
    dismiss() {
        this.state.callState = CALL_STATE_IDLE;
        this.state.transcript = [];
        this.state.warning = "";
        this.state.error = "";
        this.state.endReason = "";
        this.state.elapsedSeconds = 0;
    }

    // ------------------------------------------------------------------
    // Microphone capture (PCM16 mono at the gateway's capture_rate)
    // ------------------------------------------------------------------

    async _startCapture(captureRate) {
        const rate = captureRate || DEFAULT_CAPTURE_RATE;
        this._captureCtx = new AudioContext({ sampleRate: rate });
        if (this._captureCtx.state === "suspended") {
            await this._captureCtx.resume();
        }
        const url = URL.createObjectURL(
            new Blob([CAPTURE_PROCESSOR_SOURCE], { type: "application/javascript" })
        );
        try {
            await this._captureCtx.audioWorklet.addModule(url);
        } finally {
            URL.revokeObjectURL(url);
        }
        this._workletNode = new AudioWorkletNode(this._captureCtx, "odooclaw-capture");
        this._workletNode.port.onmessage = (ev) => this._onCaptureChunk(ev.data);
        this._sourceNode = this._captureCtx.createMediaStreamSource(this._stream);
        this._sourceNode.connect(this._workletNode);
    }

    _onCaptureChunk(pcm) {
        this._runBargeInDetection(pcm);
        // Accumulate into ~32 ms frames before sending.
        if (!this._frame || this._frame.length !== FRAME_SAMPLES) {
            this._frame = new Int16Array(FRAME_SAMPLES);
            this._frameFill = 0;
        }
        let offset = 0;
        while (offset < pcm.length) {
            const take = Math.min(pcm.length - offset, FRAME_SAMPLES - this._frameFill);
            this._frame.set(pcm.subarray(offset, offset + take), this._frameFill);
            this._frameFill += take;
            offset += take;
            if (this._frameFill === FRAME_SAMPLES) {
                this._sendFrame();
                this._frameFill = 0;
            }
        }
    }

    _sendFrame() {
        if (this._ws && this._ws.readyState === WebSocket.OPEN && this._frame) {
            // Copy: the frame buffer is reused for the next chunk.
            this._ws.send(this._frame.slice().buffer);
        }
    }

    _runBargeInDetection(pcm) {
        if (this.state.callState !== CALL_STATE_SPEAKING || this._bargeInSent) {
            return;
        }
        let sum = 0;
        for (let i = 0; i < pcm.length; i++) {
            sum += pcm[i] * pcm[i];
        }
        const rms = Math.sqrt(sum / pcm.length);
        const now = Date.now();
        if (rms >= VAD_RMS_THRESHOLD) {
            if (!this._speechSince) {
                this._speechSince = now;
            } else if (now - this._speechSince >= BARGE_IN_SPEECH_MS) {
                this._bargeInSent = true;
                this.interrupt();
            }
        } else {
            this._speechSince = 0;
        }
    }

    // ------------------------------------------------------------------
    // Agent playback (PCM16 chunks at the gateway's sample_rate)
    // ------------------------------------------------------------------

    _enqueuePlayback(pcm) {
        if (this._intentionalEnd || this.state.callState === CALL_STATE_ENDED) {
            // Hung up or call over: never lazily recreate an AudioContext
            // for a frame that was still in flight (NRA-6813 B3a).
            return;
        }
        if (!this._playbackCtx) {
            this._playbackCtx = new AudioContext({ sampleRate: this._playbackRate });
        }
        const ctx = this._playbackCtx;
        if (ctx.state === "suspended") {
            ctx.resume();
        }
        const rate = this._playbackRate;
        const buffer = ctx.createBuffer(1, pcm.length, rate);
        const channel = buffer.getChannelData(0);
        for (let i = 0; i < pcm.length; i++) {
            channel[i] = pcm[i] / 0x8000;
        }
        const source = ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(ctx.destination);
        const now = ctx.currentTime;
        if (this._nextPlayTime < now + 0.05) {
            this._nextPlayTime = now + 0.05;
        }
        source.start(this._nextPlayTime);
        this._nextPlayTime += buffer.duration;
        this._playSources.add(source);
        source.onended = () => this._playSources.delete(source);
    }

    _stopPlayback() {
        for (const source of this._playSources) {
            try {
                source.stop();
            } catch (ev) {
                /* already stopped */
            }
        }
        this._playSources.clear();
        this._nextPlayTime = 0;
    }

    // ------------------------------------------------------------------
    // Timer and teardown
    // ------------------------------------------------------------------

    _startTimer() {
        this._stopTimer();
        this._timer = setInterval(() => {
            this.state.elapsedSeconds = Math.floor((Date.now() - this._startedAt) / 1000);
        }, 1000);
    }

    _stopTimer() {
        if (this._timer) {
            clearInterval(this._timer);
            this._timer = null;
        }
    }

    /**
     * Detach every handler and close the current socket. Detaching first
     * guarantees no late event of a hung-up or superseded call can touch
     * the service state (NRA-6813 B3).
     */
    _closeSocket() {
        const ws = this._ws;
        this._ws = null;
        if (!ws) {
            return;
        }
        ws.onopen = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        try {
            ws.close();
        } catch (ev) {
            /* already closed */
        }
    }

    _teardown() {
        this._intentionalEnd = true;
        this._teardownAudio();
        this._closeSocket();
    }

    _teardownAudio() {
        this._stopPlayback();
        if (this._workletNode) {
            this._workletNode.port.onmessage = null;
            try {
                this._workletNode.disconnect();
            } catch (ev) {
                /* already disconnected */
            }
            this._workletNode = null;
        }
        if (this._sourceNode) {
            try {
                this._sourceNode.disconnect();
            } catch (ev) {
                /* already disconnected */
            }
            this._sourceNode = null;
        }
        if (this._stream) {
            for (const track of this._stream.getTracks()) {
                track.stop();
            }
            this._stream = null;
        }
        for (const ctx of [this._captureCtx, this._playbackCtx]) {
            if (ctx && ctx.state !== "closed") {
                ctx.close();
            }
        }
        this._captureCtx = null;
        this._playbackCtx = null;
        this._frame = null;
        this._frameFill = 0;
        this._speechSince = 0;
        this._bargeInSent = false;
    }
}

registry.category("services").add("odooclaw_voice_call", {
    start: (env) => new OdooClawVoiceCallService(env),
});