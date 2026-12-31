"""Streaming voice transport: Twilio ConversationRelay over a WebSocket (production default).

/voice/incoming answers with
    <Connect action="/voice/relay-end"><ConversationRelay url="wss://.../voice/relay?t=TOKEN" .../></Connect>
Twilio runs streaming STT + TTS; we exchange JSON over the socket:
    in : setup {callSid, from, to} | prompt {voicePrompt, last} | interrupt | dtmf | error
    out: text {token, last, interruptible} | end {handoffData}
The call notice (`guard.disclosure(sms)`, and the Spanish notice on a Spanish line) is played with TwiML <Say> BEFORE
<Connect> (legal decisions 2026-11-27, item 1; `voice.notice_then_ask`): Twilio runs the verbs in order, so the relay
session, and with it speech-to-text, starts only after the notice has finished; nothing the caller says over it is
transcribed or sent to the AI (SA §8, "AI and recording notice"). The relay's welcomeGreeting is only the closing
question ("How can I help?"), welcomeGreetingInterruptible="none". Second line of defense (legal review 2026-11-27,
privacy item 3.1): a prompt that arrives while that welcome question is still playing (estimated from its length) is
discarded, not processed later (never sent to Claude, the transcript or any record), and the caller is asked again
(NOTICE_REASK). The session's `setup` stamps calls.notice_completed_at (`VoiceFlow.notice_heard`).
After `end`, Twilio requests the Connect action (/voice/relay-end) with HandoffData: we answer
<Dial> (handoff / urgent line) or <Hangup>. If the relay session fails, /voice/relay-end
continues the same call in turn-based <Gather> mode (same conversation state).

Security: the socket is accepted only with (1) a valid X-Twilio-Signature over the wss URL and
(2) a short-lived HMAC token in the URL bound to this call (CRED_KEY), checked again against the
setup message's callSid. Silence: no prompt within VOICE_SILENCE_SECONDS (+ estimated speaking
time of our last sentence) counts as a silent turn.

Latency: Claude's reply is streamed and spoken sentence by sentence (app.speech): every guarded
sentence goes out as a non-final `text` token as soon as it is complete, then an empty `last` token
closes the reply. Each turn records (total, llm) ms and, for Claude turns, the time to the first
sentence and its Claude share; server time = total - Claude (target p95 < 150 ms). End-to-end
< 1 s = STT final + server + Claude to first sentence + Twilio TTS start (docs/reports/VOICE-LATENCY.md).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, Request, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import VoiceResponse

from . import crypto, guard, voices
from .runtime_ctx import Runtime
from .tenants import TenantConfigError, TenantRecord, load_record
from .voice import (DIAL_TIMEOUT_S, REPEAT_TEXT, TWIML, _say, notice_then_ask, sms_on, speech_hints,
                    twiml_gather, twiml_say_hangup)

log = logging.getLogger("rt.voice_stream")

TOKEN_TTL_S = 900
# said once the welcome question has ended, if the caller spoke over it (their words were discarded, not heard)
NOTICE_REASK = "Sorry, I missed that. How can I help?"


# Stage 2 of "the assistant answered half a sentence" (VOICE_FRAGMENT_HOLD_SECONDS, off by default): a short prompt with
# no end punctuation whose last word cannot end a sentence is held for a moment and joined with what comes next.
FRAGMENT_MAX_WORDS = 8
FRAGMENT_MAX_HOLDS = 2   # per turn: the caller is never kept waiting longer than twice the hold
_DANGLING = frozenset(
    "a an the some any my your our their his her this these is are was am be to for of per with without from about in on "
    "at by and or but so because if how what when where which who i i'd i'm i'll we we'd we're like "
    "un una el la los las de del para por con en y o que mi su es".split())


def looks_unfinished(text: str) -> bool:
    """A short prompt that stops in the middle of a sentence: "I'd like to have some", "Per", "How long is"."""
    t = (text or "").strip()
    words = t.split()
    if not words or len(words) > FRAGMENT_MAX_WORDS or t[-1] in ".?!":
        return False
    return words[-1].strip(",;:").lower().replace("\u2019", "'") in _DANGLING


def ws_base(rt: Runtime, request_or_ws: Any) -> str:
    base = rt.settings.public_base_url
    if not base:
        h = request_or_ws.headers
        scheme = h.get("x-forwarded-proto") or request_or_ws.url.scheme
        base = f"{scheme}://{h.get('host', 'localhost')}"
    return base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)


def tts(tenant: TenantRecord, lang: str | None = None) -> tuple[str, str]:
    """(ttsProvider, voice) of the relay: the owner's chosen voice (app.voices), or the tenant's own `tts_voice`."""
    return voices.relay(tenant.config.voice, lang)


# End-of-turn tuning (prepared 2026-12-31, OFF by default): optional <ConversationRelay> attributes from the environment
# (VOICE_RELAY_ATTRS, a JSON object). Only these names pass, each with a value of the listed kind; none of them may
# replace an attribute this module sets itself. The names exist in the Twilio SDK this runtime ships with; their values
# and effects have NOT been verified against Twilio's documentation or a live call: verify before switching any on.
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
RELAY_TUNING: dict[str, Any] = {
    "turnDetection": "token",              # how the end of the caller's turn is decided
    "speechTimeout": ("int", 0, 10_000),   # milliseconds of silence that end a turn (or the token "auto")
    "partialPrompts": "bool",              # prompts before the caller finished (the session must handle last=false)
    "interruptSensitivity": "token",       # how easily caller speech interrupts the assistant
    "ignoreBackchannel": "bool",           # "uh-huh", "okay" while the assistant speaks do not interrupt
    "speechModel": "token",                # the speech-to-text model of transcriptionProvider
    "eagerEotThreshold": ("float", 0.0, 1.0),
    "turnMinSilence": ("int", 0, 10_000),
}


def relay_tuning(raw: str) -> dict[str, Any]:
    """The checked extra attributes of `VOICE_RELAY_ATTRS`. Anything not understood is left out (and logged by name
    only): a typo in an environment variable never breaks a call and never reaches Twilio."""
    if not (raw or "").strip():
        return {}
    try:
        given = json.loads(raw)
    except (ValueError, RecursionError):   # RecursionError: absurdly deep nesting
        log.warning("VOICE_RELAY_ATTRS is not valid JSON: ignored")
        return {}
    if not isinstance(given, dict):
        log.warning("VOICE_RELAY_ATTRS is not a JSON object: ignored")
        return {}
    out: dict[str, Any] = {}
    for name, value in given.items():
        kind = RELAY_TUNING.get(name)
        ok = False
        if kind == "bool":
            ok = isinstance(value, bool)
        elif kind == "token":
            ok = isinstance(value, str) and bool(_TOKEN.fullmatch(value))
        elif isinstance(kind, tuple):
            number = isinstance(value, (int, float)) and not isinstance(value, bool) and kind[1] <= value <= kind[2]
            ok = (number and (kind[0] == "float" or isinstance(value, int))) or (name == "speechTimeout" and value == "auto")
        if ok:
            out[name] = value
        else:
            log.warning("VOICE_RELAY_ATTRS: %s ignored (unknown name or bad value)", str(name)[:40])
    return out


def relay_twiml(rt: Runtime, request: Request, tenant: TenantRecord, call_sid: str) -> str:
    token = crypto.sign(rt.settings.cred_key, {"c": call_sid, "t": tenant.id}, ttl_s=TOKEN_TTL_S)
    provider, voice = tts(tenant)
    en, es, ask = notice_then_ask(tenant, sms_on(rt))
    vr = VoiceResponse()
    _say(vr, en, voices.say(tenant.config.voice), guard.ENGLISH_LANG)  # the notice, before anything listens
    if es:  # ADD-ES: the Spanish notice in the Spanish voice, also before the relay starts
        _say(vr, es, voices.say(tenant.config.voice, "es"), guard.SPANISH_LANG)
    connect = vr.connect(action="/voice/relay-end", method="POST")
    relay = connect.conversation_relay(
        url=f"{ws_base(rt, request)}/voice/relay?t={token}", welcome_greeting=ask,
        welcome_greeting_interruptible="none", interruptible="speech", language=guard.ENGLISH_LANG,
        tts_provider=provider, voice=voice, transcription_provider="Deepgram", dtmf_detection=False,
        hints=speech_hints(tenant.config) or None,  # the tenant's names, services and FAQ terms, spelled right
        **relay_tuning(getattr(rt.settings, "voice_relay_attrs", "")))  # optional end-of-turn tuning: nothing by default
    if "es" in tenant.config.voice.languages:  # ADD-ES: the Spanish voice + STT, switched per turn with a `language` frame
        es_provider, es_voice = tts(tenant, "es")
        relay.language(code=guard.SPANISH_LANG, tts_provider=es_provider, voice=es_voice, transcription_provider="Deepgram")
    return str(vr)


def speaking_seconds(rt: Runtime, text: str) -> float:
    return len((text or "").split()) / max(rt.settings.voice_tts_wps, 0.1)


router = APIRouter()


@router.websocket("/voice/relay")
async def voice_relay(ws: WebSocket) -> None:
    rt: Runtime = ws.app.state.rt
    token = ws.query_params.get("t", "")
    url = f"{ws_base(rt, ws)}{ws.url.path}?{ws.url.query}"
    sig = ws.headers.get("x-twilio-signature", "")
    auth = rt.settings.twilio_auth_token
    try:
        claims = crypto.verify(rt.settings.cred_key, token) if rt.settings.cred_key else None
    except crypto.CryptoError:
        claims = None
    if not (auth and sig and claims and RequestValidator(auth).validate(url, {}, sig)):
        log.warning("relay socket refused (signature or token)")
        await ws.close(code=1008)
        return
    rows = rt.store.select("tenants", id=claims["t"])
    try:
        tenant = load_record(rows[0]) if rows else None
    except TenantConfigError:
        tenant = None
    if tenant is None or not tenant.active:
        await ws.close(code=1008)
        return
    await ws.accept()
    await RelaySession(rt, tenant, claims["c"], ws).run()


class RelaySession:
    def __init__(self, rt: Runtime, tenant: TenantRecord, call_sid: str, ws: WebSocket):
        self.rt, self.tenant, self.call_sid, self.ws = rt, tenant, call_sid, ws
        self.queue: asyncio.Queue = asyncio.Queue()
        self.caller = ""
        self.lang = guard.ENGLISH_LANG

    async def _reader(self) -> None:
        try:
            while True:
                raw = await self.ws.receive_text()
                try:
                    await self.queue.put(json.loads(raw))
                except ValueError:
                    continue
        except (WebSocketDisconnect, RuntimeError):
            await self.queue.put(None)

    async def send(self, msg: dict[str, Any]) -> None:
        await self.ws.send_text(json.dumps(msg))

    async def run(self) -> None:
        reader = asyncio.create_task(self._reader())
        try:
            await self._loop()
        finally:
            reader.cancel()

    async def _loop(self) -> None:
        flow, now = self.rt.flow, self.rt.now
        first = await self.queue.get()
        if not first or first.get("type") != "setup" or first.get("callSid") != self.call_sid:
            await self.ws.close(code=1008)
            return
        self.caller = str(first.get("from", ""))
        loop = asyncio.get_running_loop()
        # the relay starts only after the <Say> with the notice: the notice is complete now
        await run_in_threadpool(flow.notice_heard, self.tenant, self.call_sid, now())
        greeting_s = speaking_seconds(self.rt, notice_then_ask(self.tenant, sms_on(self.rt))[2])  # the welcome question
        greeting_ends = loop.time() + greeting_s
        timeout = self.rt.settings.voice_silence_s + greeting_s
        spoke_over_notice = False
        while True:
            try:
                msg = await asyncio.wait_for(self.queue.get(), timeout)
            except asyncio.TimeoutError:
                if spoke_over_notice:  # the welcome question has ended; words said over it were dropped: ask again (not a silent turn)
                    spoke_over_notice = False
                    await self.send({"type": "text", "token": NOTICE_REASK, "last": True, "interruptible": True})
                    timeout = self.rt.settings.voice_silence_s + speaking_seconds(self.rt, NOTICE_REASK)
                    continue
                msg = {"type": "prompt", "voicePrompt": "", "last": True, "_silence": True}
            if msg is None:  # socket closed by Twilio: hang-up OR relay failure -> wait for relay-end / status
                await run_in_threadpool(flow.relay_lost, self.tenant, self.call_sid, now())
                return
            kind = msg.get("type")
            if kind == "interrupt":
                await run_in_threadpool(self._note_interrupt, msg)
                continue
            if kind == "error":
                log.warning("relay error message: %s", str(msg.get("description", ""))[:120])
                continue
            if kind != "prompt" or not msg.get("last", True):
                continue
            hold = greeting_ends - loop.time()
            if hold > 0 and self.rt.settings.voice_greeting_hold and not msg.get("_silence"):
                # caller spoke over the welcome question: discarded (its words are never sent to Claude, stored or
                # logged); wait for its end, then ask again unless the caller speaks after it
                spoke_over_notice = True
                timeout = hold
                log.info("relay: speech during the welcome question discarded")
                continue
            spoke_over_notice = False
            said, closed = str(msg.get("voicePrompt") or ""), False
            if self.rt.settings.voice_fragment_hold_s > 0 and not msg.get("_silence"):
                said, closed = await self._collect(said)
            if closed:   # the socket closed while a fragment was held: the words are still processed, nothing is spoken
                await run_in_threadpool(flow.turn, self.tenant, self.call_sid, self.caller, said, now(), None)
                await run_in_threadpool(flow.relay_lost, self.tenant, self.call_sid, now())
                return
            turn = await run_in_threadpool(flow.turn, self.tenant, self.call_sid, self.caller,
                                           said, now(), self._sentence_sink())
            ending = bool(turn.end or turn.dial or turn.dispatch)
            want = guard.SPANISH_LANG if turn.lang == "es" and "es" in self.tenant.config.voice.languages else guard.ENGLISH_LANG
            if want != self.lang and not turn.streamed:  # ADD-ES: switch TTS + STT before the reply is spoken
                self.lang = want
                await self.send({"type": "language", "ttsLanguage": want, "transcriptionLanguage": want})
            elif want != self.lang:  # sentences already went out in the old voice; switch for the next turn
                self.lang = want
                await self.send({"type": "language", "ttsLanguage": want, "transcriptionLanguage": want})
            if turn.streamed:  # sentences already went out as they were ready; close this reply
                await self.send({"type": "text", "token": "", "last": True, "interruptible": not ending})
            elif turn.reply:
                await self.send({"type": "text", "token": turn.reply, "last": True, "interruptible": not ending})
            if ending:
                await asyncio.sleep(speaking_seconds(self.rt, turn.reply))  # let the goodbye be heard
                handoff = ({"action": "dispatch"} if turn.dispatch else
                           {"action": "dial", "number": turn.dial} if turn.dial else {"action": "hangup"})
                if not (turn.dial or turn.dispatch):  # close the call before the socket goes away (nothing runs after `end`)
                    await run_in_threadpool(flow.finalize, self.tenant, self.call_sid, now())
                await self.send({"type": "end", "handoffData": json.dumps(handoff)})
                return
            # a relay call (legal decisions item 19): twice VOICE_SILENCE_SECONDS before a turn counts as silent
            timeout = self.rt.settings.voice_silence_s * (2 if turn.relay else 1) + speaking_seconds(self.rt, turn.reply)

    def _urgent(self, said: str) -> bool:
        """Words about danger are never held back, not for a moment"""
        return bool(guard.present_danger(said) or guard.detect_emergency(said, self.tenant.config))

    async def _collect(self, said: str) -> tuple[str, bool]:
        """(the caller's words for this turn, the socket closed meanwhile). Prompts that queued up while the last turn
        was running are joined to this one; then a short prompt that looks unfinished waits up to
        `voice_fragment_hold_s` for its rest, at most FRAGMENT_MAX_HOLDS times. A held prompt is never dropped: when
        nothing follows, or the socket closes, it is returned as it is."""
        hold_s, holds = self.rt.settings.voice_fragment_hold_s, 0
        while True:
            while not self.queue.empty():           # already waiting: no delay
                more = self.queue.get_nowait()
                if more is None:
                    return said, True
                said = await self._joined(said, more)
            if self._urgent(said) or holds >= FRAGMENT_MAX_HOLDS or not looks_unfinished(said):
                return said, False
            holds += 1
            try:
                more = await asyncio.wait_for(self.queue.get(), hold_s)
            except asyncio.TimeoutError:
                return said, False                    # nothing followed: the fragment is the turn
            if more is None:
                return said, True
            said = await self._joined(said, more)

    async def _joined(self, said: str, msg: dict[str, Any]) -> str:
        kind = msg.get("type")
        if kind == "interrupt":
            await run_in_threadpool(self._note_interrupt, msg)
        elif kind == "error":
            log.warning("relay error message: %s", str(msg.get("description", ""))[:120])
        elif kind == "prompt" and msg.get("last", True):
            more = str(msg.get("voicePrompt") or "").strip()
            if more:
                return f"{said.strip()} {more}".strip()
        return said

    def _sentence_sink(self):
        """Called from the worker thread for each guarded sentence: send it now, in order, as a
        non-final `text` token (Twilio starts TTS on it while Claude is still writing the next one)."""
        loop = asyncio.get_running_loop()
        sent = [0]

        def sink(sentence: str) -> None:
            token = (" " if sent[0] else "") + sentence  # Twilio concatenates tokens as they are
            sent[0] += 1
            fut = asyncio.run_coroutine_threadsafe(
                self.send({"type": "text", "token": token, "last": False, "interruptible": True}), loop)
            try:
                fut.result(timeout=5)
            except Exception:  # noqa: BLE001 - socket gone: the turn still completes and is persisted
                log.warning("relay: sentence not sent")

        return sink

    def _note_interrupt(self, msg: dict[str, Any]) -> None:
        eng = self.rt.engine
        c = eng.find_convo(self.tenant, "voice", self.call_sid)
        if c is not None:
            c.meta["interrupts"] = int(c.meta.get("interrupts", 0)) + 1
            eng.save_convo(c)


@router.post("/voice/relay-end")
async def voice_relay_end(request: Request) -> Response:
    """Connect action: what happens on the call after the relay session ends."""
    rt: Runtime = request.app.state.rt
    form = await request.form()
    tenant, problem = rt.resolve_tenant(str(form.get("To", "")))
    if problem or not tenant:
        return Response(twiml_say_hangup(""), media_type=TWIML)
    try:
        handoff = json.loads(str(form.get("HandoffData") or "{}"))
    except ValueError:
        handoff = {}
    if handoff.get("action") == "dial" and handoff.get("number"):
        vr = VoiceResponse()
        vr.dial(str(handoff["number"]), timeout=DIAL_TIMEOUT_S, action="/voice/dial-result", method="POST")
        return Response(str(vr), media_type=TWIML)
    call_sid = str(form.get("CallSid", ""))
    if handoff.get("action") == "dispatch":  # ADD-DISPATCH: ring the on-call waterfall (app.dispatch)
        return Response(await run_in_threadpool(rt.dispatcher.leg_twiml, tenant, call_sid, ""), media_type=TWIML)
    if handoff.get("action") != "hangup" and await run_in_threadpool(rt.flow.resume_gather, tenant, call_sid):
        # Session ended without our `end` (relay failure, socket closed) and the call is live:
        # continue the same conversation turn by turn - never hang up, never close the call here.
        rt.store.for_tenant(tenant.id).log_event("voice.relay_failed", {
            "call_sid": call_sid, "status": str(form.get("SessionStatus", "")), "error": str(form.get("ErrorCode", ""))})
        c = rt.engine.find_convo(tenant, "voice", call_sid)
        from .voice import voice_for
        return Response(twiml_gather(REPEAT_TEXT, *voice_for(tenant, (c.meta.get("lang") if c else None)),
                                     hints=speech_hints(tenant.config)), media_type=TWIML)
    return Response(twiml_say_hangup(""), media_type=TWIML)
