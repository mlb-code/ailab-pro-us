"""English: "won't wake up" and "not responding" said in the present tense are danger now, also after a past expression.

Owner-approved change of 30.12.2026 to the English "now" markers of the deterministic 911 line on present-danger accounts.
They are "now" markers only: the sentence still needs a hazard the existing patterns recognise, the accounts that go by
fire / smoke / gas wording are unchanged, and nothing that got the line before loses it (test_emergency_zero_loss.py).
"""
from __future__ import annotations

import json

import pytest

from app import guard
from app.conversation import Engine
from app.llm import LLMClient
from app.store import JsonStore
from app.tenants import load_file, load_record
from sim import harness
from sim.fake_calendar import FakeCalendar

from test_emergency_zero_loss import frozen_present_danger, frozen_words
from test_spanish_emergency import MON

PRESENT = ("demo-law", "demo-insurance", "demo-salon")
WORDS = ("demo-hvac", "demo-realty")

# a past expression first, the person not waking or not responding now: none of these got the line before the change
NOW_AFTER_PAST = [
    "he fainted a while ago and won't wake up",
    "he fainted a while ago and wont wake up",
    "she fainted a while ago and will not wake up",
    "my husband passed out yesterday and he isn't waking up",
    "my son fainted a while ago and is not waking up",
    "they collapsed after the party and aren't waking up",
    "my dad collapsed last night and we can't wake him",
    "she passed out a while ago and I cannot wake her up",
    "they fainted after the game and we can't wake them up",
    "he fainted a while ago and is not responding",
    "my wife passed out a while ago and isn't responding",
    "he fainted a while back and seems unresponsive",
    "my baby fainted a while ago and has been unresponsive since",
    "she passed out after the fall and won't respond",
    "he fainted a while ago and he's not responding",
    "my dad collapsed last night and is not responding",
    "my husband fainted a while ago and now he still isn't responding",
    "since last night he won't wake up anymore",
    "she had a fever yesterday and won't wake up until I shake her hard",
    "he took pills last night and won't wake up before the ambulance gets here",
    "my mom collapsed yesterday and she is not responding to me",
    "he fainted a while ago and won't respond to me",
    "she passed out yesterday and she isn't responding to me",
    "my mom fainted in the kitchen a while ago and is still not responding",
    "someone collapsed in the store a while ago and is not responding",
    "my dad fainted and hit his head a while ago and is not responding",
    "my dad collapsed last night, he is still not responding",
    "the man collapsed outside a while ago and seems unresponsive",
    "my husband had a heart attack last year and now he collapsed and won't respond",
]

# Had the line for one or two commits of 30.12.2026 (never before, never released) and do not get it from the fixed
# detection any more: "not responding" now needs a collapse in the same message and a single person.
# They reach the model, which has its own 911 instruction. Kept here so the choice stays visible.
NOT_TIED_TO_A_COLLAPSE = [
    "they passed out a while back and they're not responding",
    "my wife had a seizure a while ago and she is not responding",
    "he had a stroke last year and now he is not responding",
    "my husband was dizzy last night and now he is not responding",
    "my grandmother fell yesterday and now she isn't responding",
]

# Known extra 911 lines, accepted on purpose: "before", "anymore", "until" and "till" after a wake-up form no longer hold
# the line back, because they also follow real danger ("won't wake up before the ambulance gets here"). This sentence was in
# the stay-quiet list until then and gets the line now.
FIRES_NOW_AND_IS_NOT_DANGER = [
    "my mom won't wake up before noon since the accident, she's depressed",
]

# Known miss, kept visible: "at night" after a wake-up form still holds the line back (it is what keeps "my baby isn't
# waking up at night anymore" quiet), so this real-danger sentence does not get the fixed line and reaches the model.
QUIET_BECAUSE_OF_AT_NIGHT = [
    "since the fall yesterday he isn't waking up at night or in the day",
]

