"""Booking slots lie inside BOTH a booking window and the opening hours of that day (fix 2026-11-28).

New tenants get the sign-up windows 08:00-12:00 / 12:00-16:00 and nothing changes them when the owner enters other hours.
Before this fix the calendar layer offered the configured windows on every open day whatever the hours said (a salon that
opens at 09:00 was offered at "8 AM to 12 PM"; a Saturday that closes at noon was offered "12 PM to 4 PM"), and a time
offered right at the lead-time limit was refused a minute later at booking ("Sorry, that time was just taken"), which made
the go-live booking check fail for any business that opens at 09:00.

Rules checked here, for every provider (fake, Google and Calendly on fake HTTP) and the simulator's FakeCalendar:
  - a window partly outside the hours is clipped to them, and dropped when less than MIN_CLIPPED_SLOT remains;
  - a window outside the hours and a closed day offer nothing; a configuration with no overlap at all offers nothing, the
    caller leaves a message, and go-live says why;
  - a time offered on a call can still be booked for OFFER_HOLD (the lead time is not re-applied to the minute);
  - bookings stored under the configured window id (before clipping) still count against the clipped slot.
"""
from __future__ import annotations

import copy
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import golive
from app.calendar.base import MIN_CLIPPED_SLOT, OFFER_HOLD, candidate_windows, has_bookable_window
from app.tenants import DAYS, load_record
from app.voice import MAX_CALL
from sim import harness
from sim.fake_calendar import FakeCalendar

from test_b5_calendar_contract import DETAILS, PROVIDERS, make_env
from test_b5_support import MON_9
from test_setup_agent_final_configs import MON_10, row

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")


def hours(span, sat=None, sun=None, **days) -> dict:
    out = {d: list(span) if span else None for d in WEEKDAYS}
    out.update(sat=list(sat) if sat else None, sun=list(sun) if sun else None)
    out.update({k: (list(v) if v else None) for k, v in days.items()})
    return out


def raw_with(demo_raw: dict, hrs: dict, **booking) -> dict:
    raw = copy.deepcopy(demo_raw)
    raw["config"]["hours"] = hrs
    raw["config"]["booking"].update(booking)
    return raw


def assert_inside(cfg, slots: list[dict]) -> None:
    """Every slot lies inside one configured window and inside the opening hours of its own local day."""
    tz = ZoneInfo(cfg.business.timezone)
    for s in slots:
        start, end = datetime.fromisoformat(s["start"]).astimezone(tz), datetime.fromisoformat(s["end"]).astimezone(tz)
        span = getattr(cfg.hours, DAYS[start.weekday()])
        assert span is not None, f"{s['slot_id']} offered on a closed day"
        assert time.fromisoformat(span[0]) <= start.time() and end.time() <= time.fromisoformat(span[1]), (s, span)
        assert any(time.fromisoformat(a) <= start.time() and end.time() <= time.fromisoformat(b)
                   for a, b in cfg.booking.windows), (s, cfg.booking.windows)
        assert end > start and s["slot_id"] == f"{start.date().isoformat()}T{start:%H:%M}-{end:%H:%M}"
        if "provider_start" in s:  # Calendly: the start Calendly books is inside the clipped slot
            assert start <= datetime.fromisoformat(s["provider_start"]) < end, s


def local(cfg, s: dict, key: str = "start") -> str:
    return datetime.fromisoformat(s[key]).astimezone(ZoneInfo(cfg.business.timezone)).strftime("%a %H:%M")


# --- availability, every provider ----------------------------------------------------------------------------------

