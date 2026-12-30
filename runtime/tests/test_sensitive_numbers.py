"""Payment card and Social Security numbers a customer says or types are never kept: guard.scrub_sensitive runs where
customer text enters (Engine.handle, the message-only and safe-mode paths, inbound SMS) and on every tool argument, so
the transcript, the model's history, the owner's alert and e-mail hold "[card number removed]" / "[SSN removed]".
brain.payment_rule tells every account's assistant not to ask for or accept them. All numbers here are published test
numbers (4111 1111 1111 1111 and the like, 078-05-1120)."""
from __future__ import annotations

import copy
import json
import random
import time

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
    # written the way a card is written: removed wherever it stands, whatever is glued to it
    (f"my card is {VISA} thanks", f"my card is {CARD} thanks"),
    ("4111111111111111", CARD), ("6011111111111117", CARD), ("5555555555554444", CARD), ("2223003122003222", CARD),
    ("it's 4111-1111-1111-1111.", f"it's {CARD}."),
    ("amex 3782 822463 10005", f"amex {CARD}"), ("3782 822463 10005", CARD),            # 15 digits, 4-6-5
    ("card #5500 0000 0000 0004", f"card #{CARD}"),
    ("card:4111111111111111", f"card:{CARD}"), ("card:4111 1111 1111 1111", f"card:{CARD}"),
    ("visa-4111111111111111", f"visa-{CARD}"), ("(4111111111111111)", f"({CARD})"), ("#4111111111111111", f"#{CARD}"),
    ("4111.1111.1111.1111", CARD), ("4111_1111_1111_1111", CARD), ("4111,1111,1111,1111", CARD),
    ("4111  1111  1111  1111", CARD), ("4111\n1111\n1111\n1111", CARD),
    (f"{VISA} {VISA}", f"{CARD} {CARD}"),                                               # two cards in one run
    (f"my zip is 77002 {VISA}", f"my zip is 77002 {CARD}"),
    (f"{VISA}. Call me at 713-555-0142", f"{CARD}. Call me at 713-555-0142"),
    (f"555 123 4567 {VISA}", f"555 123 4567 {CARD}"), (f"{VISA} 555 123 4567", f"{CARD} 555 123 4567"),
    ("card 4111111111111111 phone 5551234567", f"card {CARD} phone 5551234567"),
    # said digit by digit, or grouped another way: removed when a payment word names it
    (f"the card number is {SPOKEN}", f"the card number is {CARD}"),
    ("my visa is 4 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1", f"my visa is {CARD}"),
    ("credit card four double one, double one, double one, double one, double one, double one, double one one",
     f"credit card {CARD}"),
    ("tarjeta cuatro uno uno uno uno uno uno uno uno uno uno uno uno uno uno uno", f"tarjeta {CARD}"),
    ("four one one one, one one one one, one one one one, one one one one is my debit card", f"{CARD} is my debit card"),
    ("my amex is 378282246310005", f"my amex is {CARD}"),
    ("my card number is 4111 1111 1111 1112", f"my card number is {CARD}"),            # one digit heard wrong: still a card
])
def test_card_numbers_are_removed(raw, want):
    assert guard.scrub_sensitive(raw) == want and guard.has_sensitive_removed(want)


def test_a_payment_word_in_the_turn_before_counts():
    assert guard.payment_context("Can I pay by credit card?", None) and not guard.payment_context("My AC is out", "")
    assert guard.scrub_sensitive(f"sure, it's {SPOKEN}", True) == f"sure, it's {CARD}"
    assert guard.scrub_sensitive(f"sure, it's {SPOKEN}") == f"sure, it's {SPOKEN}"      # no payment word anywhere: left
    phone = "my number is two five six one seven four eight three three eight oh one four one two"   # Luhn-valid
    assert guard.scrub_sensitive(phone, True) == phone                                  # "my number" says what it is


