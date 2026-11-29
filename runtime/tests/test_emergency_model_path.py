"""An emergency only the model noticed, and what is said after the 911 line (live test 2026-11-29).

1. "My chest hurts." matched none of the fixed patterns; the model's own rule told the caller "Please hang up and call 911
   right now.", yet the call was saved as "Message (normal)" and the owner got no urgent alert. Now the reply the caller
   hears is read (guard.directs_to_911): an unconditional instruction to call 911 records the conversation as an emergency
   and sends the owner's urgent alert, the same as the deterministic path. Hedged sentences ("call 911 if anyone is in
   danger right now") never count.
2. After the 911 line the caller said "Okay." and heard "I'm sorry, but we're closed right now ...". Now the first short
   answer gets a fixed sentence that stays on the emergency, and a longer one goes to the model with the emergency named
   in its context instead of the after-hours wording. Both 911 modes (words / present_danger).
Scenarios 88-91 run the same flows end to end; the prompts and tools of every tenant are unchanged (nothing was added to
them), so no recorded scenario of demo-hvac or demo-realty changed.
"""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import guard
from app.conversation import EMERGENCY_SUMMARY, Engine
from app.llm import LLMClient
from app.notify.core import lead_from
from app.store import JsonStore
from app.tenants import load_record
from app.voice import summary
from sim import harness
from sim.fake_calendar import FakeCalendar

TZ = ZoneInfo("America/Chicago")
MON_10 = datetime(2026, 10, 12, 10, 0, tzinfo=TZ)      # open
SUN_NIGHT = datetime(2026, 10, 11, 22, 30, tzinfo=TZ)  # closed
CALL_NOW = "Please hang up and call 911 right now."


def say(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}


def tool(name: str, args: dict) -> dict:
    return {"content": [{"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": args}], "stop_reason": "tool_use"}


def engine(tmp_path, slug: str, script=None, **patch):
    raw = json.loads(harness.tenant_path(slug).read_text())
    for k, v in patch.items():
        raw["config"][k] = {**raw["config"].get(k, {}), **v}
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(raw))
    eng = Engine(store, LLMClient(settings, script=script, mode="mock"), FakeCalendar(), settings)
    seen: list[dict] = []
    inner = eng.llm.mock.respond
    eng.llm.mock.respond = lambda request: (seen.append(json.loads(json.dumps(request, default=str))), inner(request))[1]
    return eng, tenant, seen


def context_of(request: dict) -> str:
    return next(b["text"] for b in request["messages"][-1]["content"] if b.get("type") == "text" and b["text"].startswith("[context]"))


def kinds(res) -> list[str]:
    return [a.get("kind") for a in res.actions if a.get("type") == "alert"]


# --- the sentence -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("reply", [
    CALL_NOW,
    "I'm so sorry. Please hang up and call 911 right now.",
    "You should call 911 immediately.",
    "Don't wait, call 911 now.",
    "Don't wait and call 911 right now.",
    "Please call 911 right now if you haven't already.",
    "If you haven't already, call 911 now.",
    "I can't call 911 for you, but please hang up and call 911 now.",
    "Hang up and dial 9-1-1 now.",
    "That sounds serious. Please call nine-one-one right away.",
    "Por favor cuelgue y llame al 911 ahora.",
])
def test_an_instruction_to_call_911_counts(reply):
    assert guard.directs_to_911(reply)


@pytest.mark.parametrize("reply", [
    "Call 911 if anyone is in danger right now.",
    "I'm sorry to hear about the fire last month. Call 911 if anyone is in danger right now, otherwise I can take a message.",
    "If anyone is in danger, please hang up and call 911 now.",
    "If this is an emergency, please hang up and call 911.",
    "Should anyone be in danger, call 911.",
    "For emergencies, please call 911.",
    "In an emergency, always call 911.",
    "Unless it's an emergency, there's no need to call 911.",
    "Did you call 911?",
    "Have you called 911?",
    "You don't need to call 911 for that.",
    "You don't need to hang up and call 911.",
    "I can't call 911 for you.",
    "Our number is 713-555-0911.",
    "Si hay peligro, cuelgue y llame al 911 ahora.",
    guard.LIFE_SAFETY_TEXT + guard.SAFETY_QUESTION,
    guard.TRADE_WORDING.advice, guard.GENERAL_WORDING.advice,
    guard.EMERGENCY_SAFE_TEXT, guard.EMERGENCY_SAFE_TEXT_ES,
    "", None,
])
def test_a_hedged_or_negated_911_sentence_does_not_count(reply):
    assert not guard.directs_to_911(reply)