@pytest.mark.parametrize("provider", PROVIDERS)
def test_hours_9_to_18_clip_the_first_sign_up_window(provider, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, hours(["09:00", "18:00"])))
    slots = env.hub.availability(env.tid, env.cfg, MON_9, limit=100)
    assert_inside(env.cfg, slots)
    ids = [s["slot_id"] for s in slots]
    assert ids[:3] == ["2026-10-12T12:00-16:00", "2026-10-13T09:00-12:00", "2026-10-13T12:00-16:00"], ids
    assert not any("T08:00" in i for i in ids)
    assert slots[1]["label"] == "Tuesday Oct 13, 9 AM to 12 PM"
    res = env.hub.book(env.tid, env.cfg, MON_9, "2026-10-13T09:00-12:00", dict(DETAILS))
    assert res["ok"] and local(env.cfg, res) == "Tue 09:00" and res["label"] == "Tuesday Oct 13, 9 AM to 12 PM"
    created = env.created()
    assert len(created) == 1
    if provider == "google":
        assert created[0]["start"]["dateTime"].startswith("2026-10-13T09:00")
    # the configured window id is not a slot any more (the caller is never booked from 8 AM)
    assert env.hub.book(env.tid, env.cfg, MON_9, "2026-10-14T08:00-12:00", dict(DETAILS, phone="+17135550400"))["reason"] \
        == "slot_unavailable"


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("span,tuesday", [
    (["10:00", "14:00"], ["10:00-12:00", "12:00-14:00"]),          # both windows clipped
    (["08:00", "15:00"], ["08:00-12:00", "12:00-15:00"]),          # hours end before the second window ends
    (["08:30", "17:00"], ["08:30-12:00", "12:00-16:00"]),          # hours not on the hour
    (["08:00", "12:20"], ["08:00-12:00"]),                          # 20 minutes left of 12-16: dropped
    (["08:00", "12:30"], ["08:00-12:00", "12:00-12:30"]),          # exactly MIN_CLIPPED_SLOT left: kept
    (["07:00", "19:00"], ["08:00-12:00", "12:00-16:00"]),          # windows inside the hours: unchanged
])
def test_partial_overlap_is_clipped_and_short_rests_dropped(provider, span, tuesday, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, hours(span)))
    slots = env.hub.availability(env.tid, env.cfg, MON_9, limit=100)
    assert_inside(env.cfg, slots)
    got = [s["slot_id"][11:] for s in slots if s["slot_id"].startswith("2026-10-13")]
    assert got == tuesday, got


def test_min_clipped_slot_is_30_minutes_and_a_short_window_the_owner_set_is_kept(demo_raw):
    assert MIN_CLIPPED_SLOT == timedelta(minutes=30)
    cfg = load_record(raw_with(demo_raw, hours(["08:00", "17:00"]), windows=[["09:00", "09:15"], ["16:50", "17:30"]])).config
    tue = [w.slot_id for w in candidate_windows(cfg, MON_9) if w.slot_id.startswith("2026-10-13")]
    # 09:00-09:15 is what the owner configured (inside the hours): kept as before; 16:50-17:00 is a clipped rest: dropped
    assert tue == ["2026-10-13T09:00-09:15"], tue


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_closed_day_offers_nothing(provider, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, hours(["09:00", "18:00"], wed=None, sat=["09:00", "13:00"])))
    slots = env.hub.availability(env.tid, env.cfg, MON_9, limit=100)
    assert_inside(env.cfg, slots)
    days = {s["slot_id"][:10] for s in slots}
    assert "2026-10-14" not in days and "2026-10-18" not in days          # Wednesday and Sunday closed
    sat = [s["slot_id"][11:] for s in slots if s["slot_id"].startswith("2026-10-17")]
    assert sat == ["09:00-12:00", "12:00-13:00"], sat


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("tz", ["America/Los_Angeles", "America/New_York", "America/Denver", "Pacific/Honolulu"])
def test_other_time_zones_clip_in_the_business_local_time(provider, tz, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, hours(["09:00", "18:00"])), tz=tz)
    now = datetime(2026, 10, 12, 9, 0, tzinfo=ZoneInfo(tz))
    slots = env.hub.availability(env.tid, env.cfg, now, limit=100)
    assert slots
    assert_inside(env.cfg, slots)
    assert {local(env.cfg, s)[4:] for s in slots} == {"09:00", "12:00"}
    first_tue = next(s for s in slots if s["slot_id"].startswith("2026-10-13"))
    assert first_tue["slot_id"] == "2026-10-13T09:00-12:00" and first_tue["label"] == "Tuesday Oct 13, 9 AM to 12 PM"
    assert env.hub.book(env.tid, env.cfg, now, first_tue["slot_id"], dict(DETAILS))["ok"]