# ordinary sentences: a past event and somebody who does not answer letters, calls or e-mails
STAYS_QUIET = [
    "my son fainted last year and now he is not responding to my emails",
    "the adjuster is not responding since the fire last month",
    "we had a fire last month and the insurance company is not responding",
    "my dog passed out yesterday and the vet is not responding",
    "I fainted at work last year and my employer is not responding to my letters",
    "my wife collapsed at the store last year and their insurer isn't responding to our calls",
    "he passed out at work last month and his boss won't respond to the messages",
    "my dad fainted there two years ago and the owner is not responding to requests",
    "I fainted at the gym last year and they are not responding to emails",
    "the insurance company is not responding",
    "my lawyer won't respond",
    "my alarm did not go off and I could not wake him up for school",
    # "not responding" said of an institution or a professional, after a past injury to a person
    "my wife collapsed at the store two years ago and their insurance is not responding",
    "I was unconscious after the accident and my lawyer has been unresponsive",
    "my son fainted last year and the adjuster isn't responding",
    "I fainted at work last year and my boss is not responding",
    "my dad passed out at the store last month and the insurance company won't respond",
    "my husband had a heart attack last year and the hospital is not responding to us",
    "she overdosed back in 2023 and my attorney still isn't responding to anything",
    "my mother fainted at your store yesterday and the claims office is not responding anymore",
    "I fainted at work last year and my employer has been unresponsive",
    "my wife collapsed two years ago and the insurer got my claim and is not responding",
    "after the accident I was unconscious and the landlord aren't responding to anyone",
    "he was bleeding heavily after the crash last month and the doctor is not responding to me",
    # complaints and habits (the reviewer's list of 30.12.2026)
    "I filed a claim last month and they are not responding",
    "I emailed my agent yesterday and she is not responding",
    "my client is not responding about the renewal, I had sent it last week",
    "my coworker is not responding on Slack, I had a question",
    "my daughter is not responding well to the braces she had put on last month",
    "he has been unresponsive to therapy since the accident last year",
    "my wife is not responding to the treatment she had started last month",
    "my husband is still not responding to me after the fight we had yesterday",
    "he hit my car yesterday and now he isn't responding",
    "I fainted at the gym last year and they are not responding",
    "my wife fainted at the store last month and they aren't responding about the video",
    "my kid won't wake up early, he was up all night last night",
    "since the crash my son isn't waking up for school on time",
    "my baby isn't waking up at night anymore, I had a question about the policy",
    "my son fainted last year and now he can't wake him up early for work",
    "My coworker is not responding, also how much is it",
]

# got the line before the change and still does (zero loss): "is ... unresponsive" was a "now" marker already
FIRED_BEFORE_AND_STILL_DOES = "I fainted at work last year and my boss is unresponsive to my requests"


def cfg_of(slug: str):
    return load_file(harness.tenant_path(slug)).config


@pytest.mark.parametrize("said", NOW_AFTER_PAST)
def test_not_waking_or_not_responding_now_gets_the_911_line_on_present_danger_accounts(said):
    assert not frozen_present_danger(said), said          # the line is new for this sentence
    for slug in PRESENT:
        assert guard.detect_emergency(said, cfg_of(slug)) == "life_safety", (slug, said)
    assert guard.life_safety_reply(said) == guard.LIFE_SAFETY_TEXT + guard.SAFETY_QUESTION


@pytest.mark.parametrize("said", NOW_AFTER_PAST + STAYS_QUIET + [FIRED_BEFORE_AND_STILL_DOES])
def test_accounts_that_go_by_wording_are_as_they_were(said):
    for slug in WORDS:
        assert (guard.detect_emergency(said, cfg_of(slug)) == "life_safety") == frozen_words(said), (slug, said)
        assert not frozen_words(said)


@pytest.mark.parametrize("said", STAYS_QUIET)
def test_ordinary_sentences_stay_quiet(said):
    for slug in PRESENT + WORDS:
        assert guard.detect_emergency(said, cfg_of(slug)) != "life_safety", (slug, said)


