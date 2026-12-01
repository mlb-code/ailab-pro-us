"""Automatic provisioning (2026-11-25): number purchase behind TWILIO_PROVISION_LIVE (dry run by default), the four
webhooks, idempotent retries, failures -> retry -> `failed` + English note to Meir, the go-live simulator job against the
client's real config, /jobs/tick and /admin/sim-run. Twilio is always httpx.MockTransport here: no network."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl

import httpx
import pytest

from app.golive import run_checks
from app.notify.routes import SIM_ADMIN_TOKEN
from app.provisioning import Provisioner, TwilioNumbers, simulated_number, webhooks
from app.store import JsonStore
from sim import harness

NOW = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)
BASE = "https://rt.example.test"


class Settings:
    is_sim = False
    public_base_url = BASE
    twilio_account_sid = "AC" + "0" * 32
    twilio_auth_token = "test-token"


# state per area code for the fake's InRegion filter (written out here, independent of app.area_codes)
FAKE_STATES = {"713": "TX", "281": "TX", "832": "TX", "512": "TX", "472": "NC", "919": "NC", "212": "NY"}


class FakeTwilioRest:
    """AvailablePhoneNumbers + IncomingPhoneNumbers, recording every request. region_status = the HTTP status an
    InRegion search answers instead of results (e.g. 400 or 503)."""

    def __init__(self, available=("+17135551234", "+17135555678"), owned=None, fail=0, no_geodata=False, region_status=None):
        self.available, self.owned, self.fail, self.no_geodata = list(available), dict(owned or {}), fail, no_geodata
        self.region_status = region_status
        self.reqs: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.reqs.append(req)
        if self.fail:
            self.fail -= 1
            return httpx.Response(500, json={"code": 20500})
        q = dict(parse_qsl(req.url.query.decode()))
        if req.url.path.endswith("/AvailablePhoneNumbers/US/Local.json"):
            if self.no_geodata and q.get("NearNumber"):  # Twilio: "Geodata not available for number"
                return httpx.Response(400, json={"code": 400})
            if self.region_status and q.get("InRegion"):
                return httpx.Response(self.region_status, json={"code": self.region_status})
            nums = [n for n in self.available if not q.get("AreaCode") or n.startswith("+1" + q["AreaCode"])]
            nums = [n for n in nums if not q.get("InRegion") or FAKE_STATES.get(n[2:5]) == q["InRegion"]]
            return httpx.Response(200, json={"available_phone_numbers": [{"phone_number": n} for n in nums]})
        if req.url.path.endswith("/IncomingPhoneNumbers.json") and req.method == "GET":
            n = self.owned.get(q.get("FriendlyName"))
            return httpx.Response(200, json={"incoming_phone_numbers": [{"phone_number": n}] if n else []})
        if req.url.path.endswith("/IncomingPhoneNumbers.json") and req.method == "POST":
            form = dict(parse_qsl(req.content.decode()))
            self.owned[form["FriendlyName"]] = form["PhoneNumber"]
            return httpx.Response(201, json={"sid": "PN1", "phone_number": form["PhoneNumber"]})
        return httpx.Response(404, json={"code": 20404})

    def buys(self):
        return [dict(parse_qsl(r.content.decode())) for r in self.reqs if r.method == "POST"]


@pytest.fixture
def store(tmp_path, demo_raw):
    s = JsonStore(tmp_path)
    row = copy.deepcopy(demo_raw)
    row.update(id="t-new", slug="new-hvac", twilio_number=None)
    row["config"]["business"]["main_phone"] = "+17135550100"
    s.insert("tenants", row)
    return s


def job(store, kind="number", **kw):
    return store.insert("provisioning_jobs", {"tenant_id": "t-new", "client_id": "c1", "kind": kind, "status": "pending",
                                              "attempts": 0, "next_attempt_at": None, **kw})


def prov(store, env=None, rest=None, settings=None, **kw):
    alerts: list[tuple] = []
    numbers = TwilioNumbers("AC" + "0" * 32, "test-token", transport=httpx.MockTransport(rest)) if rest else None
    p = Provisioner(store, settings or Settings(), admin_alert=lambda *a: alerts.append(a), numbers=numbers,
                    env=env if env is not None else {}, **kw)
    return p, alerts


def tenant(store):
    return store.select("tenants", id="t-new")[0]


def test_dry_run_is_the_default_and_never_calls_twilio_in_production(store):
    rest = FakeTwilioRest()
    j = job(store)
    p, alerts = prov(store, env={}, rest=rest)
    assert p.run_due(NOW) == {"done": 0, "held": 1, "failed": 0, "retry": 0}
    row = store.select("provisioning_jobs", id=j["id"])[0]
    assert (row["status"], row["dry_run"], tenant(store)["twilio_number"]) == ("held", True, None)
    assert row["result"]["would_buy"].startswith("+1713555") and rest.reqs == []
    assert alerts and alerts[0][0] == "number_dry_run" and "TWILIO_PROVISION_LIVE" in alerts[0][3]


def test_simulator_dry_run_writes_a_fictional_number_once(store):
    class Sim(Settings):
        is_sim = True
    job(store)
    p, _ = prov(store, settings=Sim())
    assert p.run_due(NOW)["done"] == 1
    n = tenant(store)["twilio_number"]
    assert n.startswith("+171355501") and len(n) == 12 and n != "+17135550100"  # never the client's own business line
    job(store)  # a second job for the same tenant (e.g. admin retry) keeps the number
    p.run_due(NOW)
    assert tenant(store)["twilio_number"] == n


def test_fictional_numbers_are_unique():
    taken = {simulated_number("713", "same-seed", set())}
    assert simulated_number("713", "same-seed", taken) not in taken


def test_live_purchase_near_the_area_code_with_the_four_webhooks(store):
    rest = FakeTwilioRest()
    job(store)
    p, alerts = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["done"] == 1
    assert tenant(store)["twilio_number"] == "+17135551234" and alerts == []
    [buy] = rest.buys()
    assert {k: buy[k] for k in webhooks(BASE)} == webhooks(BASE)
    assert buy["VoiceUrl"] == f"{BASE}/voice/incoming" and buy["SmsUrl"] == f"{BASE}/sms/incoming"
    assert buy["StatusCallback"] == f"{BASE}/voice/status" and buy["VoiceFallbackUrl"] == f"{BASE}/voice/fallback"
    assert buy["FriendlyName"] == "new-hvac"
    search = [r for r in rest.reqs if "AvailablePhoneNumbers" in r.url.path][0]
    assert dict(parse_qsl(search.url.query.decode()))["AreaCode"] == "713"


def test_live_retry_after_a_crash_reuses_the_number_bought_before(store):
    rest = FakeTwilioRest(owned={"new-hvac": "+17135559999"})
    job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    p.run_due(NOW)
    assert tenant(store)["twilio_number"] == "+17135559999" and rest.buys() == []


def test_live_falls_back_to_a_nearby_number(store):
    rest = FakeTwilioRest(available=("+12815550001",))
    job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    p.run_due(NOW)
    assert tenant(store)["twilio_number"] == "+12815550001"
    near = [dict(parse_qsl(r.url.query.decode())) for r in rest.reqs if "AvailablePhoneNumbers" in r.url.path]
    assert near[1].get("NearNumber") == "+17135550100"


def test_live_near_search_without_geodata_falls_back_to_any_us_number(store):
    # found by the first live sign-up (27.11.2026): the area code had no numbers and NearNumber answered 400
    rest = FakeTwilioRest(available=("+12815550001",), no_geodata=True)
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["done"] == 1
    assert tenant(store)["twilio_number"] == "+12815550001"
    assert store.select("provisioning_jobs", id=j["id"])[0]["result"]["same_area"] is False


def searches(rest):
    return [dict(parse_qsl(r.url.query.decode())) for r in rest.reqs if "AvailablePhoneNumbers" in r.url.path]


def test_live_sold_out_area_without_geodata_stays_in_the_same_state(store):
    # the first live sign-up (27.11.2026): 713 (Houston) sold out, NearNumber 400 -> the job bought +1 472 (North
    # Carolina). Now a Texas number comes before any US number.
    rest = FakeTwilioRest(available=("+14725550001", "+12815550001"), no_geodata=True)
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["done"] == 1
    assert tenant(store)["twilio_number"] == "+12815550001"
    q = searches(rest)
    assert [x.get("AreaCode") for x in q[:1]] == ["713"] and q[1].get("NearNumber") == "+17135550100"
    assert q[2].get("InRegion") == "TX" and "AreaCode" not in q[2] and "NearNumber" not in q[2] and len(q) == 3
    res = store.select("provisioning_jobs", id=j["id"])[0]["result"]
    assert (res["match"], res["region"], res["same_area"], res["same_region"]) == ("same_region", "TX", False, True)


def test_live_same_area_match_is_recorded(store):
    rest = FakeTwilioRest()
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    p.run_due(NOW)
    res = store.select("provisioning_jobs", id=j["id"])[0]["result"]
    assert (res["match"], res["same_area"], res["same_region"]) == ("same_area", True, True) and len(searches(rest)) == 1


def test_live_nothing_in_the_state_falls_back_to_any_us_number(store):
    rest = FakeTwilioRest(available=("+14725550001",), no_geodata=True)
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["done"] == 1
    assert tenant(store)["twilio_number"] == "+14725550001"
    q = searches(rest)
    assert q[2].get("InRegion") == "TX" and q[3] == {"VoiceEnabled": "true", "SmsEnabled": "true", "PageSize": "5"}
    res = store.select("provisioning_jobs", id=j["id"])[0]["result"]
    assert (res["match"], res["same_area"], res["same_region"]) == ("any", False, False)


def test_live_region_search_rejected_still_buys_a_number(store):
    rest = FakeTwilioRest(available=("+14725550001",), no_geodata=True, region_status=400)
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["done"] == 1
    assert tenant(store)["twilio_number"] == "+14725550001"
    assert store.select("provisioning_jobs", id=j["id"])[0]["result"]["match"] == "any"


def test_live_twilio_outage_on_a_narrow_search_retries_instead_of_buying_far_away(store):
    rest = FakeTwilioRest(available=("+14725550001",), no_geodata=True, region_status=503)
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["retry"] == 1
    assert rest.buys() == [] and not tenant(store)["twilio_number"]
    assert store.select("provisioning_jobs", id=j["id"])[0]["status"] == "pending"


def test_live_unknown_area_code_skips_the_state_search(store):
    row = tenant(store)
    row["config"]["business"]["main_phone"] = "+14165550100"  # Toronto: no US state
    store.update("tenants", "t-new", {"config": row["config"]})
    rest = FakeTwilioRest(available=("+14725550001",), no_geodata=True)
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["done"] == 1
    assert not any("InRegion" in x for x in searches(rest))
    res = store.select("provisioning_jobs", id=j["id"])[0]["result"]
    assert (res["match"], res["region"], res["same_region"]) == ("any", None, False)


def test_area_code_state_table():
    from app.area_codes import state_for_area
    assert [state_for_area(a) for a in ("713", "281", "472", "212", "202", "416", None, "")] == ["TX", "TX", "NC", "NY", "DC", None, None, None]


def test_failures_retry_then_fail_loudly(store):
    class NoUrl(Settings):
        public_base_url = ""
    j = job(store)
    p, alerts = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=FakeTwilioRest(), settings=NoUrl())
    assert p.run_due(NOW)["retry"] == 1
    row = store.select("provisioning_jobs", id=j["id"])[0]
    assert row["status"] == "pending" and "PUBLIC_BASE_URL" in row["last_error"]
    assert p.run_due(NOW)["retry"] == 0  # backoff: not due yet
    p.run_due(NOW + timedelta(minutes=6))
    p.run_due(NOW + timedelta(minutes=30))
    row = store.select("provisioning_jobs", id=j["id"])[0]
    assert (row["status"], row["attempts"]) == ("failed", 3)
    assert [a[0] for a in alerts] == ["provisioning_failed"] and "failed 3 times" in alerts[0][3]


def test_twilio_error_is_retried(store):
    rest = FakeTwilioRest(fail=1)
    job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_due(NOW)["retry"] == 1
    assert p.run_due(NOW + timedelta(minutes=6))["done"] == 1


def test_stale_running_job_is_picked_up_again(store):
    job(store, status="running", updated_at=(NOW - timedelta(hours=1)).isoformat())
    p, _ = prov(store)
    assert p.run_due(NOW)["held"] == 1


def test_golive_job_passes_on_a_good_config_and_fails_with_a_note(store, demo_raw):
    job(store, kind="golive_sim")
    store.update("tenants", "t-new", {"twilio_number": "+17135551234"})
    p, alerts = prov(store)
    assert p.run_due(NOW)["done"] == 1
    res = store.select("provisioning_jobs", kind="golive_sim")[0]["result"]
    assert res["passed"] is True and {c["name"] for c in res["checks"]} >= {"booking", "greeting", "life_safety", "stop_keyword"}
    bad = copy.deepcopy(tenant(store))
    bad["config"]["booking"]["provider"] = "calendly"  # chose Calendly but never connected it
    store.update("tenants", "t-new", {"config": bad["config"]})
    j2 = job(store, kind="golive_sim")
    p.run_due(NOW)
    row = store.select("provisioning_jobs", id=j2["id"])[0]
    assert row["status"] == "failed" and row["result"]["failed"] == ["calendar_connected"]
    assert [a[0] for a in alerts] == ["golive_check_failed"]


def test_golive_checks_messages_only_and_broken_config(demo_raw):
    raw = copy.deepcopy(demo_raw)
    raw["config"]["booking"]["enabled"] = False
    rep = run_checks(raw, now=NOW)
    assert rep["passed"] and "no_booking" in {c["name"] for c in rep["checks"]}
    raw["config"]["faq"] = [{"q": "x", "a": "y" * 700}]
    rep = run_checks(raw, now=NOW)
    assert rep["passed"] is False and rep["failed"] == ["config_valid"] and "faq[0].a" in rep["checks"][0]["detail"]
    assert "y" * 20 not in json.dumps(rep)  # field paths only, never the client's values


def test_jobs_tick_runs_provisioning_and_sim_run_needs_the_admin_token(tmp_path):
    s = harness.build(tmp_path)
    t = s.tenant("demo-hvac")
    s.store.insert("provisioning_jobs", {"tenant_id": t.id, "client_id": "c", "kind": "golive_sim", "status": "pending",
                                         "attempts": 0})
    out = s.tick().json()
    assert out["provisioning"] == {"done": 1, "held": 0, "failed": 0, "retry": 0}
    assert s.client.post("/admin/sim-run/demo-hvac").status_code == 401
    r = s.client.post("/admin/sim-run/demo-hvac", headers={"Authorization": f"Bearer {SIM_ADMIN_TOKEN}"})
    assert r.status_code == 200 and r.json()["passed"] is True
    assert s.client.post("/admin/sim-run/nope", headers={"Authorization": f"Bearer {SIM_ADMIN_TOKEN}"}).status_code == 404
    assert s.store.select("bookings") == []  # the checks never touch the real store


# ---------------------------------------------------------------- the kick (POST /jobs/provision, 2026-12-01)
# The database kicks the runtime as soon as a number job is queued; the cron tick stays the fallback. A kick and a tick (or
# two kicks) can read the same pending row at the same moment: the claim (Store.update_if on status + attempts) lets exactly
# one of them buy. Without it, both pass the "owned by FriendlyName?" check before either has bought, and both buy.

class SlowTwilio(FakeTwilioRest):
    """Every search takes a moment, so two runners that both got past the claim would both reach the purchase."""

    def __call__(self, req):
        if req.url.path.endswith("/AvailablePhoneNumbers/US/Local.json"):
            import time
            time.sleep(0.3)
        return super().__call__(req)


def test_kick_and_tick_at_the_same_moment_buy_one_number(store):
    import threading
    rest = SlowTwilio()
    j = job(store)
    kick, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    tick, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    gate, out = threading.Barrier(2), {}

    def go(name, fn):
        gate.wait()
        out[name] = fn()
    threads = [threading.Thread(target=go, args=("kick", lambda: kick.run_one(j["id"], NOW))),
               threading.Thread(target=go, args=("tick", lambda: tick.run_due(NOW)))]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert len(rest.buys()) == 1, rest.buys()
    row = store.select("provisioning_jobs", id=j["id"])[0]
    assert (row["status"], row["attempts"], tenant(store)["twilio_number"]) == ("done", 1, "+17135551234")
    results = [out["kick"]] + [k for k, n in out["tick"].items() if n]
    # exactly one runner bought; the other lost the claim (skipped), found it running (not_due) or no longer saw it
    assert results.count("done") == 1 and set(results) <= {"done", "skipped", "not_due"}, out


def test_two_kicks_at_once_buy_one_number(store):
    import threading
    rest = SlowTwilio()
    j = job(store)
    runners = [prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)[0] for _ in range(4)]
    gate, out = threading.Barrier(len(runners)), []
    threads = [threading.Thread(target=lambda p=p: (gate.wait(), out.append(p.run_one(j["id"], NOW)))) for p in runners]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert len(rest.buys()) == 1 and out.count("done") == 1, (rest.buys(), out)
    assert set(out) <= {"done", "skipped", "not_due"}
    assert store.select("provisioning_jobs", id=j["id"])[0]["attempts"] == 1


def test_a_stale_copy_of_the_job_is_never_run_again(store):
    rest = FakeTwilioRest()
    j = job(store)
    p, _ = prov(store, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    stale = dict(store.select("provisioning_jobs", id=j["id"])[0])  # what a slower runner read before the first one ran
    assert p.run_one(j["id"], NOW) == "done"
    n = len(rest.reqs)
    assert p.run(stale, NOW) == "skipped" and len(rest.reqs) == n  # claim lost: not one more request to Twilio
    assert store.select("provisioning_jobs", id=j["id"])[0]["status"] == "done"


def test_run_one_only_runs_a_due_job(store):
    p, alerts = prov(store, env={})
    assert p.run_one("nope", NOW) == "missing"
    held = job(store, status="held")
    later = job(store, next_attempt_at=(NOW + timedelta(minutes=5)).isoformat())
    busy = job(store, status="running", updated_at=NOW.isoformat())
    done = job(store, status="done")
    assert [p.run_one(x["id"], NOW) for x in (held, later, busy, done)] == ["not_due"] * 4
    assert alerts == [] and all(r["attempts"] == 0 for r in store.select("provisioning_jobs"))
    # the same guards as the tick: production without TWILIO_PROVISION_LIVE holds the job and tells Meir, buys nothing
    rest = FakeTwilioRest()
    p2, alerts2 = prov(store, env={}, rest=rest)
    fresh = job(store)
    assert p2.run_one(fresh["id"], NOW) == "held" and rest.reqs == [] and tenant(store)["twilio_number"] is None
    assert [a[0] for a in alerts2] == ["number_dry_run"]
    assert p2.run_one(fresh["id"], NOW) == "not_due" and len(alerts2) == 1  # a second kick changes nothing


def test_claim_error_never_runs_the_job(store):
    from app.store import StoreError

    class Flaky(JsonStore):
        def update_if(self, *a, **kw):
            raise StoreError("supabase PATCH /provisioning_jobs -> 503")
    s = Flaky(store.dir)
    rest = FakeTwilioRest()
    j = job(s)
    p, _ = prov(s, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_one(j["id"], NOW) == "skipped" and rest.reqs == []
    assert s.select("provisioning_jobs", id=j["id"])[0]["status"] == "pending"  # the tick tries again


def test_supabase_claim_is_one_conditional_patch():
    from app.store import SupabaseStore
    seen: list[httpx.Request] = []

    def api(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=[])  # nothing matched: another runner changed the row first
    s = SupabaseStore("https://db.example.test", "service-key", transport=httpx.MockTransport(api))
    assert s.update_if("provisioning_jobs", "j1", {"status": "pending", "attempts": 0}, {"status": "running", "attempts": 1}) is None
    [req] = seen
    q = dict(parse_qsl(req.url.query.decode()))
    assert req.method == "PATCH" and q == {"status": "eq.pending", "attempts": "eq.0", "id": "eq.j1"}
    assert json.loads(req.content) == {"status": "running", "attempts": 1}
    assert req.headers["Prefer"] == "return=representation"


def test_jobs_provision_route(tmp_path):
    s = harness.build(tmp_path)
    t = s.tenant("demo-hvac")
    s.store.update("tenants", t.id, {"twilio_number": None})
    j = s.store.insert("provisioning_jobs", {"tenant_id": t.id, "client_id": "c", "kind": "number", "status": "pending",
                                             "attempts": 0, "next_attempt_at": None})
    auth = {"Authorization": f"Bearer {SIM_ADMIN_TOKEN}"}
    assert s.client.post("/jobs/provision", json={"job_id": j["id"]}).status_code == 401
    assert s.client.post("/jobs/provision", json={"job_id": j["id"]}, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert s.client.post("/jobs/provision", json={}, headers=auth).status_code == 400
    assert s.client.post("/jobs/provision", content=b"not json", headers=auth).status_code == 400
    assert s.client.post("/jobs/provision", json={"job_id": "x' or 1=1"}, headers=auth).status_code == 400
    r = s.client.post("/jobs/provision", json={"job_id": j["id"]}, headers=auth)
    assert r.status_code == 200 and r.json() == {"job_id": j["id"], "result": "done"}
    num = s.store.select("tenants", id=t.id)[0]["twilio_number"]
    assert num and "55501" in num  # simulator: the fictional 555-01xx number, nothing reaches Twilio
    again = s.client.post("/jobs/provision", json={"job_id": j["id"]}, headers=auth).json()
    assert again["result"] == "not_due" and s.store.select("tenants", id=t.id)[0]["twilio_number"] == num
    assert s.tick().json()["provisioning"] == {"done": 0, "held": 0, "failed": 0, "retry": 0}  # the tick finds nothing left
    assert s.client.post("/jobs/provision", json={"job_id": "00000000-0000-0000-0000-000000000000"}, headers=auth).json()["result"] == "missing"