@pytest.mark.parametrize("day", [date(2026, 11, 1), date(2027, 3, 14)])  # US clocks fall back / spring forward (Sundays)
def test_daylight_saving_days(day, demo_raw):
    cfg = load_record(raw_with(demo_raw, hours(["09:00", "18:00"], sat=["09:00", "18:00"], sun=["09:30", "15:00"]))).config
    now = datetime.combine(day - timedelta(days=1), time(6), ZoneInfo("America/Chicago"))
    sunday = [w for w in candidate_windows(cfg, now) if w.slot_id.startswith(day.isoformat())]
    assert [w.slot_id[11:] for w in sunday] == ["09:30-12:00", "12:00-15:00"]
    assert [w.start.astimezone(ZoneInfo("America/Chicago")).strftime("%H:%M") for w in sunday] == ["09:30", "12:00"]


# --- no overlap at all ----------------------------------------------------------------------------------------------

EVENING = hours(["17:00", "21:00"], sat=["16:00", "20:00"])


@pytest.mark.parametrize("provider", PROVIDERS)
def test_hours_with_no_overlap_offer_nothing(provider, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, EVENING))
    assert not has_bookable_window(env.cfg)
    assert env.hub.availability(env.tid, env.cfg, MON_9, limit=100) == []
    assert env.hub.book(env.tid, env.cfg, MON_9, "2026-10-13T08:00-12:00", dict(DETAILS))["reason"] == "slot_unavailable"
    assert env.created() == []


def test_has_bookable_window(demo_raw):
    assert has_bookable_window(load_record(demo_raw).config)
    assert not has_bookable_window(load_record(raw_with(demo_raw, EVENING)).config)
    assert not has_bookable_window(load_record(raw_with(demo_raw, hours(["08:00", "12:00"]), windows=[["12:00", "16:00"]])).config)
    # one day with an overlap is enough
    assert has_bookable_window(load_record(raw_with(demo_raw, hours(["17:00", "21:00"], sat=["10:00", "14:00"]))).config)


@pytest.mark.parametrize("name", ["plumber", "salon"])  # home services and a general account
def test_no_overlap_the_caller_leaves_a_message_and_go_live_says_why(name):
    r = row(name, "fake")
    r["config"]["hours"] = EVENING
    out = golive.run_checks(r, now=MON_10)
    booking = next(c for c in out["checks"] if c["name"] == "booking")
    assert not booking["ok"] and "no booking window falls inside the opening hours" in booking["detail"], booking
    assert "08:00-12:00" in booking["detail"] and "just taken" not in booking["detail"]
    # the same caller on the engine: no times, a message for the team, the call ends normally (no loop, no crash)
    env = golive._Env(r)
    zip_ok = (r["config"]["business"].get("service_area_zips") or ["10001"])[0]
    job = r["config"]["booking"]["job_types"][0]
    replies, actions, c = env.talk([f"Hi, I need to book an appointment for {job}, my ZIP is {zip_ok}", "My name is Test Caller",
                                    f"123 Main St, Springfield {zip_ok}", "That's all, thanks"],
                                   now=datetime(2026, 12, 1, 18, 0, tzinfo=ZoneInfo("America/Chicago")))
    assert c and not c.booking and not c.offered and c.message, (replies, c and c.message)
    assert not any("just taken" in x for x in replies), replies
    assert not any(re.search(r"\b\d{1,2}(:\d\d)? ?[AP]M\b", x) for x in replies), replies   # no time is ever offered


