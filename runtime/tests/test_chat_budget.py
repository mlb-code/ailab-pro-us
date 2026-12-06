"""Website chat has its own Claude budgets and a daily session cap per tenant: anonymous chat traffic can never push a
phone call (or a text) into the budget message (Engine.budget_reason, app.chat_widget)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app import guard, settings as settings_mod
from app.conversation import chat_spend_key
from app.tenants import load_record
from sim import harness

SITE = "https://coolbreeze.example"
H = {"Origin": SITE, "X-Forwarded-For": "203.0.113.9"}
TUESDAY_10AM = datetime(2026, 10, 13, 15, 0, tzinfo=timezone.utc)
DAY = "2026-10-13"   # America/Chicago


def build(tmp_path, demo_raw, **env):
    s = harness.build(tmp_path, clock=harness.FakeClock(TUESDAY_10AM), **env)
    raw = json.loads(json.dumps(demo_raw))
    raw["config"]["webchat"] = {"enabled": True, "allowed_origins": [SITE], "title": "Chat", "max_messages_per_session": 6}
    return s, s.store.upsert_tenant(load_record(raw))


def start(s, ip="203.0.113.9"):
    return s.client.post("/chat/demo-hvac/session", json={"page": "/"}, headers={**H, "X-Forwarded-For": ip})


def test_settings_defaults_and_env():
    s = settings_mod.load({"RUNTIME_MODE": "sim"})
    assert (s.chat_daily_budget_usd, s.chat_global_daily_budget_usd, s.chat_sessions_per_tenant_day) == (2.0, 10.0, 150)
    s = settings_mod.load({"RUNTIME_MODE": "sim", "CHAT_DAILY_BUDGET_USD": "0.5", "CHAT_GLOBAL_DAILY_BUDGET_USD": "x",
                           "CHAT_SESSIONS_PER_TENANT_DAY": "-4"})
    assert (s.chat_daily_budget_usd, s.chat_global_daily_budget_usd, s.chat_sessions_per_tenant_day) == (0.5, 10.0, 0)


def test_chat_spend_goes_to_the_chat_pool_and_voice_spend_to_its_own(tmp_path, demo_raw):
    s, t = build(tmp_path, demo_raw)
    eng, now = s.rt.engine, s.rt.now()
    r = eng.handle(t, "chat", "web-a", "My AC is blowing warm air", "chat-a", now)
    assert r.cost_usd > 0
    assert eng.chat_spend(t, DAY) == pytest.approx(r.cost_usd) == pytest.approx(eng.chat_global_spend(DAY))
    assert eng.tenant_spend(t, DAY) == 0 and eng.global_spend(DAY) == 0
    v = eng.handle(t, "voice", harness.CALLER, "My AC is blowing warm air", "CA1", now)
    assert v.cost_usd > 0 and eng.tenant_spend(t, DAY) == pytest.approx(v.cost_usd)
    assert eng.chat_spend(t, DAY) == pytest.approx(r.cost_usd)   # unchanged by the call


@pytest.mark.parametrize("key", ["tenant", "global"])
def test_chat_over_its_budget_never_degrades_voice_or_sms(tmp_path, demo_raw, key):
    s, t = build(tmp_path, demo_raw)
    eng, now = s.rt.engine, s.rt.now()
    eng.state.put(chat_spend_key(t.id if key == "tenant" else "global", DAY), 1000.0)
    r = eng.handle(t, "chat", "web-b", "Can someone come tomorrow?", "chat-b", now)
    assert r.reply == guard.BUDGET_TEXT and f"budget:chat_{key}" in r.guard
    admin = [a for a in r.actions if a.get("kind") == "admin_budget"]
    assert len(admin) == 1 and admin[0]["summary"] == f"chat_{key} daily budget reached"
    calls = eng.llm.calls
    v = eng.handle(t, "voice", harness.CALLER, "Can someone come tomorrow?", "CA2", now)
    assert v.reply != guard.BUDGET_TEXT and not any(g.startswith("budget:") for g in v.guard) and eng.llm.calls > calls
    sms = eng.handle(t, "sms", "+17135550160", "Can someone come tomorrow?", "S1", now)
    assert sms.reply != guard.BUDGET_TEXT and not any(g.startswith("budget:") for g in sms.guard)


def test_the_chat_tenant_cap_never_exceeds_the_tenants_own_budget(tmp_path, demo_raw):
    s, t = build(tmp_path, demo_raw, CHAT_DAILY_BUDGET_USD="50")
    eng = s.rt.engine
    eng.state.put(chat_spend_key(t.id, DAY), t.config.guard.daily_budget_usd)   # 3.00 < 50: the tenant's own cap wins
    assert eng.budget_reason(t, "chat", DAY) == "chat_tenant"
    assert eng.budget_reason(t, "voice", DAY) == ""


def test_voice_over_budget_does_not_stop_the_chat_and_keeps_its_own_message(tmp_path, demo_raw):
    s, t = build(tmp_path, demo_raw)
    eng, now = s.rt.engine, s.rt.now()
    eng.state.put(f"spend:global:{DAY}", 1000.0)
    v = eng.handle(t, "voice", harness.CALLER, "Can someone come tomorrow?", "CA3", now)
    assert v.reply == guard.BUDGET_TEXT and "budget:global" in v.guard   # voice keeps its own caps, unchanged
    r = eng.handle(t, "chat", "web-c", "Can someone come tomorrow?", "chat-c", now)
    assert r.reply != guard.BUDGET_TEXT


def test_daily_chat_session_cap_per_tenant(tmp_path, demo_raw):
    s, t = build(tmp_path, demo_raw, CHAT_SESSIONS_PER_TENANT_DAY="2")
    assert start(s, "198.51.100.1").status_code == 200
    assert start(s, "198.51.100.2").status_code == 200
    over = start(s, "198.51.100.3")   # a new visitor (new IP) is still refused: the cap is per business
    assert over.status_code == 429 and over.json()["error"] == "tenant_limit"
    assert start(s, "198.51.100.4").status_code == 429
    alerts = [a for a in s.rt.alert_log if a.get("kind") == "admin_budget"]
    assert len(alerts) == 1 and "chat session cap reached (2 today)" in alerts[0]["summary"]
    assert len([e for e in s.store.select("events") if e["type"] == "chat.session_capped"]) == 1
    s.clock.advance(minutes=24 * 60)   # the next local day: open again
    assert start(s, "198.51.100.5").status_code == 200


def test_session_cap_zero_is_off(tmp_path, demo_raw):
    s, _ = build(tmp_path, demo_raw, CHAT_SESSIONS_PER_TENANT_DAY="0")
    assert all(start(s, f"198.51.100.{i}").status_code == 200 for i in range(1, 6))


def test_admin_daily_report_still_counts_chat_spend(tmp_path, demo_raw):
    from test_b6_reports import CHI, IL, R, seed_day
    from app.notify.calllog import twilio_cost_key
    r = R(tmp_path, demo_raw)
    seed_day(r, datetime(2026, 10, 12, 0, 0, tzinfo=CHI))
    r.state.put(f"spend:{r.tenant.id}:2026-10-12", 0.42)
    r.state.put(chat_spend_key(r.tenant.id, "2026-10-12"), 0.08)
    r.state.put(twilio_cost_key(r.tenant.id, "2026-10-12"), 0.11)
    assert r.rep.admin_daily(datetime(2026, 10, 13, 8, 0, tzinfo=IL))["sent"]["status"] == "sent"
    msg = r.email.sent[0][0]
    assert "cost $0.61" in msg.subject and '<span dir="ltr">$0.50</span>' in msg.html
    # the key stays inside the database's monthly `spend:<tenant>:<YYYY-MM>-%` cost sums
    assert chat_spend_key(r.tenant.id, "2026-10-12").startswith(f"spend:{r.tenant.id}:2026-10-")
