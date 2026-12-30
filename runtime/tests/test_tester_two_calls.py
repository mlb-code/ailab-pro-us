"""Findings from a tester's two calls to a general, English-only tutoring account with booking off and no FAQ
(2026-12-30), through the prompts and the conversation engine.
"""
from __future__ import annotations

import pytest

from app import brain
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
