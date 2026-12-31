"""Findings from a tester's two calls to a general, English-only tutoring account with booking off and no FAQ
(2026-12-30), through the prompts and the conversation engine.
"""
from __future__ import annotations

import json

import pytest

from app import brain, guard
from app.conversation import REPROMPT_TEXT, reprompt_for
from app.tenants import load_file
from sim import harness

from test_tester_call_fixes import CALLER, MON_10, engine, said, tool  # noqa: F401  (shared helpers)

TUTOR = {"business__name": "Language Services", "business__trade": "language tutoring", "faq": [],
         "booking__enabled": False, "booking__job_types": ["Spanish lessons", "French lessons"],
         "pricing": {"mode": "none", "items": []}}
ALL = sorted(p.stem for p in harness.tenant_path("demo-hvac").parent.glob("*.json")) + \
      sorted(p.stem for p in harness.tenant_path("demo-salon").parent.glob("*.json"))


# --- A: "English only" is the assistant's own language, not what the business offers -------------------------------------
@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("slug", sorted(set(ALL)))
def test_the_language_line_is_about_the_assistant_on_every_account(slug, channel):
    cfg = load_file(harness.tenant_path(slug)).config
    prompt = brain.system_prompt(cfg, channel)
    assert "Languages:" not in prompt
    spoken = ("English or Spanish (reply in the caller's language)" if "es" in cfg.voice.languages else "English only")
    assert (f"You speak: {spoken}. This is the language you speak on this call; it says nothing about what the "
            "business offers\n") in prompt


def test_a_tutoring_account_that_teaches_languages_is_not_told_it_offers_english_only(tmp_path):
    _eng, t = engine(tmp_path, "demo-salon", **TUTOR)
    for channel in ("voice", "sms", "chat"):
        prompt = brain.system_prompt(t.config, channel)
        assert "Services callers ask about: Spanish lessons, French lessons" in prompt
        assert "You speak: English only. This is the language you speak on this call" in prompt


# --- 1a: the call-back offer is made once ------------------------------------------------------------------------------------
@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_the_call_back_offer_is_made_once_and_later_questions_are_added_to_the_message(tmp_path, channel):
    _eng, t = engine(tmp_path, "demo-salon", **TUTOR)
    prompt = brain.system_prompt(t.config, channel)
    assert ("Make this offer once in a conversation. For a later question you cannot answer, do not offer again: if "
            'they agreed, say "I\'ll add that question to the message for the team."; if they said no, just say you do '
            "not have that information.") in prompt
    assert "FAQ (answer only from these" in prompt and "\n(none)\n" in prompt     # this account has no prepared answers


@pytest.mark.parametrize("slug", ["demo-hvac", "demo-realty"])
def test_home_services_and_real_estate_have_no_call_back_rule_as_before(slug):
    cfg = load_file(harness.tenant_path(slug)).config
    for channel in ("voice", "sms", "chat"):
        assert "Make this offer once" not in brain.system_prompt(cfg, channel)


# --- 3 + 6: the name is asked at most twice; a caller who declines or leaves is let go -------------------------------------
NAME_TWICE = ("- Ask for the name at most twice in a conversation. If the customer says no, does not give it or changes "
              "the subject, never ask again: when you take the message, call take_message with name null.")
LEAVING = ("- If the customer does not want to leave a message, or says they are leaving or hanging up, do not take or "
           "announce a message: say a short goodbye and call end_conversation.")


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("booking", [False, True])
def test_the_general_prompts_carry_the_two_rules(tmp_path, channel, booking):
    _eng, t = engine(tmp_path, "demo-salon", **{**TUTOR, "booking__enabled": booking})
    prompt = brain.system_prompt(t.config, channel)
    assert NAME_TWICE in prompt and LEAVING in prompt


@pytest.mark.parametrize("line, asks", [
    ("May I have your name?", True), ("Can I get your name, please?", True), ("What's your name?", True),
    ("And your first name?", True), ("I still need your name, please.", True), ("Who am I speaking with?", True),
    ("Your name, please.", True), ("¿Me puede dar su nombre?", True), ("¿Cómo se llama?", True),
    ("Thanks, Dana. Is this number the best one to call back?", False), ("How can I help?", False),
    ("I have your name as Dana Lee.", False), ("What name should I give the team?", True),
    ("Can I get a name for the message?", True), ("Could you spell your last name for me?", True),
    ("¿Su nombre, por favor?", True), ("¿Con quién hablo?", True),
    # a question that only mentions a name is not a question for the caller's own name (review 2026-12-31)
    ("What is the name of the course you asked about?", False), ("What's the business name on the policy?", False),
    ("Is the appointment under another name?", False), ("I have your name as Dana, is this number the best one?", False),
    ("Can I get the name of the business?", False), ("¿Cuál es el nombre del negocio?", False),
    ("¿Cómo se llama el curso?", False), ("What's the name on the policy?", False),
    # the usual ways of asking again are counted, or the cap of two would not engage (review 2026-12-31, round 2)
    ("Can I have your first and last name?", True), ("I didn't catch your name, could you repeat it?", True),
    ("Sorry, what was the name again?", True), ("And the name?", True), ("And your name is?", True),
    ("May I ask who's calling?", True), ("¿Cómo te llamas?", True), ("¿Me dice su nombre completo, por favor?", True),
    ("¿A nombre de quién dejo el mensaje?", True),
])
def test_what_counts_as_asking_for_the_name(line, asks):
    assert guard.asks_name(line) is asks