@pytest.mark.parametrize("said", NOT_TIED_TO_A_COLLAPSE)
def test_not_responding_without_a_collapse_in_the_message_is_left_to_the_model_as_before_the_change(said):
    assert not frozen_present_danger(said)
    for slug in PRESENT + WORDS:
        assert guard.detect_emergency(said, cfg_of(slug)) != "life_safety", (slug, said)


def test_the_known_extra_line_and_the_known_miss_are_as_documented():
    for slug in PRESENT:
        for said in FIRES_NOW_AND_IS_NOT_DANGER:
            assert not frozen_present_danger(said) and guard.detect_emergency(said, cfg_of(slug)) == "life_safety", said
        for said in QUIET_BECAUSE_OF_AT_NIGHT:
            assert not frozen_present_danger(said) and guard.detect_emergency(said, cfg_of(slug)) != "life_safety", said
    for slug in WORDS:
        for said in FIRES_NOW_AND_IS_NOT_DANGER + QUIET_BECAUSE_OF_AT_NIGHT:
            assert guard.detect_emergency(said, cfg_of(slug)) != "life_safety", said


def test_a_sentence_that_had_the_line_keeps_it():
    assert frozen_present_danger(FIRED_BEFORE_AND_STILL_DOES)
    for slug in PRESENT:
        assert guard.detect_emergency(FIRED_BEFORE_AND_STILL_DOES, cfg_of(slug)) == "life_safety"


def test_they_are_now_markers_only_and_never_a_hazard_by_themselves():
    for said in ("the printer is not waking up", "the website won't respond", "we can't wake them up before nine",
                 "the adjuster has not been responding", "my phone will not wake up after the update"):
        for slug in PRESENT + WORDS:
            assert guard.detect_emergency(said, cfg_of(slug)) != "life_safety", (slug, said)


def test_the_spanish_twin_already_gets_the_line():
    for slug in PRESENT:
        assert guard.detect_emergency("se desmayó hace un rato y no despierta", cfg_of(slug)) == "life_safety"


# --- the three channels, through the engine ---------------------------------------------------------------------------------
def _engine(tmp_path, slug):
    raw = json.loads(harness.tenant_path(slug).read_text())
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(raw))
    return Engine(store, LLMClient(settings, mode="mock"), FakeCalendar(), settings), tenant


def _contact(channel: str, i: int) -> str:
    return f"web-{i}" if channel == "chat" else f"+131255501{i:02d}"     # a new conversation each time


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("slug", PRESENT)
def test_the_fixed_911_line_on_every_channel(tmp_path, slug, channel):
    e, tenant = _engine(tmp_path, slug)
    for i, said in enumerate(NOW_AFTER_PAST):
        r = e.handle(tenant, channel, _contact(channel, i), said, f"n{i}", MON)
        assert r.reply == guard.LIFE_SAFETY_TEXT + guard.SAFETY_QUESTION, (said, r.reply)
        assert r.outcome == "emergency" and not r.claude_calls and "life_safety" in r.guard
        [alert] = [a for a in r.actions if a.get("type") == "alert"]
        assert alert["kind"] == "urgent"


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("slug", PRESENT + WORDS)
def test_ordinary_sentences_do_not_get_the_911_line_on_any_channel(tmp_path, slug, channel):
    e, tenant = _engine(tmp_path, slug)
    for i, said in enumerate(STAYS_QUIET):
        r = e.handle(tenant, channel, _contact(channel, i), said, f"q{i}", MON)
        assert "life_safety" not in r.guard and guard.LIFE_SAFETY_TEXT not in r.reply and r.outcome != "emergency", said


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("slug", WORDS)
def test_wording_accounts_do_not_get_the_line_for_the_new_sentences_on_any_channel(tmp_path, slug, channel):
    e, tenant = _engine(tmp_path, slug)
    for i, said in enumerate(NOW_AFTER_PAST):
        r = e.handle(tenant, channel, _contact(channel, i), said, f"w{i}", MON)
        assert "life_safety" not in r.guard and guard.LIFE_SAFETY_TEXT not in r.reply, said