@pytest.mark.parametrize("raw,want", [
    ("my social is 078-05-1120", f"my social is {SSN}"), ("078-05-1120", SSN), ("078.05.1120", SSN),
    ("SSN:078-05-1120", f"SSN:{SSN}"), ("SSN 078051120", f"SSN {SSN}"), ("my social: 078051120", f"my social: {SSN}"),
    ("social security number is zero seven eight zero five one one two zero", f"social security number is {SSN}"),
    ("mi seguro social es 078 05 1120", f"mi seguro social es {SSN}"),
    ("mi número de seguro social es cero siete ocho cero cinco uno uno dos cero", f"mi número de seguro social es {SSN}"),
])
def test_social_security_numbers_are_removed(raw, want):
    assert guard.scrub_sensitive(raw) == want


def test_expiry_and_security_code_said_with_the_card_go_too():
    got = guard.scrub_sensitive(f"card {VISA}, expires 04/29 and the cvv is 123")
    assert VISA not in got and "04/29" not in got and "123" not in got and CARD in got
    assert guard.scrub_sensitive("4111111111111111/123") == f"{CARD}/[removed]"
    assert guard.scrub_sensitive(f"{VISA}/12/27") == f"{CARD}/[removed]"
    assert guard.scrub_sensitive("4111-1111-1111-1111 12/27 123") == f"{CARD} [removed] [removed]"
    assert guard.scrub_sensitive("the security code is 123") == "the security code is 123"   # no card: left alone
    assert guard.scrub_sensitive("expires 12/26 cvv 123") == "expires 12/26 cvv 123"


@pytest.mark.parametrize("text", [
    "713-555-0142", "(713) 555-0142", "713 555 0142", "7135550142", "+1 713 555 0142", "17135550142", "713.555.0142",
    "1-713-555-0142", "call 713 555 0142 or 832 555 0199", "es 555 123 4567 o 555 987 6543",   # phone numbers
    "call (555) 123-4567 ext 4421", "1-555-123-4567 zip 90210", "555 123 4567 90210", "5551234567 90210", "555 1234567",
    "seven one three five five five zero one four two",                          # a spoken phone number
    "my number is two five six one seven four eight three three eight oh one four one two",   # + ZIP; passes Luhn
    "five five five, one two three, four five six seven. nine oh two one oh",
    "my zip is 9 0 2 1 0 and phone 5 5 5 1 2 3 4 5 6 7", "4 5 2 1 Oak", "unit 4 2 3, gate code 1 9 8 4, zip 6 0 6 1 4",
    "my number is 713 555 0142 and the zip is 77002", "4521 Oak Street, 90210, 555 123 4567", "I'm at 4521 90210 555 123 4567",
    "77002", "77002-1234", "1234 Main Street Apt 5, Houston TX 77002", "4521 N Oak St Apt 12, Chicago, IL 60614-1234",
    "12/30/2026", "2026-12-30", "December 30th 2026 at 3:30 PM", "between 8 and 10 tomorrow", "2026-12-30 15:30",
    "2026-12-31T09:00:00-05:00", "+13125550177", "slot_2026-12-31T09:00", "Tue Dec 31, 9:00 AM - 11:00 AM",
    "$1,250.00", "is it $89 or $129?", "1500 dollars", "$4,500 or 4,500 dollars, 1,250,000",
    "order 123456789012", "invoice 20261230001", "confirmation 4111111111", "order 1234567890123",
    "confirmation 20261230153000", "VIN 1HGCM82633A004352", "plate 7ABC123", "License #1040123456789",
    # long numbers that are named as something else (an IMEI always passes Luhn)
    "policy number 4000123412341234", "loan 3000 1234 5678 90", "IMEI 356938035643809", "my IMEI is 35 693803 564380 9",
    "tracking 420902109400111899223344556677", "member id 6011000990139424", "acct 222300004840001",
    "routing 021000021 account 123456789012",
    "account 078051120",                                                          # 9 digits, nothing says Social Security
    "078 05 1120", "born 123 45 6789", "ref 123-45-6789", "phone 555 123 45 6789", "555 12 3456 is my gate code",
    "I saw you on social media, zip 90210 1234", "the social worker is at 310 555 0199",
    "1234567812345678", "1234 5678 9012 3456", "0000 0000 0000 0000",            # no card starts or checks like this
    "4111 1111 1111 1112",                                                        # fails the checksum, nothing names it
    "Tuesday the 5th at 2 works, it's a 3 ton unit from 2014", "one two-ton unit and two three-ton units",
    "call 1 800 555 0199 option 2 then 4 5 1", "I have one or two questions", "o sea, uno o dos",
    "security code 4421 for the gate",
])
def test_everything_else_is_left_alone(text):
    assert guard.scrub_sensitive(text) == text and not guard.has_sensitive_removed(text)


WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


def _say(digits: str, oh: bool = False) -> str:
    return " ".join("oh" if oh and ch == "0" else WORDS[int(ch)] for ch in digits)


PHONE_FORMS = {   # (phone, zip, extension, house number) -> what a caller says; 13 to 19 digits in a row each time
    "spoken phone + spoken zip": lambda p, z, e, h: f"my number is {_say(p)} {_say(z, True)}",
    "spoken phone, zip (comma)": lambda p, z, e, h: f"{_say(p[:3])}, {_say(p[3:6])}, {_say(p[6:])}. {_say(z)}",
    "spaced digits phone + zip": lambda p, z, e, h: f"{' '.join(p)} {' '.join(z)}",
    "spaced digits phone + ext": lambda p, z, e, h: f"{' '.join(p)} {' '.join(e)}",
    "house no + spaced phone": lambda p, z, e, h: f"{' '.join(h)} {' '.join(p)}",
    "spoken phone + ext spoken": lambda p, z, e, h: f"{_say(p)} {_say(e)}",
    "joined phone+zip": lambda p, z, e, h: f"{p}{z}",
    "phone 3-3-2-2 + zip": lambda p, z, e, h: f"{p[:3]} {p[3:6]} {p[6:8]} {p[8:]} {z}",
    "phone 3-3-4 + zip": lambda p, z, e, h: f"{p[:3]} {p[3:6]} {p[6:]} {z}",
    "phone 3-3-4, house": lambda p, z, e, h: f"{h} {p[:3]}-{p[3:6]}-{p[6:]}",
    "phone 3 + spoken rest + zip": lambda p, z, e, h: f"{p[:3]} {_say(p[3:])} {z}",
    "phone 3-3-4 x2": lambda p, z, e, h: f"{p[:3]} {p[3:6]} {p[6:]} {p[:3]} {p[3:6]} {p[6:]}",
    "phone 3-4-3 + zip": lambda p, z, e, h: f"{p[:3]} {p[3:7]} {p[7:]} {z}",
    "phone 2-2-2-2-2 + zip": lambda p, z, e, h: " ".join(p[i:i + 2] for i in range(0, 10, 2)) + " " + z,
    "phone 4-3-3 + ext": lambda p, z, e, h: f"{p[:4]} {p[4:7]} {p[7:]} {e}",
    "phone 3-3-4 zip dash4": lambda p, z, e, h: f"{p[:3]}-{p[3:6]}-{p[6:]} {z}-{e}",
}


@pytest.mark.parametrize("form", sorted(PHONE_FORMS))
def test_no_phone_number_is_ever_taken_for_a_card(form):
    """Review 2026-12-30: said digit by digit, a phone number with a ZIP code, an extension or a house number is 13 to
    19 digits and about one in fifteen passes the card checksum. 1,000 random numbers per form, none may change."""
    rnd = random.Random(7)
    for _ in range(1000):
        p = str(rnd.randint(2, 9)) + "".join(rnd.choice("0123456789") for _ in range(9))
        z, e = ("".join(rnd.choice("0123456789") for _ in range(n)) for n in (5, 4))
        text = PHONE_FORMS[form](p, z, e, str(rnd.randint(100, 9999)))
        if form == "joined phone+zip" and p[:2] in ("34", "37") and guard._luhn(p + z):
            continue   # 15 digits in one piece that start and check like American Express are read as a card (below)
        assert guard.scrub_sensitive(text) == text