def test_no_overlap_tool_result_tells_the_model_to_take_a_message(tmp_path):
    from app.conversation import Engine
    from app.llm import LLMClient
    from app.store import JsonStore
    r = row("salon", "fake")
    r["config"]["hours"] = EVENING
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(r))
    eng = Engine(store, LLMClient(harness.sim_settings(tmp_path), mode="mock"), FakeCalendar(), harness.sim_settings(tmp_path))
    eng.handle(tenant, "voice", harness.CALLER, "Hello", "t1", datetime(2026, 12, 1, 18, 0, tzinfo=ZoneInfo("America/Chicago")))
    convo = eng.convos.get((tenant.id, "voice", "t1"))
    res = eng._execute(tenant, store.for_tenant(tenant.id), convo, "voice",
                       datetime(2026, 12, 1, 18, 0, tzinfo=ZoneInfo("America/Chicago")), "book", [], "get_availability",
                       {"job_type": "Haircut", "zip": "", "date_from": None})
    assert res["ok"] is False and res["reason"] == "no_booking_times" and "take_message" in res["note"], res


# --- offered on the call, booked a minute later ---------------------------------------------------------------------

def test_offer_hold_is_longer_than_a_call():
    assert MAX_CALL < OFFER_HOLD <= timedelta(minutes=15)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_time_offered_at_the_lead_time_limit_is_still_bookable_two_minutes_later(provider, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, hours(["09:00", "18:00"])))
    tz = ZoneInfo(env.cfg.business.timezone)
    offered_at = datetime(2026, 10, 13, 10, 0, tzinfo=tz)                     # 12:00 is exactly 2 h ahead
    first = env.hub.availability(env.tid, env.cfg, offered_at)[0]
    assert first["slot_id"] == "2026-10-13T12:00-16:00"
    later = env.hub.book(env.tid, env.cfg, offered_at + timedelta(minutes=2), first["slot_id"], dict(DETAILS))
    assert later["ok"], later
    # the lead time still holds beyond the hold: eleven minutes later the same window is refused
    too_late = env.hub.book(env.tid, env.cfg, offered_at + OFFER_HOLD + timedelta(minutes=1), first["slot_id"],
                            dict(DETAILS, phone="+17135550401"))
    assert too_late["reason"] == "slot_unavailable"
    # and a fresh availability two minutes later does not offer it (the hold is for booking only)
    assert first["slot_id"] not in [s["slot_id"] for s in
                                    env.hub.availability(env.tid, env.cfg, offered_at + timedelta(minutes=2), limit=100)]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_capacity_is_still_checked_inside_the_hold(provider, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, hours(["09:00", "18:00"])), max_per_window=1)
    tz = ZoneInfo(env.cfg.business.timezone)
    t = datetime(2026, 10, 13, 10, 0, tzinfo=tz)
    sid = env.hub.availability(env.tid, env.cfg, t)[0]["slot_id"]
    assert env.hub.book(env.tid, env.cfg, t + timedelta(minutes=1), sid, dict(DETAILS))["ok"]
    assert env.hub.book(env.tid, env.cfg, t + timedelta(minutes=2), sid, dict(DETAILS, phone="+17135550402"))["reason"] \
        == "slot_unavailable"


