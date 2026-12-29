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
    assert second.reply == (f"Fair question. {w.price_again}" if channel == "voice" else w.price_again)
    convo = eng.convo(t, channel, CALLER, "c1")
    assert convo.meta.get("price_offer") is True   # the next model turn is told what the customer really heard
    third = eng.handle(t, channel, CALLER, "But how much?", "c1", MON_10)
    assert third.reply == w.price_again and push not in third.reply   # still no third identical sentence, no push
    assert [x["text"] for x in eng.convo(t, channel, CALLER, "c1").transcript if x["who"] == "assistant"].count(first.reply) == 1


def test_the_model_is_told_what_the_customer_heard_once(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", **FLORIST, **NO_PRICES)
    c = eng.convo(t, "voice", CALLER, "c1")
    assert Engine._price_offer_note(c, t.config) == ""
    c.meta["price_offer"] = True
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
