"""Voice flow (SPEC 6.2, 6.5): shared call logic + the turn-based TwiML transport.

Two transports share `VoiceFlow` (same caps, same engine, same persistence):
- stream (production default, `app.voice_stream`): `<Connect><ConversationRelay>`; Twilio does
  streaming STT/TTS and talks to us over a WebSocket. Target < 1 s from end of speech to voice.
- gather (simulator fallback, and automatic fallback when a relay session fails):
  `<Gather input="speech">` + `<Say>` (Polly Neural) per turn, posting to `/voice/turn`.

Routes here: /voice/incoming, /voice/turn, /voice/dial-result, /voice/status, /voice/fallback.

Per call: 12 customer turns or 6 minutes, two silent turns end the call (engine), handoff via
`<Dial>` with a 20 s timeout and a message if nobody answers, emergencies say the 911 line first
(engine), and a hang-up before the caller said anything = `abandoned` -> SMS text-back job.
Per caller number: at most 3 answered calls per 10 minutes and 10 per day; the first call over
the cap hears one short sentence (+ one owner alert a day), later ones are rejected (busy), so
50 calls in a minute cost at most 4 answered calls and no extra Claude calls.
Billable minutes come from Twilio's status callback (CallDuration, rounded up per call) and feed
the monthly usage meter (80% / 100% alerts).

Call notice (SA §8 item 2, legal v1.1; AI wording 2026-11-27): every call starts with `guard.disclosure(sms)` (AI
assistant, recorded and transcribed by us and our service providers; "and we may text you about it" only while
SMS_ENABLED is on). A tenant's custom greeting that lacks any part of it gets the full sentence appended; it cannot be
removed. Nothing the caller says is transcribed or sent to the AI before the notice ends (legal decisions 2026-11-27,
item 1): gather mode plays the greeting with <Say> BEFORE <Gather> (no barge-in), and stream mode plays the notice with
<Say> BEFORE <Connect><ConversationRelay> (`notice_then_ask`): Twilio opens the relay, and so speech-to-text, only
after the <Say> has finished; the relay itself speaks only the closing question. As a second line of defense the relay
still discards a prompt that arrives while that question is playing and asks again (`voice_stream`). Message mode and
safe mode are <Say> BEFORE <Gather> as well. Every call row records the notice heard (`notice_version`, `notice_lang`)
and `notice_completed_at`, the first moment we know it had finished (the relay session started, or the first speech
turn arrived; `message_mode.notice_record`). A caller who objects to recording ends the call with no transcript kept
(`transcript_withheld`), and the transcript keeps only the greeting as proof of the notice.
"""
from __future__ import annotations

import copy
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response
from fastapi.concurrency import run_in_threadpool
from twilio.twiml.voice_response import VoiceResponse

from . import _stubs_b56 as hooks
from . import guard, voices
from .conversation import CLOSED_PRICE_SUMMARY, Convo, declined_pricing
from . import cost_caps
from .message_mode import MessageMode, insert_call, notice_completed, notice_record
from .message_mode import reason as message_mode_reason
from .runtime_ctx import Runtime, who
from .sms_outbound import after_turn
from .sms_outbound import sms_enabled as _sms_enabled
from .tenants import TenantRecord

log = logging.getLogger("rt.voice")

TWIML = "application/xml"
NOT_IN_SERVICE = "Sorry, this number is not in service. Goodbye."
UNAVAILABLE = "Sorry, we can't take your call right now. Please call back later. Goodbye."
CALL_CAP_TEXT = "Thanks for calling. Our team has your number and will call you back. Goodbye."
TURN_CAP_TEXT = ("I want to make sure the team gets your details, so I'll stop here. "
                 "Someone will call you back shortly. Goodbye.")
DIAL_NO_ANSWER_TEXT = ("Sorry, no one could pick up right now. I've passed your details to the team "
                       "and someone will call you back soon. Goodbye.")
FALLBACK_TEXT = "Sorry, we're having trouble right now. Someone from our team will call you back soon. Goodbye."
REPEAT_TEXT = "Sorry, could you say that again?"
# every part of the notice must be in the greeting (a custom greeting that only says "calls may be recorded for
# quality" would drop the service providers). The AI part needs "AI assistant" / "an AI" / "artificial intelligence"
# (a business called "AI Plumbing" does not count), so a client-written greeting without it gets the standard notice
# added. The texting part (`TEXT_PART`) is required only while SMS_ENABLED is on.
AI_PART = re.compile(r"\b(?:an\s+AI\b|AI\s+(?:assistant|receptionist|agent)|artificial\s+intelligence)", re.I)
TEXT_PART = guard.TEXT_NOTICE
DISCLOSURE_PARTS = (re.compile(r"\brecorded\b", re.I), re.compile(r"\btranscribed\b", re.I),
                    re.compile(r"\bservice providers?\b", re.I), AI_PART)

MAX_TURNS = 12
MAX_CALL = timedelta(minutes=6)
DIAL_TIMEOUT_S = 20
CALLS_PER_10MIN = 3
CALLS_PER_DAY = 10
TERMINAL = {"completed", "busy", "no-answer", "failed", "canceled"}


def sms_on(rt: Any) -> bool:
    """SMS_ENABLED (the texting master switch) for this runtime: decides the call notice's texting clause."""
    return _sms_enabled(getattr(rt, "settings", None))


_SENTENCES = re.compile(r"(?<=[.!?])\s+")


def has_disclosure(text: str, sms: bool = False) -> bool:
    """Every part of the call notice is in `text`; with sms (SMS_ENABLED on) the texting notice as well."""
    return all(p.search(text or "") for p in DISCLOSURE_PARTS) and (not sms or bool(TEXT_PART.search(text or "")))


