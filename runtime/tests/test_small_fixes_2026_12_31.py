"""Small fixes after the launch review (2026-12-31): each test names its item."""
from __future__ import annotations

import pytest

from app import guard
from app.speech import Speaker


# --- 2: only a real question to the caller counts as asking for the name ------------------------------------------------
@pytest.mark.parametrize("line, asks", [
    ("May I ask who's calling?", True), ("Who is calling, please?", True), ("Who am I speaking with?", True),
    ("¿Con quién hablo?", True), ("¿Cómo se llama?", True), ("May I have your name?", True),
    ("I'll let the team know who's calling.", False), ("The team will see who is calling on the alert.", False),
    ("I'll tell them who's calling and why.", False), ("They can see who I am speaking with.", False),
    ("Le digo al equipo con quién hablo.", False), ("Así es cómo se llama el servicio.", False),
])
def test_name_question(line, asks):
    assert guard.asks_name(line) is asks


def test_statements_do_not_use_up_the_two_name_questions():
    t = [{"who": "assistant", "text": "I'll let the team know who's calling."},
         {"who": "assistant", "text": "The owner will see who is calling."},
         {"who": "assistant", "text": "May I have your name?"}]
    assert guard.name_questions(t) == 1 and guard.name_asked_note(t, "sure") == ""


# --- 3: goodbye --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("line, bye", [
    ("Thanks for calling Tuesday.", False), ("Thanks for calling Monday, we were closed.", False),
    ("Thanks for calling Today.", False), ("Gracias por llamar Lunes.", False),
    ("Thanks for calling, Eden.", True), ("Thanks for calling Language Services.", True), ("Goodbye, April!", True),
    ("Goodbye!", True), ("Take care and have a great day.", True), ("Hasta luego, María.", True),
])
def test_a_day_is_not_a_name_in_a_goodbye(line, bye):
    assert guard.says_goodbye(line) is bye


class Ok:
    violations: list = []

    def __init__(self, text):
        self.text = text


def speaker(heard):
    return Speaker(Ok, heard.append, hold=guard.says_goodbye, urgent=guard.safety_talk)


def test_a_reply_that_opens_with_thanks_for_calling_is_not_held_back():
    heard: list[str] = []
    s = speaker(heard)
    s.feed("Thanks for calling! Our hours are 9 to 5 on weekdays. ")
    assert heard == ["Thanks for calling!", "Our hours are 9 to 5 on weekdays."]   # spoken while the reply still streams


def test_a_closing_goodbye_still_waits_for_the_tools():
    heard: list[str] = []
    s = speaker(heard)
    s.feed("The team has your message. Thanks for calling, Dana. Goodbye! ")
    s.end_response("tool_use")
    assert heard == ["The team has your message."]          # the goodbye and what follows it wait
    s.release(drop=guard.says_goodbye)
    assert heard == ["The team has your message."]
    heard2: list[str] = []
    s2 = speaker(heard2)
    s2.feed("Goodbye! ")                                       # a reply that is only a goodbye waits too
    s2.end_response("tool_use")
    assert heard2 == []
    s2.release()
    assert heard2 == ["Goodbye!"]


# --- 5: initials are not a spelled name ------------------------------------------------------------------------------------
@pytest.mark.parametrize("given, saved", [
    ("J. R. R. Tolkien", "J. R. R. Tolkien"), ("J R R Tolkien", "J R R Tolkien"), ("A B C Plumbing", "A B C Plumbing"),
    ("S T S T", "Stst"), ("Dana L E E", "Dana Lee"), ("L E E", "Lee"), ("M A R Y Ann Smith", "Mary Ann Smith"),
    ("S. T. S. T.", "Stst"), ("J R Smith", "J R Smith"),
])
def test_three_initials_before_a_surname_stay_initials(given, saved):
    assert guard.join_spelled(given) == saved


# --- 4: advice to go to the ER or urgent care is a safety turn: no "anything else?" after it -----------------------------
@pytest.mark.parametrize("line, safety", [
    ("Please go to the ER or an urgent care clinic now.", True), ("Go to urgent care today.", True),
    ("Please go to the nearest hospital.", True), ("Vaya a urgencias ahora.", True), ("Please call 911.", True),
    ("Her appointment is at ten.", False), ("We offer water heater repair.", False), ("Is the heater working?", False),
])
def test_er_and_urgent_care_are_safety_talk(line, safety):
    assert guard.safety_talk(line) is safety


def test_no_anything_else_after_er_advice(tmp_path, demo_raw):
    from sim import harness
    from tests.test_fixes_2026_10_22 import MON_9, resp, text, tool
    from tests.test_lost_confirmation import engine
    advice = "If she is getting worse, please go to the ER or urgent care now."
    script = [resp(text(f"I passed your message to the team. {advice}"),
                   tool("take_message", {"summary": "Caller asks for a call back", "urgency": "normal",
                                         "name": "Dana", "address": None, "job_type": None})),
              resp(text("Take care, Dana."), tool("end_conversation", {"outcome": "message"}, "t2")), resp()]
    eng, t = engine(tmp_path, demo_raw, script)
    heard: list[str] = []
    res = eng.handle(t, "voice", harness.CALLER, "please take a message for the team, it's Dana", "CA7", MON_9,
                     on_sentence=heard.append)
    assert res.end and guard.ANYTHING_ELSE not in res.reply and advice in res.reply, res.reply


# --- 9: no <Say> voice is written out in message mode, safe mode or the forwarding check ---------------------------------
def test_the_three_say_places_use_the_voice_selection():
    import pathlib
    from app import forwarding_probe, message_mode, voice_safe, voices
    for mod in (forwarding_probe, message_mode, voice_safe):
        assert "Polly." not in pathlib.Path(mod.__file__).read_text(), mod.__name__
    assert message_mode.VOICE == voice_safe.SAFE_VOICE == voices.LEGACY_DEFAULT == "Polly.Joanna-Neural"   # as before


@pytest.mark.parametrize("key, voice", [(None, "Polly.Joanna-Neural"), ("jessica", "Polly.Joanna-Neural"),
                                        ("eric", "Polly.Matthew-Neural")])
def test_message_mode_speaks_in_the_voice_that_matches_the_owners_choice(tmp_path, demo_raw, key, voice):
    import xml.etree.ElementTree as ET
    from app import plans
    from app.tenants import load_record
    from sim import harness
    from test_firstring_plans import FIXTURE, with_plan
    plans.set_catalog(FIXTURE, {"trial_minutes": 100})
    try:
        raw = with_plan(demo_raw, status="canceled", service="message_only", service_reason="canceled")
        if key:
            raw["config"]["voice"]["voice_key"] = key
        s = harness.build(tmp_path)
        rec = s.store.upsert_tenant(load_record(raw))
        _, first = s.twilio.start_call(rec.twilio_number, harness.CALLER)
    finally:
        plans.set_catalog(None)
    assert "can't take your call live" in first.text
    says = ET.fromstring(first.text).iter("Say")
    assert [x.get("voice") for x in says] == [voice]
