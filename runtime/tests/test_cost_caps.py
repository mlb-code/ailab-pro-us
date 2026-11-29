"""Daily Twilio cost caps (per tenant, for everyone) and the message-mode call cap (app.cost_caps, cost review 2026-11-29).

Spend = the call log's own estimate (billable minutes x calllog.rates()["voice_per_min"], outbound SMS segments), so
these tests write the state keys the call log writes and check that message-mode calls now count too."""
from __future__ import annotations

import copy

import pytest

from app import cost_caps, plans
from app.notify import calllog
from app.tenants import load_record
from sim import harness

PLAN_ENDED = {"code": "FR_STARTER", "status": "canceled", "service": "message_only", "service_reason": "canceled",
              "period_start": "2026-11-01"}


def sim_with(tmp_path, raw=None, **env):
    s = harness.build(tmp_path, **env)
    rec = s.store.upsert_tenant(load_record(raw)) if raw else s.tenant("demo-hvac")
    return s, rec


def with_plan(raw, **plan):
    raw = copy.deepcopy(raw)
    raw["config"]["plan"] = {**PLAN_ENDED, **plan}
    return raw


def admin_alerts(s):
    return [a for a in s.app.state.rt.alert_log if a.get("kind") == "admin_budget"]


# --- settings ------------------------------------------------------------------------------------------------------------
def test_defaults_and_overrides():
    assert cost_caps.from_env({}) == cost_caps.Caps(15.0, 75.0, 40)
    c = cost_caps.from_env({"TWILIO_DAILY_CAP_USD_TENANT": "8.5", "TWILIO_DAILY_CAP_USD_GLOBAL": "0",
                            "MESSAGE_MODE_CALLS_PER_DAY": "12"})
    assert (c.tenant_usd, c.global_usd, c.mm_calls_per_day) == (8.5, 0.0, 12)
    assert cost_caps.from_env({"TWILIO_DAILY_CAP_USD_TENANT": "lots", "MESSAGE_MODE_CALLS_PER_DAY": "-3"}) == \
        cost_caps.Caps(15.0, 75.0, 0)   # unreadable -> default; negative -> 0 (off)


def test_call_log_cost_also_counts_for_everyone(tmp_path):
    s, rec = sim_with(tmp_path)
    now = s.app.state.rt.now()
    calllog._add_cost(s.app.state.rt.state, rec, 1.25, now)
    t, g = cost_caps.twilio_spent(s.app.state.rt.state, rec, now)
    assert (t, g) == (1.25, 1.25)


# --- the Twilio cap ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("which,env", [("tenant", {"TWILIO_DAILY_CAP_USD_TENANT": "5"}),
                                       ("global", {"TWILIO_DAILY_CAP_USD_GLOBAL": "5"})])
def test_over_the_twilio_cap_calls_get_message_mode_and_one_admin_alert(tmp_path, which, env):
    s, rec = sim_with(tmp_path, VOICE_MODE="gather", **env)   # the demo tenant is a quote client (no plan): covered too
    rt = s.app.state.rt
    assert "can't take your call live" not in s.call(rec.slug).start().text   # under the cap: full answering
    calllog._add_cost(rt.state, rec, 5.0, rt.now())
    for n in range(2):
        first = s.call(rec.slug, caller=f"+1713555019{n}").start()
        assert "can't take your call live" in first.text, first.text
    al = admin_alerts(s)
    assert len(al) == 1 and f"{which} Twilio daily cap reached ($5.00" in al[0]["summary"]
    ev = [e for e in s.store.select("events") if e.get("type") == "message_mode.call"]
    assert ev and ev[-1]["payload"]["reason"] == cost_caps.REASON


def test_cap_zero_is_off(tmp_path):
    s, rec = sim_with(tmp_path, VOICE_MODE="gather", TWILIO_DAILY_CAP_USD_TENANT="0", TWILIO_DAILY_CAP_USD_GLOBAL="0")
    calllog._add_cost(s.app.state.rt.state, rec, 999.0, s.app.state.rt.now())
    assert "can't take your call live" not in s.call(rec.slug).start().text


def test_texts_over_the_cap_get_the_fixed_reply(tmp_path):
    s, rec = sim_with(tmp_path, TWILIO_DAILY_CAP_USD_TENANT="1")
    rt = s.app.state.rt
    calllog._add_cost(rt.state, rec, 2.0, rt.now())
    r = rt.engine.handle(rec, "sms", "+17135550123", "Can you come tomorrow?", "t1", rt.now())
    assert "passed it on" in r.reply and r.guard == [f"message_mode:{cost_caps.REASON}"] and rt.engine.llm.calls == 0
    assert [a["kind"] for a in r.actions].count("admin_budget") == 1
    r2 = rt.engine.handle(rec, "sms", "+17135550124", "Hello?", "t2", rt.now())
    assert [a["kind"] for a in r2.actions].count("admin_budget") == 0   # once a day


# --- message-mode calls --------------------------------------------------------------------------------------------------
def test_message_mode_calls_are_capped_per_day(tmp_path, demo_raw):
    plans.set_catalog(None)
    s, rec = sim_with(tmp_path, with_plan(demo_raw), VOICE_MODE="gather", MESSAGE_MODE_CALLS_PER_DAY="2")
    for n in range(2):
        assert "can't take your call live" in s.call(rec.slug, caller=f"+1281555017{n}").start().text
    third = s.call(rec.slug, caller="+12815550179").start()
    assert third.rejected and not third.text   # busy: no Twilio minutes, nothing said
    fourth = s.call(rec.slug, caller="+12815550178").start()
    assert fourth.rejected
    al = admin_alerts(s)
    assert len(al) == 1 and "message-mode call cap reached (2 calls today)" in al[0]["summary"]
    assert len([e for e in s.store.select("events") if e.get("type") == "message_mode.call_capped"]) == 2


def test_message_mode_call_minutes_count_toward_the_twilio_estimate(tmp_path, demo_raw):
    s, rec = sim_with(tmp_path, with_plan(demo_raw), VOICE_MODE="gather")
    rt = s.app.state.rt
    call = s.call(rec.slug)
    call.start()
    call.hangup(61)   # 2 billable minutes (the caller said nothing: no owner alert, so only the call's own cost)
    want = round(2 * calllog.rates()["voice_per_min"], 4)
    t, g = cost_caps.twilio_spent(rt.state, rec, rt.now())
    assert (round(t, 4), round(g, 4)) == (want, want)
    call.hangup(61)   # a repeated status callback adds nothing
    assert round(cost_caps.twilio_spent(rt.state, rec, rt.now())[0], 4) == want


def test_state_errors_never_block_a_call(tmp_path):
    class Broken:
        def get(self, *_a, **_k):
            raise RuntimeError("down")

        def incr(self, *_a, **_k):
            raise RuntimeError("down")

        def put(self, *_a, **_k):
            raise RuntimeError("down")
    s, rec = sim_with(tmp_path)
    caps = cost_caps.Caps(1.0, 1.0, 1)
    now = s.app.state.rt.now()
    assert cost_caps.twilio_reason(Broken(), rec, now, caps) == ""
    assert cost_caps.admit_message_call(Broken(), rec, now, caps) is True
    assert cost_caps.cap_alert(Broken(), rec, "tenant", now, caps) == []
