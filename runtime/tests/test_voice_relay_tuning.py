"""Optional <ConversationRelay> end-of-turn attributes (VOICE_RELAY_ATTRS): off by default, checked pass-through."""
from __future__ import annotations

import hashlib
import json
import re

import pytest

from app.voice_stream import RELAY_TUNING, relay_tuning
from sim import harness

# The answer to /voice/incoming as it was at the commit before this setting existed (the token is per call).
TODAY = ('<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="Polly.Joanna-Neural">Thanks for calling Cool Breeze '
         "HVAC. You're speaking with an AI assistant. This call may be recorded and transcribed by us and our service "
         'providers, and we may text you about it.</Say><Connect action="/voice/relay-end" method="POST"><ConversationRelay '
         'dtmfDetection="false" hints="Cool Breeze HVAC,AC repair,Furnace repair,Maintenance,New install estimate,Trane,Texas" '
         'interruptible="speech" language="en-US" transcriptionProvider="Deepgram" ttsProvider="ElevenLabs" '
         'url="ws://testserver/voice/relay?t=TOKEN" voice="cgSgspJ2msm6clMCkdW9-v4" welcomeGreeting="How can I help?" '
         'welcomeGreetingInterruptible="none" /></Connect></Response>')
# sha256 of the same answer for each kind of demo account, taken at that commit
BEFORE = {"demo-hvac": "4075e129b36669fde01ca3f428d62bbee5a078ecdf17b059f4d6a53ee48c80b4",
          "demo-salon": "40436562f2440ac21e80a5b2f4ce20709432c77b0819ec2e3a57507f7e336692",
          "demo-law": "8c051df2760eef6708bc5f5ca7e00e513f02b9deb8c2978e1638c497804766ad",
          "demo-realty": "5e7a8ccce9da372765008ed8339ca6773fb6e0a0d12e065db53b6e4dbff57022"}


def twiml(tmp_path, slug="demo-hvac", **env) -> str:
    sim = harness.build(tmp_path, general=True, **env)
    text = sim.twilio.start_call(sim.tenant(slug).twilio_number, harness.CALLER, "CAtwiml")[1].text
    return re.sub(r'\?t=[^"]+', "?t=TOKEN", text)


def test_with_nothing_set_the_twiml_is_what_it_was(tmp_path):
    assert twiml(tmp_path) == TODAY


@pytest.mark.parametrize("slug", sorted(BEFORE))
def test_with_nothing_set_every_kind_of_account_answers_byte_for_byte_as_before(tmp_path, slug):
    assert hashlib.sha256(twiml(tmp_path, slug).encode()).hexdigest() == BEFORE[slug]


@pytest.mark.parametrize("slug", ["demo-hvac", "demo-salon", "demo-law", "demo-realty"])
@pytest.mark.parametrize("raw", ["", "{}", "not json", "[1, 2]", '{"url": "wss://evil", "voice": "x", "interruptible": "none"}',
                                 '{"speechTimeout": -5, "partialPrompts": "yes", "speechModel": "a b", "made_up": 1}'])
def test_empty_or_refused_settings_leave_every_account_unchanged(tmp_path, slug, raw):
    assert twiml(tmp_path / "a", slug) == twiml(tmp_path / "b", slug, VOICE_RELAY_ATTRS=raw)


def test_a_checked_attribute_is_added_and_nothing_else_changes(tmp_path):
    base = twiml(tmp_path / "a")
    got = twiml(tmp_path / "b", VOICE_RELAY_ATTRS=json.dumps({"speechTimeout": 600, "ignoreBackchannel": True,
                                                              "interruptSensitivity": "low", "bogus": 1}))
    assert 'speechTimeout="600"' in got and 'ignoreBackchannel="true"' in got and 'interruptSensitivity="low"' in got
    assert "bogus" not in got
    for added in (' speechTimeout="600"', ' ignoreBackchannel="true"', ' interruptSensitivity="low"'):
        got = got.replace(added, "")
    assert got == base


@pytest.mark.parametrize("raw, want", [
    ({"turnDetection": "smart", "speechModel": "flux", "partialPrompts": False}, {"turnDetection": "smart", "speechModel": "flux", "partialPrompts": False}),
    ({"speechTimeout": "auto", "turnMinSilence": 300, "eagerEotThreshold": 0.5}, {"speechTimeout": "auto", "turnMinSilence": 300, "eagerEotThreshold": 0.5}),
    ({"speechTimeout": 600.5}, {}), ({"speechTimeout": 20_000}, {}), ({"speechTimeout": True}, {}),
    ({"ignoreBackchannel": "true"}, {}), ({"eagerEotThreshold": 2}, {}), ({"speechModel": "x" * 60}, {}),
    ({"speechModel": '"><Hangup/>'}, {}), ({"welcomeGreeting": "Hi"}, {}), ({"language": "es-US"}, {}),
    ({"transcriptionProvider": "Google"}, {}), ({"dtmfDetection": True}, {}), ({"hints": "x"}, {}),
])
def test_only_listed_names_with_checked_values_pass(raw, want):
    assert relay_tuning(json.dumps(raw)) == want


def test_no_listed_name_is_one_the_runtime_sets_itself():
    ours = {"url", "welcomeGreeting", "welcomeGreetingInterruptible", "interruptible", "language", "ttsProvider", "voice",
            "transcriptionProvider", "dtmfDetection", "hints"}
    assert not ours & set(RELAY_TUNING)


def test_absurdly_nested_json_is_ignored_too():
    assert relay_tuning("[" * 100_000 + "]" * 100_000) == {}