def spy_on(eng) -> list[str]:
    seen: list[str] = []
    respond = eng.llm.mock.respond

    def spy(request):
        seen.append(request["messages"][-1]["content"][0]["text"])
        return respond(request)
    eng.llm.mock.respond = spy
    return seen


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_after_two_name_questions_the_model_is_told_not_to_ask_again(tmp_path, channel):
    eng, t = engine(tmp_path, "demo-salon", [said("Sure. May I have your name?"), said("Can I get your name, please?"),
                                             said("Okay. What can I pass on to the team?"), tool("take_message", {
                                                 "name": None, "summary": "Asked about Spanish lessons.", "urgency": "normal",
                                                 "address": None, "job_type": None, "callback_phone": None, "contact": None}),
                                             said("The team has your message.")], **TUTOR)
    seen = spy_on(eng)
    eng.handle(t, channel, CALLER, "I'd like to know about Spanish lessons", "c1", MON_10)
    assert guard.NAME_ASKED_NOTE not in seen[-1]
    eng.handle(t, channel, CALLER, "How much is a lesson?", "c1", MON_10)        # changed the subject: asked a second time
    assert guard.NAME_ASKED_NOTE not in seen[-1]
    eng.handle(t, channel, CALLER, "No", "c1", MON_10)
    assert guard.NAME_ASKED_NOTE in seen[-1]                                     # the third turn: told not to ask again
    r = eng.handle(t, channel, CALLER, "Just tell them I called about Spanish lessons", "c1", MON_10)
    assert guard.NAME_ASKED_NOTE in seen[-1]
    assert r.outcome == "message" and [a for a in r.actions if a.get("kind") == "lead"]   # a message with no name goes out
    assert "name" not in eng.convo(t, channel, CALLER, "c1").collected


def test_the_note_stops_once_the_name_is_known(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [said("May I have your name?"), said("Sorry, what is your name?"),
                                             tool("take_message", {"name": "Dana Lee", "summary": "Spanish lessons.",
                                                                   "urgency": "normal", "address": None, "job_type": None,
                                                                   "callback_phone": None, "contact": None}),
                                             said("Thanks, Dana. The team has your message."), said("You're welcome.")],
                    **TUTOR)
    seen = spy_on(eng)
    for text in ("Spanish lessons please", "Hm?", "Dana Lee"):
        eng.handle(t, "voice", CALLER, text, "c1", MON_10)
    assert any(guard.NAME_ASKED_NOTE in x for x in seen)      # the third turn was told
    before = len(seen)
    eng.handle(t, "voice", CALLER, "Thanks", "c1", MON_10)
    assert len(seen) > before and not any(guard.NAME_ASKED_NOTE in x for x in seen[before:])


def test_a_silence_does_not_ask_for_the_name_a_third_time():
    once = [{"who": "assistant", "text": "Sure. May I have your name?"}]
    assert reprompt_for(once) == "Sorry, I didn't catch that. May I have your name?"
    twice = [*once, {"who": "customer", "text": "How much is it?"}, {"who": "assistant", "text": "Can I get your name, please?"}]
    assert reprompt_for(twice) == REPROMPT_TEXT == "Sorry, I didn't catch that. Could you say that again?"
    other = [*twice, {"who": "customer", "text": "No"}, {"who": "assistant", "text": "Okay. What should I tell the team?"}]
    assert reprompt_for(other) == "Sorry, I didn't catch that. What should I tell the team?"


def test_a_silence_after_the_second_name_question_through_the_engine(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [said("Sure. May I have your name?"), said("May I have your name?")], **TUTOR)
    eng.handle(t, "voice", CALLER, "Spanish lessons", "c1", MON_10)
    assert eng.handle(t, "voice", CALLER, "", "c1", MON_10).reply == "Sorry, I didn't catch that. May I have your name?"
    eng.handle(t, "voice", CALLER, "what?", "c1", MON_10)
    assert eng.handle(t, "voice", CALLER, "", "c1", MON_10).reply == REPROMPT_TEXT


@pytest.mark.parametrize("slug", ["demo-hvac", "demo-realty"])
def test_home_services_and_real_estate_never_get_the_note(tmp_path, slug):
    """Their booking needs the name (book_slot requires it): the "do not ask again" note is for general accounts only."""
    eng, t = engine(tmp_path, slug, [said("Sure. May I have your name?"), said("Can I get your name, please?"),
                                     said("Sorry, what is your name?"), said("May I have your name?")])
    assert not guard.is_general(t.config)
    seen = spy_on(eng)
    for text in ("I need someone to come out", "How much is it?", "No", "Why do you need it?"):
        eng.handle(t, "voice", CALLER, text, "c1", MON_10)
    assert len(seen) == 4 and not any(guard.NAME_ASKED_NOTE in x for x in seen)
    # and a silence repeats their open question like any other, also the third time
    assert eng.handle(t, "voice", CALLER, "", "c1", MON_10).reply == "Sorry, I didn't catch that. May I have your name?"