def test_long_input_stays_fast():
    for text in ("123456789 x " * 1600, "1 " * 20000 + "a", "1-" * 8000, "oh " * 5000 + "x", "4111 " * 4000):
        t0 = time.perf_counter()
        guard.scrub_sensitive(text)
        assert time.perf_counter() - t0 < 2


def test_nested_tool_arguments_are_cleaned():
    args = {"name": "Dana", "answers": {"pay": f"card {VISA}", "list": [f"{VISA}", 7]}, "n": 3}
    assert guard.scrub_sensitive_deep(args) == {"name": "Dana", "answers": {"pay": f"card {CARD}", "list": [CARD, 7]}, "n": 3}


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
    for raw in (VISA, "1111 1111", "one one one one", "078-05-1120", "04/29"):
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
    assert "1111 1111" not in stored and "078-05-1120" not in stored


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
    assert "1111 1111" not in stored and CARD in stored and "713 555 0123" in stored   # the phone number stays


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
    assert "1111 1111" not in stored and CARD in stored and "713 555 0123" in stored


def test_a_card_number_across_the_cut_of_a_long_message_is_removed_before_the_cut(tmp_path, demo_raw):
    """message-only mode keeps 500 characters and safe mode 300: the number is removed first, so no half stays"""
    raw = copy.deepcopy(demo_raw)
    raw["config"]["plan"] = {"code": "FR_STARTER", "status": "canceled", "period_start": "2026-11-10",
                             "period_end": "2026-12-10T00:00:00+00:00", "service": "message_only",
                             "service_reason": "canceled"}
    sim = harness.build(tmp_path / "a", VOICE_MODE="gather")
    rec = sim.store.upsert_tenant(load_record(raw))
    call = sim.call(rec.slug)
    call.start()
    call.say("This is Dana. " + "please " * 68 + f"my card is {VISA}")          # the number starts before character 500
    call.hangup(30)
    assert "1111 1111" not in json.dumps([sim.store.select("calls"), sim.store.select("events"), sim.rt.alert_log])

    safe = harness.build(tmp_path / "b", VOICE_MODE="gather")
    row = safe.store.select("tenants", slug="demo-hvac")[0]
    safe.store.update("tenants", row["id"], {"config": {**demo_raw["config"], "hours": {"mon": ["9", "5"]}}})
    call = safe.call()
    call.start()
    call.say("This is Dana. " + "please " * 39 + f"my card is {VISA}")          # ... before character 300
    call.hangup(25)
    assert "1111 1111" not in json.dumps([safe.store.select("calls"), safe.store.select("events")])


def test_a_safety_instruction_comes_before_the_stop_sentence(tmp_path):
    from app import conversation
    assert "Any safety or 911 instruction comes first" in conversation.SENSITIVE_NOTE
    sim = harness.build(tmp_path)
    number = sim.store.select("tenants", slug="demo-hvac")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CA911")
    heard = parse_twiml(sim.twilio.say(number, harness.CALLER, "CA911", f"my chest hurts, my card is {VISA}").text).text
    assert "911" in heard and guard.PAYMENT_STOP_TEXT not in heard


def test_a_card_said_digit_by_digit_after_a_payment_question_is_removed(tmp_path):
    sim = harness.build(tmp_path)
    number = sim.store.select("tenants", slug="demo-hvac")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CActx")
    sim.twilio.say(number, harness.CALLER, "CActx", "Can I pay the deposit with my credit card?")
    sim.twilio.say(number, harness.CALLER, "CActx", f"OK it is {SPOKEN}")     # no payment word in this turn
    sim.twilio.status(number, harness.CALLER, "CActx", "completed", 30)
    assert sim.rt.drain(5)
    [call] = sim.store.select("calls", call_sid="CActx")
    assert [t["text"] for t in call["transcript"] if t["who"] == "customer"][-1] == f"OK it is {CARD}"


