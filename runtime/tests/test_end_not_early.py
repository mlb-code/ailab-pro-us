"""Live call 2026-12-31, home-services demo: the caller said "No thanks, I do not want to book anything right now. Please
just take a message for the team." and the receptionist closed the call at the first sentence; the lead said "Caller hung
up before finishing" and had no name. The end of the conversation is refused while a message was asked for and none was
taken, and after a message every account kind asks whether there is anything else (it was general accounts only)."""
from __future__ import annotations

import pytest

from app import guard
from sim import harness
from tests.test_fixes_2026_10_22 import MON_9, resp, text, tool
from tests.test_lost_confirmation import engine

ASK = "No thanks, I do not want to book anything right now. Please just take a message for the team."
EARLY = [resp(text("Understood. Thanks for calling Cool Breeze HVAC. Goodbye!"),
              tool("end_conversation", {"outcome": "no_booking"}, "t1")),
         resp(text("May I have your name?"))]


def test_a_message_request_is_not_answered_with_the_end_of_the_call(tmp_path, demo_raw):
    eng, t = engine(tmp_path, demo_raw, list(EARLY))
    heard: list[str] = []
    res = eng.handle(t, "voice", harness.CALLER, ASK, "CA1", MON_9, on_sentence=heard.append)
    assert not res.end and heard == ["Understood.", "May I have your name?"], heard   # no goodbye was spoken
    assert res.reply == "Understood. May I have your name?"


def test_the_same_on_a_text_channel(tmp_path, demo_raw):
    eng, t = engine(tmp_path, demo_raw, list(EARLY))
    res = eng.handle(t, "sms", harness.CALLER, ASK, "S1", MON_9)
    assert not res.end and "Goodbye" not in res.reply and res.reply.endswith("May I have your name?"), res.reply


def test_the_end_is_refused_once_only(tmp_path, demo_raw):
    """The model insists: the second end_conversation goes through (the caller is never held in a loop)."""
    script = [EARLY[0], resp(text("Goodbye!"), tool("end_conversation", {"outcome": "no_booking"}, "t2")), resp()]
    eng, t = engine(tmp_path, demo_raw, script)
    res = eng.handle(t, "voice", harness.CALLER, ASK, "CA2", MON_9, on_sentence=lambda s: None)
    assert res.end


@pytest.mark.parametrize("said", ["No thanks, that's all. Goodbye.", "I don't want to leave a message, bye.",
                                  "No, never mind the message. Thanks."])
def test_a_caller_who_is_done_is_let_go_at_once(tmp_path, demo_raw, said):
    eng, t = engine(tmp_path, demo_raw, [resp(text("Thanks for calling. Goodbye!"),
                                              tool("end_conversation", {"outcome": "no_booking"}, "t1")), resp()])
    res = eng.handle(t, "voice", harness.CALLER, said, "CA3", MON_9, on_sentence=lambda s: None)
    assert res.end and "Goodbye" in res.reply


@pytest.mark.parametrize("said,want", [
    (ASK, True), ("Can someone call me back?", True), ("Please have someone call me back tomorrow.", True),
    ("Just leave a message for the owner please", True), ("Can you get the team to call me?", True),
    ("¿Me puede tomar un mensaje?", True), ("Prefiero que me llamen mañana.", True),
    ("I don't want to leave a message.", False), ("No quiero dejar un mensaje, gracias.", False), ("No need to take a message.", False), ("That's all, thanks.", False),
    ("Did you get my message yesterday?", False), ("I left a message last week and nobody called.", False),
])
def test_what_counts_as_asking_for_a_message(said, want):
    assert guard.asks_for_message(said) is want


def test_after_a_message_home_services_asks_whether_there_is_anything_else(tmp_path, demo_raw):
    """It was a general-account rule: now the message and the goodbye are not one turn for any account kind."""
    script = [resp(text("I passed your message to the team, Dana."),
                   tool("take_message", {"summary": "AC broken", "urgency": "normal", "name": "Dana", "address": None,
                                         "job_type": None})),
              resp(text("Goodbye, Dana!"), tool("end_conversation", {"outcome": "message"}, "t2")),
              resp(text("Goodbye, Dana!"), tool("end_conversation", {"outcome": "message"}, "t3")), resp()]
    eng, t = engine(tmp_path, demo_raw, script)
    heard: list[str] = []
    res = eng.handle(t, "voice", harness.CALLER, "just take a message, it's Dana, my AC is broken", "CA4", MON_9, on_sentence=heard.append)
    assert not res.end and heard == ["I passed your message to the team, Dana.", guard.ANYTHING_ELSE]
    heard.clear()
    res = eng.handle(t, "voice", harness.CALLER, "No, that's all.", "CA4", MON_9, on_sentence=heard.append)
    assert res.end and heard == ["Goodbye, Dana!"]   # the caller who is done hears one goodbye and the call ends


def test_a_booking_is_not_made_longer(tmp_path, demo_raw):
    from tests.test_lost_confirmation import BYE, CONFIRM, booking_script, first_slot
    eng, t = engine(tmp_path, demo_raw, [])
    eng.llm.mock.script = booking_script(first_slot(t))
    res = eng.handle(t, "sms", harness.CALLER, "Monday morning works, Dana, 12 Oak St 77002", "S5", MON_9)
    assert res.end and res.reply.startswith(f"{CONFIRM} {BYE}") and guard.ANYTHING_ELSE not in res.reply


def test_the_name_note_for_an_account_that_books(demo_raw):
    asked = [{"who": "assistant", "text": "May I have your name?"}, {"who": "customer", "text": "why"},
             {"who": "assistant", "text": "Could I get your name, please?"}]
    assert guard.name_asked_note(asked, "no", booking=True) == guard.NAME_ASKED_NOTE_BOOKING
    assert guard.name_asked_note(asked, "no") == guard.NAME_ASKED_NOTE
    assert guard.name_asked_note(asked[:1], "Dana", booking=True) == ""