def test_a_question_that_only_mentions_a_name_is_not_counted(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [said("What's the business name on the policy?"), said("Is the appointment under another name?"),
                                             said("I have your name as Dana, is this number the best one?"), said("Okay.")], **TUTOR)
    seen = spy_on(eng)
    for text in ("I have a question about my policy", "Acme", "Not sure", "Yes"):
        eng.handle(t, "voice", CALLER, text, "c1", MON_10)
    assert len(seen) == 4 and not any(guard.NAME_ASKED_NOTE in x for x in seen)
    assert guard.name_questions(eng.convo(t, "voice", CALLER, "c1").transcript) == 0


@pytest.mark.parametrize("answer, told", [("No", True), ("No.", True), ("I'd rather not", True), ("nope", True),
                                          ("Dana", False), ("What are your hours?", False)])
def test_a_no_to_the_first_name_question_is_enough(tmp_path, answer, told):
    eng, t = engine(tmp_path, "demo-salon", [said("Sure. May I have your name?"), said("Okay.")], **TUTOR)
    seen = spy_on(eng)
    eng.handle(t, "voice", CALLER, "Spanish lessons", "c1", MON_10)
    eng.handle(t, "voice", CALLER, answer, "c1", MON_10)
    assert (guard.NAME_ASKED_NOTE in seen[-1]) is told


# --- 4: a call-back number that is not a full number ("333999000") ------------------------------------------------------------
def msg(callback, name="Dana Lee"):
    return tool("take_message", {"name": name, "summary": "Asked about Spanish lessons.", "urgency": "normal",
                                 "address": None, "job_type": None, "callback_phone": callback, "contact": None})


def tool_results(eng) -> list[dict]:
    got: list[dict] = []
    respond = eng.llm.mock.respond

    def spy(request):
        for block in request["messages"][-1]["content"]:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                got.append(json.loads(block["content"]))
        return respond(request)
    eng.llm.mock.respond = spy
    return got


def leads(actions) -> list[dict]:
    return [a for a in actions if a.get("type") == "alert" and a.get("kind") == "lead"]


def test_nine_digits_are_refused_once_and_the_caller_is_asked_for_the_full_number(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [msg("333999000"), said("Could you give me the full 10-digit number?"),
                                             msg("312-555-0142"), said("Thanks, the team has your message.")], **TUTOR)
    got = tool_results(eng)
    r = eng.handle(t, "voice", CALLER, "Please call me back on 333999000", "c1", MON_10)
    assert got == [{"ok": False, "reason": "incomplete_callback_number", "note": guard.CALLBACK_NUMBER_ASK_NOTE}]
    assert r.reply.endswith("Could you give me the full 10-digit number?") and not leads(r.actions)   # nothing sent yet
    r = eng.handle(t, "voice", CALLER, "312 555 0142", "c1", MON_10)
    assert got[-1] == {"ok": True}
    [lead] = leads(r.actions)
    assert lead["summary"] == "Asked about Spanish lessons. Call back on +13125550142." and lead["contact"] == CALLER
    c = eng.convo(t, "voice", CALLER, "c1")
    assert c.message["callback_phone"] == "+13125550142" and "callback_hold" not in c.meta
    assert not eng.release_held(t, c)                                                           # nothing left waiting


def test_the_second_incomplete_number_is_saved_with_a_line_for_the_owner(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [msg("333999000"), said("Could you give me the full 10-digit number?"),
                                             msg("333999000"), said("The team has your message.")], **TUTOR)
    got = tool_results(eng)
    eng.handle(t, "voice", CALLER, "Call me back on 333999000", "c1", MON_10)
    r = eng.handle(t, "voice", CALLER, "333999000", "c1", MON_10)
    assert got[-1] == {"ok": True, "note": guard.CALLBACK_NUMBER_SAVED_NOTE}
    [lead] = leads(r.actions)
    assert lead["summary"] == "Asked about Spanish lessons. Caller gave an incomplete number: 333999000."
    assert lead["contact"] == CALLER and "callback_phone" not in eng.convo(t, "voice", CALLER, "c1").message


@pytest.mark.parametrize("how", ["hang_up", "finalize_path", "silence"])
def test_the_message_is_not_lost_when_the_call_ends_after_the_first_refusal(tmp_path, how):
    eng, t = engine(tmp_path, "demo-salon", [msg("333999000"), said("Could you give me the full 10-digit number?")], **TUTOR)
    r = eng.handle(t, "voice", CALLER, "Call me back on 333999000", "c1", MON_10)
    c = eng.convo(t, "voice", CALLER, "c1")
    assert not leads(r.actions) and c.outcome == "message" and c.meta["callback_hold"] == "333999000"
    if how == "hang_up":
        actions = eng.close(t, c, "message", None, "")
    elif how == "finalize_path":
        actions = eng.release_held(t, c)
    else:
        actions = []
        for _ in range(4):
            actions += eng.handle(t, "voice", CALLER, "", "c1", MON_10).actions
    [lead] = leads(actions)
    assert lead["summary"] == "Asked about Spanish lessons. Caller gave an incomplete number: 333999000."
    c = eng.convo(t, "voice", CALLER, "c1")
    assert lead["contact"] == CALLER and c.collected["name"] == "Dana Lee" and "callback_hold" not in c.meta
    assert not leads(eng.release_held(t, c))                                                    # once


