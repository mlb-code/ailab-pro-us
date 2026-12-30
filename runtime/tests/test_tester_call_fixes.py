"""Findings from a tester's calls to a general account (2026-12-28), end to end through the conversation engine:
an amount written in a price item's note is a listed price, the "no price to give" sentence is said once and then
becomes an offer of a message with a call back (with no new push to book), a silence right after the greeting gets
no "Sorry, I didn't catch that", and the prompts ask for a name plainly. The pure rules: tests/test_guard.py,
tests/test_reprompt.py; whole calls: scenarios 95-97.
"""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import brain, guard
from app.conversation import FIRST_REPROMPT_TEXT, Engine
from app.llm import LLMClient
from app.store import JsonStore
from app.tenants import load_record
from sim import harness
from sim.fake_calendar import FakeCalendar

MON_10 = datetime(2026, 10, 12, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
CALLER = "+13125550177"
FLORIST = {"business__name": "Bluebell Flowers", "business__trade": "flower shop", "faq": [],
           "booking__job_types": ["Bouquet pickup", "Wedding flowers consultation"]}
NO_PRICES = {"pricing": {"mode": "none", "items": []}}


def said(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}


def engine(tmp_path, slug: str, script=None, **patch):
    raw = json.loads(harness.tenant_path(slug).read_text())
    for path, value in patch.items():
        node = raw["config"]
        *head, last = path.split("__")
        for k in head:
            node = node.setdefault(k, {})
        node[last] = value
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(raw))
    return Engine(store, LLMClient(settings, script=script, mode="mock"), FakeCalendar(), settings), tenant


@pytest.mark.parametrize("channel", ["voice", "sms"])
def test_an_amount_from_the_note_is_said_and_another_amount_is_not(tmp_path, channel):
    pricing = {"mode": "listed", "items": [{"name": "Bouquet", "price_usd": 25, "note": "small; the large one is $100"}]}
    eng, t = engine(tmp_path, "demo-salon", [said("The large bouquet is $100."), said("The medium one is $60.")],
                    pricing=pricing, **FLORIST)
    assert "small; the large one is $100" in brain.system_prompt(t.config, channel)   # the model reads the note
    r = eng.handle(t, channel, CALLER, "How much is the large bouquet?", "c1", MON_10)
    assert r.reply == "The large bouquet is $100." and r.guard == []
    r = eng.handle(t, channel, CALLER, "And the medium one?", "c1", MON_10)
    assert r.reply == guard.wording(t.config).price and "reply:unlisted_price" in r.guard


@pytest.mark.parametrize("channel", ["voice", "sms"])
@pytest.mark.parametrize("slug,patch", [("demo-salon", {**FLORIST, **NO_PRICES}), ("demo-hvac", {})], ids=["general", "trade"])
def test_the_price_sentence_twice_becomes_an_offer_of_a_message(tmp_path, channel, slug, patch):
    w = guard.GENERAL_WORDING if slug == "demo-salon" else guard.TRADE_WORDING
    push = "Would you like me to check the available times?"
    eng, t = engine(tmp_path, slug, [said(f"{w.price} {push}"), said(f"Fair question. {w.price} {push}"),
                                     said(f"{w.price} {push}")], **patch)
    assert guard.wording(t.config) is w
    first = eng.handle(t, channel, CALLER, "How much is it?", "c1", MON_10)
    assert first.reply == f"{w.price} {push}" and first.guard == []
    second = eng.handle(t, channel, CALLER, "No. Why would I book if I don't know the price?", "c1", MON_10)
    assert "reply:price_repeat" in second.guard and w.price not in second.reply and push not in second.reply
    assert second.reply == f"Fair question. {w.price_again}"   # only the sentence changed; the push to book is gone
    convo = eng.convo(t, channel, CALLER, "c1")
    assert "price_offer" in convo.meta   # the next model turn is told what the customer really heard
    third = eng.handle(t, channel, CALLER, "But how much?", "c1", MON_10)
    assert third.reply == w.price_again and push not in third.reply   # still no third identical sentence, no push
    assert [x["text"] for x in eng.convo(t, channel, CALLER, "c1").transcript if x["who"] == "assistant"].count(first.reply) == 1


