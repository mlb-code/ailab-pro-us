"""Payment card and Social Security numbers a customer says or types are never kept: guard.scrub_sensitive runs where
customer text enters (Engine.handle, the message-only and safe-mode paths, inbound SMS) and on every tool argument, so
the transcript, the model's history, the owner's alert and e-mail hold "[card number removed]" / "[SSN removed]".
brain.payment_rule tells every account's assistant not to ask for or accept them. All numbers here are published test
numbers (4111 1111 1111 1111 and the like, 078-05-1120)."""
from __future__ import annotations

import copy
import json

import pytest

from app import brain, guard, hooks_b56, voice_safe
from app.llm import LLMClient
from app.tenants import load_file, load_record
from sim import harness
from sim.fake_twilio import parse_twiml

CARD, SSN = guard.CARD_REMOVED, guard.SSN_REMOVED
VISA = "4111 1111 1111 1111"
SPOKEN = "four one one one one one one one one one one one one one one one"


# --- the scrubber ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("raw,want", [
    (f"my card is {VISA} thanks", f"my card is {CARD} thanks"),
    ("4111111111111111", CARD),
    ("it's 4111-1111-1111-1111.", f"it's {CARD}."),
    ("amex 3782 822463 10005", f"amex {CARD}"),                       # 15 digits, 4-6-5
    ("card #5500 0000 0000 0004", f"card #{CARD}"),
    (f"the number is {SPOKEN}", f"the number is {CARD}"),             # speech-to-text wrote the digits as words
    ("4 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1", CARD),
    ("four double one, double one, double one, double one, double one, double one, double one one", CARD),
    ("cuatro uno uno uno uno uno uno uno uno uno uno uno uno uno uno uno", CARD),
    (f"my zip is 77002 {VISA}", f"my zip is 77002 {CARD}"),
    (f"{VISA}. Call me at 713-555-0142", f"{CARD}. Call me at 713-555-0142"),
])
def test_card_numbers_are_removed(raw, want):
    assert guard.scrub_sensitive(raw) == want and guard.has_sensitive_removed(want)


@pytest.mark.parametrize("raw,want", [
    ("my social is 078-05-1120", f"my social is {SSN}"),
    ("078 05 1120", SSN),
    ("SSN 078051120", f"SSN {SSN}"),
    ("social security number is zero seven eight zero five one one two zero",
     f"social security number is {SSN}"),
    ("mi seguro social es 078051120", f"mi seguro social es {SSN}"),
])
def test_social_security_numbers_are_removed(raw, want):
    assert guard.scrub_sensitive(raw) == want


def test_expiry_and_security_code_said_with_the_card_go_too():
    got = guard.scrub_sensitive(f"card {VISA}, expires 04/29 and the cvv is 123")
    assert VISA not in got and "04/29" not in got and "123" not in got and CARD in got
    assert guard.scrub_sensitive("the security code is 123") == "the security code is 123"   # no card: left alone


@pytest.mark.parametrize("text", [
    "713-555-0142", "(713) 555-0142", "713 555 0142", "7135550142", "+1 713 555 0142", "17135550142", "713.555.0142",
    "1-713-555-0142", "call 713 555 0142 or 832 555 0199",                       # phone numbers, any formatting
    "seven one three five five five zero one four two",                          # a spoken phone number
    "my number is 713 555 0142 and the zip is 77002",
    "77002", "77002-1234", "1234 Main Street Apt 5, Houston TX 77002",           # ZIP codes and addresses
    "12/30/2026", "2026-12-30", "December 30th 2026 at 3:30 PM", "between 8 and 10 tomorrow",
    "$1,250.00", "is it $89 or $129?", "1500 dollars",
    "order 123456789012", "invoice 20261230001", "confirmation 4111111111",      # under 13 digits
    "account 078051120",                                                          # 9 digits, nothing says Social Security
    "4111 1111 1111 1112", "1234567812345678", "1234 5678 9012 3456",            # 16 digits that fail the card checksum
    "0000 0000 0000 0000",
    "Tuesday the 5th at 2 works, it's a 3 ton unit from 2014",
])
def test_everything_else_is_left_alone(text):
    assert guard.scrub_sensitive(text) == text and not guard.has_sensitive_removed(text)


def test_empty_and_none():
    assert guard.scrub_sensitive("") == "" and guard.scrub_sensitive(None) == ""


# --- the prompt rule ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("slug", ["demo-hvac", "demo-realty", "demo-salon", "demo-insurance"])
@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_every_account_is_told_not_to_take_payment_details(slug, channel):
    cfg = load_file(harness.tenant_path(slug)).config
    prompt = brain.system_prompt(cfg, channel)
    assert prompt.count(brain.payment_rule(cfg)) == 1 and guard.PAYMENT_STOP_TEXT in prompt
    for word in ("card number", "bank account", "Social Security number"):
        assert word in brain.payment_rule(cfg)
    assert (guard.PAYMENT_STOP_TEXT_ES in prompt) == ("es" in cfg.voice.languages)


def test_spanish_accounts_get_the_spanish_sentence(demo_raw):
    raw = copy.deepcopy(demo_raw)
    raw["config"]["voice"]["languages"] = ["en", "es"]
    assert guard.PAYMENT_STOP_TEXT_ES in brain.system_prompt(load_record(raw).config, "voice")


def test_the_stop_sentence_passes_the_reply_guard_unchanged():
    cfg = load_file(harness.tenant_path("demo-hvac")).config
    for s in (guard.PAYMENT_STOP_TEXT, guard.PAYMENT_STOP_TEXT_ES):
        assert guard.check_reply(s, cfg, "voice").text == s


