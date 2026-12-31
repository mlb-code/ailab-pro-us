"""The general account type (2026-11-28): business.niche == "general", any business that needs a receptionist.

Covers: the config (niche, booking.location_mode, guard.rules, an empty urgent list), the neutral prompt and tools,
urgent words on whole words, the optional urgent path, the profession rules, the fixed sentences, the tool executor,
the owner's e-mails and calendar events, the go-live checks, and that the two existing account types did not move:
their prompts and tools are compared with hashes taken from the code before this change.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import appointments, brain, dispatch, golive, guard, sms_outbound
from app.calendar import event_text
from app.conversation import Engine
from app.llm import LLMClient
from app.notify import templates as T
from app.store import JsonStore
from app.tenants import SCHEMA_PATH, TenantConfigError, load_file, load_record, visits_customer
from sim import harness
from sim.fake_calendar import FakeCalendar

MON_10 = datetime(2026, 10, 12, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
GENERAL = ("demo-salon", "demo-bookkeeper", "demo-photographer", "demo-insurance", "demo-groomer", "demo-itsupport",
           "demo-coach", "demo-tutor")
# words a general account must never say or be told to say unless its own settings contain them
TRADE_WORDS = re.compile(r"technician|service call|on site|home.services|what is wrong|what's wrong|the problem|"
                         r"\bjob types?\b|\bvisit\b|equipment|Trane", re.I)
LOCATION_WORDS = re.compile(r"\bzip\b|\baddress\b", re.I)


def raw(slug: str) -> dict:
    return json.loads(harness.tenant_path(slug).read_text())


def cfg_of(slug: str, **patch):
    r = raw(slug)
    for path, value in patch.items():
        node = r["config"]
        *head, last = path.split("__")
        for k in head:
            node = node.setdefault(k, {})
        node[last] = value
    return load_record(r).config


def engine(tmp_path, slug: str, script=None, **patch):
    r = raw(slug)
    for path, value in patch.items():
        node = r["config"]
        *head, last = path.split("__")
        for k in head:
            node = node.setdefault(k, {})
        node[last] = value
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(r))
    return Engine(store, LLMClient(settings, script=script, mode="mock"), FakeCalendar(), settings), tenant


# --- config ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug", GENERAL)
def test_general_demo_tenants_are_valid(slug):
    rec = load_file(harness.tenant_path(slug))
    assert rec.config.business.niche == "general" and rec.config.business.trade


def test_schema_file_knows_the_general_account():
    schema = json.loads(SCHEMA_PATH.read_text())
    assert "general" in schema["$defs"]["Business"]["properties"]["niche"]["enum"]
    assert schema["$defs"]["Booking"]["properties"]["location_mode"]["enum"] == ["auto", "customer_site", "business_site", "remote", "phone", "video"]
    # 2026-12-30: "legal" (law-firm intake) added on purpose
    assert schema["$defs"]["Guard"]["properties"]["rules"]["items"]["enum"] == ["fair_housing", "lending", "insurance", "tax_financial", "legal"]
    assert set(guard.PROFESSION_RULES) == {"fair_housing", "lending", "insurance", "tax_financial", "legal"}


def test_unknown_or_repeated_rule_and_bad_location_mode_are_rejected():
    for path, value in (("guard__rules", ["hipaa"]), ("guard__rules", ["lending", "lending"]),
                        ("booking__location_mode", "everywhere"), ("business__niche", "dental")):
        with pytest.raises(TenantConfigError):
            cfg_of("demo-salon", **{path: value})


@pytest.mark.parametrize("slug", ["demo-hvac", "demo-realty", "demo-salon"])
def test_an_empty_urgent_list_is_a_valid_choice(slug):
    cfg = cfg_of(slug, emergency={"keywords": [], "dial": None})
    assert cfg.emergency.keywords == [] and guard.keyword_hit("the server is down and it is urgent", cfg.emergency.keywords) is None


def test_where_appointments_happen():
    assert visits_customer(cfg_of("demo-hvac")) and visits_customer(cfg_of("demo-realty"))
    assert visits_customer(cfg_of("demo-hvac", business__service_area_zips=[]))        # trades: always, as before
    assert not visits_customer(cfg_of("demo-salon"))                                    # auto, no service area
    assert visits_customer(cfg_of("demo-groomer"))                                      # auto, ZIP codes set
    assert visits_customer(cfg_of("demo-salon", business__service_area_places=["Oak Park"]))
    assert visits_customer(cfg_of("demo-salon", booking__location_mode="customer_site"))
    assert not visits_customer(cfg_of("demo-groomer", booking__location_mode="business_site"))
    assert not visits_customer(cfg_of("demo-bookkeeper"))                               # remote


# --- existing account types: byte for byte ------------------------------------------------------------------------------

# sha256 of the system prompt and of the tool list (json, sorted keys) of the two demo tenants, taken from the code at
# 020c38d (before the general account type). Any change to what an existing tenant's model reads fails here.
# 2026-12-29: the three demo-hvac prompts were re-hashed on purpose (brain.PRICE_ONCE and brain.NAME_RULE, tester calls);
# the tools and every demo-realty entry did not move.
# 2026-12-30: all six prompts were re-hashed on purpose: one added line, brain.payment_rule (never take card, bank or
# Social Security numbers); checked that removing that line gives the previous hashes. The tools did not move.
# 2026-12-31: all six prompts were re-hashed on purpose: the line "Languages: ..." became "You speak: ... This is the
# language you speak on this call; it says nothing about what the business offers" (a tester's caller was told "we only
# offer lessons in English"). The tools did not move.
# 2026-12-31: the two voice prompts were re-hashed on purpose: one added line, brain.UNFINISHED_RULE ("Go ahead." when the
# caller's words stop mid-sentence). The text prompts and the tools did not move.
# 2026-12-31: all six prompts were re-hashed on purpose: one added line, brain.MESSAGE_END_RULE (a customer who asks for a
# message gets one, and "anything else?" is asked after it: live call on the home-services demo); checked that removing
# that line gives the previous hashes. The tools did not move.
BEFORE = {
    "demo-hvac:voice:prompt": "e6fe3491d333b38a24da857dd7749470034ca10c7dcf1635384d4795b664e7e2",
    "demo-hvac:voice:tools": "1615f928fcea6f7b65df4a2a76fa41284da615f9ef9c074a90accb929e74c39f",
    "demo-hvac:sms:prompt": "e17f608a0b3eb4497c2833fd83a8a13750bd7f6cd530c447327ec28b9a1ea74d",
    "demo-hvac:sms:tools": "25547050fa8ca6042700e0261ea1de53594be71d10ae38e7fdba5078a0b00319",
    "demo-hvac:chat:prompt": "485fa49c9b83dfe7cfba6ef679369909e6a8f3203374d651bd98eb6890ed30b2",
    "demo-hvac:chat:tools": "bdb362e75cd2b46e1470d5562a3b3dc510be59169deb1ab803537281c37ede5b",
    "demo-realty:voice:prompt": "f64be75b4f212c9c39ab30d05d2ac864a97df88673a654459ff3760783605a4c",
    "demo-realty:voice:tools": "712a077dc9dc1a8943426fb129b1e677eefb0080debf815f986103b2d41873c4",
    "demo-realty:sms:prompt": "ba15a9afe14d8938637bbee7bb5438fb04282c0e939574269e5dd2deb4357fd3",
    "demo-realty:sms:tools": "daeab6fccbb869baa5ff7a16a54da756495000c8dfe1888a94ca30e17f4310a3",
    "demo-realty:chat:prompt": "c23d2f5585564c38d81c9e58f917ec4d5b7e0567275c344ed73bd1e4bc327ce0",
    "demo-realty:chat:tools": "0848675673918a59169a3c58a43fcc0a699038a602fa3d4cff5a3e9ae4f04b66",
}


@pytest.mark.parametrize("key", sorted(BEFORE))
def test_existing_tenants_prompt_and_tools_are_byte_identical(key):
    slug, channel, what = key.split(":")
    cfg = load_file(harness.tenant_path(slug)).config
    blob = brain.system_prompt(cfg, channel) if what == "prompt" else json.dumps(brain.tools(cfg, channel), sort_keys=True)
    assert hashlib.sha256(blob.encode()).hexdigest() == BEFORE[key]


def test_existing_tenants_fixed_sentences_did_not_move():
    hvac, realty = cfg_of("demo-hvac"), cfg_of("demo-realty")
    for cfg in (hvac, realty):
        w = guard.wording(cfg)
        assert w is guard.TRADE_WORDING and w.noun == "visit"
        assert w.price == "Our team will give you an exact price on site."
        assert w.advice == "A technician will check it when they arrive. If anyone is in danger, please call 911."
        assert w.urgent_dial == "This sounds urgent. I'm connecting you with our on-call technician now."
        assert guard.check_reply("That will be $120.", cfg, "voice").text == guard.PRICE_TEXT
        assert guard.check_reply("You should try resetting it.", cfg, "voice").text == guard.ADVICE_TEXT
        assert guard.check_reply("You're all set for tomorrow.", cfg, "voice").text == guard.UNBOOKED_TEXT
    assert guard.robot_answer("X") == "I'm an AI assistant, not a person. I work for X and can get you booked or take a message for the team."
    assert guard.robot_answer_es("X").endswith("Trabajo para X y puedo agendar su visita o tomar un mensaje para el equipo.")
    assert guard.consent_no_voice("Mon 8 AM") == "No problem, I won't text you. Your visit is Mon 8 AM. Anything else I can help with?"
    assert guard.sms_consent_q() == guard.SMS_CONSENT_Q_SMS and guard.sms_consent_q("visita", es=True) == guard.SMS_CONSENT_Q_SMS_ES
    assert guard.consent_yes_sms() == guard.CONSENT_YES_SMS and guard.consent_yes_sms("visita", es=True) == guard.CONSENT_YES_SMS_ES
    assert guard.check_reply("It's a good neighborhood.", realty, "sms").text == guard.FAIR_HOUSING_TEXT
    # a real-estate account that also lists fair_housing: its own rule, its own sentence, the prompt unchanged
    listed = cfg_of("demo-realty", guard__rules=["fair_housing"])
    assert guard.profession_rules(listed) == [] and brain.system_prompt(listed, "voice") == brain.system_prompt(realty, "voice")
    assert guard.check_reply("It's a good neighborhood.", listed, "sms").text == guard.FAIR_HOUSING_TEXT
    # home services never had the fair-housing check and still does not
    assert guard.check_reply("We are a family-owned business, great for families.", hvac, "sms").violations == []
    rec = load_file(harness.tenant_path("demo-hvac"))
    assert sms_outbound.reminder_text(rec, {"label": "Mon 8 AM"}) == \
        "Cool Breeze HVAC: reminder of your visit Mon 8 AM. Reply here to change it. Reply STOP to opt out."
    assert appointments.caller_fact({"name": "Dana", "next": "Tue 8 AM"}).startswith(
        " Returning caller (our records of the last 90 days): first name Dana; next visit Tue 8 AM.")


# --- the general prompt ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug", GENERAL)
@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_general_prompt_has_no_trade_wording(slug, channel):
    cfg = cfg_of(slug)
    p = brain.system_prompt(cfg, channel)
    assert not TRADE_WORDS.search(p), TRADE_WORDS.search(p).group(0)
    assert brain.GENERAL_MARKER in p and "LEAD SCREENING" not in p
    assert f"for {cfg.business.name}." in p and f"Kind of business: {cfg.business.trade}." in p
    assert "You are an AI assistant" in p and "under 13" in p and "Health details" in p and "please call 911" in p
    assert not re.search(r"emergenc|urgent", p.replace("health-related urgency", "").replace("explain urgency", ""), re.I)
    assert "2026" not in p  # nothing time-dependent in the cached prefix
    if visits_customer(cfg):
        assert "Appointments are at the customer's address. Service area ZIP codes: 60601" in p
    else:
        assert "Never ask the caller for a ZIP code or an address." in p
        assert not LOCATION_WORDS.search(p.replace("Never ask the caller for a ZIP code or an address.", "").replace(
            "Customers are not visited at their address.", "").replace("name, address, email", "").replace("(no name, no address)", "")
            .replace("e-mail address", "e-mail"))  # a video appointment asks where to send the link, never a street address


def test_general_prompt_follows_the_tenants_settings():
    salon, photo, books = cfg_of("demo-salon"), cfg_of("demo-photographer"), cfg_of("demo-bookkeeper")
    p = brain.system_prompt(salon, "voice")
    assert "Appointment types you can book: Haircut, Color, Blowout" in p and "- Haircut: $45" in p
    assert "book_slot" in p and "Q: Do you take walk-ins?" in p
    p = brain.system_prompt(photo, "voice")   # messages only: no booking flow, no times
    assert "Services callers ask about: Wedding photography" in p and "You cannot book" in p
    assert "book_slot" not in p and "get_availability" not in p and "confirm bookings" not in p
    assert 'say exactly: "Our team will go over pricing with you directly."' in p
    assert "Appointments are by phone or video." in brain.system_prompt(books, "voice")
    assert "Appointments are at the business." in brain.system_prompt(cfg_of("demo-insurance"), "sms")
    assert "Kind of business" not in brain.system_prompt(cfg_of("demo-salon", business__trade=""), "voice")
    assert brain.system_prompt(salon, "voice") is brain.system_prompt(salon, "voice")  # cached per (config, channel)
    es = brain.system_prompt(cfg_of("demo-salon", voice__languages=["en", "es"]), "voice")
    assert "English or Spanish" in es
    manage = brain.system_prompt(cfg_of("demo-salon", booking__self_service=True), "voice")
    assert "move or cancel an appointment" in manage and "ZIP" not in manage.split("Existing bookings")[1].split("\n")[0]


def test_general_tools_ask_for_a_location_only_when_the_customer_is_visited():
    def props(cfg, channel="sms"):
        return {t["name"]: list(t["input_schema"]["properties"]) for t in brain.tools(cfg, channel)}
    salon = props(cfg_of("demo-salon"))
    assert salon["get_availability"] == ["job_type", "date_from"]
    assert "address" not in salon["book_slot"] and "address" not in salon["take_message"]
    assert "callback_phone" in salon["take_message"]
    groomer = props(cfg_of("demo-groomer"))
    assert groomer["get_availability"] == ["job_type", "zip", "date_from"]
    assert "address" in groomer["book_slot"] and "address" in groomer["take_message"]
    assert list(props(cfg_of("demo-photographer"))) == ["take_message", "handoff", "end_conversation"]  # messages only
    assert "contact" in props(cfg_of("demo-salon"), "chat")["take_message"]
    manage = props(cfg_of("demo-salon", booking__self_service=True))
    assert {"find_my_booking", "reschedule_booking", "cancel_booking"} <= set(manage)
    for slug in GENERAL:
        cfg = cfg_of(slug)
        for t in brain.tools(cfg, "sms"):
            s = t["input_schema"]
            assert t["strict"] is True and s["additionalProperties"] is False and sorted(s["required"]) == sorted(s["properties"])
            assert not TRADE_WORDS.search(json.dumps(t)), t["name"]
        for t in brain.tools(cfg, "voice"):
            assert "strict" not in t and not TRADE_WORDS.search(json.dumps(t)) and "ZIP" not in t["description"]


# --- urgent words: whole words, and optional ---------------------------------------------------------------------------------

@pytest.mark.parametrize("keyword,text,hit", [
    ("leak", "there is a leak under the sink", True),
    ("leak", "water is leaking through the ceiling", True),
    ("leak", "it leaks every time it rains", True),
    ("leak", "someone leaked my info online", False),
    ("leak", "the outlook is bleak", False),
    ("leak", "we had some leakage last year", False),
    ("gas", "we were in Las Vegas last week", False),
    ("gas", "I smell gas", True),
    ("heat", "I went to the theater", False),
    ("heat", "there is no heat in the house", True),
    ("locked out", "we blocked outgoing mail by mistake", False),
    ("locked out", "I'm locked out of my car", True),
    ("locked out", "I'm locked-out again", True),
    ("no hot water", "we have no  hot water", True),
    ("no hot water", "there's no hot water. please hurry", True),
    ("smoke", "the unit is smoking", True),
    ("smoke", "I bought a smoker", False),
    ("drip", "the faucet keeps dripping", True),
    ("flood", "the basement is flooding", True),
    ("flood", "the floodlights are out", False),
    ("burst pipe", "we have burst pipes", True),
    ("GAS SMELL", "there is a gas smell", True),
    ("server down", "Our Server Down since nine", True),
    ("a/c", "my a/c is out", True),
    ("911", "call 911", True),
    ("911", "my number ends in 5911", False),
    ("  ", "anything at all", False),
])
def test_urgent_words_match_whole_words(keyword, text, hit):
    assert bool(guard.keyword_hit(text, [keyword])) is hit


def test_urgent_word_matching_in_the_engine_and_the_dispatcher():
    hvac = cfg_of("demo-hvac", emergency__keywords=["leak", "gas smell"])
    assert guard.detect_emergency("my pipe is leaking badly", hvac) == "urgent"
    assert guard.detect_emergency("they leaked my info", hvac) is None                 # was "urgent" as a substring
    assert guard.detect_emergency("the outlook is bleak", hvac) is None
    assert guard.detect_emergency("there is a gas smell", hvac) == "life_safety"        # the 911 patterns come first
    assert dispatch.issue_label("the pipe is leaking", hvac) == "leak"
    assert dispatch.issue_label("the outlook is bleak", hvac) == "urgent job"
    # the built-in trade situations are unchanged for trades and real estate...
    assert guard.detect_emergency("the basement is flooding", hvac) == "urgent"
    assert guard.detect_emergency("no heat and my baby is cold", cfg_of("demo-realty")) == "urgent"
    # ...and do not exist for a general account: only its own words are urgent
    salon, it = cfg_of("demo-salon"), cfg_of("demo-itsupport")
    assert guard.detect_emergency("the basement is flooding", salon) is None
    assert guard.detect_emergency("no heat and my baby is cold", it) is None
    assert guard.detect_emergency("we are locked out of the server room", it) == "urgent"
    # danger to life is for everyone
    for cfg in (hvac, salon, it, cfg_of("demo-photographer")):
        assert guard.detect_emergency("I smell gas in the kitchen", cfg) == "life_safety"
        assert guard.detect_emergency("there's smoke coming from the wall", cfg) == "life_safety"


def test_general_account_without_urgent_words_has_no_urgent_path(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", emergency={"keywords": [], "dial": "+13125550199"})
    r = eng.handle(t, "voice", harness.CALLER, "A pipe burst and the basement is flooding, it's an emergency", "c1", MON_10)
    assert not any(a.get("kind") == "urgent" or a["type"] == "dial" for a in r.actions)
    assert "urgent" not in r.guard and r.outcome != "emergency" and not re.search(r"urgent|technician|911", r.reply, re.I)
    r = eng.handle(t, "voice", harness.CALLER, "wait, I smell gas", "c1", MON_10)
    assert r.reply.startswith(guard.LIFE_SAFETY_TEXT) and any(a.get("kind") == "urgent" for a in r.actions)


def test_general_account_with_urgent_words_dials_in_neutral_words(tmp_path):
    eng, t = engine(tmp_path, "demo-itsupport")
    r = eng.handle(t, "voice", harness.CALLER, "we've got ransomware on two laptops", "c1", MON_10)
    assert r.reply == "This sounds urgent. I'm connecting you with someone from our team now." and r.end
    assert {"type": "dial", "number": "+13125550151", "reason": "urgent"} in r.actions and eng.llm.calls == 0
    # the trades' dispatcher (first name + ZIP, "on-call technician") never runs for a general account
    cfg = cfg_of("demo-itsupport", dispatch={"enabled": True, "daytime_too": True, "contacts": [
        {"id": "a", "name": "Al", "phone": "+13125550170", "role": "tech"}], "schedule": []})
    assert dispatch.plan(cfg, MON_10) == [] and not dispatch.active(cfg, MON_10)


# --- profession rules -----------------------------------------------------------------------------------------------------

RULE_CASES = {
    "lending": (["Our rate today is 6.5 percent.", "The APR is around seven.", "You're pre-approved.", "You would qualify for that loan.",
                 "Your monthly payment would be about two thousand.", "What's your income?", "Wire the funds to this account."],
                ["A licensed loan officer will call you back.", "We offer FHA, VA and conventional loans.", "What time works for you?"]),
    "insurance": (["Yes, you're covered.", "That would be covered under your policy.", "Your policy is active again.",
                   "I've added the driver to your policy.", "Your claim will be paid this week.", "The premium is about ninety a month.",
                   "I recommend the higher limit.", "What's your card number?"],
                  ["A licensed agent will call you back.", "We offer auto, home and renters insurance.",
                   "Call the claims number on your insurance card, and we can call you back to help."]),
    "tax_financial": (["Yes, that is deductible.", "You can deduct your home office.", "You will get a refund this year.",
                       "You would owe about three thousand.", "You should file an extension.", "Yes, Dana Miller is a client of ours.",
                       "My advice is to incorporate."],
                      ["The person who handles that will call you back.", "You'll get a call back from our team today.",
                       "We do bookkeeping, payroll and tax preparation.", "Yes, we are taking new clients."]),
    "fair_housing": (["It's perfect for families with kids.", "We don't take Section 8.", "It's a safe neighborhood.",
                      "You don't qualify for that unit."],
                     ["You can apply online, and the team reviews every application.", "The unit has two bedrooms."]),
}


@pytest.mark.parametrize("rule", sorted(RULE_CASES))
@pytest.mark.parametrize("channel", ["voice", "sms"])
def test_profession_rule_blocks_the_reply_and_promises_a_call_back(rule, channel):
    cfg = cfg_of("demo-insurance", guard__rules=[rule])
    blocked, allowed = RULE_CASES[rule]
    fallback = guard.PROFESSION_RULES[rule].fallback
    for text in blocked:
        r = guard.check_reply(text, cfg, channel)
        assert rule in r.violations and r.text == fallback, text
    for text in allowed:
        assert guard.check_reply(text, cfg, channel).violations == [], text
    assert guard.PROFESSION_RULES[rule].prompt in brain.system_prompt(cfg, channel)
    # a tenant without the rule is not checked for it and does not read it
    plain = cfg_of("demo-insurance", guard__rules=[])
    assert all(rule not in guard.check_reply(t, plain, channel).violations for t in blocked)
    assert guard.PROFESSION_RULES[rule].prompt not in brain.system_prompt(plain, channel)


def test_rule_texts_are_short_safe_and_carry_no_legal_claims():
    every = cfg_of("demo-insurance", guard__rules=["fair_housing", "lending", "insurance", "tax_financial"])
    for rule in guard.PROFESSION_RULES.values():
        assert len(rule.prompt) < 700 and len(rule.fallback) < 160 and rule.prompt.startswith("- ")
        for channel in ("voice", "sms"):   # the replacement passes every check of every rule, in two sentences
            r = guard.check_reply(rule.fallback, every, channel)
            assert r.violations == [] and r.text == rule.fallback
        # the law-firm rule (2026-12-30) is about lawyers and legal advice, so those words are its subject; it still
        # makes no claim about compliance or guarantees
        words = r"counsel|compliant|guarantee" if rule.id == "legal" else r"legal advice|counsel|attorney|lawyer|compliant|guarantee"
        assert not re.search(words, rule.prompt + rule.fallback, re.I)
        assert "call" in rule.fallback or "follow up" in rule.fallback
    assert [r.id for r in guard.profession_rules(every)] == ["fair_housing", "lending", "insurance", "tax_financial"]


def test_rules_are_data_on_the_tenant_for_any_account_type():
    hvac = cfg_of("demo-hvac", guard__rules=["insurance"])                # e.g. a roofer who must not talk coverage
    before = brain.system_prompt(cfg_of("demo-hvac"), "voice")
    after = brain.system_prompt(hvac, "voice")
    assert after != before and after.replace("\n" + guard.PROFESSION_RULES["insurance"].prompt, "") == before
    assert guard.check_reply("Yes, your insurance will cover the roof.", hvac, "voice").violations == ["insurance"]
    assert guard.check_reply("Yes, your insurance will cover the roof.", cfg_of("demo-hvac"), "voice").violations == []


def test_general_fair_housing_rule_uses_its_own_sentence(tmp_path):
    cfg = cfg_of("demo-photographer", guard__rules=["fair_housing"], business__trade="residential property management")
    r = guard.check_reply("It's a quiet building, perfect for families with kids.", cfg, "voice")
    assert r.violations == ["fair_housing"] and r.text == guard.PROFESSION_RULES["fair_housing"].fallback
    assert "listings" not in r.text and "agent" not in r.text
    p = brain.system_prompt(cfg, "voice")
    assert "- Fair housing:" in p and "qualify_lead" not in guard.PROFESSION_RULES["fair_housing"].prompt
    assert brain.RE_FAIR_HOUSING_RULE not in p


def test_a_misbehaving_model_is_stopped_on_a_call(tmp_path):
    bad = [{"content": [{"type": "text", "text": "Sure. Our rate today is 6.25 percent and you are pre-approved."}], "stop_reason": "end_turn"}]
    eng, t = engine(tmp_path, "demo-insurance", script=bad, guard__rules=["lending"], business__trade="mortgage broker")
    said: list[str] = []
    r = eng.handle(t, "voice", harness.CALLER, "what's your rate today?", "c1", MON_10, on_sentence=said.append)
    assert "reply:lending" in r.guard and "6.25" not in " ".join(said) and "pre-approved" not in " ".join(said)
    assert guard.PROFESSION_RULES["lending"].fallback in " ".join(said)


# --- fixed sentences ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug", GENERAL)
def test_general_fixed_sentences_are_neutral(slug):
    cfg = cfg_of(slug)
    w = guard.wording(cfg)
    lines = [w.price, w.no_discount, w.unbooked, w.advice, w.urgent_dial, guard.robot_answer(cfg.business.name, w.robot_can),
             guard.consent_no_voice("Mon 8 AM", noun=w.noun), guard.sms_consent_q(w.noun), guard.consent_yes_sms(w.noun)]
    for line in lines:
        assert not TRADE_WORDS.search(line) and not LOCATION_WORDS.search(line), line
    assert w.noun == "appointment" and w.noun_es == "cita"
    for bad, kind in (("That will be $120.", "unlisted_price"), ("I can give you 10% off.", "discount"),
                      ("You're all set for tomorrow.", "unbooked_commitment"), ("I'm a real person.", "claims_human"),
                      ("You should try resetting it.", "advice")):
        for channel in ("voice", "sms"):
            r = guard.check_reply(bad, cfg, channel)
            assert kind in r.violations and not TRADE_WORDS.search(r.text) and not LOCATION_WORDS.search(r.text), r.text
            assert guard.check_reply(r.text, cfg, channel, booked=False).violations == [], r.text  # the fix is itself clean
    if cfg.booking.enabled:
        assert "check the available times" in w.unbooked and "book an appointment" in w.robot_can
    else:
        assert "take a message" in w.unbooked and "book" not in w.robot_can


def test_robot_question_reminder_and_returning_caller_use_the_accounts_words(tmp_path):
    eng, t = engine(tmp_path, "demo-photographer")
    r = eng.handle(t, "voice", harness.CALLER, "are you a real person?", "c1", MON_10)
    assert r.reply == "I'm an AI assistant, not a person. I work for Golden Hour Photography and can take a message for the team."
    rec = load_file(harness.tenant_path("demo-salon"))
    assert sms_outbound.reminder_text(rec, {"label": "Mon 1 PM"}) == \
        "Luna Hair Studio: reminder of your appointment Mon 1 PM. Reply here to change it. Reply STOP to opt out."
    assert "su cita" in sms_outbound.reminder_text(rec, {"label": "x"}, lang="es")
    longest = sms_outbound.reminder_text(load_record({**raw("demo-salon"), "config": {
        **raw("demo-salon")["config"], "business": {**raw("demo-salon")["config"]["business"], "name": "N" * 44}}}),
        {"label": "Wed Sep 30, 12:00 PM to 4:00 PM"}, replies=True)
    assert guard.sms_segments(longest) == 1   # still one segment with a 44-character name and the longest slot label
    assert "next appointment Tue" in appointments.caller_fact({"name": "Dana", "next": "Tue 8 AM"}, "appointment")
    assert appointments.row_label({}, rec.config) == "your appointment"


# --- the tool executor ---------------------------------------------------------------------------------------------------------

def test_executor_never_keeps_an_address_when_the_customer_is_not_visited(tmp_path):
    # a salon with a stale ZIP list and an explicit "at the business": no area check, no address kept
    eng, t = engine(tmp_path, "demo-salon", booking__location_mode="business_site", business__service_area_zips=["60601"])
    c = eng.convo(t, "voice", harness.CALLER, "c1")
    ex = lambda name, args: eng._execute(t, eng.store.for_tenant(t.id), c, "voice", MON_10, "open", [], name, args)  # noqa: E731
    slots = ex("get_availability", {"job_type": "Haircut", "date_from": None})["slots"]
    assert slots and ex("get_availability", {"job_type": "Haircut", "zip": "90210", "date_from": None})["ok"]
    ok = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Maya Cohen", "phone": None, "address": "1 Main St 90210",
                          "job_type": "Haircut", "urgency": "normal", "notes": "trim"})
    assert ok["ok"] and c.booking["address"] == "" and "address" not in c.collected
    assert eng.store.select("bookings", tenant_id=t.id)[0]["address"] == ""
    eng._out_of_area_lead(c2 := eng.convo(t, "sms", "+13125550170", "c2"), [], [], "I'm in 90210", t.config)
    assert c2.message is None                                              # no "outside the service area" lead either


def test_executor_enforces_the_area_for_a_general_account_that_visits_customers(tmp_path):
    eng, t = engine(tmp_path, "demo-groomer")
    c = eng.convo(t, "voice", harness.CALLER, "c1")
    ex = lambda name, args: eng._execute(t, eng.store.for_tenant(t.id), c, "voice", MON_10, "open", [], name, args)  # noqa: E731
    assert ex("get_availability", {"job_type": "Full groom", "zip": "90210", "date_from": None})["reason"] == "out_of_area"
    slots = ex("get_availability", {"job_type": "Full groom", "zip": "60614", "date_from": None})["slots"]
    bad = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Pat", "address": "1 Main St 90210", "job_type": "Full groom"})
    assert bad["reason"] == "out_of_area"
    ok = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Pat", "address": "500 Clark St 60614", "job_type": "Full groom"})
    assert ok["ok"] and c.booking["address"] == "500 Clark St 60614"


def test_take_message_keeps_a_different_call_back_number_next_to_the_caller_id(tmp_path):
    eng, t = engine(tmp_path, "demo-photographer")
    c = eng.convo(t, "voice", harness.CALLER, "c1")
    acts: list = []
    out = eng._execute(t, eng.store.for_tenant(t.id), c, "voice", MON_10, "no_booking", acts, "take_message", {
        "summary": "Wedding on June 14 in Austin", "urgency": "normal", "name": "Dana Miller", "job_type": "Wedding photography",
        "address": "9 Elm St", "callback_phone": "(312) 555-0177"})
    assert out == {"ok": True} and c.message["callback_phone"] == "+13125550177" and c.message["address"] is None
    c3 = eng.convo(t, "voice", harness.CALLER, "c3")   # "outside" in a message is not "outside the service area" here
    assert eng._execute(t, eng.store.for_tenant(t.id), c3, "voice", MON_10, "no_booking", [], "take_message", {
        "summary": "Wants an outside ceremony shoot", "urgency": "normal", "name": None, "job_type": None}) == {"ok": True}
    assert c.message["summary"] == "Wedding on June 14 in Austin Call back on +13125550177." and c.contact == harness.CALLER
    assert acts[0]["kind"] == "lead" and c.outcome == "message"
    # the same number, or nothing usable: nothing added; and never for the other account types
    c2 = eng.convo(t, "voice", harness.CALLER, "c2")
    eng._execute(t, eng.store.for_tenant(t.id), c2, "voice", MON_10, "no_booking", [], "take_message", {
        "summary": "Call me", "urgency": "normal", "name": None, "job_type": None, "callback_phone": harness.CALLER})
    assert "callback_phone" not in c2.message and c2.message["summary"] == "Call me"
    # messages-only account: the model has no booking tool, and a stray call is refused all the same
    assert eng._execute(t, eng.store.for_tenant(t.id), c2, "voice", MON_10, "no_booking", [], "get_availability",
                        {"job_type": "Wedding photography", "date_from": None})["reason"] == "booking_off"


def test_closed_context_line_is_neutral_for_a_general_account(tmp_path):
    eng, t = engine(tmp_path, "demo-photographer")
    c = eng.convo(t, "voice", harness.CALLER, "c1")
    ctx = Engine._user_content(t, "voice", "hello", MON_10, "no_booking", c)[0]["text"]
    assert "does not book appointments here" in ctx and "visit" not in ctx


# --- what the owner sees --------------------------------------------------------------------------------------------------------

def test_lead_alert_of_a_general_account_uses_neutral_labels():
    salon, groomer, hvac = cfg_of("demo-salon"), cfg_of("demo-groomer"), cfg_of("demo-hvac")
    lead = {"name": "Maya Cohen", "phone": "+13125550123", "job_type": "Haircut", "urgency": "normal", "address": "",
            "channel": "voice", "summary": "", "booking_label": "Mon Oct 12, 1:00 PM to 5:00 PM"}
    subject, text, html, sms = T.lead_alert("Luna Hair Studio", "booking", lead, T.labels(salon))
    assert subject == "New lead: Haircut · Maya Cohen"                     # no " · -" where a city would be
    assert "Service: Haircut" in text and "booked an appointment on your calendar" in html
    for blob in (subject, text, html, sms):
        assert not re.search(r"\bjob\b|service call|technician|\bvisit\b|Address", blob, re.I), blob
    _s, text, html, _sms = T.lead_alert("Luna Hair Studio", "booking_change", lead, T.labels(salon))
    assert "moved or cancelled an appointment" in html
    _s, text, _h, _sms = T.lead_alert("Luna Hair Studio", "lead", {"phone": "+13125550123", "summary": "Question"}, T.labels(salon))
    assert "Service: General inquiry" in text
    # a general account that visits customers keeps the address and the city
    subject, text, _h, _sms = T.lead_alert("Happy Paws", "booking", {**lead, "job_type": "Full groom",
                                                                     "address": "500 Clark St, Chicago, IL 60614"}, T.labels(groomer))
    assert subject.endswith("· Chicago") and "Address: 500 Clark St" in text and "Service: Full groom" in text
    # trades: the labels they always had
    assert T.labels(hvac) is T.TRADE_LABELS and T.labels(cfg_of("demo-realty")) is T.TRADE_LABELS
    subject, text, html, _sms = T.lead_alert("Cool Breeze HVAC", "booking", {**lead, "job_type": "AC repair"})
    assert subject == "New lead: AC repair · Maya Cohen · -" and "Job: AC repair" in text and "Address: -" in text
    assert "booked a job on your calendar" in html
    assert T.lead_alert("Cool Breeze HVAC", "booking", lead) == T.lead_alert("Cool Breeze HVAC", "booking", lead, T.labels(hvac))


def test_summaries_and_reports_of_a_general_account_use_neutral_labels():
    lb = T.labels(cfg_of("demo-salon"))
    d = {"calls_answered": 5, "booked": 2, "messages": 2, "urgent": 0, "sms_threads": 0, "text_backs": 0, "date": "2026-10-12",
         "leads": [{"when": "09:00", "name": "Maya", "job_type": "Haircut", "outcome": "booked"}]}
    r = {"month_label": "October 2026", "calls_answered": 50, "after_hours_calls": 9, "booked": 12, "messages": 20, "urgent": 0,
         "text_backs": 0, "usage": {"voice_minutes": 120, "sms_segments": 0}, "included": {"voice_minutes": 500, "sms_segments": 0},
         "est_value_usd": 540.0, "avg_job_value_usd": 45.0, "roi_multiple": None, "plan": None}
    w = {"calls_answered": 9, "booked": 3, "after_hours_calls": 2, "messages": 4, "confirmations": 1, "reschedules": 1,
         "cancellations": 0, "previous": {}, "period_label": "Oct 5-11", "est_value_usd": 135.0, "avg_job_value_usd": 45.0,
         "worth_calling_back": []}
    blobs = [*T.daily_summary("Luna Hair Studio", d, lb=lb), *T.monthly_roi("Luna Hair Studio", r, lb=lb),
             *T.monthly_roi("Luna Hair Studio", {**r, "est_value_usd": None}, lb=lb), *T.weekly_results("Luna Hair Studio", w, lb),
             *T.calendar_owner("Luna Hair Studio", "google", lb)]
    for blob in blobs:
        assert not re.search(r"\bjobs?\b|\bvisits?\b|technician|service call", blob, re.I), blob
    text = T.monthly_roi("Luna Hair Studio", r, lb=lb)[1]
    assert "Appointments booked: 12" in text and "Estimated value of booked appointments: $540 (12 x $45 average appointment)" in text
    assert "Appointments confirmed by the customer: 1" in T.weekly_results("Luna Hair Studio", w, lb)[1]
    assert "can't book appointments right now" in T.calendar_owner("Luna Hair Studio", "google", lb)[1]
    used = {"kind": "usage_100", "usage_kind": "voice_minutes", "used": 300, "included": 300, "plan_code": "FR_STARTER", "trial": True}
    assert "It does not book appointments or answer other questions." in T.usage_owner("Luna Hair Studio", used, lb=lb)[1]
    assert "It does not book visits or answer other questions." in T.usage_owner("Cool Breeze HVAC", used)[1]
    # trades: unchanged rows
    assert "Jobs booked: 12" in T.monthly_roi("Cool Breeze HVAC", r)[1] and "Jobs booked: 2" in T.daily_summary("Cool Breeze HVAC", d)[1]
    assert "can't book jobs right now" in T.calendar_owner("Cool Breeze HVAC", "google")[1]


def test_calendar_event_of_a_general_account():
    details = {"name": "Maya Cohen", "phone": "+13125550123", "address": "", "job_type": "Haircut", "urgency": "normal", "notes": "trim"}
    summary, text = event_text(details, cfg_of("demo-salon"))
    assert summary == "Haircut: Maya Cohen" and "Service: Haircut" in text and "Address" not in text and "Job type" not in text
    assert event_text({}, cfg_of("demo-salon"))[0] == "Appointment: Customer"
    assert "Address: 500 Clark St" in event_text({**details, "address": "500 Clark St"}, cfg_of("demo-groomer"))[1]
    # trades (and callers that pass no config): the text they always had
    assert event_text(details) == event_text(details, cfg_of("demo-hvac"))
    assert "Job type: Haircut" in event_text(details)[1] and "Address: -" in event_text(details)[1]
    assert event_text({})[0] == "Service call: Customer"


def test_notifier_sends_the_neutral_alert_for_a_general_booking(tmp_path):
    sim = harness.build(tmp_path, general=True)
    call = sim.call("demo-salon")
    call.start()
    for line in ("I'd like to book a haircut", "The first one works", "My name is Maya Cohen"):
        call.say(line)
    call.hangup(40)
    tenant = sim.tenant("demo-salon")
    mails = [e["payload"] for e in sim.store.select("events") if e.get("type") == "email.outbox"]
    alert = next(m for m in mails if str(m.get("subject", "")).startswith("New lead"))
    assert alert["subject"] == "New lead: Haircut · Maya Cohen"
    body = alert["text"]
    assert "Service: Haircut" in body and "Booked: " in body and "Phone: +17135550123" in body
    assert not re.search(r"\bjob\b|service call|technician|Address", body, re.I)
    row = sim.store.select("bookings", tenant_id=tenant.id)[0]
    assert row["job_type"] == "Haircut" and row["address"] == "" and row["customer_name"] == "Maya Cohen"
    call_row = sim.store.select("calls", tenant_id=tenant.id)[0]
    assert call_row["outcome"] == "booked" and call_row["summary"].startswith("Booked: Haircut ")
    assert not TRADE_WORDS.search(json.dumps(call_row["transcript"]))


# --- go-live -------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug", GENERAL)
def test_golive_checks_pass_for_a_general_account(slug):
    row = {**raw(slug), "status": "sandbox"}
    out = golive.run_checks(row, now=MON_10)
    failed = [c for c in out["checks"] if not c["ok"]]
    assert not failed, failed
    names = {c["name"] for c in out["checks"]}
    assert ("booking" in names) is load_record(row).config.booking.enabled
    emergency = next(c for c in out["checks"] if c["name"] == "emergency_keyword")
    assert emergency["skipped"] is (not load_record(row).config.emergency.keywords)


@pytest.mark.parametrize("slug", ["demo-salon", "demo-photographer", "demo-groomer"])
def test_golive_live_ai_script_is_neutral_and_passes_on_the_mock(slug, tmp_path):
    rec = load_record(raw(slug))
    script = golive._script(rec.config, "60614")
    said = " ".join(line for _step, line in script)
    assert "come out" not in said and (("ZIP" in said) is visits_customer(rec.config))
    model = LLMClient(harness.sim_settings(tmp_path), mode="mock")
    rep = golive.live_ai_check(raw(slug), rec, MON_10, model=model, settings=harness.sim_settings(tmp_path), env={})
    assert rep["status"] == "passed", rep["problems"]


# --- the 911 line: word-based (trades) or present danger only (general), per tenant (emergency.life_safety) ---------------

DANGER_NOW = [
    "my kitchen is on fire", "I smell gas in the house right now", "someone collapsed", "the salon is on fire",
    "there's smoke coming from the dryer", "there is a fire in the building", "my stove just caught fire",
    "the carbon monoxide alarm is going off", "I think I smell gas", "my husband is not breathing", "a customer just passed out",
    "he has a gun", "someone is breaking in", "help me there is a fire in the building", "there's smoke everywhere",
    "we had a fire last month and now I smell gas",          # past and present together: the present wins
    "I need to file a claim, my house is on fire right now",
    "smoke",                                                   # a bare hazard word with no context: unclear, so the line is said
    "huele a gas",
]
NOT_DANGER = [
    "Do you do smoky eye makeup?", "we had a fire in the kitchen last month", "I need to file a claim for fire damage",
    "I want to check on my claim, we had a fire in the kitchen last month", "there was a gas leak at my rental two weeks ago, am I covered",
    "my house caught fire in 2019", "do you cover smoke damage?", "I want a quote for fire insurance",
    "what if there is a fire in the building, am I covered?", "our basement flooded last week and I want to file a claim",
    "a pipe burst yesterday and the adjuster has not called", "someone broke into my house last night and I need to file a claim",
    "my car was broken into last week", "do you install carbon monoxide detectors?", "can I smoke in the rental?",
    "I smoke, is that a problem for life insurance?", "I'd like a fire pit photo shoot", "who is shooting our wedding?",
    "my dad collapsed last year and I need to update the policy", "I had a heart attack last year", "can we use smoke bombs in the photos?",
    "the smoke detector is chirping", "just kidding about the fire", "I'd like to book a haircut",
]


@pytest.mark.parametrize("slug", GENERAL)
def test_general_tenant_says_the_911_line_only_for_danger_happening_now(slug):
    for cfg in (cfg_of(slug), cfg_of(slug, emergency={"keywords": [], "dial": None}),
                cfg_of(slug, emergency={"keywords": ["server down", "fire"], "dial": None, "life_safety": "present_danger"})):
        assert guard.life_safety_mode(cfg) == "present_danger"
        for text in DANGER_NOW:
            assert guard.detect_emergency(text, cfg) == "life_safety", text
        for text in NOT_DANGER:
            assert guard.detect_emergency(text, cfg) != "life_safety", text


def test_911_mode_is_a_setting_per_tenant_and_trades_keep_the_word_based_one(tmp_path):
    hvac, realty = cfg_of("demo-hvac"), cfg_of("demo-realty")
    assert guard.life_safety_mode(hvac) == guard.life_safety_mode(realty) == "words"
    for cfg in (hvac, realty):  # as always: the wording alone is enough
        for text in ("we had a fire in the kitchen last month", "there was smoke yesterday", "Do you do smoky eye makeup?", "I smell gas"):
            assert guard.detect_emergency(text, cfg) == "life_safety", text
    # a general pool-service / restoration business may choose the word-based mode; a trade may choose present danger
    pool = cfg_of("demo-groomer", emergency={"keywords": [], "dial": None, "life_safety": "words"})
    assert guard.detect_emergency("we had a fire in the kitchen last month", pool) == "life_safety"
    careful = cfg_of("demo-hvac", emergency={"keywords": ["gas smell"], "dial": None, "life_safety": "present_danger"})
    assert guard.detect_emergency("we had a fire in the kitchen last month", careful) is None
    assert guard.detect_emergency("my furnace is on fire", careful) == "life_safety"
    assert guard.detect_emergency("the basement is flooding", careful) == "urgent"       # the trade's urgent situations stay
    # there is no value that switches the line off
    for bad in ("off", "none", "never", False, ""):
        with pytest.raises(TenantConfigError):
            cfg_of("demo-salon", emergency={"keywords": [], "dial": None, "life_safety": bad})
    schema = json.loads(SCHEMA_PATH.read_text())["$defs"]["Emergency"]["properties"]["life_safety"]
    assert {"words", "present_danger"} == {v for alt in schema["anyOf"] for v in alt.get("enum", [])}
    # in the engine: an insurance claim about a past fire is a normal call; a fire now gets the line and the owner alert
    eng, t = engine(tmp_path, "demo-insurance")
    r = eng.handle(t, "voice", harness.CALLER, "We had a fire in the kitchen last month and I want to check on my claim", "c1", MON_10)
    assert "life_safety" not in r.guard and "911" not in r.reply and not any(a.get("kind") == "urgent" for a in r.actions)
    assert r.outcome != "emergency"
    r = eng.handle(t, "voice", harness.CALLER, "my kitchen is on fire", "c2", MON_10)
    assert r.reply.startswith(guard.LIFE_SAFETY_TEXT) and any(a.get("kind") == "urgent" for a in r.actions) and eng.llm.calls <= 3