def test_the_model_is_told_what_the_customer_heard_once(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", **FLORIST, **NO_PRICES)
    c = eng.convo(t, "voice", CALLER, "c1")
    assert Engine._price_offer_note(c, t.config) == ""
    c.transcript += [{"who": "assistant", "text": "x"}, {"who": "customer", "text": "Yes please"}]
    c.meta["price_offer"] = 0   # the follow-up reply is transcript entry 0, the customer's answer entry 1
    note = Engine._price_offer_note(c, t.config)
    assert guard.wording(t.config).price_again in note and "take_message" in note and "do not offer booking again" in note
    assert "price_offer" not in c.meta and Engine._price_offer_note(c, t.config) == ""
    ctx = Engine._user_content(t, "voice", "Yes please", MON_10, "open", c, note)[0]["text"]
    assert ctx.startswith("[context]") and ctx.endswith(note)


def test_a_yes_to_the_offer_becomes_a_message_not_a_booking(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", **FLORIST, **NO_PRICES)
    w = guard.wording(t.config)
    for line in ("How much is a bouquet pickup?", "No, how much does it cost?"):
        r = eng.handle(t, "voice", CALLER, line, "c1", MON_10)
    assert r.reply == w.price_again
    r = eng.handle(t, "voice", CALLER, "Yes please", "c1", MON_10)
    assert "name" in r.reply and "Which works better" not in r.reply and not r.tool_calls
    eng.handle(t, "voice", CALLER, "This is Dana Miller", "c1", MON_10)
    r = eng.handle(t, "voice", CALLER, "Yes it is", "c1", MON_10)
    assert [x["name"] for x in r.tool_calls] == ["take_message"] and r.outcome == "message"


def test_silence_right_after_the_greeting(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", **FLORIST)
    c = eng.convo(t, "voice", CALLER, "c1")
    c.transcript.append({"who": "assistant", "text": "Thanks for calling Bluebell Flowers. How can I help?"})
    eng.save_convo(c)
    r = eng.handle(t, "voice", CALLER, "", "c1", MON_10)
    assert r.reply == "I'm here. How can I help?" == FIRST_REPROMPT_TEXT and r.guard == ["silence:reprompt"] and not r.end
    r = eng.handle(t, "voice", CALLER, "", "c1", MON_10)   # the thresholds did not move: a second silence still ends the call
    assert r.end and r.outcome == "spam" and r.guard == ["silence:end_spam"]


def test_a_later_silence_keeps_the_old_reprompt(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", **FLORIST)
    eng.handle(t, "voice", CALLER, "Hi, I'd like to book a bouquet pickup", "c1", MON_10)
    r = eng.handle(t, "voice", CALLER, "", "c1", MON_10)
    assert r.reply == "Sorry, I didn't catch that. Which works better?"


def test_first_silence_in_spanish(tmp_path):
    eng, t = engine(tmp_path, "demo-hvac", voice__languages=["en", "es"])
    c = eng.convo(t, "voice", CALLER, "c1")
    c.meta["lang"] = "es"
    eng.save_convo(c)
    assert eng.handle(t, "voice", CALLER, "", "c1", MON_10).reply == guard.FIRST_REPROMPT_TEXT_ES == "Aquí estoy. ¿En qué le puedo ayudar?"
    c = eng.convo(t, "voice", CALLER, "c2")
    c.meta["lang"], c.ever_spoke = "es", True
    eng.save_convo(c)
    assert eng.handle(t, "voice", CALLER, "", "c2", MON_10).reply == guard.REPROMPT_TEXT_ES


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_prompt_rules(channel):
    def cfg(slug, **patch):
        raw = json.loads(harness.tenant_path(slug).read_text())
        raw["config"].update(patch)
        return load_record(raw).config
    salon, photo, hvac, realty = cfg("demo-salon", **NO_PRICES), cfg("demo-photographer"), cfg("demo-hvac"), cfg("demo-realty")
    for c in (salon, photo, hvac):
        p = brain.system_prompt(c, channel)
        assert brain.NAME_RULE in p and 'ask plainly ("May I have your name?")' in p and '"I still need..."' in p
        assert f'"{guard.wording(c).price}"{brain.PRICE_ONCE}' in p
    assert brain.DECLINED_RULE in brain.system_prompt(salon, channel)
    for c in (photo, hvac, realty):   # messages only: nothing to offer again; trade and real estate: their flow is unchanged
        assert brain.DECLINED_RULE not in brain.system_prompt(c, channel)
    assert brain.PRICE_ONCE not in brain.system_prompt(realty, channel) and brain.NAME_RULE not in brain.system_prompt(realty, channel)
    assert brain.PRICE_ONCE not in brain.system_prompt(cfg("demo-salon"), channel)   # a price list: no fixed sentence to repeat


# ---- review findings 2026-12-29: the follow-up never costs the caller a 911 instruction, a booking confirmation or a
# ---- listed price; in each case below the reply, the outcome and the alerts are what origin/main gives ----------------

CALL_911 = "Please hang up and call 911 right now."
PUSH = "Would you like me to check the available times?"


def tool(name: str, args: dict, text: str = "") -> dict:
    content = ([{"type": "text", "text": text}] if text else []) + [{"type": "tool_use", "id": f"toolu_test_{name}", "name": name, "input": args}]
    return {"content": content, "stop_reason": "tool_use"}


def asked_once(tmp_path, channel, slug="demo-salon", **patch):
    """A conversation in which the price sentence was already said once (with a push to book)."""
    eng, t = engine(tmp_path, slug, **({**FLORIST, **NO_PRICES} if slug == "demo-salon" and not patch else patch))
    w = guard.wording(t.config)
    eng.llm.mock.script.append(said(f"{w.price} {PUSH}"))
    assert eng.handle(t, channel, CALLER, "How much is it?", "c1", MON_10).reply == f"{w.price} {PUSH}"
    return eng, t, w


def kinds(result) -> set:
    return {a.get("kind") or a["type"] for a in result.actions}


@pytest.mark.parametrize("channel", ["chat", "sms", "voice"])
@pytest.mark.parametrize("order", ["911-first", "price-first"])
def test_a_911_instruction_survives_and_the_owner_is_alerted(tmp_path, channel, order):
    eng, t, w = asked_once(tmp_path, channel)
    model = f"{CALL_911} {w.price}" if order == "911-first" else f"{w.price} {CALL_911}"
    eng.llm.mock.script.append(said(model))
    # a sentence the fixed 911 line does not catch, so the model's own instruction is what is tested here. Until the
    # owner-approved change of 30.12.2026 this was "My coworker is not responding, also how much is it"; "not responding"
    # is now a "now" marker and that sentence gets the fixed 911 line before the model is asked (see the test below).
    r = eng.handle(t, channel, CALLER, "My coworker looks really unwell, also how much is it", "c1", MON_10)
    assert CALL_911 in r.reply and "life_safety_model" in r.guard and r.outcome == "emergency" and "urgent" in kinds(r)
    if channel == "voice" and order == "price-first":
        # the phone had already spoken the first sentence when the 911 sentence arrived; nothing after it is muted
        assert r.reply == f"{w.price_again} {CALL_911}"
    else:
        assert r.reply == model and "reply:price_repeat" not in r.guard   # exactly what origin/main says
    assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta   # no "take a message" note in an emergency


@pytest.mark.parametrize("channel", ["chat", "sms", "voice"])
def test_not_responding_with_a_price_question_gets_the_fixed_911_line_before_the_model(tmp_path, channel):
    eng, t, w = asked_once(tmp_path, channel)
    r = eng.handle(t, channel, CALLER, "My coworker is not responding, also how much is it", "c1", MON_10)
    assert r.reply == guard.LIFE_SAFETY_TEXT + guard.SAFETY_QUESTION and "life_safety" in r.guard and not r.claude_calls
    assert r.outcome == "emergency" and "urgent" in kinds(r)
    assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta


def book_first_slot(eng, t, channel):
    r = eng.handle(t, channel, CALLER, "I'd like to book a bouquet pickup", "c1", MON_10)
    assert "Which works better" in r.reply
    slot_id, slot = next(iter(eng.convo(t, channel, CALLER, "c1").offered.items()))
    args = {"slot_id": slot_id, "name": "Dana Lee", "phone": None, "address": None, "job_type": "Bouquet pickup",
            "urgency": "normal", "notes": None}
    return args, slot["label"]


@pytest.mark.parametrize("channel", ["chat", "sms", "voice"])
def test_a_booking_confirmation_survives(tmp_path, channel):
    eng, t, w = asked_once(tmp_path, channel)
    args, label = book_first_slot(eng, t, channel)
    if channel == "chat":
        args["phone"] = "3125550177"
    confirmation = f"You're all set for {label}. {w.price}"
    eng.llm.mock.script += [tool("book_slot", args), said(confirmation)]
    r = eng.handle(t, channel, CALLER, "OK book me the first time, I'm Dana Lee. What will it cost though?", "c1", MON_10)
    assert r.outcome == "booked" and "booking" in kinds(r)
    assert confirmation in r.reply and "reply:price_repeat" not in r.guard and w.price_again not in r.reply   # as on origin/main
    assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta
    if channel != "chat" and eng.settings.sms_enabled:   # the texting-consent question still follows the confirmation
        assert "sms_consent:asked" in r.guard


def test_on_the_phone_a_price_sentence_before_the_booking_tool_does_not_mute_the_confirmation(tmp_path):
    eng, t, w = asked_once(tmp_path, "voice")
    args, label = book_first_slot(eng, t, "voice")
    eng.llm.mock.script += [tool("book_slot", args, text=w.price), said(f"You're all set for {label}.")]
    r = eng.handle(t, "voice", CALLER, "What will it cost? Anyway book me the first time, I'm Dana Lee.", "c1", MON_10)
    assert r.outcome == "booked" and "booking" in kinds(r)
    assert r.reply == f"{w.price_again} You're all set for {label}."   # the follow-up was already spoken; the confirmation is too
    assert "reply:price_repeat" in r.guard
    c = eng.convo(t, "voice", CALLER, "c1")
    assert "price_offer" not in c.meta        # a booking exists: the next turn is not told to take a message
    # the follow-up ends with a yes/no question, so the texting-consent question waits for a later reply
    assert "sms_consent:asked" not in r.guard and guard.SMS_CONSENT_Q_VOICE not in r.reply and "sms_consent" not in c.meta


@pytest.mark.parametrize("channel", ["chat", "sms", "voice"])
def test_once_a_booking_exists_the_price_sentence_is_left_alone(tmp_path, channel):
    eng, t, w = asked_once(tmp_path, channel)
    args, label = book_first_slot(eng, t, channel)
    if channel == "chat":
        args["phone"] = "3125550177"
    eng.llm.mock.script += [tool("book_slot", args), said(f"You're all set for {label}.")]
    eng.handle(t, channel, CALLER, "The first one, I'm Dana Lee", "c1", MON_10)
    eng.llm.mock.script.append(said(f"{w.price} Anything else I can help with?"))
    r = eng.handle(t, channel, CALLER, "And how much will it be?", "c1", MON_10)
    assert r.reply.startswith(f"{w.price} Anything else I can help with?") and w.price_again not in r.reply
    assert "reply:price_repeat" not in r.guard


@pytest.mark.parametrize("channel", ["chat", "sms", "voice"])
def test_a_listed_price_survives(tmp_path, channel):
    pricing = {"mode": "listed", "items": [{"name": "Haircut", "price_usd": 40, "note": ""}]}
    eng, t = engine(tmp_path, "demo-salon", [said("Color is $90.")], pricing=pricing)
    w = guard.wording(t.config)
    assert eng.handle(t, channel, CALLER, "How much is color?", "c1", MON_10).reply == w.price   # not listed: replaced, as before
    eng.llm.mock.script.append(said(f"A haircut is $40. For color, {w.price.lower()}"))
    r = eng.handle(t, channel, CALLER, "And a haircut? And color again?", "c1", MON_10)
    assert r.reply == f"A haircut is $40. For color, {w.price_again}" and "reply:price_repeat" in r.guard


@pytest.mark.parametrize("channel", ["chat", "sms", "voice"])
def test_real_estate_keeps_its_repeat(tmp_path, channel):
    line = f"{guard.PRICE_TEXT} Would you like to schedule a showing?"
    eng, t = engine(tmp_path, "demo-realty", [said(line), said(line)])
    for _ in range(2):
        r = eng.handle(t, channel, CALLER, "How much is the house on Oak Street?", "c1", MON_10)
        assert r.reply == line and "reply:price_repeat" not in r.guard
    assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta


@pytest.mark.parametrize("channel", ["chat", "sms", "voice"])
def test_the_note_for_the_model_expires_after_one_turn(tmp_path, channel):
    eng, t, w = asked_once(tmp_path, channel)
    seen: list[str] = []
    respond = eng.llm.mock.respond

    def spy(request):
        seen.append(request["messages"][-1]["content"][0]["text"])
        return respond(request)
    eng.llm.mock.respond = spy
    eng.llm.mock.script.append(said(f"{w.price} {PUSH}"))
    assert eng.handle(t, channel, CALLER, "But how much?", "c1", MON_10).reply == w.price_again
    r = eng.handle(t, channel, CALLER, "Are you a robot?", "c1", MON_10)      # answered without the model
    assert "robot_question" in r.guard and len(seen) == 1
    eng.handle(t, channel, CALLER, "This is Dana Miller", "c1", MON_10)        # two turns later: the note would be wrong
    assert len(seen) == 2 and "the customer heard this instead" not in seen[1]
    assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta
    # the same conversation without the turn in between: the model is told on the very next turn, and only then
    eng.llm.mock.script.append(said(f"{w.price} {PUSH}"))
    assert eng.handle(t, channel, CALLER, "How much though?", "c1", MON_10).reply == w.price_again
    eng.handle(t, channel, CALLER, "Yes please", "c1", MON_10)
    assert w.price_again in seen[-1] and "the customer heard this instead" in seen[-1]
    eng.handle(t, channel, CALLER, "Thanks", "c1", MON_10)
    assert "the customer heard this instead" not in seen[-1]


# ---- review round 2: safety sentences next to (or inside) the repeated price sentence -----------------------------------

@pytest.mark.parametrize("slug", ["demo-salon", "demo-hvac"])
@pytest.mark.parametrize("channel", ["chat", "voice"])
@pytest.mark.parametrize("template", [
    "{price} Is anyone in danger at this time?",
    "{price} Have you called 911, or should I send someone?",
    "{bare}, and if anyone is in danger please call 911.",
    "{bare}, but this sounds like an emergency so please call emergency services now.",
])
def test_a_safety_sentence_next_to_the_price_sentence_is_always_said(tmp_path, slug, channel, template):
    eng, t, w = asked_once(tmp_path, channel, slug, **({} if slug == "demo-salon" else {"faq": []}))
    model = template.format(price=w.price, bare=w.price[:-1])
    eng.llm.mock.script.append(said(model))
    r = eng.handle(t, channel, CALLER, "Something smells odd here, and how much is it?", "c1", MON_10)
    safety = model.split(". ", 1)[1] if template.startswith("{price}") else model
    assert safety in r.reply
    if channel == "voice" and template.startswith("{price}"):
        # the phone had spoken the first sentence before the question arrived; the question itself is untouched
        assert r.reply == f"{w.price_again} {safety}"
    else:
        assert r.reply == model and "reply:price_repeat" not in r.guard   # exactly what origin/main says
        assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta


@pytest.mark.parametrize("channel", ["chat", "voice"])
@pytest.mark.parametrize("question,kept", [
    ("Is this the best number to call you back?", True), ("What's the address for the visit?", True),
    ("May I have your name?", True),
    ("Would you like me to check available times for a delivery appointment, or is there anything else I can help with?", False),
    ("Is there anything else I can help you with today, or would you like to book a delivery appointment?", False),
])
def test_process_questions_are_kept_and_booking_pushes_are_dropped(tmp_path, channel, question, kept):
    eng, t, w = asked_once(tmp_path, channel)
    eng.llm.mock.script.append(said(f"{w.price} {question}"))
    r = eng.handle(t, channel, CALLER, "But how much?", "c1", MON_10)
    assert r.reply == (f"{w.price_again} {question}" if kept else w.price_again) and "reply:price_repeat" in r.guard


# ---- review round 3: more than the price sentence in one sentence; a question that mixes an offer with safety ----------

@pytest.mark.parametrize("slug", ["demo-salon", "demo-hvac"])
@pytest.mark.parametrize("channel", ["chat", "voice"])
@pytest.mark.parametrize("template", [
    "{bare}, but please leave the building right now.",
    "{bare}, but please call the fire department right away.",
    "{bare}, but if you smell gas, get everyone outside first.",
    "{bare}, but first, is anyone hurt?",
    "{bare}, but please call Poison Control right away.",
    "{bare}, pero salga de la casa y llame a los bomberos ahora.",
])
def test_a_sentence_that_says_more_than_the_price_sentence_is_left_alone(tmp_path, slug, channel, template):
    eng, t, w = asked_once(tmp_path, channel, slug, **({} if slug == "demo-salon" else {"faq": []}))
    model = template.format(bare=w.price[:-1])
    eng.llm.mock.script.append(said(model))
    r = eng.handle(t, channel, CALLER, "Something is odd here, and how much is it?", "c1", MON_10)
    assert r.reply == model and "reply:price_repeat" not in r.guard   # exactly what origin/main says
    assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta


@pytest.mark.parametrize("slug", ["demo-salon", "demo-hvac"])
@pytest.mark.parametrize("channel", ["chat", "voice"])
@pytest.mark.parametrize("question", [
    "Do you want me to check the schedule or is anyone hurt?",
    "Should I book a technician, or is there smoke in the house right now?",
    "Can I take a message, or do you need help getting everyone out safely?",
    "Would you like me to schedule someone urgently because of the burning smell?",
])
def test_a_question_that_mixes_an_offer_with_safety_is_said(tmp_path, slug, channel, question):
    eng, t, w = asked_once(tmp_path, channel, slug, **({} if slug == "demo-salon" else {"faq": []}))
    eng.llm.mock.script.append(said(f"{w.price} {question}"))
    r = eng.handle(t, channel, CALLER, "Something is odd here, and how much is it?", "c1", MON_10)
    if channel == "voice":   # the phone had spoken the first sentence already; the question is word for word
        assert r.reply == f"{w.price_again} {question}"
    else:
        assert r.reply == f"{w.price} {question}" and "reply:price_repeat" not in r.guard   # exactly what origin/main says


@pytest.mark.parametrize("slug", ["demo-salon", "demo-hvac"])
@pytest.mark.parametrize("channel", ["chat", "voice"])
@pytest.mark.parametrize("template", [
    "Get out {lower}",
    "Stay outside and {lower}",
    "Salga ya {lower}",
    "{price} Leave now, {lower}",
])
def test_a_lead_in_without_a_comma_or_before_a_second_price_sentence_is_said(tmp_path, slug, channel, template):
    """Review round 4: no word in front of the price sentence is lost."""
    eng, t, w = asked_once(tmp_path, channel, slug, **({} if slug == "demo-salon" else {"faq": []}))
    model = template.format(price=w.price, lower=w.price[0].lower() + w.price[1:])
    eng.llm.mock.script.append(said(model))
    r = eng.handle(t, channel, CALLER, "Something is odd here, and how much is it?", "c1", MON_10)
    if channel == "voice" and template.startswith("{price}"):   # the phone had spoken the first sentence already
        assert r.reply == model.replace(w.price, w.price_again, 1)
    else:
        assert r.reply == model and "reply:price_repeat" not in r.guard   # exactly what origin/main says
        assert "price_offer" not in eng.convo(t, channel, CALLER, "c1").meta


@pytest.mark.parametrize("slug", ["demo-salon", "demo-hvac"])
@pytest.mark.parametrize("channel", ["chat", "voice"])
@pytest.mark.parametrize("lead", ["Fair question. ", "As I said, ", "Okay, ", "Sure, ", "For color, "])
def test_a_filler_lead_in_still_gets_the_follow_up(tmp_path, slug, channel, lead):
    eng, t, w = asked_once(tmp_path, channel, slug, **({} if slug == "demo-salon" else {"faq": []}))
    eng.llm.mock.script.append(said(lead + (w.price if lead.endswith(". ") else w.price[0].lower() + w.price[1:])))
    r = eng.handle(t, channel, CALLER, "But how much is it?", "c1", MON_10)
    assert r.reply == lead + w.price_again and "reply:price_repeat" in r.guard


def test_a_general_account_offers_a_call_back_for_any_question_it_cannot_answer(tmp_path):
    """Tester suggestion 2026-12-29. The rule is in the general prompts only; home services and real estate are unchanged."""
    _, salon = engine(tmp_path, "demo-salon")
    assert brain.CALLBACK_RULE_VOICE in brain.system_prompt(salon.config, "voice")
    for channel in ("sms", "chat"):
        assert brain.CALLBACK_RULE_TEXT in brain.system_prompt(salon.config, channel)
    assert "call you back about that" in brain.CALLBACK_RULE_VOICE and "get back to you about that" in brain.CALLBACK_RULE_TEXT
    for slug in ("demo-hvac", "demo-realty"):
        _, t = engine(tmp_path / slug, slug)
        for channel in ("voice", "sms", "chat"):
            prompt = brain.system_prompt(t.config, channel)
            assert "Whenever you cannot answer a question" not in prompt, (slug, channel)


@pytest.mark.parametrize("channel", ["chat", "voice"])
def test_the_models_call_back_offer_is_not_said_next_to_the_follow_up(tmp_path, channel):
    eng, t, w = asked_once(tmp_path, channel, "demo-salon")
    offer = guard.CALLBACK_OFFERS[0 if channel == "voice" else 1]
    eng.llm.mock.script.append(said(f"{w.price} {offer} {guard.CALLBACK_ASK}"))
    r = eng.handle(t, channel, CALLER, "But how much is it?", "c1", MON_10)
    assert r.reply == w.price_again and "reply:price_repeat" in r.guard