@pytest.mark.parametrize("text,kind", [
    ("Okay.", "ack"), ("ok", "ack"), ("Okay, thank you", "ack"), ("I'm calling now", "ack"), ("I will", "ack"), ("Yes", "ack"),
    ("I already called 911", "ack"), ("Thanks, I'm calling", "ack"), ("De acuerdo, gracias", "ack"),
    ("No", "safe"), ("No, we're fine", "safe"), ("We're all okay now", "safe"), ("Nobody", "safe"), ("Estamos bien", "safe"),
    ("No, everyone went outside, we're fine", None),
    ("No, we're all outside and fine. Can someone come check the furnace? 77005", None),
    ("Okay but can I book a haircut", None), ("I need a haircut", None), ("", None),
])
def test_the_first_answer_after_the_911_line(text, kind):
    assert guard.emergency_answer(text) == kind


def test_present_danger_also_knows_chest_pain_and_a_person_who_is_not_moving():
    for text in ("My chest hurts.", "My friend just fell down and she is not moving.", "He isn't moving", "My mom's not responding",
                 "I have a pain in my chest"):
        assert guard.present_danger(text), text
    for text in ("My dad had chest pains last year, do you offer life insurance?", "My car is not moving",
                 "The line is not moving", "the appointment isn't moving, right?"):
        assert not guard.present_danger(text), text


# --- fix 1: the conversation is an emergency ------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug,channel", [("demo-salon", "voice"), ("demo-salon", "sms"), ("demo-salon", "chat"),
                                          ("demo-hvac", "voice"), ("demo-hvac", "sms"), ("demo-realty", "voice")])
def test_the_models_911_instruction_is_recorded_and_alerted_like_the_fixed_path(tmp_path, slug, channel):
    eng, t, _ = engine(tmp_path, slug, script=[say(CALL_NOW)])
    text = "I feel dizzy and my arm went numb"
    assert guard.detect_emergency(text, t.config) is None           # the fixed patterns do not know this one
    spoken: list[str] = []
    r = eng.handle(t, channel, "+13125550170", text, "c1", MON_10, on_sentence=spoken.append if channel == "voice" else None)
    assert r.reply == CALL_NOW and r.claude_calls == 1 and (channel != "voice" or spoken == [CALL_NOW])
    assert r.outcome == "emergency" and "life_safety_model" in r.guard
    assert kinds(r) == ["urgent"] and r.actions[0]["summary"] == EMERGENCY_SUMMARY and r.actions[0]["urgency"] == "urgent"
    c = eng.find_convo(t, channel, "c1")
    assert c.urgency == "urgent" and c.outcome == "emergency" and c.meta["emergency_911"] == "model"
    # the same alert as the deterministic path, and only once per conversation
    eng2, t2, _ = engine(tmp_path / "fixed", slug)
    fixed = eng2.handle(t2, channel, "+13125550171", "There is smoke coming from the wall right now", "c2", MON_10)
    assert [(a["kind"], a["summary"], a["urgency"]) for a in fixed.actions] == [(a["kind"], a["summary"], a["urgency"]) for a in r.actions]
    eng.llm.mock.script.append(say(CALL_NOW))
    again = eng.handle(t, channel, "+13125550170", "It is getting worse and I cannot stand up", "c1", MON_10)
    assert "urgent" not in kinds(again) and again.outcome == "emergency"


def test_a_message_taken_in_the_same_turn_is_urgent_and_the_call_summary_says_so(tmp_path):
    eng, t, _ = engine(tmp_path, "demo-salon", script=[
        tool("take_message", {"summary": "Caller reports a health-related urgency.", "urgency": "normal", "name": "Dana",
                              "address": None, "job_type": None, "callback_phone": None, "contact": None}),
        say(CALL_NOW)])
    r = eng.handle(t, "voice", "+13125550172", "I feel dizzy and my arm went numb, tell Luna I can't come", "c1", MON_10)
    c = eng.find_convo(t, "voice", "c1")
    assert r.outcome == "emergency" and sorted(kinds(r)) == ["lead", "urgent"]
    assert all(a["urgency"] == "urgent" for a in r.actions)
    assert c.message["urgency"] == "urgent" and summary(c).startswith("Message (urgent)")   # was "Message (normal)"
    assert lead_from(c)["urgency"] == "urgent"


