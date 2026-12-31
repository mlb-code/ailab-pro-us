"""The receptionist voice (2026-12-31): a default ElevenLabs voice, four the owner can choose by key, a tenant's own
`tts_voice` kept, Spanish in the same voice behind a flag, and every <Say> in a valid Amazon Polly voice."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from app import guard, voices
from app.tenants import TenantConfigError, load_record
from app.voice import voice_for
from sim import harness

ROOT = Path(__file__).resolve().parents[2]
IDS = {"jessica": "cgSgspJ2msm6clMCkdW9", "sarah": "EXAVITQu4vr4xnSDxMaL", "eric": "cjVigY5qzO86Huf0OWal",
       "chris": "iP95p4xoKVk53GoZ742B"}
SAY = {"jessica": ("Polly.Joanna-Neural", "Polly.Lupe-Neural"), "sarah": ("Polly.Joanna-Neural", "Polly.Lupe-Neural"),
       "eric": ("Polly.Matthew-Neural", "Polly.Pedro-Neural"), "chris": ("Polly.Matthew-Neural", "Polly.Pedro-Neural")}


def tenant(demo_raw, **voice):
    demo_raw["config"]["voice"].update(voice)
    return load_record(demo_raw)


def incoming(tmp_path, record) -> ET.Element:
    sim = harness.build(tmp_path, VOICE_MODE="stream")
    sim.store.upsert_tenant(record)
    _, resp = sim.twilio.start_call(sim.tenant("demo-hvac").twilio_number, harness.CALLER)
    return ET.fromstring(resp.text)


def test_the_catalogue_is_the_four_voices_with_jessica_as_default_and_one_copy():
    cat = voices.catalogue()
    assert cat["default"] == "jessica" and cat["model"] == "v4"
    assert {v["key"]: v["id"] for v in cat["voices"]} == IDS and voices.keys() == list(IDS)
    assert {v["key"]: (v["say"], v["say_es"]) for v in cat["voices"]} == SAY
    assert [v["label"] for v in cat["voices"]] == ["Jessica: woman, warm and bright", "Sarah: woman, mature and reassuring",
                                                   "Eric: man, smooth and trustworthy", "Chris: man, natural and down-to-earth"]
    src = (ROOT / "config/voices.json").read_bytes()
    for copy in ("runtime/app/voices.json", "site/assets/voices.json", "supabase/functions/_shared/voices.json"):
        assert (ROOT / copy).read_bytes() == src, copy


def test_the_database_accepts_exactly_the_catalogue_keys():
    sql = (ROOT / "supabase/migrations/20261231100000_us_receptionist_voice.sql").read_text()
    listed = re.search(r"private\.receptionist_voices\(\) returns text\[\].*?select array\[(.*?)\]", sql, re.S).group(1)
    assert re.findall(r"'([a-z]+)'", listed) == voices.keys()


def test_default_is_jessica_on_v4(demo_raw):
    v = tenant(demo_raw).config.voice
    assert v.voice_key is None and v.tts_voice == "Polly.Joanna-Neural"     # what every stored config holds today
    assert voices.relay(v) == ("ElevenLabs", "cgSgspJ2msm6clMCkdW9-v4")
    assert voices.say(v) == "Polly.Joanna-Neural" and voices.say(v, "es") == "Polly.Lupe-Neural"


@pytest.mark.parametrize("key", list(IDS))
def test_each_key_resolves_to_its_voice_and_a_polly_voice_of_the_same_gender(demo_raw, key):
    v = tenant(demo_raw, voice_key=key).config.voice
    assert voices.relay(v) == ("ElevenLabs", IDS[key] + "-v4") == voices.relay(v, "es")
    assert (voices.say(v), voices.say(v, "es")) == SAY[key]


def test_an_unknown_key_is_the_default_voice(demo_raw):
    v = tenant(demo_raw, voice_key="nobody").config.voice
    assert voices.relay(v) == ("ElevenLabs", "cgSgspJ2msm6clMCkdW9-v4") and voices.say(v) == "Polly.Joanna-Neural"


@pytest.mark.parametrize("bad", ["cgSgspJ2msm6clMCkdW9", "Polly.Joanna-Neural", "jessica-v4", "a" * 21, ""])
def test_a_voice_id_can_never_be_stored_as_the_key(demo_raw, bad):
    with pytest.raises(TenantConfigError):
        tenant(demo_raw, voice_key=bad)


def test_a_tenant_with_its_own_polly_voice_keeps_it(tmp_path, demo_raw):
    t = tenant(demo_raw, tts_voice="Polly.Matthew-Neural", languages=["en", "es"])
    assert voices.relay(t.config.voice) == ("Amazon", "Matthew-Neural") and voices.relay(t.config.voice, "es") == ("Amazon", "Lupe-Neural")
    assert voice_for(t, None) == ("Polly.Matthew-Neural", "en-US") and voice_for(t, "es") == ("Polly.Lupe-Neural", "es-US")
    root = incoming(tmp_path, t)
    relay = root.find("Connect/ConversationRelay")
    assert (relay.get("ttsProvider"), relay.get("voice")) == ("Amazon", "Matthew-Neural")
    assert [s.get("voice") for s in root.findall("Say")] == ["Polly.Matthew-Neural", "Polly.Lupe-Neural"]


def test_a_tenant_with_its_own_elevenlabs_id_keeps_it_and_a_key_wins_over_it(demo_raw):
    v = tenant(demo_raw, tts_voice="UgBBYS2sOqTuMpoF3BR0").config.voice
    assert voices.relay(v) == ("ElevenLabs", "UgBBYS2sOqTuMpoF3BR0") and voices.say(v) == "Polly.Joanna-Neural"
    v = tenant(demo_raw, tts_voice="Polly.Matthew-Neural", voice_key="sarah").config.voice
    assert voices.relay(v) == ("ElevenLabs", "EXAVITQu4vr4xnSDxMaL-v4") and voices.say(v) == "Polly.Joanna-Neural"


def test_spanish_is_spoken_by_the_chosen_voice_and_the_flag_puts_polly_back(tmp_path, demo_raw, monkeypatch):
    t = tenant(demo_raw, voice_key="eric", languages=["en", "es"])
    root = incoming(tmp_path, t)
    relay = root.find("Connect/ConversationRelay")
    lang = relay.find("Language")
    assert (relay.get("ttsProvider"), relay.get("voice")) == ("ElevenLabs", "cjVigY5qzO86Huf0OWal-v4")
    assert (lang.get("code"), lang.get("ttsProvider"), lang.get("voice")) == ("es-US", "ElevenLabs", "cjVigY5qzO86Huf0OWal-v4")
    monkeypatch.setattr(voices, "SPANISH_SAME_VOICE", False)
    assert voices.relay(t.config.voice, "es") == ("Amazon", "Lupe-Neural") and voices.relay(t.config.voice)[0] == "ElevenLabs"


@pytest.mark.parametrize("key", [None, *IDS])
def test_the_notice_before_the_relay_is_always_a_polly_say(tmp_path, demo_raw, key):
    """The AI and recording notice is a legal requirement: it must play, so its <Say> voice is never an ElevenLabs id."""
    t = tenant(demo_raw, voice_key=key, languages=["en", "es"])
    root = incoming(tmp_path, t)
    assert [el.tag for el in root] == ["Say", "Say", "Connect"]
    en, es = root.findall("Say")
    assert (en.get("voice"), es.get("voice")) == SAY[key or "jessica"]
    assert "AI assistant" in en.text and "transcribed" in en.text and es.get("language") == guard.SPANISH_LANG


@pytest.mark.parametrize("key", [None, *IDS])
def test_the_non_streaming_fallback_and_the_on_call_lines_use_a_polly_voice(demo_raw, key):
    t = tenant(demo_raw, voice_key=key, languages=["en", "es"])
    assert voice_for(t, None) == (SAY[key or "jessica"][0], "en-US") and voice_for(t, "es") == (SAY[key or "jessica"][1], "es-US")
    src = (ROOT / "runtime/app/dispatch.py").read_text() + (ROOT / "runtime/app/voice.py").read_text()
    assert "voice=tenant.config.voice.tts_voice" not in src and "tenant.config.voice.tts_voice)" not in src