@pytest.mark.parametrize("channel", ["sms", "chat"])
def test_by_text_the_message_goes_out_at_once_with_the_line(tmp_path, channel):
    eng, t = engine(tmp_path, "demo-salon", [msg("333999000"), said("The team has your message.")], **TUTOR)
    got = tool_results(eng)
    r = eng.handle(t, channel, CALLER, "Call me back on 333999000", "c1", MON_10)
    assert got == [{"ok": True, "note": guard.CALLBACK_NUMBER_SAVED_NOTE}]
    assert leads(r.actions)[0]["summary"] == "Asked about Spanish lessons. Caller gave an incomplete number: 333999000."


@pytest.mark.parametrize("given, digits", [("333999000", "333999000"), ("333-999-000", "333999000"), ("555 0142", "5550142"),
                                           ("0125550142", "0125550142"), ("[SSN removed]", ""), ("3125550142", None),
                                           ("+1 (312) 555-0142", None), ("", None), (None, None), ("my cell", None)])
def test_what_is_an_incomplete_number(given, digits):
    assert guard.incomplete_number(given) == digits


def test_the_owner_line_is_not_masked_as_a_card_or_social_security_number():
    for digits in ("333999000", "5550142", "33399900012", "312555014"):
        line = "Asked about Spanish lessons. " + guard.incomplete_number_line(digits)
        assert guard.scrub_sensitive(line) == line and guard.scrub_sensitive(line, context=True) == line
        assert guard.scrub_sensitive_deep({"summary": line, "callback_phone": digits}) == {"summary": line, "callback_phone": digits}
    assert guard.incomplete_number_line("") == "Caller gave an incomplete number."


def test_a_full_number_and_no_number_are_as_before(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [msg("312-555-0142"), said("Done."), msg(None), said("Done.")], **TUTOR)
    got = tool_results(eng)
    r = eng.handle(t, "voice", CALLER, "Call me on 312-555-0142", "c1", MON_10)
    assert got == [{"ok": True}] and leads(r.actions)[0]["summary"].endswith("Call back on +13125550142.")
    r = eng.handle(t, "voice", "+13125550199", "Just a message", "c2", MON_10)
    assert got[-1] == {"ok": True} and leads(r.actions)[0]["summary"] == "Asked about Spanish lessons."


def test_home_services_ignore_the_field_as_before(tmp_path):
    eng, t = engine(tmp_path, "demo-hvac", [msg("333999000"), said("Done.")])
    got = tool_results(eng)
    r = eng.handle(t, "voice", CALLER, "Take a message", "c1", MON_10)
    assert got == [{"ok": True}] and "incomplete" not in leads(r.actions)[0]["summary"]


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_the_prompt_says_a_number_has_ten_digits_and_is_read_back(tmp_path, channel):
    _eng, t = engine(tmp_path, "demo-salon", **TUTOR)
    assert ("- A different number to call back: a US phone number has 10 digits. Read it back digit by digit before you "
            "save it; if it is not 10 digits, ask for the full number.") in brain.system_prompt(t.config, channel)


# --- 7: a spelled-out name is saved as one word -------------------------------------------------------------------------------
@pytest.mark.parametrize("given, saved", [
    ("S T S T", "Stst"), ("s t s t", "Stst"), ("S-T-S-T", "Stst"), ("S. T. S. T.", "Stst"), ("Dana L E E", "Dana Lee"),
    ("D A N A  L E E", "Danalee"), ("M A R Y Ann Smith", "Mary Ann Smith"),
    ("Dana Lee", "Dana Lee"), ("J R Smith", "J R Smith"), ("J. R. Smith", "J. R. Smith"), ("Mary J Blige", "Mary J Blige"),
    ("O'Neil", "O'Neil"), ("Jean-Luc Picard", "Jean-Luc Picard"), ("", ""), (None, ""),
])
def test_join_spelled(given, saved):
    assert guard.join_spelled(given) == saved


def test_the_spelled_name_from_the_call_is_saved_and_alerted_as_one_word(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [msg(None, name="S T S T"), said("Thanks, the team has your message.")], **TUTOR)
    r = eng.handle(t, "voice", CALLER, "It's S T S T", "c1", MON_10)
    c = eng.convo(t, "voice", CALLER, "c1")
    assert c.collected["name"] == "Stst" and c.message["name"] == "Stst" and leads(r.actions)


