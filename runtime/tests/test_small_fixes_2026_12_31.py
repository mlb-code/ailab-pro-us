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
