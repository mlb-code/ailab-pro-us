"""Call forwarding: the automatic check call and the carrier lookup (app.forwarding_probe). No Twilio: a fake REST client
and httpx.MockTransport; the webhooks are posted by the simulator's signed fake Twilio."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import forwarding_probe as fp
from app.notify.routes import SIM_ADMIN_TOKEN
from app.store import JsonStore, StateStore
from sim import harness

PROBE = "+12025550143"
BUSINESS = "+17135550100"      # demo-hvac business.main_phone
NUMBER = "+17135550199"        # demo-hvac twilio_number
TENANT = "00000000-0000-4000-8000-000000000001"
PID = "11111111-2222-4333-8444-555555555555"
T0 = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
LIVE = {"FORWARDING_PROBE_NUMBER": PROBE, "FORWARDING_PROBE_LIVE": "1"}


class Settings:
    is_sim = False
    public_base_url = "https://rt.example.test"
    twilio_account_sid = ""
    twilio_auth_token = ""


class FakeCalls:
    def __init__(self, fail=False):
        self.created, self.ended, self.fail = [], [], fail

    def create(self, **kw):
        if self.fail:
            raise RuntimeError("twilio calls -> 500")
        self.created.append(kw)
        return "CA" + "a" * 32

    def hangup(self, sid):
        self.ended.append(sid)


class Tenant:
    id = TENANT


@pytest.fixture
def store(tmp_path, demo_raw):
    s = JsonStore(tmp_path)
    s.insert("tenants", demo_raw)
    return s


def prober(store, env=None, calls=None, settings=None, **kw):
    return fp.Prober(store, StateStore(store), settings or Settings(), env=LIVE if env is None else env,
                     calls=calls if calls is not None else FakeCalls(), **kw)


def row(store, **cfg):
    r = store.select("tenants", id=TENANT)[0]
    if cfg:
        r = {**r, "config": {**r["config"], "business": {**r["config"]["business"], **cfg}}}
    return r


def results(store):
    return [(e["payload"]["outcome"], e["payload"]) for e in store.select("events", type="forwarding.result")]


# --- which numbers may be dialled -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("number,ok", [
    ("+17135550100", True), ("+12125551234", True), ("+18085551234", True),
    ("+18005551234", False), ("+18885551234", False),      # toll-free
    ("+19005551234", False),                               # premium
    ("+14165551234", False), ("+16045551234", False),      # Canada
    ("+18765551234", False), ("+12425551234", False),      # the Caribbean (same +1, international rates)
    ("+17879111234", False),                               # territory
    ("+17139111234", False), ("+17134111234", False),      # N11 exchange
    ("+17139761234", False),                               # 976 premium
    ("+17139501234", False), ("+17139581234", False), ("+17139591234", False),   # carrier access / test exchanges
    ("+17135551212", False),                               # directory assistance (billed)
    ("+19115551234", False), ("+12115551234", False),      # N11 is never an area code
    ("+442079460000", False), ("+972501234567", False), ("911", False), ("", False), ("+1713555010", False),
])
def test_only_us_local_numbers_are_dialable(number, ok):
    assert fp.dialable(number)[0] is ok


def test_probe_number_must_be_a_us_number_of_ours():
    assert fp.probe_number({"FORWARDING_PROBE_NUMBER": "(202) 555-0143"}) == PROBE
    assert fp.probe_number({"FORWARDING_PROBE_NUMBER": "+442079460000"}) == ""
    assert fp.probe_number({}) == ""


# --- dry mode ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("env", [{}, {"FORWARDING_PROBE_NUMBER": PROBE}, {"FORWARDING_PROBE_LIVE": "1"}])
def test_without_the_number_or_the_live_switch_nothing_is_dialled(store, env):
    calls = FakeCalls()
    out = prober(store, env=env, calls=calls).start(row(store), PID, "missed", T0)
    assert out == {"mode": "manual"} and calls.created == []
    assert results(store)[-1][0] == "manual"


def test_the_simulator_never_dials_even_with_the_switch_on(store):
    class Sim(Settings):
        is_sim = True
    calls = FakeCalls()
    assert prober(store, calls=calls, settings=Sim()).start(row(store), PID, "missed", T0) == {"mode": "manual"}
    assert calls.created == []


# --- the check call ---------------------------------------------------------------------------------------------------------
def test_live_check_call_goes_from_the_probe_number_to_the_business_number(store):
    calls = FakeCalls()
    out = prober(store, calls=calls).start(row(store), PID, "missed", T0)
    assert out == {"mode": "auto", "placed": True, "from": PROBE, "ring_seconds": 40, "silent_ring": False}
    c = calls.created[0]
    assert (c["to"], c["from_"], c["ring_s"], c["amd"]) == (BUSINESS, PROBE, 40, False)
    assert c["answer_url"] == "https://rt.example.test/voice/probe/answer" and c["status_url"].endswith("/voice/probe/status")
    assert results(store)[-1] == ("ringing", {"probe_id": PID, "outcome": "ringing", "from": PROBE})


def test_every_call_mode_rings_for_a_short_time_only(store):
    calls = FakeCalls()
    out = prober(store, calls=calls).start(row(store), PID, "all", T0)
    assert out["ring_seconds"] == 12 and out["silent_ring"] is True and calls.created[0]["ring_s"] == 12


@pytest.mark.parametrize("forwarded_from,second_proof", [("", None), ("7135550100", True), ("+12815550000", False)])
def test_the_call_coming_back_is_the_proof_with_or_without_forwarded_from(store, forwarded_from, second_proof):
    calls = FakeCalls()
    p = prober(store, calls=calls)
    p.start(row(store), PID, "missed", T0)
    twiml = p.intercept(Tenant, {"From": PROBE, "To": NUMBER, "ForwardedFrom": forwarded_from}, T0 + timedelta(seconds=22))
    assert "<Reject" in twiml
    outcome, detail = results(store)[-1]
    assert outcome == "forwarded" and detail["proof"] == {"caller_id": True, "business_caller_id": False, "forwarded_from": second_proof}
    # a later status callback of the same check changes nothing
    p.status({"CallSid": "CA" + "a" * 32, "CallStatus": "busy"}, T0 + timedelta(seconds=25))
    assert [o for o, _ in results(store)] == ["ringing", "forwarded"]


def test_a_phone_system_that_shows_the_business_line_as_the_caller_counts_while_the_check_rings(store):
    p = prober(store)
    p.start(row(store), PID, "missed", T0)
    assert "<Reject" in p.intercept(Tenant, {"From": BUSINESS, "To": NUMBER}, T0 + timedelta(seconds=20))
    assert results(store)[-1][1]["proof"] == {"caller_id": False, "business_caller_id": True, "forwarded_from": None}


def test_another_caller_during_the_check_is_a_normal_call(store):
    p = prober(store)
    p.start(row(store), PID, "missed", T0)
    assert p.intercept(Tenant, {"From": "+12815550177", "To": NUMBER}, T0 + timedelta(seconds=10)) is None
    assert [o for o, _ in results(store)] == ["ringing"]


def test_the_business_line_calling_with_no_check_running_is_a_normal_call(store):
    assert prober(store).intercept(Tenant, {"From": BUSINESS, "To": NUMBER}, T0) is None


def test_a_call_from_the_probe_number_never_reaches_the_receptionist_even_without_a_check(store):
    p = prober(store)
    assert "<Reject" in p.intercept(Tenant, {"From": PROBE, "To": NUMBER}, T0)
    assert "<Reject" in p.intercept(None, {"From": PROBE, "To": "+19999999999"}, T0)
    assert results(store) == []


def test_a_return_after_the_window_is_rejected_but_proves_nothing(store):
    p = prober(store)
    p.start(row(store), PID, "missed", T0)
    assert "<Reject" in p.intercept(Tenant, {"From": PROBE, "To": NUMBER}, T0 + timedelta(seconds=200))
    assert [o for o, _ in results(store)] == ["ringing"]


def test_answered_by_voicemail_or_a_person_is_answered_elsewhere(store):
    p = prober(store)
    p.start(row(store), PID, "missed", T0)
    twiml = p.answered({"CallSid": "CA" + "a" * 32, "AnsweredBy": "machine_start"}, T0 + timedelta(seconds=18))
    assert "automatic check from FirstRing" in twiml and "<Hangup" in twiml
    assert results(store)[-1][0] == "answered_elsewhere" and results(store)[-1][1]["answered_by"] == "machine_start"
    # the call that comes back after that is rejected and does not turn the result around
    assert "<Reject" in p.intercept(Tenant, {"From": PROBE, "To": NUMBER}, T0 + timedelta(seconds=19))
    assert results(store)[-1][0] == "answered_elsewhere"


@pytest.mark.parametrize("status,outcome", [("no-answer", "no_answer"), ("busy", "busy"), ("failed", "failed"),
                                            ("canceled", "no_answer"), ("completed", "answered_elsewhere")])
def test_how_the_check_call_ended_is_the_result(store, status, outcome):
    p = prober(store)
    p.start(row(store), PID, "missed", T0)
    p.status({"CallSid": "CA" + "a" * 32, "CallStatus": status}, T0 + timedelta(seconds=41))
    assert results(store)[-1][0] == outcome
    p.status({"CallSid": "CA" + "a" * 32, "CallStatus": "completed"}, T0 + timedelta(seconds=42))   # once only
    assert len(results(store)) == 2


def test_status_of_an_unknown_call_is_ignored(store):
    prober(store).status({"CallSid": "CAnope", "CallStatus": "completed"}, T0)
    assert results(store) == []


def test_twilio_refusing_the_call_is_failed_not_an_exception(store):
    out = prober(store, calls=FakeCalls(fail=True)).start(row(store), PID, "missed", T0)
    assert out == {"mode": "auto", "placed": False} and results(store)[-1][0] == "failed"


@pytest.mark.parametrize("phone", ["+18005551234", "+19005551234", "+14165551234", "+18765551234", "+17139111234", NUMBER, PROBE, ""])
def test_a_number_we_must_not_dial_is_blocked_and_never_dialled(store, phone):
    calls = FakeCalls()
    out = prober(store, calls=calls).start(row(store, main_phone=phone), PID, "missed", T0)
    assert out == {"mode": "blocked"} and calls.created == [] and results(store)[-1][0] == "blocked_number"


def test_rate_limit_per_tenant(store):
    calls = FakeCalls()
    p = prober(store, calls=calls)
    assert p.start(row(store), PID, "missed", T0)["mode"] == "auto"
    assert p.start(row(store), PID, "missed", T0 + timedelta(seconds=5)) == {"mode": "limited"}          # still ringing
    p.status({"CallSid": "CA" + "a" * 32, "CallStatus": "no-answer"}, T0 + timedelta(seconds=10))
    assert p.start(row(store), PID, "missed", T0 + timedelta(seconds=12)) == {"mode": "limited"}         # inside the gap
    t = T0
    for i in range(9):                                                                                    # 10 an hour in all
        t += timedelta(minutes=2)
        assert p.start(row(store), f"{i}{PID[1:]}", "missed", t)["mode"] == "auto"
        p.status({"CallSid": "CA" + "a" * 32, "CallStatus": "no-answer"}, t + timedelta(seconds=1))
    assert p.start(row(store), PID, "missed", t + timedelta(minutes=2)) == {"mode": "limited"}
    assert len(calls.created) == 10


def test_rate_limit_per_tenant_per_day_is_ten(store):
    """Owner decision 2026-11-30: at most 10 checks a day per account (was 25), even when no hour reaches its own cap."""
    assert fp.config()["probe"]["max_per_day"] == 10 and fp.DEFAULTS["probe"]["max_per_day"] == 10
    calls = FakeCalls()
    p = prober(store, calls=calls)
    t = T0
    for i in range(10):                                                                                   # one every 2 hours
        assert p.start(row(store), f"{i}{PID[1:]}", "missed", t)["mode"] == "auto", i
        p.status({"CallSid": "CA" + "a" * 32, "CallStatus": "no-answer"}, t + timedelta(seconds=1))
        t += timedelta(hours=2)
    assert p.start(row(store), PID, "missed", t) == {"mode": "limited"}                                  # the 11th within 24 h
    assert p.start(row(store), PID, "missed", T0 + timedelta(hours=24, minutes=1))["mode"] == "auto"     # the first one aged out
    assert len(calls.created) == 11


def test_each_placed_check_counts_against_the_runtime_wide_twilio_cap_and_none_is_placed_past_it(store, monkeypatch):
    from app import cost_caps
    monkeypatch.setenv("TWILIO_DAILY_CAP_USD_GLOBAL", "1")
    calls, state = FakeCalls(), StateStore(store)
    p = fp.Prober(store, state, Settings(), env=LIVE, calls=calls)
    key = cost_caps.global_key(cost_caps.utc_day(T0))
    assert p.start(row(store), PID, "missed", T0)["mode"] == "auto"
    assert float(state.get(key)) == pytest.approx(fp.PROBE_USD_ESTIMATE)
    state.put(key, 1.0)                                                       # the day's cap is reached (calls, texts)
    p.status({"CallSid": "CA" + "a" * 32, "CallStatus": "no-answer"}, T0 + timedelta(seconds=40))
    out = p.start(row(store), "2" + PID[1:], "missed", T0 + timedelta(minutes=5))
    assert out == {"mode": "manual"} and len(calls.created) == 1
    assert results(store)[-1][0] == "manual" and results(store)[-1][1]["reason"] == "cost_cap"


def test_dry_mode_adds_no_cost(store):
    state = StateStore(store)
    fp.Prober(store, state, Settings(), env={}, calls=FakeCalls()).start(row(store), PID, "missed", T0)
    from app import cost_caps
    assert not state.get(cost_caps.global_key(cost_caps.utc_day(T0)))


def test_a_check_whose_callback_never_came_ends_as_failed(store):
    p = prober(store)
    p.start(row(store), PID, "missed", T0)
    p.sweep(TENANT, T0 + timedelta(seconds=30))
    assert results(store)[-1][0] == "ringing"
    p.sweep(TENANT, T0 + timedelta(seconds=120))
    assert results(store)[-1][0] == "failed"


# --- silent re-checks -------------------------------------------------------------------------------------------------------
def test_silent_rechecks_run_only_live_and_only_for_every_call_accounts(store):
    due = [{"tenant_id": TENANT, "probe_id": PID, "mode": "all", "silent": True, "business_phone": BUSINESS},
           {"tenant_id": TENANT, "probe_id": PID, "mode": "missed", "business_phone": BUSINESS}]
    store.forwarding_due = lambda limit=5: due
    calls = FakeCalls()
    assert prober(store, env={}, calls=calls).run_due(T0) == {"started": 0, "skipped": 0} and calls.created == []
    assert prober(store, calls=calls).run_due(T0) == {"started": 1, "skipped": 1}
    assert len(calls.created) == 1 and calls.created[0]["ring_s"] == 12


def test_a_silent_recheck_whose_number_changed_after_the_database_listed_it_dials_nothing(store):
    store.forwarding_due = lambda limit=5: [{"tenant_id": TENANT, "probe_id": PID, "mode": "all", "silent": True,
                                             "business_phone": "+12125550199"}]
    calls = FakeCalls()
    assert prober(store, calls=calls).run_due(T0) == {"started": 0, "skipped": 1} and calls.created == []
    assert results(store)[-1][0] == "blocked_number" and results(store)[-1][1]["reason"] == "number_changed"


# --- the checked number (time of check = time of use) --------------------------------------------------------------------------
def test_nothing_is_dialled_when_the_number_changed_after_the_database_checked_it(store):
    calls = FakeCalls()
    out = prober(store, calls=calls).start(row(store), PID, "missed", T0, checked="+12125550199")
    assert out == {"mode": "blocked"} and calls.created == []
    assert results(store)[-1][0] == "blocked_number" and results(store)[-1][1]["reason"] == "number_changed"
    out = prober(store, calls=FakeCalls()).start(row(store), "2" + PID[1:], "missed", T0, checked="")   # no checked number given
    assert out == {"mode": "blocked"}
    ok = FakeCalls()
    assert prober(store, calls=ok).start(row(store), "3" + PID[1:], "missed", T0, checked="(713) 555-0100")["mode"] == "auto"
    assert ok.created and ok.created[0]["to"] == BUSINESS


# --- carrier lookup ---------------------------------------------------------------------------------------------------------
def lookup_transport(seen, body=None, status=200):
    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(status, json=body if body is not None else {"line_type_intelligence": {"carrier_name": "Verizon Wireless", "type": "mobile",
                                                                                                    "mobile_network_code": "480", "error_code": None}})
    return httpx.MockTransport(handle)


def test_lookup_is_off_unless_the_flag_is_on(store):
    seen = []
    p = prober(store, lookup_transport=lookup_transport(seen))
    assert p.cfg["lookup"]["enabled"] is False      # the shipped flag
    assert p.lookup(row(store), T0) == {"ok": True, "found": False, "source": "off"} and seen == []


def test_lookup_reads_line_type_and_carrier_once_and_caches(store):
    seen = []
    p = prober(store, lookup_transport=lookup_transport(seen))
    p.cfg["lookup"]["enabled"] = True
    out = p.lookup(row(store), T0)
    assert out == {"ok": True, "found": True, "source": "lookup", "line_type": "mobile", "carrier_name": "Verizon Wireless"}
    assert len(seen) == 1 and "/v2/PhoneNumbers/" in seen[0] and "17135550100" in seen[0] and seen[0].endswith("Fields=line_type_intelligence")
    assert p.lookup(row(store), T0 + timedelta(days=3))["source"] == "cache" and len(seen) == 1
    assert p.lookup(row(store), T0 + timedelta(days=31))["source"] == "lookup" and len(seen) == 2


def test_lookup_error_or_a_number_we_would_not_dial_is_simply_not_found(store):
    seen = []
    p = prober(store, lookup_transport=lookup_transport(seen, status=404, body={}))
    p.cfg["lookup"]["enabled"] = True
    assert p.lookup(row(store), T0)["found"] is False
    assert p.lookup(row(store, main_phone="+18005551234"), T0) == {"ok": True, "found": False, "source": "not_us"} and len(seen) == 1


def test_lookup_never_runs_in_the_simulator(store):
    class Sim(Settings):
        is_sim = True
    seen = []
    p = prober(store, settings=Sim(), lookup_transport=lookup_transport(seen))
    p.cfg["lookup"]["enabled"] = True
    assert p.lookup(row(store), T0)["source"] == "off" and seen == []


# --- through the HTTP routes (dry mode that the test drives) ------------------------------------------------------------------
@pytest.fixture
def driven(tmp_path, monkeypatch):
    monkeypatch.setenv("FORWARDING_PROBE_NUMBER", PROBE)
    monkeypatch.setenv("FORWARDING_PROBE_DRY", "drive")
    monkeypatch.delenv("FORWARDING_PROBE_LIVE", raising=False)
    return harness.build(tmp_path, VOICE_MODE="gather")


def admin(sim, path, body):
    return sim.client.post(path, json=body, headers={"Authorization": f"Bearer {SIM_ADMIN_TOKEN}"})


def test_routes_need_the_admin_token_and_a_real_tenant(driven):
    assert driven.client.post("/forwarding/probe", json={"tenant_id": TENANT, "probe_id": PID}).status_code == 401
    assert admin(driven, "/forwarding/probe", {"tenant_id": "nope", "probe_id": PID}).status_code == 404
    assert admin(driven, "/forwarding/probe", {"tenant_id": TENANT, "probe_id": "x"}).status_code == 400
    assert admin(driven, "/forwarding/lookup", {"tenant_id": TENANT}).json() == {"ok": True, "found": False, "source": "off"}


def test_the_route_needs_the_checked_number_and_compares_it(driven):
    assert admin(driven, "/forwarding/probe", {"tenant_id": TENANT, "probe_id": PID, "mode": "missed"}).json() == {"mode": "blocked"}
    r = admin(driven, "/forwarding/probe", {"tenant_id": TENANT, "probe_id": "2" + PID[1:], "business_phone": "+12125550199"})
    assert r.json() == {"mode": "blocked"} and driven.rt.state.get(f"fwdprobe:{TENANT}")["status"] == "done"
    assert admin(driven, "/forwarding/probe", {"tenant_id": TENANT, "probe_id": "3" + PID[1:], "business_phone": BUSINESS}).json()["mode"] == "auto"


def test_the_returning_check_call_is_rejected_before_any_call_row_ai_turn_or_minute(driven):
    r = admin(driven, "/forwarding/probe", {"tenant_id": TENANT, "probe_id": PID, "mode": "missed", "business_phone": BUSINESS})
    assert r.status_code == 200 and r.json()["mode"] == "auto" and r.json()["from"] == PROBE
    tw = driven.twilio
    resp = tw.post("/voice/incoming", tw.call_params(NUMBER, PROBE, "CAprobeinbound", ForwardedFrom="7135550100"))
    assert resp.status_code == 200 and "<Reject" in resp.text and "<Gather" not in resp.text and "<Say" not in resp.text
    assert driven.store.select("calls") == []                                          # no call row
    assert results(driven.store)[-1][0] == "forwarded" and results(driven.store)[-1][1]["proof"]["forwarded_from"] is True
    # Twilio's status callback for the rejected inbound leg: nothing is billed, nothing is created
    tenant = driven.tenant("demo-hvac")
    before = driven.rt.engine.usage.used(tenant, "voice", driven.rt.now())
    tw.post("/voice/status", {**tw.call_params(NUMBER, PROBE, "CAprobeinbound"), "CallStatus": "busy", "CallDuration": "0"})
    assert driven.rt.engine.usage.used(tenant, "voice", driven.rt.now()) == before == 0
    assert driven.store.select("calls") == [] and driven.rt.alert_log == []


def test_probe_webhooks_need_twilios_signature(driven):
    admin(driven, "/forwarding/probe", {"tenant_id": TENANT, "probe_id": PID, "business_phone": BUSINESS})
    sid = driven.rt.state.get(f"fwdprobe:{TENANT}")["sid"]
    params = {"CallSid": sid, "CallStatus": "no-answer"}
    assert driven.twilio.post("/voice/probe/status", params, signed=False).status_code in (401, 403)
    assert results(driven.store)[-1][0] == "ringing"
    assert driven.twilio.post("/voice/probe/status", params).status_code == 204
    assert results(driven.store)[-1][0] == "no_answer"
    answer = driven.twilio.post("/voice/probe/answer", {"CallSid": sid, "CallStatus": "in-progress"})
    assert answer.status_code == 200 and "<Hangup" in answer.text


def test_default_simulator_reports_manual_and_a_real_caller_is_still_answered(sim):
    assert admin(sim, "/forwarding/probe", {"tenant_id": TENANT, "probe_id": PID, "business_phone": BUSINESS}).json() == {"mode": "manual"}
    call = sim.call()
    call.start()
    assert len(sim.store.select("calls")) == 1


def test_jobs_tick_reports_the_forwarding_part(sim):
    assert sim.tick().json()["forwarding"] == {"started": 0, "skipped": 0}


# --- the Supabase store: results and the due list go through the service-role RPCs ---------------------------------------------
def test_supabase_store_uses_the_forwarding_rpcs():
    import json as _json

    from app.store import SupabaseStore
    seen = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, _json.loads(req.content or b"{}")))
        if req.url.path.endswith("/rpc/runtime_forwarding_due"):
            return httpx.Response(200, json=[{"tenant_id": TENANT, "probe_id": PID, "mode": "all", "silent": True}])
        return httpx.Response(200, json=True)
    s = SupabaseStore("https://proj.supabase.co", "service-key", transport=httpx.MockTransport(handle))
    assert s.forwarding_result(TENANT, PID, "forwarded", {"proof": {"caller_id": True}}) is True
    assert s.forwarding_due(3) == [{"tenant_id": TENANT, "probe_id": PID, "mode": "all", "silent": True}]
    assert seen[0] == ("/rest/v1/rpc/runtime_forwarding_result", {"p_tenant": TENANT, "p_probe": PID, "p_outcome": "forwarded", "p_detail": {"proof": {"caller_id": True}}})
    assert seen[1] == ("/rest/v1/rpc/runtime_forwarding_due", {"p_limit": 3})