def test_a_spelled_name_in_a_booking_is_one_word_too(tmp_path):
    from test_tester_call_fixes import book_first_slot  # noqa: F401
    eng, t = engine(tmp_path, "demo-salon", **{"business__name": "Bluebell Flowers", "faq": [],
                                                 "booking__job_types": ["Bouquet pickup"]})
    r = eng.handle(t, "sms", CALLER, "I'd like to book a bouquet pickup", "c1", MON_10)
    slot_id = next(iter(eng.convo(t, "sms", CALLER, "c1").offered))
    eng.llm.mock.script.append(tool("book_slot", {"slot_id": slot_id, "name": "D A N A Lee", "phone": None, "address": None,
                                                  "job_type": "Bouquet pickup", "urgency": "normal", "notes": None}))
    eng.llm.mock.script.append(said("You're booked."))
    eng.handle(t, "sms", CALLER, "the first one, D A N A Lee", "c1", MON_10)
    c = eng.convo(t, "sms", CALLER, "c1")
    assert c.booking and c.collected["name"] == "Dana Lee", (r.reply, c.booking)


# --- 8: the call is not rushed to an end (tester's report and the "Eden" call) ------------------------------------------------
VAGUE = ('If the request is vague ("I\'m looking for lessons"), first ask one short question about what exactly they '
         "need, so the message is useful to the team.")
AFTER = ('In that same reply ask once: "Is there anything else I can help with?" and do not say goodbye yet. If they ask '
         "something else, answer it, or call take_message again with the updated summary. Call end_conversation only "
         "after they say no or goodbye.")
END = {"content": [{"type": "tool_use", "id": "toolu_test_end", "name": "end_conversation", "input": {}}], "stop_reason": "tool_use"}


def eden(summary="Looking for tutoring lessons."):
    return tool("take_message", {"name": "Eden", "summary": summary, "urgency": "normal", "address": None,
                                 "job_type": None, "callback_phone": None, "contact": None})


def end_with(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}, END["content"][0]], "stop_reason": "tool_use"}


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("booking", [False, True])
def test_the_general_prompts_ask_about_a_vague_request_and_ask_anything_else_before_goodbye(tmp_path, channel, booking):
    _eng, t = engine(tmp_path, "demo-salon", **{**TUTOR, "booking__enabled": booking})
    prompt = brain.system_prompt(t.config, channel)
    assert VAGUE in prompt and AFTER in prompt
    if not booking:
        assert "Then end_conversation." not in prompt and "Then call end_conversation." not in prompt


def test_the_eden_call_is_not_ended_in_the_reply_that_takes_the_message(tmp_path):
    """The model does what it did on the live call (message, goodbye and end in one go): the end is refused once, the
    caller is asked whether there is anything else, and her next question is handled."""
    eng, t = engine(tmp_path, "demo-salon", [
        said("Happy to help with tutoring lessons. May I have your name?"),
        said("Thanks, Eden. Is this phone number the best one to call you back on?"),
        eden(), end_with("The team has your message, Eden, and will get back to you. Goodbye!"),
        eden("Looking for tutoring lessons. Also asks whether lessons can be on weekends."),
        said("I'll add that question to the message for the team. Is there anything else I can help with?"),
        end_with("You're welcome, Eden. Goodbye!"), said(""),
    ], **TUTOR)
    got = tool_results(eng)
    eng.handle(t, "voice", CALLER, "I'm looking for tutoring lessons.", "c1", MON_10)
    eng.handle(t, "voice", CALLER, "Eden.", "c1", MON_10)
    r = eng.handle(t, "voice", CALLER, "Yeah.", "c1", MON_10)
    # the refusal closes the turn in code (review 2026-12-31): the model is not called again and no goodbye is said
    assert r.reply == "One moment. The team has your message, Eden, and will get back to you. Is there anything else I can help with?"
    assert not r.end and leads(r.actions) and got == [{"ok": True}]
    c = eng.convo(t, "voice", CALLER, "c1")
    assert json.loads(c.messages[-2]["content"][0]["content"]) == {"ok": False, "reason": "ask_anything_else",
                                                                   "note": guard.ANYTHING_ELSE_NOTE}
    assert c.messages[-1] == {"role": "assistant", "content": [{"type": "text", "text": guard.ANYTHING_ELSE}]}
    assert not c.ended and c.message["summary"] == "Looking for tutoring lessons."
    r = eng.handle(t, "voice", CALLER, "Yes, do you have lessons on weekends?", "c1", MON_10)   # her other question
    assert not r.end and "add that question to the message" in r.reply
    assert eng.convo(t, "voice", CALLER, "c1").message["summary"].endswith("can be on weekends.")
    r = eng.handle(t, "voice", CALLER, "No, that's all. Thank you.", "c1", MON_10)
    assert r.end and got[-1] == {"ok": True} and eng.convo(t, "voice", CALLER, "c1").meta["closed_by_assistant"]


