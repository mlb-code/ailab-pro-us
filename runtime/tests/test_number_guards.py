"""Number guards (owner decision 2026-12-01), runtime side; the database side is supabase/tests/number_guards_test.sql.
  1 + 2. The database's guard can turn the runtime's claim of a number job into 'held' (daily limit / failed payment):
         the runtime must then buy nothing.
  3. Early release of a never-paid trial number (reason 'payment_failed'): its own warning e-mail, at least a day of notice,
     the runtime's last check (a payment or any call cancels it), dry run unless TWILIO_RELEASE_LIVE=1.
  4. One admin e-mail a day when everyone's estimated Twilio spend today passes TWILIO_DAILY_ALERT_USD (default 10).
Twilio is httpx.MockTransport: nothing reaches the network."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import cost_caps
from app.notify import templates as T
from app.notify.routes import SIM_ADMIN_TOKEN
from app.provisioning import EARLY_NOTICE, Provisioner, TwilioNumbers, early_release_eligible
from app.store import JsonStore
from sim import harness
from tests.test_firstring_p2 import NOW, NUMBER, SID, FakeTwilio, Settings, releaser
from tests.test_provisioning import FakeTwilioRest, job, prov

iso = lambda d: d.isoformat()  # noqa: E731


# ------------------------------------------------------------------ 1 + 2. the database holds the claim
class Guarded(JsonStore):
    """What PostgREST answers when the BEFORE trigger provisioning_jobs_gate held the job: the row, status 'held'."""

    def update_if(self, table, row_id, expect, patch):
        if table == "provisioning_jobs" and patch.get("status") == "running":
            held = {**patch, "status": "held", "last_error": "needs_approval: daily_cap",
                    "result": {"needs_approval": True, "reasons": ["daily_cap"]}}
            return super().update_if(table, row_id, expect, held)
        return super().update_if(table, row_id, expect, patch)


@pytest.fixture
def gstore(tmp_path, demo_raw):
    s = Guarded(tmp_path)
    row = copy.deepcopy(demo_raw)
    row.update(id="t-new", slug="new-hvac", twilio_number=None)
    row["config"]["business"]["main_phone"] = "+17135550100"
    s.insert("tenants", row)
    return s


def test_a_claim_held_by_the_database_buys_nothing(gstore):
    rest = FakeTwilioRest()
    j = job(gstore)
    p, alerts = prov(gstore, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_one(j["id"], NOW) == "skipped"
    assert p.run_due(NOW) == {"done": 0, "held": 0, "failed": 0, "retry": 0}  # held: not due any more
    assert rest.reqs == [] and alerts == []  # the database e-mails the owner, not the runtime
    row = gstore.select("provisioning_jobs", id=j["id"])[0]
    assert (row["status"], row["last_error"]) == ("held", "needs_approval: daily_cap")
    assert gstore.select("tenants", id="t-new")[0]["twilio_number"] is None


# ------------------------------------------------------------------ the number on demand (20261204100700_us_number_on_demand.sql)
class DeferredGuard(JsonStore):
    """What PostgREST answers when the BEFORE trigger provisioning_jobs_deferred_guard refused the claim of a deferred job."""

    def update_if(self, table, row_id, expect, patch):
        rows = self.select(table, id=row_id)
        if table == "provisioning_jobs" and rows and rows[0].get("status") == "deferred" and patch.get("status") == "running":
            return rows[0]
        return super().update_if(table, row_id, expect, patch)


def test_a_deferred_number_job_is_never_due_and_never_bought(gstore, tmp_path):
    rest = FakeTwilioRest()
    j = job(gstore, status="deferred")
    p, alerts = prov(gstore, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert not Provisioner.is_due(j, NOW) and p.due(NOW) == []
    assert p.run_one(j["id"], NOW) == "not_due"  # a kick for it (there is none) would buy nothing
    assert p.run_due(NOW) == {"done": 0, "held": 0, "failed": 0, "retry": 0}
    assert rest.reqs == [] and alerts == []
    assert gstore.select("tenants", id="t-new")[0]["twilio_number"] is None
    # even a runner that tried to claim it: the database keeps it deferred, the runtime buys nothing
    d = DeferredGuard(tmp_path / "d")
    d.insert("tenants", gstore.select("tenants", id="t-new")[0])
    jd = job(d, status="deferred")
    pd, alerts = prov(d, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert pd.run(dict(jd), NOW) == "skipped" and rest.reqs == [] and alerts == []
    assert d.select("provisioning_jobs", id=jd["id"])[0]["status"] == "deferred"


def test_a_requested_number_is_bought_once_by_a_kick_and_the_tick(gstore, tmp_path):
    rest, s = FakeTwilioRest(), JsonStore(tmp_path / "plain")
    s.insert("tenants", gstore.select("tenants", id="t-new")[0])
    j = job(s, status="deferred")
    s.update("provisioning_jobs", j["id"], {"status": "pending"})  # public.request_my_number
    p, _ = prov(s, env={"TWILIO_PROVISION_LIVE": "1"}, rest=rest)
    assert p.run_one(j["id"], NOW) == "done"
    assert p.run_due(NOW)["done"] == 0 and p.run_one(j["id"], NOW) == "not_due"
    assert len([r for r in rest.reqs if r.method == "POST"]) == 1


# ------------------------------------------------------------------ 3. early release of a never-paid trial number
def _trial(**kw):
    base = {"client_id": "c1", "plan_code": "FR_STARTER", "status": "past_due", "created_at": iso(NOW - timedelta(days=5)),
            "first_paid_at": None, "last_payment_failed_at": iso(NOW - timedelta(days=4)), "trial_ends_at": iso(NOW + timedelta(days=2))}
    return {**base, **kw}


@pytest.mark.parametrize("sub, calls, ok", [
    (_trial(), 0, True),
    (_trial(status="trialing"), 0, True),
    (_trial(status="paused"), 0, True),
    (_trial(), 1, False),                                            # any call keeps the number
    (_trial(first_paid_at=iso(NOW - timedelta(hours=1))), 0, False),  # paid
    (_trial(last_payment_failed_at=None), 0, False),
    (_trial(status="active"), 0, False),
    (_trial(status="canceled"), 0, False),                           # the regular release handles a cancelled plan
    (_trial(), None, False),                                         # calls unreadable: never release
    (None, 0, False),
])
def test_early_release_eligible(sub, calls, ok):
    assert early_release_eligible(sub, calls, NOW)[0] is ok


@pytest.fixture
def estore(tmp_path, demo_raw):
    s = JsonStore(tmp_path)
    row = copy.deepcopy(demo_raw)
    row.update(id="t1", slug="cool-breeze", client_id="c1", twilio_number=NUMBER, status="sandbox")
    row["config"]["plan"] = {"code": "FR_STARTER", "status": "past_due", "service": "full", "service_reason": ""}
    s.insert("tenants", row)
    s.insert("subscriptions", _trial())
    return s


def early_row(store, **kw):
    failed = NOW - timedelta(days=4)
    base = {"tenant_id": "t1", "client_id": "c1", "number": NUMBER, "reason": "payment_failed", "status": "scheduled",
            "service_ended_at": iso(failed), "warn_at": iso(NOW - timedelta(hours=1)), "release_at": iso(NOW + timedelta(days=1)),
            "warned_at": None, "force": False, "attempts": 0, "next_attempt_at": None, "dry_run": False, "result": {}}
    return store.insert("number_releases", {**base, **kw})


def test_early_release_warns_with_its_own_mail_then_releases_a_day_later(estore):
    rest = FakeTwilio()
    early_row(estore)
    p, alerts, mails = releaser(estore, env={"TWILIO_RELEASE_LIVE": "1"}, rest=rest)
    assert p.run_releases(NOW)["warned"] == 1
    [(tenant, subject, text, html, key, to)] = mails
    assert subject == "Your receptionist's number (713) 555-1234 will be released on November 26, 2026"
    assert "the payment for your plan didn't go through" in text and "Update your payment in your online account" in text
    assert "plan has ended" not in text and "Restart your plan" not in text
    # the three sentences stay, and the number can be moved to another provider, as in the regular release warning
    assert "Already sending calls to this number? Then it stays, and you can ignore this e-mail." in text
    assert ("Want to take the number with you to another provider? Reply to this e-mail before that date and we'll help "
            "you transfer it where the carrier allows (carrier fees apply).") in text and "another provider" in html
    assert rest.deletes() == []
    assert p.run_releases(NOW + timedelta(hours=12))["warned"] == 0 and rest.deletes() == []  # not due yet
    assert p.run_releases(NOW + timedelta(days=1, minutes=1))["released"] == 1
    assert len(rest.deletes()) == 1 and estore.select("tenants", id="t1")[0]["twilio_number"] is None
    assert [a[0] for a in alerts] == ["number_released"]


def test_early_release_gets_at_least_a_day_of_notice(estore):
    early_row(estore, release_at=iso(NOW + timedelta(minutes=5)))
    p, _, mails = releaser(estore, env={"TWILIO_RELEASE_LIVE": "1"}, rest=FakeTwilio())
    p.run_releases(NOW)
    r = estore.select("number_releases")[0]
    assert r["release_at"] == iso(NOW + EARLY_NOTICE) and "November 26, 2026" in mails[0][1]
    assert EARLY_NOTICE == timedelta(days=1)


def test_a_call_or_a_payment_cancels_the_early_release(estore):
    early_row(estore, warned_at=iso(NOW - timedelta(days=1)), release_at=iso(NOW - timedelta(minutes=1)))
    estore.insert("calls", {"tenant_id": "t1", "call_sid": "CA1"})
    rest = FakeTwilio()
    p, _, _ = releaser(estore, env={"TWILIO_RELEASE_LIVE": "1"}, rest=rest)
    assert p.run_releases(NOW)["canceled"] == 1 and rest.deletes() == []
    assert estore.select("number_releases")[0]["cancel_reason"] == "had calls"
    estore.delete("calls", tenant_id="t1")
    estore.update("number_releases", estore.select("number_releases")[0]["id"], {"status": "scheduled"})
    sub = estore.select("subscriptions")[0]
    estore.update("subscriptions", sub["id"], {"first_paid_at": iso(NOW - timedelta(minutes=3))})
    assert p.run_releases(NOW)["canceled"] == 1 and rest.deletes() == []
    assert estore.select("number_releases")[0]["cancel_reason"] == "paid"


def test_early_release_is_a_dry_run_without_twilio_release_live(estore):
    early_row(estore, warned_at=iso(NOW - timedelta(days=1)), release_at=iso(NOW - timedelta(minutes=1)))
    rest = FakeTwilio()
    p, alerts, _ = releaser(estore, env={}, rest=rest)
    assert p.run_releases(NOW)["held"] == 1 and rest.reqs == []
    assert alerts[0][0] == "number_release_dry_run" and "Early release: the trial payment failed on 2026-11-21" in alerts[0][3]
    assert "The service ended" not in alerts[0][3]


def test_regular_release_keeps_the_seven_day_warning(estore):
    # the same row with a regular reason: the 7-day rule is unchanged
    sub = estore.select("subscriptions")[0]
    estore.update("subscriptions", sub["id"], {"status": "canceled", "ends_at": iso(NOW - timedelta(days=30))})
    t = estore.select("tenants")[0]
    estore.update("tenants", "t1", {"config": {**t["config"], "plan": {"service": "message_only", "service_reason": "canceled"}}})
    early_row(estore, reason="canceled", release_at=iso(NOW + timedelta(days=1)))
    p, _, mails = releaser(estore, env={"TWILIO_RELEASE_LIVE": "1"}, rest=FakeTwilio())
    p.run_releases(NOW)
    assert estore.select("number_releases")[0]["release_at"] == iso(NOW + timedelta(days=7)) and "plan has ended" in mails[0][2]


# ------------------------------------------------------------------ 4. Twilio spend alert
def test_spend_alert_once_a_day_past_the_level(tmp_path):
    s = harness.build(tmp_path)
    state = s.app.state.rt.state
    now = s.app.state.rt.now()
    day = cost_caps.utc_day(now)
    sent = lambda: [e["payload"] for e in s.store.select("events", type="email.outbox")  # noqa: E731
                    if "Twilio spend today passed the alert level" in (e["payload"].get("subject") or "")]
    state.put(cost_caps.global_key(day), 9.99)
    assert s.tick().json()["twilio_spend_alert"] is False and sent() == []
    state.put(cost_caps.global_key(day), 10.5)
    assert s.tick().json()["twilio_spend_alert"] is True
    assert s.tick().json()["twilio_spend_alert"] is False  # once a day
    [m] = sent()
    assert "Estimated Twilio spend today (UTC) is $10.50, past the alert level of $10.00." in m["text"]
    assert "Nothing was switched off by this e-mail." in m["text"]


def test_spend_alert_level_from_the_environment():
    assert cost_caps.from_env({}).alert_usd == 10.0
    assert cost_caps.from_env({"TWILIO_DAILY_ALERT_USD": "25"}).alert_usd == 25.0
    caps = cost_caps.from_env({"TWILIO_DAILY_ALERT_USD": "0"})

    class State(dict):
        def put(self, k, v, t=None):
            self[k] = v
    st = State({cost_caps.global_key("2026-12-01"): 500.0})
    assert cost_caps.spend_alert_due(st, datetime(2026, 12, 1, 12, tzinfo=timezone.utc), caps) is None  # 0 = off
    caps10 = cost_caps.from_env({})
    assert cost_caps.spend_alert_due(st, datetime(2026, 12, 1, 12, tzinfo=timezone.utc), caps10) == 500.0
    assert cost_caps.spend_alert_due(st, datetime(2026, 12, 1, 23, tzinfo=timezone.utc), caps10) is None
    assert cost_caps.spend_alert_due(State({cost_caps.global_key("2026-12-02"): 11}), datetime(2026, 12, 2, 0, 5, tzinfo=timezone.utc), caps10) == 11
