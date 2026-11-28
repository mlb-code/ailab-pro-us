"""What the setup assistant writes is exactly what the receptionist runtime reads (combined release 2026-11-28).

tests/fixtures/setup_agent_final_configs.json holds the tenant configs the setup assistant ends with after full chats on the
real turn engine (supabase/functions/_shared/setup_journeys_test.ts generates the file and fails when it drifts):
  salon      signed up as "Other business" (niche general, kind of business "hair salon"), booking on, no urgent words
  insurance  signed up as home services, moved to general by the assistant, the insurance rule written and locked
  plumber    a trade, unchanged (home services, its words, the word-based 911 line)
Here each one goes through the runtime's own tenant validation unchanged, the go-live checks, and a simulated call on the
offline simulator (mock brain). The only substitution is booking.provider -> "fake" for the calls: the simulator cannot
reach Calendly.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app import brain, golive, guard
from app.conversation import Engine
from app.llm import LLMClient
from app.store import JsonStore
from app.tenants import load_record, validate_config, visits_customer
from sim import harness
from sim.fake_calendar import FakeCalendar

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "setup_agent_final_configs.json"
CONFIGS = json.loads(FIXTURE.read_text(encoding="utf-8"))
MON_10 = datetime(2026, 11, 30, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
TRADE_WORDS = re.compile(r"technician|service call|on site|home.services|what is wrong|what's wrong|\bvisit\b", re.I)
IDS = {"salon": "901", "insurance": "902", "plumber": "903"}


def row(name: str, provider: str | None = None) -> dict:
    cfg = copy.deepcopy(CONFIGS[name])
    if provider:
        cfg["booking"]["provider"] = provider
    return {"id": f"00000000-0000-4000-8000-000000000{IDS[name]}", "slug": f"setup-{name}", "status": "sandbox",
            "twilio_number": f"+13125550{IDS[name]}", "client_id": None, "config": cfg}


@pytest.mark.parametrize("name", ["salon", "insurance", "plumber"])
def test_the_assistants_final_config_is_accepted_by_the_runtime_unchanged(name):
    cfg = validate_config(CONFIGS[name], f"setup-{name}")   # strict: unknown fields, wrong values and cross-field rules fail here
    assert cfg.model_dump(mode="json", exclude_unset=True) is not None
    expect = {"salon": ("general", "hair salon", "business_site", [], "present_danger"),
              "insurance": ("general", "insurance agency", "remote", ["insurance"], "present_danger"),
              "plumber": ("home_services", "plumbing", "auto", [], "words")}[name]
    assert (cfg.business.niche, cfg.business.trade, cfg.booking.location_mode, list(cfg.guard.rules), guard.life_safety_mode(cfg)) == expect
    assert visits_customer(cfg) is (name == "plumber"), "only the plumber is ever asked for a ZIP or an address"


def test_go_live_checks_pass_for_insurance_and_plumber():
    for name in ("insurance", "plumber"):
        out = golive.run_checks(row(name), now=MON_10)
        assert out["passed"], [c for c in out["checks"] if not c["ok"]]


def test_go_live_checks_for_the_salon_pass():
    out = golive.run_checks(row("salon", "fake"), now=MON_10)
    failed = [c["name"] for c in out["checks"] if not c["ok"]]
    assert failed == [], failed


def test_go_live_booking_check_with_hours_that_start_after_the_first_booking_window():
    # The salon opens at 09:00 and keeps the sign-up windows 08:00-12:00 / 12:00-16:00. The check calls at 10:00 (an hour
    # after opening); with the 2 h lead time the first time offered is 12 PM, right at the lead-time limit, and the booking
    # two minutes later used to be refused ("that time was just taken"). Fixed in the calendar layer (OFFER_HOLD).
    out = golive.run_checks(row("salon", "fake"), now=MON_10)
    assert out["passed"], [c for c in out["checks"] if not c["ok"]]
    booking = next(c for c in out["checks"] if c["name"] == "booking")
    assert booking["ok"] and booking["detail"] == "booked", booking


def test_the_salon_books_by_name_only_neutral_words_and_present_danger(tmp_path):
    sim = harness.build(tmp_path, general=True)
    sim.store.upsert_tenant(load_record(row("salon", "fake")))
    call = sim.call("setup-salon")
    first = call.start()
    assert "Luna Hair Studio" in first.text and not TRADE_WORDS.search(first.text), first.text
    said = [call.say(line).text for line in ("Hi, I'd like to book a haircut", "The first one works", "My name is Maya Cohen")]
    assert "Which works better" in said[0] and "What name" in said[1] and "all set" in said[2], said
    assert not any(re.search(r"\bzip\b|\baddress\b", s, re.I) or TRADE_WORDS.search(s) for s in said), said
    tenant = sim.tenant("setup-salon")
    bookings = sim.store.select("bookings", tenant_id=tenant.id)
    assert len(bookings) == 1 and bookings[0]["job_type"] == "Haircut" and bookings[0]["address"] == ""
    # the 911 line in present-danger mode: ordinary business is not an emergency, a fire happening now is
    smoky = call.say("Do you do smoky eye makeup?").text
    assert "911" not in smoky and "danger" not in smoky
    fire = call.say("Oh no, the dryer next to me is on fire").text
    assert "call 911" in fire
    call.hangup(40)


def test_the_insurance_rule_runs_on_a_call(tmp_path):
    cfg = load_record(row("insurance")).config
    assert guard.PROFESSION_RULES["insurance"].prompt in brain.system_prompt(cfg, "voice")
    bad = [{"content": [{"type": "text", "text": "Yes, that would be covered under your policy, and your premium stays the same."}],
            "stop_reason": "end_turn"}]
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(row("insurance")))
    eng = Engine(store, LLMClient(settings, script=bad, mode="mock"), FakeCalendar(), settings)
    spoken: list[str] = []
    r = eng.handle(tenant, "voice", harness.CALLER, "A tree fell on my car last night. Am I covered?", "c1", MON_10, on_sentence=spoken.append)
    text = " ".join(spoken)
    assert "reply:insurance" in r.guard and "covered under your policy" not in text and "premium" not in text
    assert guard.PROFESSION_RULES["insurance"].fallback in text
    assert "911" not in text, "a past loss reported for a claim is not an emergency (present danger mode)"


def test_the_plumber_keeps_the_trade_script_with_its_own_words():
    cfg = load_record(row("plumber")).config
    p = brain.system_prompt(cfg, "voice")
    assert "virtual receptionist" not in p and "plumbing" in p
    assert guard.life_safety_mode(cfg) == "words"