BYE = "The team has your message, Eden. Goodbye!"


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_a_refused_end_says_no_goodbye_and_an_insisting_model_cannot_break_the_turn(tmp_path, channel):
    """Review 2026-12-31: the caller heard "...Goodbye! Is there anything else I can help with?", and a model that called
    end_conversation three times in one turn got "Sorry, I'm having trouble on my end". After the one refusal the code
    closes the turn itself: the question, no goodbye, no further model call."""
    eng, t = engine(tmp_path, "demo-salon", [eden(), end_with(BYE), end_with("Goodbye, Eden!"), end_with("Goodbye!"),
                                             end_with("Bye!")], **TUTOR)
    heard: list[str] = []
    r = eng.handle(t, channel, CALLER, "Tell them Eden is looking for tutoring lessons", "c1", MON_10,
                   **({"on_sentence": heard.append} if channel == "voice" else {}))
    said_ = ["The team has your message, Eden.", "Is there anything else I can help with?"]
    if channel == "voice":
        said_.insert(0, "One moment.")                                      # the fixed filler while the message is stored
    assert r.reply == " ".join(said_)
    assert not r.end and "settled:anything_else" in r.guard and not any(n.startswith("fallback") for n in r.guard)
    assert r.claude_calls == 2 and len(eng.llm.mock.script) == 3            # the insisting answers were never asked for
    if channel == "voice":
        assert heard == said_
    c = eng.convo(t, channel, CALLER, "c1")
    assert not c.ended and "settle" not in c.meta and "goodbye" not in " ".join(x["text"] for x in c.transcript).lower()


def test_message_and_end_in_one_response_on_a_call(tmp_path):
    both = {"content": [{"type": "text", "text": "Got it, Eden. Thanks for calling. Goodbye!"}, eden()["content"][-1],
                        END["content"][0]], "stop_reason": "tool_use"}
    eng, t = engine(tmp_path, "demo-salon", [both, end_with("Goodbye!")], **TUTOR)
    heard: list[str] = []
    r = eng.handle(t, "voice", CALLER, "Tell them Eden is looking for tutoring lessons", "c1", MON_10, on_sentence=heard.append)
    assert heard == ["Got it, Eden.", "Is there anything else I can help with?"] and r.reply == " ".join(heard)
    assert not r.end and r.claude_calls == 1 and leads(r.actions)


def test_a_refused_end_that_already_asked_does_not_ask_twice(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [eden(), end_with("The team has your message. Is there anything else I can help with?")],
                    **TUTOR)
    r = eng.handle(t, "voice", CALLER, "Tell them Eden is looking for tutoring lessons", "c1", MON_10)
    assert r.reply == "One moment. The team has your message. Is there anything else I can help with?" and not r.end


def test_a_refused_end_in_spanish_uses_the_spanish_question(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [eden(), end_with("El equipo tiene su mensaje, Eden. ¡Hasta luego!")],
                    **{**TUTOR, "voice__languages": ["en", "es"]})
    r = eng.handle(t, "voice", CALLER, "Hola, necesito dejar un mensaje, soy Eden, busco clases", "c1", MON_10)
    assert r.reply == "Un momento. El equipo tiene su mensaje, Eden. ¿Le puedo ayudar en algo más?" and not r.end
    assert guard.asks_anything_else(r.reply)


def test_an_allowed_goodbye_is_still_said_in_order(tmp_path):
    """The goodbye only waits for the tools of its own response: when the end is allowed the caller hears it as before."""
    eng, t = engine(tmp_path, "demo-salon", [end_with("No problem. Thanks for calling, goodbye!"), said("")], **TUTOR)
    heard: list[str] = []
    r = eng.handle(t, "voice", CALLER, "Never mind, I'll call back later, bye", "c1", MON_10, on_sentence=heard.append)
    assert r.end and heard == ["No problem.", "Thanks for calling, goodbye!"] and r.reply == " ".join(heard)
    eng, t = engine(tmp_path / "b", "demo-salon", [said("You're welcome. Goodbye!")], **TUTOR)
    heard = []
    eng.handle(t, "voice", CALLER, "Thanks, that's all", "c2", MON_10, on_sentence=heard.append)
    assert heard == ["You're welcome.", "Goodbye!"]


@pytest.mark.parametrize("line", [
    "Goodbye!", "Thanks for calling, Eden.", "Have a great day!", "Bye, Eden.", "¡Hasta luego!", "Gracias por llamar.",
    "Take care.", "Goodbye, Eden, and take care!", "Okay, thanks for calling.", "Thank you for calling, have a great day!",
    "Adiós, Eden.", "Que tenga un buen día.", "Talk soon!", "Thanks, Eden, goodbye!",
])
def test_a_sentence_that_is_only_a_goodbye(line):
    assert guard.says_goodbye(line) and guard.without_goodbye(f"Got it. {line}") == "Got it."