# --- a call: transcript, the model's next request, the owner's alert and e-mail ------------------------------------------
class Recording(LLMClient):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.requests: list[str] = []

    def create(self, system, messages, tools, *a, **kw):
        self.requests.append(json.dumps(messages))
        return super().create(system, messages, tools, *a, **kw)


def test_a_card_number_said_on_a_call_is_not_stored_sent_to_the_model_or_e_mailed(tmp_path):
    """The model is scripted to do the wrong thing too: it repeats the number in take_message. Nothing keeps it."""
    script = [
        {"content": [{"type": "text", "text": guard.PAYMENT_STOP_TEXT}], "stop_reason": "end_turn"},
        {"content": [{"type": "tool_use", "id": "m1", "name": "take_message", "input": {
            "name": "Dana Miller", "summary": f"Wants to pay a deposit, card {VISA} exp 04/29, SSN 078-05-1120",
            "urgency": "normal"}}], "stop_reason": "tool_use"},
        {"content": [{"type": "text", "text": "Got it, I'll pass that to the team."}], "stop_reason": "end_turn"},
    ]
    llm = Recording(harness.sim_settings(tmp_path), script=script, mode="mock")
    sim = harness.build(tmp_path, llm=llm)
    q = hooks_b56.queue_for(sim.store, sim.client.app.state.rt.state)
    q.autostart = False
    q.stop()
    number = sim.store.select("tenants", slug="demo-hvac")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CAcard")
    sim.twilio.say(number, harness.CALLER, "CAcard", f"I want to pay the deposit, my card is {SPOKEN}")
    sim.twilio.say(number, harness.CALLER, "CAcard", f"OK. It's Dana Miller, and it was {VISA}")
    sim.twilio.status(number, harness.CALLER, "CAcard", "completed", 40)
    assert sim.rt.drain(5)
    q.drain()

    [call] = sim.store.select("calls", call_sid="CAcard")
    said = [t["text"] for t in call["transcript"] if t["who"] == "customer"]
    assert said == [f"I want to pay the deposit, my card is {CARD}", f"OK. It's Dana Miller, and it was {CARD}"]
    assert len(llm.requests) == 3 and CARD in llm.requests[0]                # the turn itself reaches the model masked
    assert "it was removed and you cannot see it" in llm.requests[0] and guard.PAYMENT_STOP_TEXT in llm.requests[0]
    everything = json.dumps([sim.store.select(t) for t in ("calls", "events", "runtime_state", "sms_messages")]
                            + [sim.rt.alert_log, llm.requests])
    for raw in (VISA, "4111", "one one one one", "078-05-1120", "04/29"):
        assert raw not in everything, raw
    [lead] = [a for a in sim.rt.alert_log if a["kind"] == "lead"]
    assert CARD in lead["summary"] and SSN in lead["summary"]
    [mail] = [e["payload"] for e in sim.store.select("events")
              if e["type"] == "email.outbox" and "Summary:" in e["payload"]["text"]]
    assert CARD in mail["text"] and SSN in mail["text"] and "Dana Miller" in mail["text"]   # the rest still arrives


def test_the_mock_model_answers_with_the_stop_sentence(tmp_path):
    sim = harness.build(tmp_path)
    number = sim.store.select("tenants", slug="demo-hvac")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CAmock")
    heard = sim.twilio.say(number, harness.CALLER, "CAmock", f"Can I pay now? It's {VISA}").text
    assert guard.PAYMENT_STOP_TEXT in parse_twiml(heard).text


# --- the other ways in ----------------------------------------------------------------------------------------------------
def test_a_text_message_with_a_card_number(tmp_path, demo_raw):
    sim = harness.build(tmp_path)
    num = demo_raw["twilio_number"]
    sim.twilio.sms(num, harness.CALLER, f"Here is my card {VISA} and my social 078-05-1120")
    rows = sim.store.select("sms_messages")
    assert [r["body"] for r in rows if r["direction"] == "inbound"] == [f"Here is my card {CARD} and my social {SSN}"]
    stored = json.dumps([sim.store.select(t) for t in ("sms_messages", "events", "runtime_state")])
    assert "4111" not in stored and "078-05" not in stored


def test_message_only_service_keeps_no_card_number(tmp_path, demo_raw):
    raw = copy.deepcopy(demo_raw)
    raw["config"]["plan"] = {"code": "FR_STARTER", "status": "canceled", "period_start": "2026-11-10",
                             "period_end": "2026-12-10T00:00:00+00:00", "service": "message_only",
                             "service_reason": "canceled"}
    sim = harness.build(tmp_path, VOICE_MODE="gather")
    rec = sim.store.upsert_tenant(load_record(raw))
    call = sim.call(rec.slug)
    call.start()
    call.say(f"This is Dana, 713 555 0123, charge my card {VISA}")
    call.hangup(30)
    stored = json.dumps([sim.store.select("calls"), sim.store.select("events"), sim.rt.alert_log])
    assert "4111" not in stored and CARD in stored and "713 555 0123" in stored   # the phone number stays


def test_safe_mode_keeps_no_card_number(tmp_path, demo_raw):
    sim = harness.build(tmp_path, VOICE_MODE="gather")
    row = sim.store.select("tenants", slug="demo-hvac")[0]
    sim.store.update("tenants", row["id"], {"config": {**demo_raw["config"], "hours": {"mon": ["9", "5"]}}})
    call = sim.call()
    call.start()
    call.say(f"This is Dana Miller, call me at 713 555 0123, my card is {VISA}")
    call.hangup(25)
    assert parse_twiml(sim.twilio.sms(demo_raw["twilio_number"], harness.CALLER, f"card {VISA}").text).text \
        == voice_safe.SAFE_SMS_REPLY
    stored = json.dumps([sim.store.select("calls"), sim.store.select("sms_messages"), sim.store.select("events")])
    assert "4111" not in stored and CARD in stored and "713 555 0123" in stored