def default_greeting(cfg: Any, sms: bool = False) -> str:
    """Generated greeting per niche, with the call notice for the line's texting state (sms = settings.sms_enabled)."""
    notice = guard.disclosure(sms)
    if cfg.business.niche == "real_estate":
        agent = (cfg.real_estate.agent_name or "").strip()
        who = f"{agent}'s assistant at {cfg.business.name}" if agent else f"the assistant for {cfg.business.name}"
        missed = f"Sorry {agent.split()[0]} missed you! " if agent else "Sorry we missed your call! "
        return f"Hi, this is {who}. {missed}{notice} What are you calling about?"
    return f"Thanks for calling {cfg.business.name}. {notice} How can I help?"


def _greeting_parts(tenant: TenantRecord, sms: bool) -> tuple[str, str]:
    """(English greeting with the full notice, Spanish part with the Spanish notice; "" when the line has no Spanish)."""
    cfg = tenant.config
    text = (cfg.voice.greeting or "").strip() or default_greeting(cfg, sms)
    text = text if has_disclosure(text, sms) else f"{text} {guard.disclosure(sms)}"
    legal = guard.legal_intake(cfg)   # law-firm intake: "not a lawyer, no attorney-client relationship", once, at the start
    if legal and guard.LEGAL_NOTICE_TEXT not in text:
        parts = _SENTENCES.split(text)
        text = (" ".join([*parts[:-1], guard.LEGAL_NOTICE_TEXT, parts[-1]]) if len(parts) > 1 and parts[-1].endswith("?")
                else f"{text} {guard.LEGAL_NOTICE_TEXT}")
    es = ""
    if "es" in cfg.voice.languages:  # ADD-ES: the notice (and an invitation) in Spanish too, never removable
        es = (cfg.voice.greeting_es or "").strip() or guard.SPANISH_INVITE
        if guard.disclosure_es(sms) not in es:
            es = f"{es} {guard.disclosure_es(sms)}"
        if legal and guard.LEGAL_NOTICE_TEXT_ES not in es:
            es = f"{es} {guard.LEGAL_NOTICE_TEXT_ES}"
    return text, es


def greeting(tenant: TenantRecord, sms: bool = False) -> str:
    """The greeting a call plays. sms = settings.sms_enabled (`sms_on(rt)`): the texting clause of the notice is spoken
    only while texting is on. Default off, as in production until A2P 10DLC is approved."""
    en, es = _greeting_parts(tenant, sms)
    return f"{en} {es}" if es else en


ASK = "How can I help?"  # the relay's question when the greeting does not end with one of its own


def notice_then_ask(tenant: TenantRecord, sms: bool = False) -> tuple[str, str, str]:
    """Stream mode (legal decisions 2026-11-27, item 1): (English part played with <Say> before <Connect>, Spanish part
    played with <Say> in the Spanish voice or "", the question the relay speaks as its welcome greeting once it is
    listening). The question is the greeting's own last sentence when it is one and the notice is complete without it
    ("How can I help?", "What are you calling about?"); otherwise the whole greeting is played and the relay asks ASK.
    The words of the notice are those of `greeting()`; only the closing question moves after the Spanish part."""
    en, es = _greeting_parts(tenant, sms)
    parts = _SENTENCES.split(en)
    if len(parts) > 1 and parts[-1].endswith("?") and has_disclosure(" ".join(parts[:-1]), sms):
        return " ".join(parts[:-1]), es, parts[-1]
    return en, es, ASK


def say_voice(voice: str, lang: str = guard.ENGLISH_LANG) -> str:
    """A <Say> voice for a configured TTS voice: Amazon Polly voices as they are; another provider's voice id (ElevenLabs,
    ConversationRelay only) gets the default Polly neural voice of that language."""
    if voice.startswith("Polly."):
        return voice
    return "Polly.Lupe-Neural" if lang == guard.SPANISH_LANG else "Polly.Joanna-Neural"


def voice_for(tenant: TenantRecord, lang: str | None) -> tuple[str, str]:
    """(<Say> voice, BCP-47 language) for a turn of the non-streaming path: Spanish once the caller used Spanish (ADD-ES).
    Always an Amazon Polly voice (<Say> has no ElevenLabs voices): the one that matches the chosen voice (app.voices)."""
    if lang == "es" and "es" in tenant.config.voice.languages:
        return voices.say(tenant.config.voice, "es"), guard.SPANISH_LANG
    return voices.say(tenant.config.voice), guard.ENGLISH_LANG


@dataclass
class VoiceTurn:
    reply: str
    end: bool = False
    dial: str | None = None
    outcome: str | None = None
    actions: list[dict[str, Any]] = field(default_factory=list)
    streamed: bool = False  # the reply was already sent sentence by sentence (relay); only `last` remains
    lang: str | None = None  # "es" once the caller used Spanish (ADD-ES): TTS voice + STT language follow
    dispatch: bool = False  # ADD-DISPATCH: the call goes to the on-call waterfall (app.dispatch)
    relay: bool = False  # a relay call (guard.is_relay_call, legal decisions item 19): the silence wait is doubled


def _first_sentence_stats(rows: list[list[float]]) -> dict[str, float]:
    """Time to first spoken sentence per Claude turn: total and server share (= total - Claude time)."""
    if not rows:
        return {}
    server = [t - llm for t, llm in rows]
    return {"first_sentence_ms_p50": round(percentile([t for t, _ in rows], 50), 2),
            "first_sentence_ms_p95": round(percentile([t for t, _ in rows], 95), 2),
            "first_sentence_server_ms_p95": round(percentile(server, 95), 2)}


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(pct / 100 * len(s)) - 1))]