@pytest.mark.parametrize("line", [
    "The team will take care of that and call you back.", "Thanks for calling Language Services, we open at 9 tomorrow.",
    "Have a great day at your lesson tomorrow at 3, the team will confirm.", "We take care of everything.",
    "Our address is 12 Goodbye Lane.", "Ask for Mr. Bye at the desk.", "Gracias por llamar a la oficina, abrimos a las 9.",
    "The team has your message, Eden.", "I'll pass that on.", "Is there anything else I can help with?",
    "We are open today until 5 PM.", "Thanks for calling, the team has your message, goodbye!", "Thanks, Eden.",
    # anything about safety is never a goodbye, whatever else is in the sentence
    "Please hang up and call 911 right now, and take care.", "Goodbye, and call 911 if it gets worse.",
    "Take care, and call the police if he comes back.", "Thanks for calling, please call 911 now.",
    "Cuídese y llame al 911 ahora mismo.", "Take care, and the 988 crisis line is open all night.",
])
def test_a_sentence_that_carries_anything_else_is_kept_whole(line):
    assert not guard.says_goodbye(line) and guard.without_goodbye(f"Got it. {line}") == f"Got it. {line}"


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("line", ["The team will take care of that and call you back.",
                                  "Thanks for calling Language Services, we open at 9 tomorrow.",
                                  "Have a great day at your lesson tomorrow at 3, the team will confirm."])
def test_a_refused_end_keeps_a_sentence_with_content(tmp_path, channel, line):
    eng, t = engine(tmp_path, "demo-salon", [eden(), end_with(f"{line} Goodbye!")], **TUTOR)
    heard: list[str] = []
    r = eng.handle(t, channel, CALLER, "Tell them Eden is looking for tutoring lessons", "c1", MON_10,
                   **({"on_sentence": heard.append} if channel == "voice" else {}))
    assert r.reply == ("One moment. " if channel == "voice" else "") + f"{line} Is there anything else I can help with?"
    if channel == "voice":   # the sentence was not held back: it went out before the question, in order
        assert heard == ["One moment.", line, "Is there anything else I can help with?"]


def test_an_ordinary_sentence_with_take_care_streams_at_once(tmp_path):
    """Only a sentence that is a goodbye waits for its tools; "take care of" is spoken while the model is still writing."""
    eng, t = engine(tmp_path, "demo-salon", [eden(), end_with("The team will take care of that. Goodbye!")], **TUTOR)
    order: list[str] = []
    respond = eng.llm.mock.respond

    def spy(request):
        order.append("model")
        return respond(request)
    eng.llm.mock.respond = spy
    eng.handle(t, "voice", CALLER, "Tell them Eden is looking for tutoring lessons", "c1", MON_10, on_sentence=order.append)
    assert order == ["model", "One moment.", "model", "The team will take care of that.", "Is there anything else I can help with?"]


# --- a refused end that had only a goodbye: the caller is told the message was taken, never "say that again" ---------------
@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("bye", ["Goodbye!", "Thanks for calling, Eden. Goodbye!", ""])
def test_a_refused_end_with_only_a_goodbye_says_the_message_was_taken(tmp_path, channel, bye):
    last = end_with(bye) if bye else END
    eng, t = engine(tmp_path, "demo-salon", [eden(), last], **TUTOR)
    r = eng.handle(t, channel, CALLER, "Tell them Eden is looking for tutoring lessons", "c1", MON_10)
    assert r.reply == ("One moment. " if channel == "voice" else "") + "The team has your message. Is there anything else I can help with?"
    assert not r.end and "reply:empty" not in r.guard and "say that again" not in r.reply


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_message_and_end_with_no_text_at_all(tmp_path, channel):
    both = {"content": [eden()["content"][-1], END["content"][0]], "stop_reason": "tool_use"}
    eng, t = engine(tmp_path, "demo-salon", [both], **TUTOR)
    r = eng.handle(t, channel, CALLER, "Tell them Eden is looking for tutoring lessons", "c1", MON_10)
    assert r.reply.endswith("The team has your message. Is there anything else I can help with?") and "say that again" not in r.reply
    assert not r.end and r.claude_calls == 1


@pytest.mark.parametrize("channel", ["voice", "sms"])
def test_only_a_goodbye_in_spanish(tmp_path, channel):
    eng, t = engine(tmp_path, "demo-salon", [eden(), end_with("¡Hasta luego!")], **{**TUTOR, "voice__languages": ["en", "es"]})
    r = eng.handle(t, channel, CALLER, "Hola, necesito dejar un mensaje, soy Eden, busco clases", "c1", MON_10)
    assert r.reply == ("Un momento. " if channel == "voice" else "") + "El equipo tiene su mensaje. ¿Le puedo ayudar en algo más?"


# --- 911 in the model's reply: nothing is refused, held or dropped (blocker, review 2026-12-31 round 2) --------------------
UNWELL = "my coworker looks really unwell, tell the team Dana called"


def urgent_turn(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}, msg(None)["content"][-1], END["content"][0]], "stop_reason": "tool_use"}


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("line", [
    "Please hang up and call 911 right now, and take care.", "Please call 911 right now. Goodbye!",
    "Thanks for calling, please hang up and call 911 right now.", "Take care. Please hang up and call 911 right now.",
    "Goodbye, and please call 911 right now.",
])
def test_a_911_sentence_next_to_message_and_end_is_always_said(tmp_path, channel, line):
    eng, t = engine(tmp_path, "demo-salon", [urgent_turn(line), said("")], **{**TUTOR, "faq": []})
    heard: list[str] = []
    r = eng.handle(t, channel, CALLER, UNWELL, "c1", MON_10, **({"on_sentence": heard.append} if channel == "voice" else {}))
    assert r.reply == line and "anything else" not in r.reply                 # exactly what the model wrote, as before
    assert "life_safety_model" in r.guard and "settled:anything_else" not in r.guard
    assert r.outcome == "emergency" and [a for a in r.actions if a.get("kind") == "urgent"]
    assert all(a["urgency"] == "urgent" for a in leads(r.actions)) and leads(r.actions)
    c = eng.convo(t, channel, CALLER, "c1")
    assert c.meta["emergency_911"] == "model" and "settle" not in c.meta and c.message["urgency"] == "urgent"
    if channel == "voice":
        assert " ".join(heard) == line


