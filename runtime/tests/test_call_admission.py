"""Call admission (app.cost_caps, security review 2026-12-06): a call's worst-case Twilio cost is reserved when it is
answered and reconciled at the status callback, a tenant has a cap on simultaneous AI-answered calls, and the public
demo line has its own, smaller caps. Normal traffic (calls that end and report their minutes) is counted as before."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app import cost_caps, settings as settings_mod, voice
from app.notify import calllog
from app.tenants import load_record
from sim import harness

TUESDAY_10AM = datetime(2026, 10, 13, 15, 0, tzinfo=timezone.utc)
LIVE_REFUSED = "can't take your call live"


def build(tmp_path, **env):
    s = harness.build(tmp_path, clock=harness.FakeClock(TUESDAY_10AM), VOICE_MODE="gather", **env)
    return s, s.tenant("demo-hvac")


def spent(s, rec):
    t, g = cost_caps.twilio_spent(s.rt.state, rec, s.rt.now())
    return round(t, 4), round(g, 4)


def admin(s, text):
    return [a for a in s.rt.alert_log if a.get("kind") == "admin_budget" and text in a.get("summary", "")]


# --- settings ------------------------------------------------------------------------------------------------------------
def test_defaults_env_and_the_demo_line_from_brand():
    c = cost_caps.from_env({})
    assert (c.max_concurrent_calls, c.demo_number, c.demo_tenant_usd, c.demo_max_concurrent_calls) == (5, "", 3.0, 2)
    c = cost_caps.from_env({"MAX_CONCURRENT_CALLS_PER_TENANT": "9", "DEMO_LINE_TWILIO_CAP_USD": "1.5",
                            "DEMO_LINE_MAX_CONCURRENT_CALLS": "x", "DEMO_LINE_E164": "+15550001111"}, demo_number="+1999")
    assert (c.max_concurrent_calls, c.demo_number, c.demo_tenant_usd, c.demo_max_concurrent_calls) == \
        (9, "+15550001111", 1.5, 2)
    brand_demo = (settings_mod.brand().get("demo") or {}).get("phone_e164")
    assert brand_demo and settings_mod.load({"RUNTIME_MODE": "sim"}).cost_caps.demo_number == brand_demo
    assert cost_caps.RESERVE_MINUTES * 60 >= voice.MAX_CALL.total_seconds() + 60   # the longest AI call + rounding


# --- reservation -----------------------------------------------------------------------------------------------------------
def test_a_call_reserves_its_worst_case_and_the_status_callback_reconciles_it(tmp_path):
    s, rec = build(tmp_path)
    resv = cost_caps.reserve_usd()
    assert resv == round(cost_caps.RESERVE_MINUTES * calllog.rates()["voice_per_min"], 4) > 0
    call = s.call(rec.slug)
    assert call.start().text
    assert spent(s, rec) == (resv, resv)                       # counted while the call is still going
    call.hangup(61)                                            # 2 billable minutes
    want = round(2 * calllog.rates()["voice_per_min"], 4)
    assert spent(s, rec) == (want, want)                       # reservation back, real minutes in: as before
    call.hangup(61)                                            # a repeated callback changes nothing
    assert spent(s, rec) == (want, want)
    assert s.rt.state.get(cost_caps.active_key(rec)) == {}


def test_a_twilio_retry_of_the_same_call_is_reserved_once(tmp_path):
    s, rec = build(tmp_path)
    params = s.twilio.call_params(rec.twilio_number, harness.CALLER, "CAretry0001")
    for _ in range(2):
        assert s.twilio.post("/voice/incoming", params).status_code == 200
    assert spent(s, rec)[0] == cost_caps.reserve_usd()


def test_a_burst_of_calls_hits_the_cap_before_any_call_has_ended(tmp_path):
    resv = cost_caps.reserve_usd()
    s, rec = build(tmp_path, TWILIO_DAILY_CAP_USD_TENANT=str(round(resv * 2 - 0.01, 4)))
    texts = [s.call(rec.slug, caller=f"+1713555020{n}").start().text for n in range(3)]
    assert LIVE_REFUSED not in texts[0] and LIVE_REFUSED not in texts[1]
    assert LIVE_REFUSED in texts[2]                            # message mode: no Claude, no ConversationRelay
    assert len(admin(s, "tenant Twilio daily cap reached")) == 1


def test_calls_that_never_connect_release_their_reservation(tmp_path):
    s, rec = build(tmp_path)
    call = s.call(rec.slug)
    call.start()
    s.twilio.status(rec.twilio_number, harness.CALLER, call.call_sid, "canceled", 0)
    assert spent(s, rec) == (0.0, 0.0)


# --- concurrent calls ------------------------------------------------------------------------------------------------------
def test_concurrent_call_cap_per_tenant(tmp_path):
    s, rec = build(tmp_path, MAX_CONCURRENT_CALLS_PER_TENANT="2")
    a, b = s.call(rec.slug, caller="+17135550301"), s.call(rec.slug, caller="+17135550302")
    assert a.start().text and b.start().text
    third = s.call(rec.slug, caller="+17135550303").start()
    assert third.rejected and not third.text                  # busy: no Twilio minutes, nothing said
    assert s.call(rec.slug, caller="+17135550304").start().rejected
    assert len([e for e in s.store.select("events") if e.get("type") == "voice.concurrent_cap"]) == 2
    assert len(admin(s, "concurrent call cap reached (2 calls at the same time)")) == 1
    assert spent(s, rec)[0] == round(2 * cost_caps.reserve_usd(), 4)   # rejected calls reserve nothing
    a.hangup(30)
    assert not s.call(rec.slug, caller="+17135550305").start().rejected   # a slot is free again


def test_a_slot_whose_status_callback_never_came_is_freed(tmp_path):
    s, rec = build(tmp_path, MAX_CONCURRENT_CALLS_PER_TENANT="1")
    s.call(rec.slug, caller="+17135550311").start()
    assert s.call(rec.slug, caller="+17135550312").start().rejected
    s.clock.advance(minutes=cost_caps.ACTIVE_STALE.total_seconds() / 60 + 1)
    assert not s.call(rec.slug, caller="+17135550313").start().rejected


def test_concurrent_cap_zero_is_off(tmp_path):
    s, rec = build(tmp_path, MAX_CONCURRENT_CALLS_PER_TENANT="0")
    assert not any(s.call(rec.slug, caller=f"+1713555032{n}").start().rejected for n in range(8))


def test_one_tenant_at_its_concurrent_cap_does_not_affect_another(tmp_path):
    s, rec = build(tmp_path, MAX_CONCURRENT_CALLS_PER_TENANT="1")
    s.call(rec.slug, caller="+17135550331").start()
    assert s.call(rec.slug, caller="+17135550332").start().rejected
    assert not s.call("demo-realty", caller="+17135550333").start().rejected


# --- the demo line ---------------------------------------------------------------------------------------------------------
def test_the_demo_line_has_its_own_smaller_caps(tmp_path):
    s0 = harness.build(tmp_path / "probe")
    demo_number = s0.tenant("demo-hvac").twilio_number
    s, rec = build(tmp_path / "run", DEMO_LINE_E164=demo_number, DEMO_LINE_TWILIO_CAP_USD="1",
                   DEMO_LINE_MAX_CONCURRENT_CALLS="1")
    caps = s.settings.cost_caps
    other = s.tenant("demo-realty")
    assert cost_caps.is_demo_line(rec, caps) and not cost_caps.is_demo_line(other, caps)
    assert (cost_caps.tenant_cap_usd(rec, caps), cost_caps.tenant_cap_usd(other, caps)) == (1.0, 15.0)
    assert (cost_caps.max_concurrent(rec, caps), cost_caps.max_concurrent(other, caps)) == (1, 5)
    first = s.call(rec.slug, caller="+17135550341")
    first.start()
    assert s.call(rec.slug, caller="+17135550342").start().rejected   # one demo call at a time
    first.hangup(60)
    calllog._add_cost(s.rt.state, rec, 1.0, s.rt.now())
    assert LIVE_REFUSED in s.call(rec.slug, caller="+17135550343").start().text   # the demo's $1 cap, not $15
    assert LIVE_REFUSED not in s.call("demo-realty", caller="+17135550344").start().text   # everyone else answers


def test_demo_caps_never_loosen_the_regular_ones():
    rec = load_record(json.loads(harness.tenant_path("demo-hvac").read_text()))
    caps = cost_caps.Caps(tenant_usd=2.0, max_concurrent_calls=1, demo_number=rec.twilio_number,
                          demo_tenant_usd=3.0, demo_max_concurrent_calls=4)
    assert cost_caps.tenant_cap_usd(rec, caps) == 2.0 and cost_caps.max_concurrent(rec, caps) == 1


# --- failure modes ---------------------------------------------------------------------------------------------------------
def test_state_errors_never_block_or_break_a_call(tmp_path):
    class Broken:
        def get(self, *_a, **_k):
            raise RuntimeError("down")

        def put(self, *_a, **_k):
            raise RuntimeError("down")
    s, rec = build(tmp_path)
    now = s.rt.now()
    assert cost_caps.admit_call(Broken(), rec, "CA1", now, cost_caps.Caps(max_concurrent_calls=1)) == ""
    cost_caps.release_call(Broken(), rec, "CA1")   # no exception
    assert cost_caps.admit_call(None, rec, "CA1", now, cost_caps.Caps()) == ""


@pytest.mark.parametrize("status", ["busy", "no-answer", "failed"])
def test_every_terminal_status_frees_the_slot(tmp_path, status):
    s, rec = build(tmp_path, MAX_CONCURRENT_CALLS_PER_TENANT="1")
    call = s.call(rec.slug, caller="+17135550351")
    call.start()
    s.twilio.status(rec.twilio_number, harness.CALLER, call.call_sid, status, 0)
    assert not s.call(rec.slug, caller="+17135550352").start().rejected


# --- concurrency: reservations and the call log's increments share one lock ------------------------------------------------
def test_reservation_updates_are_atomic_with_the_call_logs_increments(tmp_path):
    import threading
    import time

    from app.store import JsonStore, StateStore

    class SlowState(StateStore):   # a slow read widens the window a read-modify-write outside the lock would lose
        def get(self, key, default=None):
            v = super().get(key, default)
            time.sleep(0.0005)
            return v

    state = SlowState(JsonStore(tmp_path))
    key = "cost:twilio:t1:2026-10-13"

    def log_side():
        for _ in range(40):
            state.incr(key, 1.0, "t1")          # what notify.calllog._add_cost does

    def admission_side():
        for _ in range(40):
            cost_caps._adjust(state, key, 1.0, "t1")   # a reservation
    threads = [threading.Thread(target=log_side), threading.Thread(target=admission_side)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state.get(key) == 80.0
    cost_caps._adjust(state, key, -1000.0, "t1")
    assert state.get(key) == 0.0                # never below zero