@pytest.mark.parametrize("reply", [
    "I'm sorry to hear that. Call 911 if anyone is in danger right now.",
    "I can't advise on that, but I can take a message for the team. If anyone is in danger, please call 911.",
    "I'm sorry about the fire. Would you like to book an appointment?",
])
def test_a_hedged_sentence_after_a_past_fire_is_not_an_emergency(tmp_path, reply):
    eng, t, _ = engine(tmp_path, "demo-salon", script=[say(reply)])
    r = eng.handle(t, "voice", "+13125550173", "We had a fire at our house last month", "c1", MON_10)
    c = eng.find_convo(t, "voice", "c1")
    assert r.outcome != "emergency" and kinds(r) == [] and "life_safety_model" not in r.guard
    assert c.urgency == "normal" and "emergency_911" not in c.meta and not c.awaiting_safety


def test_a_reply_the_guard_replaced_is_judged_by_what_the_caller_heard(tmp_path):
    # the model's text broke a rule (a discount) and was replaced: the 911 words the caller never heard do not count
    eng, t, _ = engine(tmp_path, "demo-salon", script=[say("Call 911 now and I'll give you a 20% discount.")])
    r = eng.handle(t, "sms", "+13125550174", "hello there", "c1", MON_10)
    assert "911" not in r.reply and r.outcome != "emergency" and kinds(r) == []


def test_the_models_own_danger_question_makes_yes_a_confirmation(tmp_path):
    eng, t, _ = engine(tmp_path, "demo-salon", script=[say(CALL_NOW + " Is anyone in danger right now?")])
    eng.handle(t, "voice", "+13125550175", "I feel dizzy and my arm went numb", "c1", MON_10)
    assert eng.find_convo(t, "voice", "c1").awaiting_safety
    r = eng.handle(t, "voice", "+13125550175", "Yes", "c1", MON_10)
    assert r.reply == guard.CONFIRMED_DANGER_TEXT and r.end and r.claude_calls == 0 and "danger_confirmed" in r.guard


# --- fix 2: what is said after the 911 line ---------------------------------------------------------------------------------

LIFE = {"words": "There is smoke coming from the wall", "present_danger": "The dryer next to me is on fire"}


@pytest.mark.parametrize("slug", ["demo-salon", "demo-hvac", "demo-realty", "demo-insurance"])
@pytest.mark.parametrize("mode", ["words", "present_danger"])
@pytest.mark.parametrize("now", [SUN_NIGHT, MON_10])
def test_okay_after_the_911_line_stays_on_the_emergency_in_both_modes(tmp_path, slug, mode, now):
    eng, t, seen = engine(tmp_path, slug, emergency={"life_safety": mode})
    first = eng.handle(t, "voice", "+13125550176", LIFE[mode], "c1", now)
    assert "life_safety" in first.guard and first.reply.endswith("Is anyone in danger right now?")
    r = eng.handle(t, "voice", "+13125550176", "Okay.", "c1", now)
    assert r.reply == guard.EMERGENCY_ACK_TEXT and r.claude_calls == 0 and not r.end and seen == []
    assert "emergency_followup:ack" in r.guard and r.outcome == "emergency"
    assert "closed" not in r.reply.lower()


def test_no_after_the_question_gets_the_safe_sentence_and_yes_still_ends_the_call(tmp_path):
    eng, t, seen = engine(tmp_path, "demo-salon")
    eng.handle(t, "voice", "+13125550177", LIFE["present_danger"], "c1", SUN_NIGHT)
    r = eng.handle(t, "voice", "+13125550177", "No, we're fine", "c1", SUN_NIGHT)
    assert r.reply == guard.EMERGENCY_SAFE_TEXT and r.claude_calls == 0 and seen == []
    eng.handle(t, "voice", "+13125550178", LIFE["present_danger"], "c2", SUN_NIGHT)
    r = eng.handle(t, "voice", "+13125550178", "Yes, please hurry", "c2", SUN_NIGHT)
    assert r.reply == guard.CONFIRMED_DANGER_TEXT and r.end