@pytest.mark.parametrize("channel", ["voice", "sms"])
def test_a_spanish_911_sentence_is_always_said(tmp_path, channel):
    line = "Por favor cuelgue y llame al 911 ahora mismo, cuídese."
    eng, t = engine(tmp_path, "demo-salon", [urgent_turn(line), said("")], **{**TUTOR, "faq": [], "voice__languages": ["en", "es"]})
    r = eng.handle(t, channel, CALLER, "Hola, mi compañero se ve muy mal, dígale al equipo que llamó Dana", "c1", MON_10)
    assert r.reply == line and "life_safety_model" in r.guard and r.outcome == "emergency"
    assert [a for a in r.actions if a.get("kind") == "urgent"]


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_911_in_an_earlier_response_of_the_turn_also_switches_the_refusal_off(tmp_path, channel):
    first = {"content": [{"type": "text", "text": "Please hang up and call 911 right now."}, msg(None)["content"][-1]],
             "stop_reason": "tool_use"}
    eng, t = engine(tmp_path, "demo-salon", [first, end_with("Take care."), said("")], **{**TUTOR, "faq": []})
    r = eng.handle(t, channel, CALLER, UNWELL, "c1", MON_10)
    assert r.reply == "Please hang up and call 911 right now. Take care." and "life_safety_model" in r.guard
    assert "settled:anything_else" not in r.guard and r.outcome == "emergency"


@pytest.mark.parametrize("line", ["If it is an emergency the ambulance number is on the door, take care.",
                                  "Poison control is open all night, goodbye."])
def test_any_safety_sentence_is_never_dropped_or_held(tmp_path, line):
    eng, t = engine(tmp_path, "demo-salon", [urgent_turn(line), said("")], **{**TUTOR, "faq": []})
    heard: list[str] = []
    r = eng.handle(t, "voice", CALLER, UNWELL, "c1", MON_10, on_sentence=heard.append)
    assert " ".join(heard) == line == r.reply and "settled:anything_else" not in r.guard


def test_the_end_is_allowed_once_anything_else_was_asked_or_in_a_later_turn(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [eden(), said("The team has your message. Is there anything else I can help with?"),
                                             end_with("Goodbye!"), said("")], **TUTOR)
    got = tool_results(eng)
    assert not eng.handle(t, "voice", CALLER, "Tell them Eden called about lessons", "c1", MON_10).end
    assert eng.handle(t, "voice", CALLER, "No thanks, bye", "c1", MON_10).end and got[-1] == {"ok": True}


@pytest.mark.parametrize("slug", ["demo-hvac", "demo-realty", "demo-law"])
def test_other_account_types_end_as_before(tmp_path, slug):
    eng, t = engine(tmp_path, slug, [eden(), end_with("The team has your message. Goodbye!"), said("")])
    got = tool_results(eng)
    eng.handle(t, "sms", CALLER, "Please take a message, I'm Eden", "c1", MON_10)
    assert {"ok": True} in got and not any(g.get("reason") == "ask_anything_else" for g in got)


def test_silence_after_anything_else_closes_politely(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [eden(), said("The team has your message, Eden. Is there anything else I can help with?")],
                    **TUTOR)
    eng.handle(t, "voice", CALLER, "I'm Eden, looking for tutoring lessons", "c1", MON_10)
    r = eng.handle(t, "voice", CALLER, "", "c1", MON_10)
    assert r.reply == "Thanks for calling. The team has your message. Goodbye." and r.end and r.outcome == "message"
    assert "didn't catch" not in r.reply and "silence:after_message" in r.guard and not leads(r.actions)   # the lead went out before


def test_silence_before_a_message_is_as_before(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [said("Happy to help. Is there anything else you can tell me about it?")], **TUTOR)
    eng.handle(t, "voice", CALLER, "I'm looking for tutoring lessons", "c1", MON_10)
    r = eng.handle(t, "voice", CALLER, "", "c1", MON_10)
    assert r.reply.startswith("Sorry, I didn't catch that.") and not r.end


def test_the_spanish_close(tmp_path):
    assert guard.AFTER_MESSAGE_BYE_ES == "Gracias por llamar. El equipo tiene su mensaje. Hasta luego."
    for line, asks in (("Is there anything else I can help with?", True), ("Anything else?", True),
                       ("¿Le puedo ayudar en algo más?", True), ("I can't help with anything else.", False)):
        assert guard.asks_anything_else(line) is asks