class VoiceFlow:
    def __init__(self, rt: Runtime):
        self.rt = rt
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock(self, call_sid: str) -> threading.Lock:
        with self._guard:
            if len(self._locks) > 2000:
                self._locks.clear()
            return self._locks.setdefault(call_sid, threading.Lock())

    def note_interrupt(self, tenant: TenantRecord, call_sid: str) -> None:
        """The caller spoke over the assistant: counted on the conversation. Under the call's lock, like every other
        read-change-save of a call: without it a count read before the call was finalized could be saved after it and
        bring back the unfinalized conversation (the call would be finalized, and its alert sent, a second time)."""
        with self._lock(call_sid):
            eng = self.rt.engine
            c = eng.find_convo(tenant, "voice", call_sid)
            if c is None or c.meta.get("finalized"):
                return
            c.meta["interrupts"] = int(c.meta.get("interrupts", 0)) + 1
            eng.save_convo(c)

    # --- admission: blocklist + per-number call cap -------------------------------------------
    def admit(self, tenant: TenantRecord, caller: str, now: datetime) -> str:
        """'ok' | 'capped' (one short sentence, then hang up) | 'reject' (busy, no answer)."""
        cfg = tenant.config
        if caller in cfg.guard.blocklist:
            return "reject"
        key = f"callcap:{tenant.id}:{who(caller)}"
        st = self.rt.state.get(key) or {"times": [], "capped_day": None, "rejected": 0}
        times = [t for t in st["times"] if now - datetime.fromisoformat(t) < timedelta(hours=24)]
        recent = [t for t in times if now - datetime.fromisoformat(t) < timedelta(minutes=10)]
        day = now.astimezone(ZoneInfo(cfg.business.timezone)).date().isoformat()
        if len(recent) < CALLS_PER_10MIN and len(times) < CALLS_PER_DAY:
            st["times"] = times + [now.isoformat()]
            self.rt.state.put(key, st, tenant.id)
            return "ok"
        if st.get("capped_day") != day:
            st["capped_day"] = day
            st["times"] = times
            self.rt.state.put(key, st, tenant.id)
            ts = self.rt.store.for_tenant(tenant.id)
            ts.log_event("voice.call_cap", {"caller": who(caller), "recent": len(recent), "today": len(times)})
            self.rt.deliver(tenant, [{"type": "alert", "kind": "call_cap", "channel": "voice", "contact": caller,
                                      "summary": "Same number called too many times; extra calls are not answered"}],
                            f"callcap:{who(caller)}:{day}")
            return "capped"
        st["rejected"] = int(st.get("rejected", 0)) + 1
        st["times"] = times
        self.rt.state.put(key, st, tenant.id)
        return "reject"

    # --- call lifecycle --------------------------------------------------------------------------
    def start(self, tenant: TenantRecord, call_sid: str, caller: str, now: datetime, mode: str,
              forwarded_from: str = "") -> Convo:
        eng = self.rt.engine
        c = eng.convo(tenant, "voice", caller, call_sid)
        if c.meta.get("call_row_id"):
            return c  # Twilio retried the webhook
        ts = self.rt.store.for_tenant(tenant.id)
        existing = ts.select("calls", call_sid=call_sid)
        new_row = {"call_sid": call_sid, "from_e164": caller, "started_at": now.isoformat(), "transcript": [],
                   "outcome": None, **notice_record(sms_on(self.rt), "es" in tenant.config.voice.languages)}
        if forwarded_from:  # Twilio's ForwardedFrom: the line that forwarded the call (the forwarding test checks it)
            new_row["forwarded_from"] = forwarded_from
        row = existing[0] if existing else insert_call(ts, new_row)
        c.meta.update({"call_row_id": row["id"], "started_at": now.isoformat(), "mode": mode, "turns": 0,
                       "timing": []})
        c.transcript.append({"who": "assistant", "text": greeting(tenant, sms_on(self.rt))})
        eng.save_convo(c)
        ts.log_event("voice.incoming", {"call_sid": call_sid, "mode": mode})
        if eng.llm.mode == "live" and eng.llm.prompt_cache:
            # While the greeting plays: warm the API connection and the tools+system prompt cache, so the
            # caller's first turn does not pay the cold start (~$0.0003 cache write per call, Haiku).
            threading.Thread(target=self._prewarm, args=(tenant,), daemon=True).start()
        return c

    def notice_heard(self, tenant: TenantRecord, call_sid: str, now: datetime) -> None:
        """The call notice has finished playing (stream: the relay session started, which Twilio does only after the
        <Say> with the notice; gather: the first speech turn arrived, after the <Say>): calls.notice_completed_at, once."""
        with self._lock(call_sid):
            self._notice_heard(tenant, call_sid, now)

    def _notice_heard(self, tenant: TenantRecord, call_sid: str, now: datetime) -> None:
        c = self.rt.engine.find_convo(tenant, "voice", call_sid)
        if c is None or c.meta.get("notice_completed_at"):
            return
        c.meta["notice_completed_at"] = now.isoformat()
        self.rt.engine.save_convo(c)
        ts = self.rt.store.for_tenant(tenant.id)
        rows = ts.select("calls", call_sid=call_sid)
        notice_completed(ts, rows[0] if rows else None, now)

    def _prewarm(self, tenant: TenantRecord) -> None:
        from .brain import prewarm
        try:
            prewarm(self.rt.engine.llm, tenant.config, "voice")
        except Exception:  # noqa: BLE001 - best effort, never affects the call
            log.warning("prewarm crashed")

    def turn(self, tenant: TenantRecord, call_sid: str, caller: str, text: str, now: datetime,
             on_sentence: Any = None) -> VoiceTurn:
        """One caller utterance ("" = silence). Thread-safe per call. `on_sentence` (stream mode) receives
        each guarded sentence of Claude's reply as soon as it is ready."""
        with self._lock(call_sid):
            return self._turn(tenant, call_sid, caller, text, now, on_sentence)

    def _turn(self, tenant: TenantRecord, call_sid: str, caller: str, text: str, now: datetime,
              on_sentence: Any = None) -> VoiceTurn:
        t0 = time.perf_counter()
        eng = self.rt.engine
        c = eng.convo(tenant, "voice", caller, call_sid)
        if not c.meta.get("call_row_id"):
            c = self.start(tenant, call_sid, caller, now, "gather")
        if not c.meta.get("notice_completed_at"):  # gather mode: this turn comes only after the <Say> with the notice
            self._notice_heard(tenant, call_sid, now)
            c = eng.convo(tenant, "voice", caller, call_sid)
        if c.ended:
            return VoiceTurn("", end=True, outcome=c.outcome)
        started = datetime.fromisoformat(c.meta["started_at"])
        if c.meta.get("turns", 0) >= MAX_TURNS or now - started >= MAX_CALL:
            actions = eng.close(tenant, c, "message", "lead", "Call reached the length limit; please call back")
            c.transcript.append({"who": "assistant", "text": TURN_CAP_TEXT})
            self._persist(tenant, c)
            self.rt.deliver(tenant, actions, call_sid)
            return VoiceTurn(TURN_CAP_TEXT, end=True, outcome=c.outcome, actions=actions)

        # persist=False: this turn is written to the database once, by _persist below (not also inside handle)
        res = eng.handle(tenant, "voice", caller, text, call_sid, now, on_sentence=on_sentence, persist=False)
        c = eng.convo(tenant, "voice", caller, call_sid)
        c.meta["turns"] = c.meta.get("turns", 0) + 1
        if guard.is_relay_call(text):  # a relay operator: wait twice as long for replies for the rest of the call
            c.meta["relay_call"] = True
        dial = next((a["number"] for a in res.actions if a.get("type") == "dial"), None)
        if dial:
            c.meta["dialing"] = {"number": dial, "reason": next(a.get("reason") for a in res.actions if a.get("type") == "dial")}
        dispatching = any(a.get("type") == "dispatch" for a in res.actions) and self.rt.dispatcher.start(tenant, c, now)
        reply, end = res.reply, res.end
        if not reply and not end:  # e.g. over the reply limit: never leave a caller in dead air
            reply, end = CALL_CAP_TEXT, True
            c.transcript.append({"who": "assistant", "text": reply})
        # An alert is built by the delivery queue from the conversation IN THE DATABASE (hooks_b56._saved_convo,
        # crm.base), not from this process: the turn is written before anything is handed over, so the owner's alert
        # never goes out without the caller's details and a taken message survives a crash right after this line.
        # Also when after_turn is about to emit lead.created (an outcome is set and the event was not sent yet): its
        # CRM job reads the conversation from the database too, also on a turn whose alert is held (law-firm intake).
        emits = (c.outcome in ("booked", "message", "handoff", "emergency") and not c.meta.get("lead_emitted")) or (
            c.booking and not c.meta.get("booking_followup"))
        written = self._persist(tenant, c) if res.actions or emits else None
        self.rt.deliver(tenant, res.actions, call_sid)
        after_turn(self.rt, tenant, c, now)
        if c.meta.get("legal_hold") and not c.meta.get("legal_hold_due"):
            self._watch_hold(tenant, c, call_sid, now)
        total_ms = (time.perf_counter() - t0) * 1000
        c.meta["timing"] = (c.meta.get("timing") or []) + [[round(total_ms, 2), round(res.llm_ms, 2)]]
        if res.first_sentence_ms is not None:  # Claude turns: [to first sentence, Claude share of it] ms
            c.meta["first_sentence"] = (c.meta.get("first_sentence") or []) + [
                [res.first_sentence_ms, res.first_sentence_llm_ms or 0.0]]
        self._persist(tenant, c, written)   # the timing of this turn; the call row only if it changed since `written`
        streamed = res.streamed and reply == res.reply
        return VoiceTurn(reply, end=end, dial=dial, outcome=c.outcome, actions=res.actions, streamed=streamed,
                         lang=res.lang or c.meta.get("lang"), dispatch=bool(dispatching),
                         relay=bool(c.meta.get("relay_call")))

    # --- law-firm intake: a held message never waits longer than the time limit -----------------------
    def _watch_hold(self, tenant: TenantRecord, c: Convo, call_sid: str, now: datetime) -> None:
        """The firm's alert waits for the answer to "already represented?" (Engine._release_held). It goes out with the
        answer, at the hang-up (finalize), or at this limit, whichever is first, and once only. The limit is a job in
        the state store (run by /jobs/tick, so it survives a restart and a status callback that never comes) and, in
        this process, a timer that runs that job on time (same pattern as the relay grace timer below)."""
        wait = float(getattr(self.rt.settings, "legal_hold_max_s", 90.0))
        due = now + timedelta(seconds=wait)
        c.meta["legal_hold_due"] = due.isoformat()
        self.rt.outbound._add_job(tenant, {"kind": "legal_release", "contact": "", "call_sid": call_sid,
                                           "due": due.isoformat(), "dedupe": f"legal_release:{call_sid}"})
        t = threading.Timer(wait + 1, self._hold_timer, args=(tenant,))
        t.daemon = True
        t.start()

    def _hold_timer(self, tenant: TenantRecord) -> None:
        try:
            self.rt.outbound.run_due(self.rt.now(), tenant)
        except Exception:  # noqa: BLE001 - a timer must never crash the worker
            log.exception("held message timer failed")

    def release_held(self, tenant: TenantRecord, call_sid: str, now: datetime) -> dict[str, Any]:
        """The time limit of a held message was reached. Nothing to do when the answer or the hang-up came first."""
        with self._lock(call_sid):
            eng = self.rt.engine
            c = eng.find_convo(tenant, "voice", call_sid)
            if c is None or not c.meta.get("legal_hold"):
                return {"released": False}
            actions = eng.release_held(tenant, c)
            self._persist(tenant, c)
            self.rt.deliver(tenant, actions, call_sid)
            self.rt.store.for_tenant(tenant.id).log_event("voice.held_message_released", {"call_sid": call_sid})
            return {"released": bool(actions)}

    # --- relay socket lost (streaming mode) ---------------------------------------------------------
    def relay_lost(self, tenant: TenantRecord, call_sid: str, now: datetime) -> None:
        """The relay socket closed without our `end`. The caller may still be on the line: Twilio next
        requests /voice/relay-end (-> continue with <Gather>, same conversation) or, if the caller hung
        up, sends the status callback (-> finalize). Nothing is closed here; a grace timer finalizes only
        if neither arrives."""
        with self._lock(call_sid):
            c = self.rt.engine.find_convo(tenant, "voice", call_sid)
            if c is None or c.meta.get("finalized") or c.meta.get("relay_resumed") or c.ended:
                return
            c.meta["relay_lost"] = now.isoformat()
            self.rt.engine.save_convo(c)
        t = threading.Timer(self.rt.settings.voice_relay_grace_s, self._relay_grace, args=(tenant, call_sid))
        t.daemon = True
        t.start()

    def _relay_grace(self, tenant: TenantRecord, call_sid: str) -> None:
        try:
            c = self.rt.engine.find_convo(tenant, "voice", call_sid)
            if c is not None and not c.meta.get("relay_resumed") and not c.meta.get("finalized"):
                self.finalize(tenant, call_sid, self.rt.now())
                self.rt.outbound.run_due(self.rt.now(), tenant)
        except Exception:  # noqa: BLE001 - a timer must never crash the worker
            log.exception("relay grace finalize failed")

    def resume_gather(self, tenant: TenantRecord, call_sid: str) -> bool:
        """Relay session ended without handoff data while the call is live: continue turn by turn."""
        with self._lock(call_sid):
            c = self.rt.engine.find_convo(tenant, "voice", call_sid)
            if c is None or c.ended or c.meta.get("finalized"):
                return False
            c.meta.update({"relay_resumed": True, "mode": "gather-fallback"})
            c.meta.pop("relay_lost", None)
            self.rt.engine.save_convo(c)
            return True

    def dial_result(self, tenant: TenantRecord, call_sid: str, status: str, now: datetime) -> VoiceTurn:
        with self._lock(call_sid):
            c = self.rt.engine.find_convo(tenant, "voice", call_sid)
            if c is None:
                return VoiceTurn("", end=True)
            info = c.meta.pop("dialing", None) or {}
            c.meta["dial_status"] = status
            if status == "completed":
                self.rt.engine.save_convo(c)
                return VoiceTurn("", end=True, outcome=c.outcome)
            if info.get("reason") == "handoff" or c.outcome == "handoff":
                actions = self.rt.engine.close(tenant, c, "message", "human_needed",
                                               "HUMAN NEEDED: caller asked for a person; nobody answered the call",
                                               force=True)
            else:  # urgent dial: outcome stays "emergency", the urgent alert already went out
                actions = self.rt.engine.close(tenant, c, "message", "lead", "Urgent call: on-call line did not answer")
            c.transcript.append({"who": "assistant", "text": DIAL_NO_ANSWER_TEXT})
            self._persist(tenant, c)
            self.rt.deliver(tenant, actions, call_sid)
            return VoiceTurn(DIAL_NO_ANSWER_TEXT, end=True, outcome=c.outcome, actions=actions, lang=c.meta.get("lang"))

    def finalize(self, tenant: TenantRecord, call_sid: str, now: datetime) -> dict[str, Any]:
        """Call is over (caller hung up, we hung up, or Twilio reports a terminal status). Idempotent."""
        with self._lock(call_sid):
            eng = self.rt.engine
            c = eng.find_convo(tenant, "voice", call_sid)
            if c is None or c.meta.get("finalized"):
                return {}
            out: dict[str, Any] = {}
            actions: list[dict] = []
            if c.meta.get("sms_consent") == "asked":  # hung up before answering the texting question: no texts
                c.meta["sms_consent"] = "no_answer"
                self.rt.store.for_tenant(tenant.id).record_consent(c.contact, "voice", "booking_texts", "no_answer", "",
                                                                   call_sid, guard.CONSENT_PROMPT_VERSION)
            if c.outcome is None:
                if not c.ever_spoke:
                    c.outcome = "abandoned"
                    out["textback"] = self.rt.outbound.enqueue_textback(tenant, c.contact, call_sid, now)
                elif declined_pricing(c, tenant.config):
                    # the caller answered the price follow-up and the assistant then said goodbye and closed the call:
                    # the owner is still told, but nothing was missed and nobody hung up half way (live call 2026-12-29)
                    actions = eng.close(tenant, c, "message", "lead", CLOSED_PRICE_SUMMARY)
                    for a in actions:
                        if a.get("type") == "alert" and a.get("kind") == "lead":
                            a["closed"] = True
                else:
                    actions = eng.close(tenant, c, "message", "lead", "Caller hung up before finishing; please call back")
                    for a in actions:  # the owner's alert says "Missed call", not "New lead" (notify.templates.lead_alert)
                        if a.get("type") == "alert" and a.get("kind") == "lead":
                            a["missed"] = True
            actions = [*actions, *eng.release_held(tenant, c)]   # law-firm intake: a message still waiting for an answer
            actions = [*actions, *eng.follow_up(tenant, c)]      # the message changed after the alert: the final one, once
            c.ended = True
            c.meta["finalized"] = True
            c.meta.setdefault("duration_s", int((now - datetime.fromisoformat(c.meta["started_at"])).total_seconds()))
            self._persist(tenant, c)
            self.rt.deliver(tenant, actions, call_sid)
            after_turn(self.rt, tenant, c, now)
            timing = c.meta.get("timing") or []
            server = [t - llm for t, llm in timing]
            ts = self.rt.store.for_tenant(tenant.id)
            ts.log_event("voice.latency", {"call_sid": call_sid, "mode": c.meta.get("mode"), "turns": len(timing),
                                           "server_ms_p50": round(percentile(server, 50), 2),
                                           "server_ms_p95": round(percentile(server, 95), 2),
                                           "total_ms_p95": round(percentile([t for t, _ in timing], 95), 2),
                                           **_first_sentence_stats(c.meta.get("first_sentence") or [])})
            self.rt.emit(tenant, "call.completed", {"call_sid": call_sid, "outcome": c.outcome,
                                                    "duration_s": c.meta["duration_s"], "summary": summary(c, tenant.config)},
                         call_sid)
            out["outcome"] = c.outcome
            return out

    def record_minutes(self, tenant: TenantRecord, call_sid: str, duration_s: int, now: datetime) -> list[dict]:
        """Billable minutes from Twilio's CallDuration (rounded up), once per call."""
        flag = f"callusage:{tenant.id}:{call_sid}"
        if duration_s <= 0 or self.rt.state.get(flag):
            return []
        self.rt.state.put(flag, True, tenant.id)
        ts = self.rt.store.for_tenant(tenant.id)
        c = self.rt.engine.find_convo(tenant, "voice", call_sid)
        if c is not None and c.meta.get("call_row_id"):
            # B6 cost hook: Twilio minutes + Claude cost into the calls row and the daily cost counter, one
            # JSON log line with p50/p95 turn times (no transcript content in logs).
            hooks.record_call(self.rt.store, self.rt.state, tenant, call_sid=call_sid, from_e164=c.contact,
                              started_at=datetime.fromisoformat(c.meta["started_at"]), duration_s=int(duration_s),
                              outcome=c.outcome or "abandoned", transcript=c.transcript, summary=summary(c, tenant.config),
                              claude_cost_usd=c.cost_usd, claude_calls=c.claude_calls,
                              turn_ms=[t - llm for t, llm in c.meta.get("timing") or []])
        else:
            rows = ts.select("calls", call_sid=call_sid)
            if rows:
                ts.update("calls", rows[0]["id"], {"duration_s": int(duration_s)})
        actions: list[dict] = []
        self.rt.engine._usage(tenant, ts, "voice", math.ceil(duration_s / 60), now, actions)
        self.rt.deliver(tenant, actions, f"usage:{now:%Y-%m}")
        return actions

    def _persist(self, tenant: TenantRecord, c: Convo, written: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Write the conversation and the call row. `written` = what an earlier _persist of this turn already wrote:
        the part that did not change since is not written again. Returns what is in the database now."""
        raw = c.to_dict()
        if written is None or written.get("convo") != raw:
            self.rt.engine.save_convo(c)
        row_id, patch = c.meta.get("call_row_id"), None
        if row_id:
            patch = {"transcript": list(c.transcript), "outcome": c.outcome, "summary": summary(c, tenant.config),
                     "cost_usd": round(c.cost_usd, 4)}
            if c.meta.get("transcript_withheld"):
                patch["transcript_withheld"] = True
            if "duration_s" in c.meta:
                patch["duration_s"] = c.meta["duration_s"]
            if written is None or written.get("call") != patch:
                self.rt.store.for_tenant(tenant.id).update("calls", row_id, patch)
        return {"convo": copy.deepcopy(raw), "call": copy.deepcopy(patch)}


def summary(c: Convo, cfg: Any = None) -> str:
    if c.meta.get("transcript_withheld"):  # no job type, address or problem text (only the booked time, if any)
        booked = f" Booked: {c.booking.get('label') or c.booking.get('start')}." if c.booking else ""
        return f"Caller objected to recording; transcript not kept. Call them back.{booked}"[:400]
    if c.booking:
        return f"Booked: {c.booking.get('job_type')} {c.booking.get('label') or c.booking.get('start')}"[:400]
    if c.message:
        details = [v for v in (c.message.get("name"), c.message.get("job_type"), c.message.get("address")) if v]
        if not details and not c.meta.get("transcript_withheld"):
            details = [c.collected.get(k) for k in ("name", "job_type", "address") if c.collected.get(k)]
        tail = f" ({', '.join(details)})" if details else ""
        return f"Message ({c.message.get('urgency', 'normal')}): {c.message.get('summary', '')}{tail}"[:400]
    said = guard.keep_health(cfg, next((t["text"] for t in c.transcript if t["who"] == "customer"), ""))
    return (f"Caller said: {said}" if said else "No speech")[:400]


# --- TwiML ---------------------------------------------------------------------------------------

def _say(vr: Any, text: str, voice: str | None, lang: str) -> None:
    kw = {"voice": voice} if voice else {}
    if lang != guard.ENGLISH_LANG:
        kw["language"] = lang
    vr.say(text, **kw)


def twiml_say_hangup(text: str, voice: str | None = None, lang: str = guard.ENGLISH_LANG) -> str:
    vr = VoiceResponse()
    if text:
        _say(vr, text, voice, lang)
    vr.hangup()
    return str(vr)


HINTS_MAX = 50          # phrases
HINTS_MAX_CHARS = 1000  # the whole comma-separated list (it is a TwiML attribute)
_HINT_WORD = re.compile(r"(?<![\w'])([A-Z][A-Za-z0-9]*(?:['&-][A-Za-z0-9]+)*)")
_HINT_SKIP = {"i", "i'm", "i'll", "i've", "i'd", "we", "we're", "we'll", "yes", "no", "our", "you", "your", "the", "a",
              "an", "it", "it's", "if", "and", "or", "please", "sorry", "thanks", "ok", "okay"}


def speech_hints(cfg: Any) -> str:
    """Speech recognition hints for this tenant (Twilio `hints`, ConversationRelay and <Gather>): the business name,
    job types, price-list names, service-area places, and the names in the FAQ (capitalized words that do not start a
    sentence, e.g. the brand "Trane" in "Do you service Trane units?"). Only the tenant's own configured facts; they
    make the transcript spell those words right, so the brain can match the FAQ. "" = none."""
    out: list[str] = []
    seen: set[str] = set()

    def add(phrase: str) -> None:
        p = " ".join(str(phrase or "").replace(",", " ").split())[:100]
        if len(p) < 2 or p.lower() in seen or p.lower() in _HINT_SKIP or len(out) >= HINTS_MAX:
            return
        seen.add(p.lower())
        out.append(p)

    add(cfg.business.name)
    for x in list(cfg.booking.job_types) + [i.name for i in cfg.pricing.items] + list(cfg.business.service_area_places):
        add(x)
    for f in cfg.faq:
        for part in (f.q, f.a):
            for sentence in re.split(r"(?<=[.!?])\s+", part):
                for m in _HINT_WORD.finditer(sentence):
                    if m.start() > 0 and sentence[:m.start()].strip():  # not the first word of the sentence
                        add(m.group(1))
    text = ""
    for p in out:
        if len(text) + len(p) + 1 > HINTS_MAX_CHARS:
            break
        text = f"{text},{p}" if text else p
    return text


# Twilio's <Gather> waits 5 s for speech to start by default; a relay call (an operator reads and types) gets twice that
RELAY_GATHER_TIMEOUT_S = 10


def twiml_gather(text: str, voice: str, barge_in: bool = True, lang: str = guard.ENGLISH_LANG, hints: str = "",
                 timeout_s: int | None = None) -> str:
    """Speak `text` and listen. `barge_in=False` (the greeting with the call notice): <Say> before <Gather>, so the
    caller cannot cut the notice off and nothing they say is processed before it ends. `lang` = the STT language and
    the <Say> language of this turn (es-US once the caller used Spanish). `hints` = speech_hints(tenant config)."""
    vr = VoiceResponse()
    if not barge_in:
        _say(vr, text, voice, lang)
    g = vr.gather(input="speech", action="/voice/turn", method="POST", speech_model="phone_call", enhanced=True,
                  speech_timeout="auto", action_on_empty_result=True, language=lang, hints=hints or None,
                  timeout=timeout_s)
    if barge_in:
        _say(g, text, voice, lang)
    return str(vr)


def twiml_dial(text: str, voice: str, number: str, lang: str = guard.ENGLISH_LANG) -> str:
    vr = VoiceResponse()
    if text:
        _say(vr, text, voice, lang)
    vr.dial(number, timeout=DIAL_TIMEOUT_S, action="/voice/dial-result", method="POST")
    return str(vr)


def twiml_for(turn: VoiceTurn, tenant: TenantRecord) -> str:
    voice, lang = voice_for(tenant, turn.lang)
    if turn.dial:
        return twiml_dial(turn.reply, voice, turn.dial, lang)
    if turn.end:
        return twiml_say_hangup(turn.reply, voice, lang)
    return twiml_gather(turn.reply, voice, lang=lang, hints=speech_hints(tenant.config),
                        timeout_s=RELAY_GATHER_TIMEOUT_S if turn.relay else None)


def twiml_reject() -> str:
    vr = VoiceResponse()
    vr.reject(reason="busy")
    return str(vr)


# --- routes --------------------------------------------------------------------------------------

router = APIRouter()


def _rt(request: Request) -> Runtime:
    return request.app.state.rt


def _xml(body: str) -> Response:
    return Response(body, media_type=TWIML)


@router.post("/voice/incoming")
async def voice_incoming(request: Request) -> Response:
    rt = _rt(request)
    form = await request.form()
    caller, call_sid = str(form.get("From", "")), str(form.get("CallSid", ""))
    tenant, problem = rt.resolve_tenant(str(form.get("To", "")))
    # a call-forwarding check call coming back (app.forwarding_probe): rejected here, before any call row, AI or usage
    from .forwarding_probe import intercept
    if (probe := await run_in_threadpool(intercept, rt, None if problem else tenant, form)) is not None:
        return _xml(probe)
    if problem == "unknown":
        return _xml(twiml_say_hangup(NOT_IN_SERVICE))
    if problem == "invalid_config":
        return _xml(await _safe_voice(rt, form, "incoming"))
    now = rt.now()
    forwarded = _e164(form.get("ForwardedFrom"))
    # FirstRing plan tenants: trial ended / cancelled / past due / paused / trial or plan minutes used, and every tenant
    # over the daily Twilio cap (app.cost_caps) -> short message flow, at most MESSAGE_MODE_CALLS_PER_DAY a day
    caps = cost_caps.of(rt.settings)
    why = await run_in_threadpool(message_mode_reason, tenant, rt.engine.usage, now, caps)
    if why:
        if caller in tenant.config.guard.blocklist:
            return _xml(twiml_reject())
        alerts = cost_caps.cap_alert(rt.state, tenant, cost_caps.twilio_reason(rt.state, tenant, now, caps), now, caps) \
            if why == cost_caps.REASON else []
        if not await run_in_threadpool(cost_caps.admit_message_call, rt.state, tenant, now, caps):
            rt.store.for_tenant(tenant.id).log_event("message_mode.call_capped", {"call_sid": call_sid, "reason": why})
            alerts += cost_caps.cap_alert(rt.state, tenant, "mm_calls", now, caps)
            if alerts:
                await run_in_threadpool(rt.deliver, tenant, alerts, f"costcap:{now:%Y-%m-%d}")
            return _xml(twiml_reject())
        if alerts:
            await run_in_threadpool(rt.deliver, tenant, alerts, f"costcap:{now:%Y-%m-%d}")
        return _xml(await run_in_threadpool(MessageMode(rt).voice_incoming, tenant, call_sid, caller, why, now, forwarded))
    if not tenant.active:
        return _xml(twiml_say_hangup(UNAVAILABLE))
    admitted = await run_in_threadpool(rt.flow.admit, tenant, caller, now)
    if admitted == "reject":
        return _xml(twiml_reject())
    if admitted == "capped":
        return _xml(twiml_say_hangup(CALL_CAP_TEXT, voices.say(tenant.config.voice)))
    # concurrent AI-answered calls per tenant + the call's worst-case Twilio cost reserved now (app.cost_caps, item 4)
    if await run_in_threadpool(cost_caps.admit_call, rt.state, tenant, call_sid, now, caps) == "concurrent":
        rt.store.for_tenant(tenant.id).log_event("voice.concurrent_cap", {"call_sid": call_sid})
        if alerts := cost_caps.cap_alert(rt.state, tenant, "concurrent", now, caps):
            await run_in_threadpool(rt.deliver, tenant, alerts, f"costcap:{now:%Y-%m-%d}")
        return _xml(twiml_reject())
    mode = rt.settings.voice_mode
    await run_in_threadpool(rt.flow.start, tenant, call_sid, caller, now, mode, forwarded)
    if mode == "stream":
        from .voice_stream import relay_twiml
        return _xml(relay_twiml(rt, request, tenant, call_sid))
    return _xml(twiml_gather(greeting(tenant, sms_on(rt)), voices.say(tenant.config.voice), barge_in=False,
                             hints=speech_hints(tenant.config)))


async def _safe_voice(rt: Runtime, form: Any, step: str) -> str:
    """Tenant config does not validate: polite sentence + name/number message (app.voice_safe)."""
    from .voice_safe import SafeMode, broken_tenant
    bt = await run_in_threadpool(broken_tenant, rt, str(form.get("To", "")))
    if bt is None:
        return twiml_say_hangup(UNAVAILABLE)
    safe, now = SafeMode(rt), rt.now()
    call_sid, caller = str(form.get("CallSid", "")), str(form.get("From", ""))
    if step == "message":
        return await run_in_threadpool(safe.voice_message, bt, call_sid, caller, str(form.get("SpeechResult", "") or ""), now)
    return await run_in_threadpool(safe.voice_incoming, bt, call_sid, caller, now)


def _e164(v: Any) -> str:
    """Twilio's ForwardedFrom comes as E.164 or as 10/11 digits, depending on the carrier."""
    raw = str(v or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ""


@router.post("/voice/message-mode")
async def voice_message_mode(request: Request) -> Response:
    """The caller's speech turn in message-only mode (app.message_mode; one re-ask after an empty turn)."""
    rt = _rt(request)
    form = await request.form()
    tenant, problem = rt.resolve_tenant(str(form.get("To", "")))
    if problem or not tenant:
        return _xml(twiml_say_hangup(UNAVAILABLE))
    return _xml(await run_in_threadpool(MessageMode(rt).voice_message, tenant, str(form.get("CallSid", "")),
                                        str(form.get("From", "")), str(form.get("SpeechResult", "") or ""), rt.now()))


@router.post("/voice/safe-message")
async def voice_safe_message(request: Request) -> Response:
    rt = _rt(request)
    form = await request.form()
    return _xml(await _safe_voice(rt, form, "message"))


@router.post("/voice/turn")
async def voice_turn(request: Request) -> Response:
    rt = _rt(request)
    form = await request.form()
    tenant, problem = rt.resolve_tenant(str(form.get("To", "")))
    if problem == "invalid_config":  # config broke mid-call: switch to the safe message
        return _xml(await _safe_voice(rt, form, "incoming"))
    if problem or not tenant:
        return _xml(twiml_say_hangup(UNAVAILABLE))
    call_sid = str(form.get("CallSid", ""))
    turn = await run_in_threadpool(rt.flow.turn, tenant, call_sid, str(form.get("From", "")),
                                   str(form.get("SpeechResult", "") or ""), rt.now())
    if turn.dispatch:
        return _xml(await run_in_threadpool(rt.dispatcher.leg_twiml, tenant, call_sid, turn.reply))
    return _xml(twiml_for(turn, tenant))


@router.post("/voice/dial-result")
async def voice_dial_result(request: Request) -> Response:
    rt = _rt(request)
    form = await request.form()
    tenant, problem = rt.resolve_tenant(str(form.get("To", "")))
    if problem or not tenant:
        return _xml(twiml_say_hangup(""))
    leg = request.query_params.get("leg")
    if leg is not None and leg.isdigit():  # ADD-DISPATCH waterfall leg
        return _xml(await run_in_threadpool(rt.dispatcher.leg_result, tenant, str(form.get("CallSid", "")), int(leg),
                                            str(form.get("DialCallStatus", "")), rt.now()))
    turn = await run_in_threadpool(rt.flow.dial_result, tenant, str(form.get("CallSid", "")),
                                   str(form.get("DialCallStatus", "")), rt.now())
    return _xml(twiml_say_hangup(turn.reply, *voice_for(tenant, turn.lang)))


@router.post("/voice/status")
async def voice_status(request: Request, background: BackgroundTasks) -> Response:
    rt = _rt(request)
    form = await request.form()
    tenant, problem = rt.resolve_tenant(str(form.get("To", "")))
    status = str(form.get("CallStatus", ""))
    if problem == "invalid_config" and status in TERMINAL:
        from .voice_safe import SafeMode, broken_tenant
        bt = await run_in_threadpool(broken_tenant, rt, str(form.get("To", "")))
        if bt is not None:
            try:
                duration = int(form.get("CallDuration") or 0)
            except ValueError:
                duration = 0
            background.add_task(SafeMode(rt).voice_finished, bt, str(form.get("CallSid", "")),
                                str(form.get("From", "")), duration, rt.now())
    if tenant and not problem and status in TERMINAL:
        now, call_sid = rt.now(), str(form.get("CallSid", ""))
        await run_in_threadpool(cost_caps.release_call, rt.state, tenant, call_sid)  # slot + reservation (admit_call)
        try:
            duration = int(form.get("CallDuration") or 0)
        except ValueError:
            duration = 0
        mm = MessageMode(rt)
        if await run_in_threadpool(mm.is_call, call_sid):
            await run_in_threadpool(mm.voice_finished, tenant, call_sid, duration, now)
            return Response(status_code=204)
        await run_in_threadpool(rt.flow.finalize, tenant, call_sid, now)
        await run_in_threadpool(rt.dispatcher.on_finalize, tenant, call_sid, now)
        await run_in_threadpool(rt.flow.record_minutes, tenant, call_sid, duration, now)
        background.add_task(rt.outbound.run_due, now, tenant)
    return Response(status_code=204)


@router.post("/voice/fallback")
async def voice_fallback(request: Request) -> Response:
    """Twilio's fallback URL for this runtime: an error in the primary handler. Never raises."""
    rt = _rt(request)
    try:
        form = await request.form()
        tenant, problem = rt.resolve_tenant(str(form.get("To", "")))
        if tenant and not problem:
            rt.store.for_tenant(tenant.id).log_event("voice.fallback", {"call_sid": str(form.get("CallSid", "")),
                                                                        "error": str(form.get("ErrorCode", ""))})
    except Exception:  # noqa: BLE001 - the fallback must always answer
        log.exception("voice fallback logging failed")
    return _xml(twiml_say_hangup(FALLBACK_TEXT))