def test_after_the_fixed_sentence_the_model_is_told_about_the_emergency_and_not_to_say_closed(tmp_path):
    eng, t, seen = engine(tmp_path, "demo-salon")
    eng.handle(t, "voice", "+13125550179", LIFE["present_danger"], "c1", SUN_NIGHT)
    eng.handle(t, "voice", "+13125550179", "Okay.", "c1", SUN_NIGHT)
    eng.handle(t, "voice", "+13125550179", "Yes please, tell Luna that Dana called about the dryer", "c1", SUN_NIGHT)
    ctx = context_of(seen[0])
    assert "An emergency was reported in this conversation and the customer was told to call 911" in ctx
    assert "do not say the business is closed" in ctx and "offer to take a message" in ctx
    assert "The customer reported an urgent issue" not in ctx
    # the fixed sentence is said once: a second "okay" is an ordinary turn for the model
    n = len(seen)
    r = eng.handle(t, "voice", "+13125550179", "Okay", "c1", SUN_NIGHT)
    assert len(seen) > n and r.reply not in (guard.EMERGENCY_ACK_TEXT, guard.EMERGENCY_SAFE_TEXT)


def test_a_longer_first_answer_goes_to_the_model_with_the_emergency_context_when_closed(tmp_path):
    eng, t, seen = engine(tmp_path, "demo-salon")
    eng.handle(t, "voice", "+13125550180", LIFE["present_danger"], "c1", SUN_NIGHT)
    r = eng.handle(t, "voice", "+13125550180", "No, the fire is out now, but I need to move my appointment", "c1", SUN_NIGHT)
    assert r.claude_calls >= 1 and "An emergency was reported" in context_of(seen[0])


def test_during_opening_hours_the_models_context_is_what_it_always_was(tmp_path):
    # demo-hvac scenario 05: the answer goes to the model with the same context as before (its recording is unchanged)
    eng, t, seen = engine(tmp_path, "demo-hvac")
    eng.handle(t, "voice", "+13125550181", "There's a gas smell in my kitchen and the furnace is making noise", "c1", MON_10)
    r = eng.handle(t, "voice", "+13125550181", "No, we're all outside and fine. Can someone come check the furnace? 77005", "c1", MON_10)
    ctx = context_of(seen[0])
    assert r.claude_calls >= 1 and "The customer reported an urgent issue; the owner was alerted." in ctx
    assert "An emergency was reported" not in ctx


def test_after_the_models_911_line_okay_gets_the_fixed_sentence_too(tmp_path):
    eng, t, seen = engine(tmp_path, "demo-salon", script=[say(CALL_NOW)])
    eng.handle(t, "voice", "+13125550182", "I feel dizzy and my arm went numb", "c1", SUN_NIGHT)
    r = eng.handle(t, "voice", "+13125550182", "Okay.", "c1", SUN_NIGHT)
    assert r.reply == guard.EMERGENCY_ACK_TEXT and r.claude_calls == 0 and len(seen) == 1
    # "yes" without a danger question asked is an acknowledgement, not a confirmation
    eng.llm.mock.script.append(say(CALL_NOW))
    eng.handle(t, "voice", "+13125550183", "I feel dizzy and my arm went numb", "c2", SUN_NIGHT)
    assert eng.handle(t, "voice", "+13125550183", "Yes", "c2", SUN_NIGHT).reply == guard.EMERGENCY_ACK_TEXT


def test_spanish_callers_hear_the_follow_up_in_spanish(tmp_path):
    eng, t, _ = engine(tmp_path, "demo-hvac", voice={"languages": ["en", "es"]})
    eng.handle(t, "sms", "+13125550184", "Ayuda, huele a gas en la casa", "c1", MON_10)
    r = eng.handle(t, "sms", "+13125550184", "De acuerdo, gracias", "c1", MON_10)
    assert r.reply == guard.EMERGENCY_ACK_TEXT_ES and r.claude_calls == 0


def test_a_recording_objection_after_the_911_line_is_still_honoured(tmp_path):
    eng, t, _ = engine(tmp_path, "demo-salon")
    eng.handle(t, "voice", "+13125550185", LIFE["present_danger"], "c1", MON_10)
    r = eng.handle(t, "voice", "+13125550185", "Okay, but do not record me", "c1", MON_10)
    assert "recording_objection" in r.guard or r.reply != guard.EMERGENCY_ACK_TEXT