# ---- second review, 2026-12-30: a phone number stays a phone number after a payment word too ---------------------------
CONTEXT_FORMS = {   # (phone, zip) -> (what the caller says, a payment word was said in the turn before)
    "ctx bare spoken phone+zip": (lambda p, z: f"{_say(p)} {_say(z)}", True),
    "ctx it's spoken phone+zip": (lambda p, z: f"sure, it's {_say(p)} {_say(z)}", True),
    "ctx best number spaced phone + ext": (lambda p, z: f"the best number is {' '.join(p)} {' '.join(z[:4])}", True),
    "ctx my number is spoken phone+zip": (lambda p, z: f"my number is {_say(p)} {_say(z)}", True),
    "ctx contact me at joined phone+zip": (lambda p, z: f"you can contact me at {p}{z}", True),
    "ctx house + spaced phone": (lambda p, z: f"I'm at {' '.join(z[:4])} {' '.join(p)}", True),
    "ctx 3-3-4 + zip bare": (lambda p, z: f"{p[:3]} {p[3:6]} {p[6:]} {z}", True),
    "ctx 3-3-4 dashed + zip": (lambda p, z: f"{p[:3]}-{p[3:6]}-{p[6:]} {z}", True),
    "same turn pay by card, my number is": (lambda p, z: f"I'll pay by card when you come, my number is {_say(p)} {_say(z)}", False),
    "same turn pay by card. bare number": (lambda p, z: f"I'll pay by card when you come. {_say(p)} {_say(z)}", False),
    "same turn number then pay by card": (lambda p, z: f"{_say(p)} {_say(z)} and I'll pay by card", False),
    "same turn credit question + it's": (lambda p, z: f"do you take credit? anyway it's {' '.join(p)} {' '.join(z)}", False),
    "same turn 3-3-4 zip, do you take visa": (lambda p, z: f"{p[:3]} {p[3:6]} {p[6:]} {z}, do you take visa", False),
    "same turn warranty expired + address/phone": (lambda p, z: f"my warranty expired, I'm at {z[:4]} {p[:3]} {p[3:6]} {p[6:]}", False),
}


@pytest.mark.parametrize("form", sorted(CONTEXT_FORMS))
def test_no_phone_number_is_taken_for_a_card_after_a_payment_word(form):
    rnd = random.Random(11)
    say, context = CONTEXT_FORMS[form]
    for _ in range(1000):
        p = str(rnd.randint(2, 9)) + "".join(rnd.choice("0123456789") for _ in range(9))
        text = say(p, "".join(rnd.choice("0123456789") for _ in range(5)))
        assert guard.scrub_sensitive(text, context) == text


@pytest.mark.parametrize("text", ["521 179 8508 40176", "679-462-7315 19767", "4521 713 555 0142 90210",
                                  "card on file? sure. 521 179 8508 40176"])
def test_a_number_written_3_3_4_is_a_phone_number_in_every_mode(text):
    assert guard.scrub_sensitive(text, True) == text and guard.scrub_sensitive(text) == text


def test_only_the_customers_words_or_a_question_about_a_card_make_context():
    said = lambda who, text: {"who": who, "text": text}
    assert guard.payment_context(said("customer", "can I pay by card"))
    assert guard.payment_context({"direction": "inbound", "body": "I have a visa"})
    assert guard.payment_context(said("assistant", "Which card would you like to use?"))
    assert not guard.payment_context(said("assistant", guard.PAYMENT_STOP_TEXT), said("customer", "ok"))
    assert not guard.payment_context(said("assistant", guard.PAYMENT_STOP_TEXT_ES + " ¿Algo más?"))
    assert not guard.payment_context(said("assistant", "We accept cash, check or card on site."))
    assert not guard.payment_context({"direction": "outbound", "body": "We take card on site."})
    # everyday words that are not about a card number
    for text in ("I'd like to discover my options", "my debit was declined", "when does my warranty expire",
                 "Would you like to book? The diagnostic visit is $89, credited toward the repair."):
        assert not guard.payment_context(text)


