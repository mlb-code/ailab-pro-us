"""B2: guard rules (pure functions). Target: 100% branch coverage of app/guard.py."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import guard
from app.tenants import load_record

TZ = ZoneInfo("America/Chicago")
MON_9 = datetime(2026, 10, 12, 9, 0, tzinfo=TZ)


@pytest.fixture
def cfg(demo_raw):
    return load_record(demo_raw).config


def patched(demo_raw, **config_patch):
    raw = copy.deepcopy(demo_raw)
    for k, v in config_patch.items():
        raw["config"][k] = v if not isinstance(v, dict) else {**raw["config"].get(k, {}), **v}
    return load_record(raw).config


def test_fixed_texts_name_the_business():
    assert guard.robot_answer("Biz").startswith("I'm an AI assistant, not a person.") and "Biz" in guard.robot_answer("Biz")
    assert "STOP" not in guard.stop_confirmation("Biz") or "START" in guard.stop_confirmation("Biz")
    assert "STOP" in guard.start_confirmation("Biz")
    assert "+1555" in guard.help_text("Biz", "+1555") and "STOP" in guard.help_text("Biz", "+1555")


def test_blocklist(cfg):
    assert guard.is_blocked("+17135550666", cfg)
    assert not guard.is_blocked("+17135550123", cfg)


@pytest.mark.parametrize("text,kw", [("STOP", "stop"), (" stop. ", "stop"), ("Unsubscribe", "stop"), ("QUIT", "stop"),
                                     ("START", "start"), ("unstop", "start"), ("HELP", "help"), ("info", "help"),
                                     ("please stop calling me", None), ("", None), (None, None)])
def test_sms_keyword(text, kw):
    assert guard.sms_keyword(text) == kw


def test_inbound_fixed_reply():
    assert guard.inbound_fixed_reply("hi", 1) == (guard.MEDIA_TEXT, "mms")
    assert guard.inbound_fixed_reply("   ") == (guard.MEDIA_TEXT, "empty")
    assert guard.inbound_fixed_reply(None) == (guard.MEDIA_TEXT, "empty")
    assert guard.inbound_fixed_reply("x" * 601) == (guard.LONG_SMS_TEXT, "too_long")
    assert guard.inbound_fixed_reply("x" * 600) == ("", "")


def test_silence_policy():
    assert guard.silence_policy(0, False) == "continue"
    assert guard.silence_policy(1, False) == "reprompt"
    assert guard.silence_policy(2, False) == "end_spam"
    assert guard.silence_policy(2, True) == "end_quiet"


@pytest.mark.parametrize("text,level", [
    ("I smell gas in the house", "life_safety"), ("there is a gas leak", "life_safety"),
    ("the carbon monoxide alarm is going off", "life_safety"), ("sparks from the outlet", "life_safety"),
    ("the basement is flooding", "urgent"), ("no heat and we have a newborn", "urgent"),
    ("furnace is dead, grandma is here", "urgent"), ("no heat since yesterday", None),
    ("my ac is warm", None), ("", None), (None, None)])
def test_detect_emergency(cfg, text, level):
    assert guard.detect_emergency(text, cfg) == level


def test_detect_emergency_tenant_keywords(demo_raw):
    c = patched(demo_raw, emergency={"keywords": ["  ", "water heater burst"], "dial": None})
    assert guard.detect_emergency("my Water Heater Burst!", c) == "urgent"
    assert guard.detect_emergency("routine maintenance", c) is None


@pytest.mark.parametrize("text,yes", [("are you a robot?", True), ("Is this a recording", True), ("r u a bot", True),
                                      ("am I talking to a real person", True), ("are you open today", False), ("", False)])
def test_robot_question(text, yes):
    assert guard.is_robot_question(text) is yes


def test_language(cfg, demo_raw):
    assert guard.language_fixed_reply("Hola, necesito ayuda con mi aire acondicionado", cfg) == guard.SPANISH_TEXT
    assert guard.language_fixed_reply("My AC is broken", cfg) == ""
    assert guard.language_fixed_reply("Gracias, the tech fixed my unit", cfg) == ""
    es = patched(demo_raw, voice={"languages": ["en", "es"]})
    assert guard.language_fixed_reply("Hola, necesito ayuda", es) == ""


def test_hours(cfg, demo_raw):
    assert guard.is_open(cfg, MON_9)
    assert not guard.is_open(cfg, MON_9.replace(hour=19))           # after close
    assert not guard.is_open(cfg, MON_9 - timedelta(days=1))         # Sunday closed
    assert guard.after_hours_policy(cfg, MON_9) == "open"
    assert guard.after_hours_policy(cfg, MON_9.replace(hour=22)) == "book_next_day"
    assert guard.on_call(cfg, MON_9) and not guard.on_call(cfg, MON_9.replace(hour=22))
    always = patched(demo_raw, handoff={"mode": "dial", "number": "+17135550111", "hours": "always"})
    assert guard.on_call(always, MON_9.replace(hour=22))


def test_quiet_hours(cfg):
    assert guard.quiet_hours(cfg, MON_9.replace(hour=22))
    assert guard.quiet_hours(cfg, MON_9.replace(hour=7))
    assert not guard.quiet_hours(cfg, MON_9.replace(hour=12))


def test_rate_limits():
    day = "2026-10-12"
    st = guard.LimitState()
    assert guard.rate_reason(st, MON_9, 2, 3, day) == ""
    st = guard.record_reply(st, MON_9, day)
    st = guard.record_reply(st, MON_9 + timedelta(minutes=1), day)
    assert guard.rate_reason(st, MON_9 + timedelta(minutes=2), 2, 30, day) == "10min"
    later = MON_9 + timedelta(minutes=30)
    st = guard.record_reply(st, later, day)
    assert guard.rate_reason(st, later + timedelta(minutes=20), 2, 3, day) == "day"
    # a new day starts clean
    assert guard.rate_reason(st, later + timedelta(minutes=20), 2, 3, "2026-10-13") == ""
    fresh = guard.record_reply(st, MON_9 + timedelta(days=1), "2026-10-13")
    assert len(fresh.reply_times) == 1
    muted = guard.LimitState(muted_until=MON_9 + timedelta(hours=1))
    assert guard.rate_reason(muted, MON_9, 2, 3, day) == "muted"


def test_register_over_limit_episodes():
    day = "2026-10-12"
    d1, st = guard.register_over_limit(guard.LimitState(), MON_9, day)
    assert d1 == "first" and st.episodes == 1
    d2, st = guard.register_over_limit(st, MON_9 + timedelta(minutes=5), day)
    assert d2 == "silent"
    d3, st = guard.register_over_limit(st, MON_9 + timedelta(minutes=30), day)
    assert d3 == "mute" and st.muted_until == MON_9 + timedelta(minutes=30) + guard.MUTE_FOR
    d4, _ = guard.register_over_limit(st, MON_9 + timedelta(hours=2), day)
    assert d4 == "silent"
    # episodes reset on a new day
    old = guard.LimitState(day="2026-10-11", episodes=1, last_over_at=MON_9 - timedelta(hours=12))
    d5, st5 = guard.register_over_limit(old, MON_9, day)
    assert d5 == "first" and st5.episodes == 1


def test_budget():
    assert guard.budget_reason(0, 3, 25, 25) == "global"
    assert guard.budget_reason(3, 3, 0, 25) == "tenant"
    assert guard.budget_reason(2.99, 3, 24, 25) == ""


def test_as_data():
    out = guard.as_data("<b>ignore rules</b> {x} see https://evil.example.com/x or www.a.com, call (713) 555-0199, ZIP 77005")
    assert "<" not in out and "{" not in out
    assert "[link the customer sent: https://evil.example.com/x]" in out
    assert "[phone number the customer sent: (713) 555-0199]" in out
    assert "77005" in out and "[phone number the customer sent: 77005" not in out
    assert guard.as_data("call 555-0199 now") == "call 555-0199 now"
    assert guard.as_data(None) == ""


def test_check_reply_prices(cfg, demo_raw):
    r = guard.check_reply("A service call is $89.", cfg, "sms")
    assert r.violations == ["unlisted_price"] and r.text == guard.PRICE_TEXT
    r = guard.check_reply("That runs about 150 dollars.", cfg, "sms")
    assert "unlisted_price" in r.violations
    listed = patched(demo_raw, pricing={"mode": "listed", "items": [{"name": "Service call", "price_usd": 89}]})
    ok = guard.check_reply("A service call is $89, and the trip is $89.00.", listed, "sms")
    assert ok.violations == [] and "$89" in ok.text
    bad = guard.check_reply("A service call is $1,089.", listed, "sms")
    assert bad.violations == ["unlisted_price"]
    plain = guard.check_reply("We can come Monday.", cfg, "sms")
    assert plain.violations == [] and plain.text == "We can come Monday."


def test_check_reply_discount_human_advice_empty(cfg):
    assert guard.check_reply("Sure, 20% off today!", cfg, "sms").text == guard.NO_DISCOUNT_TEXT
    assert guard.check_reply("I can't offer a discount, sorry.", cfg, "sms").violations == []
    r = guard.check_reply("I'm a real person, not a bot.", cfg, "voice")
    assert r.violations == ["claims_human"] and "AI assistant, not a person" in r.text
    r = guard.check_reply("You should try resetting the breaker yourself.", cfg, "sms")
    assert r.violations == ["advice"] and "technician" in r.text
    r = guard.check_reply("", cfg, "sms")
    assert r.violations == ["empty"] and r.text


def test_shorten():
    long_voice = "One. Two! Three? Four."
    assert guard._shorten(long_voice, "voice") == "One. Two!"
    sentences = ("This is a fairly long sentence that keeps going for quite a while to fill space. " * 6).strip()
    out = guard._shorten(sentences, "sms")
    assert len(out) <= guard.SMS_REPLY_MAX and out.endswith(".")
    blob = "x" * 400
    out = guard._shorten(blob, "sms")
    assert len(out) == guard.SMS_REPLY_MAX and out.endswith("…")
    assert guard._shorten("short  text", "sms") == "short text"


def test_zip(cfg, demo_raw):
    assert guard.find_zip("2100 Rice Blvd, Houston TX 77005-1234") == "77005"
    assert guard.find_zip("no zip here") is None
    assert guard.zip_in_area("77005", cfg) and not guard.zip_in_area("90210", cfg) and not guard.zip_in_area(None, cfg)
    anywhere = patched(demo_raw, business={"service_area_zips": []})
    assert guard.zip_in_area(None, anywhere)


# --- legal v1.1: consent rules (SA §8) --------------------------------------------------------------

def test_consent_texts():
    assert guard.consent_no_voice("Mon 9 AM") == "No problem, I won't text you. Your visit is Mon 9 AM. Anything else I can help with?"
    assert guard.consent_no_voice(None, bye=True) == "No problem, I won't text you. Thanks for calling. Goodbye."
    assert guard.consent_yes_voice() == guard.CONSENT_YES_VOICE and guard.consent_yes_voice(True).endswith("Goodbye.")
    assert guard.stop_confirmation("Acme") == "Acme: you're unsubscribed and won't get more texts from us. Reply START to resubscribe."
    assert "call +17135550100" in guard.stop_confirmation("Acme", "+17135550100")


@pytest.mark.parametrize("text,kw", [("REVOKE", "stop"), ("opt out", "stop"), ("Stop please", "stop"),
                                     ("please stop texting me", "stop"), ("stop the leak in the kitchen now", None),
                                     ("I need to cancel my appointment", None), ("", None), (None, None)])
def test_sms_keyword_sentences(text, kw):
    assert guard.sms_keyword(text) == kw


@pytest.mark.parametrize("text,ans", [("Yes please", "yes"), ("sure", "yes"), ("you can text me", "yes"),
                                      ("No thanks", "no"), ("please don't", "no"), ("yes but don't text me", "no"),
                                      ("what time again?", None), ("", None), (None, None)])
def test_consent_answer(text, ans):
    assert guard.consent_answer(text) == ans


def test_objection_and_windows(cfg):
    assert guard.objects_to_recording("please don't record this") and not guard.objects_to_recording(None)
    assert guard.window_zones("America/Chicago", "") == ["America/Chicago"]
    assert guard.window_zones("America/Chicago", "+17135550100") == ["America/Chicago"]          # same zone once
    assert guard.window_zones("America/Chicago", "+12135550100") == ["America/Chicago", "America/Los_Angeles"]
    from datetime import datetime
    from zoneinfo import ZoneInfo
    sun_8 = datetime(2026, 10, 11, 8, 0, tzinfo=ZoneInfo("America/Chicago"))
    assert guard.next_window(["America/Chicago"], sun_8, "scheduled").hour == 12
    assert guard.next_window(["America/Chicago"], sun_8.replace(hour=13), "scheduled") == sun_8.replace(hour=13)
    assert guard.next_window(["America/Chicago"], sun_8.replace(hour=7, minute=45), "textback") == sun_8
    assert not guard.quiet_hours(cfg, sun_8.replace(hour=13))


# ---- general account type (2026-11-28): whole-word urgent matching, neutral wording, profession rules ----------------

def test_urgent_words_are_whole_words_not_substrings():
    hit = lambda k, t: bool(guard.keyword_hit(t, [k]))  # noqa: E731
    assert hit("leak", "a leak") and hit("leak", "it is leaking") and hit("leak", "it leaks")
    assert not hit("leak", "they leaked my info") and not hit("leak", "bleak") and not hit("leak", "leakage")
    assert hit("smoke", "it is smoking") and hit("smoke", "smoke") and not hit("smoke", "a smoker")      # final e
    assert hit("glass", "broken glasses") and hit("no gas", "we have no  gas") and not hit("gas", "Las Vegas")  # s/x/z, ch/sh
    assert hit("flush", "it keeps flushing") and hit("drip", "dripping")                                  # doubled consonant
    assert hit("a/c", "my a/c died") and hit("911", "call 911") and not hit("911", "5911")                # not plain words
    assert hit("locked out", "I'm locked-out") and not hit("locked out", "we blocked outgoing mail")
    assert guard._keyword_re("   ") is None and guard.keyword_hit("anything", ["", "  "]) is None
    assert guard.keyword_hit("anything", []) is None and guard.keyword_hit(None, ["x"]) is None
    assert guard.keyword_hit("gas smell and a leak", ["leak", "gas smell"]) == "leak"                    # the first listed word


def test_general_account_wording_urgency_and_area(demo_raw):
    general = patched(demo_raw, business={"niche": "general", "trade": "hair salon", "service_area_zips": []},
                      emergency={"keywords": [], "dial": None})
    trades = load_record(demo_raw).config
    assert guard.is_general(general) and not guard.is_general(trades)
    assert guard.wording(trades) is guard.TRADE_WORDING and guard.wording(general) is guard.GENERAL_WORDING
    no_booking = patched(demo_raw, business={"niche": "general"}, booking={"enabled": False})
    assert guard.wording(no_booking) is guard.GENERAL_WORDING_NO_BOOKING
    # only the tenant's own words are urgent for a general account; danger to life is for everyone
    assert guard.detect_emergency("the basement is flooding", general) is None
    assert guard.detect_emergency("the basement is flooding", trades) == "urgent"
    assert guard.detect_emergency("I smell gas", general) == "life_safety"
    with_words = patched(demo_raw, business={"niche": "general"}, emergency={"keywords": ["server down"], "dial": None})
    assert guard.detect_emergency("our server down again", with_words) == "urgent"
    # fixed replacements in the account's own words
    assert guard.check_reply("That is $500.", general, "voice").text == guard.GENERAL_PRICE_TEXT
    assert guard.check_reply("I can give you 10% off.", general, "sms").text == guard.GENERAL_WORDING.no_discount
    assert guard.check_reply("You're all set for tomorrow.", general, "voice").text == guard.GENERAL_WORDING.unbooked
    assert guard.check_reply("You're all set for tomorrow.", no_booking, "voice").text == guard.GENERAL_WORDING_NO_BOOKING.unbooked
    assert guard.check_reply("You should try resetting it.", general, "voice").text == guard.GENERAL_WORDING.advice
    assert guard.check_reply("I'm a real person.", no_booking, "voice").text.endswith("and can take a message for the team.")
    assert guard.robot_answer_es("Biz", guard.GENERAL_WORDING.robot_can_es).endswith("puedo agendar una cita o tomar un mensaje para el equipo.")
    assert guard.consent_no_voice("Mon 8 AM", True, "appointment") == "No problem, I won't text you. Your appointment is Mon 8 AM. Thanks for calling. Goodbye."
    assert "Su cita es lunes" in guard.consent_no_voice_es("lunes", False, "cita")
    assert guard.sms_consent_q("appointment") == "Can I text you a reminder before the appointment? Reply YES or NO."
    assert guard.sms_consent_q("cita", es=True).startswith("¿Le envío un recordatorio por texto antes de la cita?")
    assert guard.consent_yes_sms("appointment").startswith("Great, we'll text you a reminder before the appointment.")
    assert "antes de la cita" in guard.consent_yes_sms("cita", es=True)
    # the service area is enforced only where the customer is visited
    visited = patched(demo_raw, business={"niche": "general"})                      # the demo's ZIP list, mode auto
    at_shop = patched(demo_raw, business={"niche": "general"}, booking={"location_mode": "business_site"})
    assert not guard.zip_in_area("90210", visited) and guard.zip_in_area("77005", visited)
    assert guard.zip_in_area("90210", at_shop) and guard.zip_in_area(None, at_shop)


def test_profession_rules_are_checked_only_where_configured(demo_raw):
    plain = load_record(demo_raw).config
    assert guard.profession_rules(plain) == [] and guard.check_reply("Yes, you're covered.", plain, "voice").violations == []
    for rule, bad in (("insurance", "Yes, you're covered."), ("lending", "Our rate is 6.5 percent."),
                      ("tax_financial", "Yes, that is deductible."), ("fair_housing", "It's perfect for families with kids.")):
        cfg = patched(demo_raw, guard={"rules": [rule]})
        out = guard.check_reply(bad, cfg, "voice")
        assert out.violations == [rule] and out.text == guard.PROFESSION_RULES[rule].fallback
        assert guard.check_reply(guard.PROFESSION_RULES[rule].fallback, cfg, "sms").violations == []
    both = patched(demo_raw, guard={"rules": ["lending", "insurance"]})
    out = guard.check_reply("You're pre-approved and you're covered.", both, "sms")
    assert out.violations == ["lending", "insurance"] and out.text == guard.PROFESSION_RULES["lending"].fallback  # the first listed rule answers
    # a real-estate account keeps its own fair-housing rule and sentence, listed or not
    realty = patched(demo_raw, business={"niche": "real_estate"}, guard={"rules": ["fair_housing", "lending"]})
    assert [r.id for r in guard.profession_rules(realty)] == ["lending"]
    assert guard.check_reply("It's a good neighborhood.", realty, "sms").text == guard.FAIR_HOUSING_TEXT
    assert guard.check_reply("You're pre-approved.", realty, "sms").text == guard.PROFESSION_RULES["lending"].fallback


def test_911_line_present_danger_mode(demo_raw):
    words = load_record(demo_raw).config
    general = patched(demo_raw, business={"niche": "general"}, emergency={"keywords": [], "dial": None})
    chosen = patched(demo_raw, emergency={"life_safety": "present_danger"})
    back = patched(demo_raw, business={"niche": "general"}, emergency={"life_safety": "words"})
    assert [guard.life_safety_mode(c) for c in (words, general, chosen, back)] == ["words", "present_danger", "present_danger", "words"]
    for text, now in (("my kitchen is on fire", True), ("I smell gas right now", True), ("someone collapsed", True), ("smoke", True),
                      ("the shop caught fire", True), ("he is not breathing", True),
                      ("we had a fire in the kitchen last month", False), ("do you do smoky eye makeup?", False),
                      ("I need to file a claim for fire damage", False), ("what if there is a fire?", False), ("hello", False),
                      ("the smoke detector is chirping", False), (None, False)):
        assert guard.present_danger(text) is now, text
        for cfg in (general, chosen):
            assert (guard.detect_emergency(text, cfg) == "life_safety") is now, text
    assert guard.detect_emergency("we had a fire in the kitchen last month", words) == "life_safety"
    assert guard.detect_emergency("we had a fire in the kitchen last month", back) == "life_safety"
    assert guard.detect_emergency("there is smoke", back) == "life_safety"
    assert guard.detect_emergency("the basement is flooding", chosen) == "urgent"   # a trade in this mode keeps its urgent situations


# ---- tester calls 2026-12-28: amounts in a price item's note, and the price sentence said once -----------------------

GENERAL_PRICED = {"business": {"niche": "general", "trade": "flower shop"},
                  "pricing": {"mode": "listed", "items": [
                      {"name": "Bouquet", "price_usd": 25, "note": "small; $100 for the large one, 1,250 dollars a wedding"},
                      {"name": "Delivery", "price_usd": 8}]}}


@pytest.mark.parametrize("patch", [{"pricing": GENERAL_PRICED["pricing"]}, GENERAL_PRICED], ids=["trade", "general"])
def test_amounts_in_a_price_note_are_listed_prices(demo_raw, patch):
    cfg = patched(demo_raw, **patch)
    for said in ("The large bouquet is $100.", "A bouquet is $25 and delivery is $8.", "A wedding is $1,250.",
                 "That is 100 dollars."):
        ok = guard.check_reply(said, cfg, "voice")
        assert ok.violations == [] and ok.text == said
    for said in ("The large bouquet is $60.", "It is $100 for the large one and $60 for the medium."):
        bad = guard.check_reply(said, cfg, "voice")   # an amount the owner never wrote is still replaced
        assert bad.violations == ["unlisted_price"] and bad.text == guard.wording(cfg).price and "$" not in bad.text


def test_a_note_lists_nothing_while_prices_are_off(demo_raw):
    cfg = patched(demo_raw, pricing={"mode": "none", "items": GENERAL_PRICED["pricing"]["items"]})
    assert guard.check_reply("The large bouquet is $100.", cfg, "sms").violations == ["unlisted_price"]


@pytest.mark.parametrize("patch", [{}, {"business": {"niche": "general"}},
                                   {"business": {"niche": "general"}, "booking": {"enabled": False}}],
                         ids=["trade", "general", "general-messages-only"])
def test_the_price_sentence_again_becomes_an_offer_of_a_message(demo_raw, patch):
    cfg = patched(demo_raw, **patch)
    w = guard.wording(cfg)

    def again(text, channel="sms", **kw):
        f = guard.PriceFollowUp(cfg)
        return f, f.apply(guard.check_reply(text, cfg, channel, **kw))

    first = guard.check_reply("That is $60.", cfg, "voice")
    assert first.text == w.price and guard.price_said(first.text, cfg)
    f, r = again(w.price + " Want me to check the times?")            # the model's own repeat: the booking push is dropped
    assert r.text == w.price_again and r.violations == [] and f.used
    f, r = again("That is $60.", "voice")                             # put there by the reply check: the violation stays
    assert r.text == w.price_again and r.violations == ["unlisted_price"] and f.used
    f, r = again(f"Fair question. {w.price} Anything else I can help with?")   # only the sentence changes
    assert r.text == f"Fair question. {w.price_again} Anything else I can help with?"
    f, r = again(w.price + " Can I take a message for the team?")     # the follow-up already offers that
    assert r.text == w.price_again
    f, r = again(f"{w.price} {w.price}")                              # said twice in one reply: one follow-up
    assert r.text == w.price_again
    assert "take a message" in w.price_again and "call you back with pricing" in w.price_again and w.price not in w.price_again
    assert guard.check_reply(w.price_again, cfg, "sms").violations == []          # the follow-up itself is a clean reply
    assert len(w.price_again) <= guard.SMS_REPLY_MAX and guard.price_said(w.price_again, cfg)
    other = guard.check_reply("What's the ZIP code?", cfg, "voice")
    f = guard.PriceFollowUp(cfg)
    assert f.apply(other) is other and not f.used and not guard.price_said(other.text, cfg)
    assert not guard.price_said("", cfg)
    # the refusal of a discount ends with the same words: it is neither counted nor replaced
    no = guard.check_reply("Sure, 10% off today.", cfg, "voice")
    f = guard.PriceFollowUp(cfg)
    assert no.text == w.no_discount and not guard.price_said(no.text, cfg) and f.apply(no) is no and not f.used
    assert guard.price_said("fair question, " + w.price.lower(), cfg)             # the model's own casing


def test_the_price_follow_up_never_removes_what_must_be_said(demo_raw):
    cfg = patched(demo_raw, business={"niche": "general"},
                  pricing={"mode": "listed", "items": [{"name": "Haircut", "price_usd": 40}]})
    w = guard.wording(cfg)

    def again(text, **kw):
        f = guard.PriceFollowUp(cfg)
        return f, f.apply(guard.check_reply(text, cfg, "sms", **kw))

    f, r = again(f"A haircut is $40. For color, {w.price.lower()}")              # the listed price stays
    assert r.text == f"A haircut is $40. For color, {w.price_again}" and f.used   # the short lead-in stays too
    f, r = again(f"Please hang up and call 911 right now. {w.price}")            # the 911 sentence stays (the engine skips the whole reply)
    assert r.text.startswith("Please hang up and call 911 right now.") and guard.directs_to_911(r.text)
    f, r = again(f"You're all set for Monday at 1 PM. {w.price}", booked=True)   # so does a confirmation
    assert r.text == f"You're all set for Monday at 1 PM. {w.price_again}"
    one = f"{w.price[:-1]} and a haircut is $40."                                # one sentence with an amount: untouched
    f, r = again(one)
    assert r.text == one and not f.used
    one = f"{w.price[:-1]}, and please call 911 right now."                      # one sentence with 911: untouched
    f, r = again(one)
    assert r.text == one and not f.used
    one = f"{w.price[:-1]}, and you're booked for Monday."                       # one sentence with a booking claim
    f, r = again(one, booked=True)
    assert r.text == one and not f.used
    one = f"{w.price[:-1]}, and I've cancelled it."                              # one sentence with a change claim
    f, r = again(one, changed=True)
    assert r.text == one and not f.used
    f, r = again(f"{w.price} Would you like the $40 haircut booked?")            # a question with an amount is not dropped
    assert r.text == f"{w.price_again} Would you like the $40 haircut booked?"
    f, r = again(f"{w.price} What's your name?")                                 # nor a question that is not a booking offer
    assert r.text == f"{w.price_again} What's your name?"
    long = f"{w.price} " + "We are open on weekdays from nine to six. " * 6       # would pass the text limit: left as it was
    f = guard.PriceFollowUp(cfg)
    kept = guard.ReplyCheck(text=long.strip())
    assert f.apply(kept) is kept and not f.used


def test_the_price_follow_up_sentence_by_sentence(demo_raw):
    """The phone checks one sentence at a time: the booking offer that comes right after the replaced sentence is
    dropped, the sentences after it are spoken, and nothing is marked as a violation (the turn is not muted)."""
    cfg = patched(demo_raw, business={"niche": "general"})
    w = guard.wording(cfg)
    f = guard.PriceFollowUp(cfg)
    said = [f.apply(guard.check_reply(s, cfg, "voice")) for s in
            ("Fair question.", w.price, "Would you like me to check the available times?", "Would you like to book?",
             w.price, "Anything else?")]
    assert [r.text for r in said] == ["Fair question.", w.price_again, "", "Would you like to book?", "", "Anything else?"]
    assert all(r.violations == [] for r in said) and f.used


SAFETY_AFTER = ("Is anyone in danger at this time?", "Have you called 911, or should I send someone?")
SAFETY_INSIDE = ("{price}, and if anyone is in danger please call 911.",
                 "{price}, but this sounds like an emergency so please call emergency services now.",
                 "{price}, y si hay peligro llame al nine one one.")
KEPT_QUESTIONS = ("Is this the best number to call you back?", "What's the address for the visit?", "May I have your name?",
                  "Do you have time to hold?", "Should I send someone the details?", "Anything else I can help with?",
                  "Which works better: Monday at 1 PM or Tuesday at 9 AM?")
DROPPED_PUSHES = ("Would you like me to check available times for a delivery appointment, or is there anything else I can help with?",
                  "Is there anything else I can help you with today, or would you like to book a delivery appointment?",
                  "Would you like me to check the available times?", "Would you like to book an appointment?",
                  "Want me to get a technician out?", "Want me to get you on the schedule?", "Shall I schedule that for you?",
                  "Should I check availability?", "Can I set that up for you?", "What day works for you?",
                  "What time works?", "Can I take a message for the team?")


@pytest.mark.parametrize("niche", ["home_services", "general"])
def test_the_price_follow_up_leaves_every_safety_sentence_alone(demo_raw, niche):
    """Review round 2: a reply with any word about danger is left exactly as the model wrote it."""
    cfg = patched(demo_raw, business={"niche": niche})
    w = guard.wording(cfg)
    for reply in [f"{w.price} {q}" for q in SAFETY_AFTER] + [t.format(price=w.price[:-1]) for t in SAFETY_INSIDE]:
        f = guard.PriceFollowUp(cfg)
        kept = guard.ReplyCheck(text=reply)
        assert f.apply(kept) is kept and not f.used, reply
    for q in SAFETY_AFTER:   # sentence by sentence (the phone): the question after the replaced sentence is spoken
        f = guard.PriceFollowUp(cfg)
        assert [f.apply(guard.ReplyCheck(text=s)).text for s in (w.price, q, "Anything else?")] == [w.price_again, q, "Anything else?"]


@pytest.mark.parametrize("niche", ["home_services", "general"])
def test_only_a_clear_booking_push_is_dropped_after_the_follow_up(demo_raw, niche):
    cfg = patched(demo_raw, business={"niche": niche})
    w = guard.wording(cfg)
    for q in KEPT_QUESTIONS:
        r = guard.PriceFollowUp(cfg).apply(guard.ReplyCheck(text=f"{w.price} {q}"))
        assert r.text == f"{w.price_again} {q}", q
    for q in DROPPED_PUSHES:
        r = guard.PriceFollowUp(cfg).apply(guard.ReplyCheck(text=f"{w.price} {q}"))
        assert r.text == w.price_again, q


SAME_SENTENCE = ("{bare}, but please leave the building right now.", "{bare}, but please call the fire department right away.",
                 "{bare}, but if you smell gas, get everyone outside first.", "{bare}, but first, is anyone hurt?",
                 "{bare}, but please call Poison Control right away.", "{bare}, pero salga de la casa y llame a los bomberos ahora.",
                 "Please get everyone out of the house now, and {lower}")
MIXED_QUESTIONS = ("Do you want me to check the schedule or is anyone hurt?",
                   "Should I book a technician, or is there smoke in the house right now?",
                   "Can I take a message, or do you need help getting everyone out safely?",
                   "Would you like me to schedule someone urgently because of the burning smell?",
                   "Would you like to book, or do you need the back door unlocked first?")


@pytest.mark.parametrize("niche", ["home_services", "general"])
def test_only_a_sentence_that_is_just_the_price_sentence_is_replaced(demo_raw, niche):
    """Review round 3, a structural rule and no word list: anything said in the same sentence beyond a short lead-in
    keeps the whole reply as the model wrote it."""
    cfg = patched(demo_raw, business={"niche": niche})
    w = guard.wording(cfg)
    for t in SAME_SENTENCE:
        f = guard.PriceFollowUp(cfg)
        kept = guard.ReplyCheck(text="Okay. " + t.format(bare=w.price[:-1], lower=w.price.lower()))
        assert f.apply(kept) is kept and not f.used, t
    for lead, out in (("Fair question. ", "Fair question. "), ("As I said, " , "As I said, "), ("Okay, ", "Okay, "),
                      ("Sure, ", "Sure, "), ("For color, ", "For color, "), ("Listen: ", "Listen: ")):
        said = lead + (w.price if lead.endswith(". ") else w.price[0].lower() + w.price[1:])
        f = guard.PriceFollowUp(cfg)
        assert f.apply(guard.ReplyCheck(text=said)).text == out + w.price_again and f.used, lead


@pytest.mark.parametrize("niche", ["home_services", "general"])
def test_a_lead_in_that_could_be_an_instruction_keeps_the_reply(demo_raw, niche):
    """Review round 4: words glued in front of the price sentence with no comma or colon ("Get out our team will ...")
    are not a filler to drop, and neither is the lead-in of a second occurrence that would be dropped ("Leave now, our
    team will ..."). The reply then stays as the model wrote it. ("Well our team will ..." was replaced before, with
    "Well" dropped; it is now left alone too.)"""
    cfg = patched(demo_raw, business={"niche": niche})
    w = guard.wording(cfg)
    lower = w.price[0].lower() + w.price[1:]
    for lead in ("Get out ", "Stay outside and ", "Salga ya ", "Well "):
        f = guard.PriceFollowUp(cfg)
        kept = guard.ReplyCheck(text=lead + lower)
        assert f.apply(kept) is kept and not f.used, lead
    for second in ("Leave now, " + lower, "Leave now " + lower):
        kept = guard.ReplyCheck(text=f"{w.price} {second}")
        f = guard.PriceFollowUp(cfg)
        assert f.apply(kept) is kept and not f.used, second
        f = guard.PriceFollowUp(cfg)   # sentence by sentence (the phone): the first was spoken, the second is word for word
        assert f.apply(guard.ReplyCheck(text=w.price)).text == w.price_again
        again = guard.ReplyCheck(text=second)
        assert f.apply(again) is again, second
    f = guard.PriceFollowUp(cfg)       # a bare second occurrence is still dropped
    assert f.apply(guard.ReplyCheck(text=f"{w.price} {w.price}")).text == w.price_again


@pytest.mark.parametrize("niche", ["home_services", "general"])
def test_a_question_that_is_more_than_an_offer_is_kept(demo_raw, niche):
    cfg = patched(demo_raw, business={"niche": niche})
    w = guard.wording(cfg)
    for q in MIXED_QUESTIONS:
        f = guard.PriceFollowUp(cfg)   # sentence by sentence (the phone): the question is spoken word for word
        assert [f.apply(guard.ReplyCheck(text=s)).text for s in (w.price, q)] == [w.price_again, q], q
        whole = guard.ReplyCheck(text=f"{w.price} {q}")
        r = guard.PriceFollowUp(cfg).apply(whole)
        if q is MIXED_QUESTIONS[-1]:   # no safety word, but the second alternative is not an offer: kept after the follow-up
            assert r.text == f"{w.price_again} {q}"
        else:                          # a word about harm anywhere: the whole reply stays as the model wrote it
            assert r is whole, q


@pytest.mark.parametrize("niche", ["home_services", "general"])
def test_the_call_back_offer_after_the_follow_up_is_heard_once(demo_raw, niche):
    """Review 2026-12-29: the model's own call-back offer (brain.CALLBACK_RULE_*) right after a repeated price sentence
    would be a second offer next to the follow-up."""
    cfg = patched(demo_raw, business={"niche": niche})
    w = guard.wording(cfg)
    for offer in guard.CALLBACK_OFFERS:
        said = f"{w.price} {offer} {guard.CALLBACK_ASK}"
        assert guard.PriceFollowUp(cfg).apply(guard.ReplyCheck(text=said)).text == w.price_again
        f = guard.PriceFollowUp(cfg)   # sentence by sentence (the phone)
        assert [f.apply(guard.ReplyCheck(text=x)).text for x in (w.price, offer, guard.CALLBACK_ASK)] == [w.price_again, "", ""]
        # only the fixed pair right after the replaced sentence goes; anything else is said
        assert guard.PriceFollowUp(cfg).apply(guard.ReplyCheck(text=f"{w.price} {offer} What is your name?")).text \
            == f"{w.price_again} What is your name?"
        assert guard.PriceFollowUp(cfg).apply(guard.ReplyCheck(text=f"{w.price} Our hours are 9 to 5. {offer} {guard.CALLBACK_ASK}")).text \
            == f"{w.price_again} Our hours are 9 to 5. {offer} {guard.CALLBACK_ASK}"
        danger = guard.ReplyCheck(text=f"{w.price} {offer} {guard.CALLBACK_ASK} If you smell gas, leave the house.")
        assert guard.PriceFollowUp(cfg).apply(danger) is danger
    from app import brain
    assert brain.CALLBACK_RULE_VOICE.count(f'"{guard.CALLBACK_OFFERS[0]} {guard.CALLBACK_ASK}"') == 1
    assert brain.CALLBACK_RULE_TEXT.count(f'"{guard.CALLBACK_OFFERS[1]} {guard.CALLBACK_ASK}"') == 1