def test_fake_calendar_hold_and_lead_time(demo_raw):
    cfg = load_record(raw_with(demo_raw, hours(["09:00", "18:00"]))).config
    cal = FakeCalendar()
    t = datetime(2026, 10, 13, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
    sid = cal.availability("t", cfg, t)[0]["slot_id"]
    assert sid == "2026-10-13T12:00-16:00"
    assert cal.book("t", cfg, t + OFFER_HOLD + timedelta(minutes=1), sid, {"phone": "+15550000009"})["reason"] == "slot_unavailable"
    assert cal.book("t", cfg, t + timedelta(minutes=2), sid, {"phone": "+15550000009"})["ok"]


# --- bookings made before the fix ------------------------------------------------------------------------------------

@pytest.mark.parametrize("provider", PROVIDERS)
def test_bookings_stored_under_the_configured_window_still_count(provider, tmp_path, demo_raw):
    env = make_env(provider, tmp_path, raw_with(demo_raw, hours(["09:00", "18:00"])), max_per_window=2)
    p = env.hub.provider(env.cfg)
    tz = ZoneInfo(env.cfg.business.timezone)
    rows = [{"event_id": f"old-{i}", "slot_id": "2026-10-13T08:00-12:00", "local_day": "2026-10-13", "phone": f"h{i}",
             "start": datetime(2026, 10, 13, 8, 0, tzinfo=tz).isoformat(),
             "end": datetime(2026, 10, 13, 12, 0, tzinfo=tz).isoformat(), "status": "booked"} for i in range(2)]
    p._save_ledger(env.tid, rows, MON_9)
    ids = [s["slot_id"] for s in env.hub.availability(env.tid, env.cfg, MON_9, limit=100)]
    assert "2026-10-13T09:00-12:00" not in ids and "2026-10-13T12:00-16:00" in ids and "2026-10-14T09:00-12:00" in ids
    assert env.hub.book(env.tid, env.cfg, MON_9, "2026-10-13T09:00-12:00", dict(DETAILS))["reason"] == "slot_unavailable"


# --- one rule for the providers and the simulator -------------------------------------------------------------------

@pytest.mark.parametrize("span", [["09:00", "18:00"], ["10:00", "14:00"], ["08:30", "12:20"], ["17:00", "21:00"], ["07:00", "19:00"]])
def test_simulator_calendar_and_providers_offer_the_same_slots(span, tmp_path, demo_raw):
    env = make_env("fake", tmp_path, raw_with(demo_raw, hours(span, sat=["09:00", "13:00"])))
    a = [(s["slot_id"], s["label"]) for s in env.hub.availability(env.tid, env.cfg, MON_9, limit=100)]
    b = [(s["slot_id"], s["label"]) for s in FakeCalendar().availability(env.tid, env.cfg, MON_9, limit=100)]
    assert a == b


# --- go-live and a caller, both account types -----------------------------------------------------------------------

@pytest.mark.parametrize("name", ["plumber", "salon"])
@pytest.mark.parametrize("span,tz", [(["09:00", "18:00"], "America/Chicago"), (["09:00", "18:00"], "America/Los_Angeles"),
                                     (["10:00", "14:00"], "America/New_York"), (["08:30", "17:00"], "America/Denver"),
                                     (["09:00", "15:00"], "Pacific/Honolulu")])
def test_go_live_passes_when_the_hours_start_after_the_first_window(name, span, tz):
    r = row(name, "fake")
    r["config"]["hours"] = hours(span, sat=["10:00", "15:00"])
    r["config"]["business"]["timezone"] = tz
    out = golive.run_checks(r, now=MON_10)
    assert out["passed"], [c for c in out["checks"] if not c["ok"]]


@pytest.mark.parametrize("mode,offer_text,end", [
    # the salon's owner chose "at my business": exact start times, one appointment (30 minutes by default) long (2026-11-29)
    ("business_site", "Monday Nov 30 at 12 PM or Tuesday Dec 1 at 9 AM. Which works better?", "2026-12-01T09:30"),
    # nothing chosen (auto): arrival windows, exactly as before
    ("auto", "Monday Nov 30, 12 PM to 4 PM or Tuesday Dec 1, 9 AM to 12 PM. Which works better?", "2026-12-01T12:00"),
])
def test_a_caller_of_a_9_to_18_business_is_only_offered_times_inside_the_hours(tmp_path, mode, offer_text, end):
    sim = harness.build(tmp_path, general=True, clock=harness.FakeClock(MON_10))
    r = row("salon", "fake")                                        # hours 09:00-18:00, windows 08-12 / 12-16
    assert r["config"]["booking"]["location_mode"] == "business_site"
    r["config"]["booking"]["location_mode"] = mode
    sim.store.upsert_tenant(load_record(r))
    call = sim.call("setup-salon")
    call.start()
    offer = call.say("Hi, can I book a haircut early tomorrow morning, like 8 AM?").text
    assert offer_text in offer, offer
    said = [call.say(line).text for line in ("The second one works", "My name is Maya Cohen")]
    assert "all set" in said[-1], said
    tenant = sim.tenant("setup-salon")
    [b] = sim.store.select("bookings", tenant_id=tenant.id)
    assert b["start_at"].startswith("2026-12-01T09:00") and b["end_at"].startswith(end), b
    call.hangup(30)