@pytest.mark.parametrize("raw,context,want", [
    # "credit", "debit", "discover", "expires": only right before the number
    ("my debit is 4111 11111111 1111", False, f"my debit is {CARD}"),
    ("credit 5555 55555555 4444", False, f"credit {CARD}"),
    ("my debit was declined, call 4111 11111111 1111", False, "my debit was declined, call 4111 11111111 1111"),
    ("my warranty expired, I'm at 3381 688 443 3079", False, "my warranty expired, I'm at 3381 688 443 3079"),
    # said one digit at a time after a payment word in the turn before: only what cannot be a phone number with a ZIP code
    (SPOKEN, True, CARD),
    ("three seven eight two eight two two four six three one zero zero zero five", True,
     "three seven eight two eight two two four six three one zero zero zero five"),
    ("4111-1111-11111111", True, CARD), ("4111-1111-11111111", False, "4111-1111-11111111"),
    # American Express in one piece needs no payment word; words that call it something else still win
    ("378282246310005", False, CARD), ("it's 371449635398431", False, f"it's {CARD}"),
    ("my number is 378282246310005", False, "my number is 378282246310005"),
    ("IMEI 378282246310005", False, "IMEI 378282246310005"), ("account 371449635398431", False, "account 371449635398431"),
    ("my amex is three seven eight two eight two two four six three one zero zero zero five", False, f"my amex is {CARD}"),
    ("three seven eight two eight two two four six three one zero zero zero five is my amex", False, f"{CARD} is my amex"),
    # Diners Club (14 digits) and the old 13-digit Visa, with a payment word
    ("my diners is 30569309025904", False, f"my diners is {CARD}"),
    ("I'll pay with diners, 30569309025904", False, f"I'll pay with diners, {CARD}"),
    ("diners club 3056 930902 5904", False, f"diners club {CARD}"),
    ("my visa is 4222222222222", False, f"my visa is {CARD}"), ("30569309025904", False, "30569309025904"),
    # "account" and "order" do not protect a number written like a card; an identifier's own name still does
    ("charge my account, 4111 1111 1111 1111", False, f"charge my account, {CARD}"),
    ("order 4111111111111111", False, f"order {CARD}"), ("acct 2223000048400011", False, f"acct {CARD}"),
    ("policy number 4000123412341234", False, "policy number 4000123412341234"),
    ("member id 6011000990139424", False, "member id 6011000990139424"),
    ("IMEI 356938035643809", False, "IMEI 356938035643809"),
])
def test_second_review_cases(raw, context, want):
    assert guard.scrub_sensitive(raw, context) == want


def test_our_own_stop_sentence_does_not_make_the_next_number_a_card(tmp_path):
    """Caller reads a card, hears the stop sentence, then gives a callback number and ZIP code digit by digit"""
    sim = harness.build(tmp_path)
    number = sim.store.select("tenants", slug="demo-hvac")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CAstop")
    sim.twilio.say(number, harness.CALLER, "CAstop", "4111 1111 1111 1111")
    phone = "two five six one seven four eight three three eight oh one four one two"   # passes the card checksum
    sim.twilio.say(number, harness.CALLER, "CAstop", "okay")
    sim.twilio.say(number, harness.CALLER, "CAstop", phone)
    sim.twilio.status(number, harness.CALLER, "CAstop", "completed", 30)
    assert sim.rt.drain(5)
    [call] = sim.store.select("calls", call_sid="CAstop")
    said = [t["text"] for t in call["transcript"] if t["who"] == "customer"]
    assert said[0] == CARD and said[-1] == phone
