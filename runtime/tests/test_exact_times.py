"""Exact appointment times, and the e-mail address for a video call (owner decisions after the live test, 2026-11-29).

A salon caller was offered "Wednesday, December 2, from 9 AM to 12 PM" for a haircut: an arrival window, which is right
for a plumber driving to a house and wrong for an appointment. Now a general account whose appointments are at the
business, by phone or by video (booking.location_mode business_site / phone / video / remote; tenants.exact_times) is
offered and booked an exact start time ("Wednesday Dec 2 at 10 AM"). Each booking window, clipped to the opening hours,
is cut into appointments of booking.slot_minutes (default 60). One appointment per time: an event of the owner or an
appointment we booked blocks the time it overlaps. Arrival windows stay, byte for byte, for home services, real estate,
customer_site and auto.

Video appointments: the receptionist asks for the e-mail address the business sends the link to, reads it back, and the
address is kept with the booking (calendar event, owner's alert, the bookings row). A caller may decline.
Scenarios 85-87 and 92-93 run the same flows end to end.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import brain, guard
from app.appointments import row_label
from app.calendar import event_text
from app.calendar.base import (MIN_CLIPPED_SLOT, OFFER_HOLD, candidate_windows, day_windows, has_bookable_window, is_exact_slot,
                               label, label_for, pick_exact)
from app.conversation import Engine, _clock
from app.llm import LLMClient
from app.notify import templates as T
from app.notify.core import lead_from
from app.sms_outbound import confirmation_text
from app.store import JsonStore
from app.tenants import SCHEMA_PATH, TenantConfigError, exact_times, load_record
from sim import harness
from sim.fake_calendar import FakeCalendar

from test_b5_calendar_contract import make_env

TZ = ZoneInfo("America/Chicago")
MON_10 = datetime(2026, 10, 12, 10, 0, tzinfo=TZ)
TUE = date(2026, 10, 13)
REAL = ["fake", "google", "apple"]   # the providers customers can have (Calendly is retired)


def raw(slug: str, **patch) -> dict:
    r = json.loads(harness.tenant_path(slug).read_text())
    for path, value in patch.items():
        node = r["config"]
        *head, last = path.split("__")
        for k in head:
            node = node.setdefault(k, {})
        node[last] = value
    return r


def cfg_of(slug: str, **patch):
    return load_record(raw(slug, **patch)).config


def salon(**patch) -> dict:
    """demo-salon (hours Mon-Fri 09:00-18:00, Sat 10:00-15:00) with windows 09-12 / 12-17, the owner's choice made and
    one-hour appointments (the default is 30 minutes; see test_slot_minutes_is_optional_with_a_default_of_30)."""
    return raw("demo-salon", **{"booking__location_mode": "business_site", "booking__slot_minutes": 60,
                                "booking__windows": [["09:00", "12:00"], ["12:00", "17:00"]], **patch})


def engine(tmp_path, r: dict, script=None):
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(r))
    return Engine(store, LLMClient(settings, script=script, mode="mock"), FakeCalendar(), settings), tenant


def run(eng, t, c, name, args, channel="voice", now=MON_10, actions=None):
    return eng._execute(t, eng.store.for_tenant(t.id), c, channel, now, "open", [] if actions is None else actions, name, args)


def starts(windows) -> list[str]:
    return [f"{w.start:%H:%M}" for w in windows]


# --- who gets exact times ----------------------------------------------------------------------------------------------

def test_exact_times_follow_the_owners_meeting_type():
    for mode in ("business_site", "phone", "video", "remote"):
        assert exact_times(cfg_of("demo-salon", booking__location_mode=mode)), mode
    for mode in ("auto", "customer_site"):
        assert not exact_times(cfg_of("demo-salon", booking__location_mode=mode)), mode
    assert exact_times(cfg_of("demo-coach")) and exact_times(cfg_of("demo-tutor")) and exact_times(cfg_of("demo-bookkeeper"))
    assert not exact_times(cfg_of("demo-salon")) and not exact_times(cfg_of("demo-groomer"))   # auto, customer_site
    # trades and real estate always drive to the customer: the field means nothing there
    for slug in ("demo-hvac", "demo-realty"):
        assert not exact_times(cfg_of(slug, booking__location_mode="business_site")), slug


def test_slot_minutes_is_optional_with_a_default_of_30():
    props = json.loads(SCHEMA_PATH.read_text())["$defs"]["Booking"]["properties"]["slot_minutes"]
    assert props["default"] == 30 and props["minimum"] == 15 and props["maximum"] == 240   # owner decision 2026-11-29
    cfg = cfg_of("demo-salon", booking__location_mode="business_site")     # a stored config without the field stays valid
    assert cfg.booking.slot_minutes == 30
    assert starts(day_windows(cfg, TUE))[:5] == ["09:00", "09:30", "10:00", "10:30", "11:00"]
    assert all(w.end - w.start == timedelta(minutes=30) for w in day_windows(cfg, TUE))
    assert "last about 30 minutes" in brain.system_prompt(cfg, "voice")
    assert cfg_of("demo-salon", booking__slot_minutes=90).booking.slot_minutes == 90
    for bad in (10, 300, "an hour"):
        with pytest.raises(TenantConfigError):
            cfg_of("demo-salon", booking__slot_minutes=bad)


def test_max_parallel_is_optional_with_a_default_of_1():
    props = json.loads(SCHEMA_PATH.read_text())["$defs"]["Booking"]["properties"]["max_parallel"]
    assert props["default"] == 1 and props["minimum"] == 1 and props["maximum"] == 20
    assert cfg_of("demo-salon").booking.max_parallel == 1 and cfg_of("demo-salon", booking__max_parallel=3).booking.max_parallel == 3
    for bad in (0, 21, "two", 1.5):
        with pytest.raises(TenantConfigError):
            cfg_of("demo-salon", booking__max_parallel=bad)


# --- the slots -----------------------------------------------------------------------------------------------------------

def test_each_window_inside_the_hours_is_cut_into_appointments():
    cfg = load_record(salon()).config
    day = day_windows(cfg, TUE)
    assert starts(day) == ["09:00", "10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00"]
    assert all(w.exact and w.end - w.start == timedelta(hours=1) for w in day)
    assert day[0].slot_id == "2026-10-13T09:00-10:00" and day[0].window_id == "2026-10-13T09:00-12:00"
    assert starts(day_windows(cfg, date(2026, 10, 17))) == ["10:00", "11:00", "12:00", "13:00", "14:00"]   # Sat 10-15
    assert day_windows(cfg, date(2026, 10, 18)) == []                                                    # Sun closed
    half = load_record(salon(booking__slot_minutes=30)).config
    assert starts(day_windows(half, TUE))[:4] == ["09:00", "09:30", "10:00", "10:30"] and len(day_windows(half, TUE)) == 16
    # what is left at the end of a window (shorter than one appointment) is not offered
    odd = load_record(salon(booking__slot_minutes=45)).config
    assert starts(day_windows(odd, TUE)) == ["09:00", "09:45", "10:30", "11:15", "12:00", "12:45", "13:30", "14:15", "15:00", "15:45"]
    assert max(w.end for w in day_windows(odd, TUE)).time() <= time(17, 0)


def test_appointments_stay_inside_the_opening_hours_when_a_window_is_clipped():
    r = salon(booking__windows=[["08:00", "12:00"], ["12:00", "16:00"]])      # the sign-up windows; the salon opens at 09:00
    r["config"]["hours"]["tue"] = ["09:30", "13:15"]
    cfg = load_record(r).config
    assert starts(day_windows(cfg, TUE)) == ["09:30", "10:30", "12:00"]          # 11:30-12:30 would leave its window
    for w in candidate_windows(cfg, MON_10):
        span = getattr(cfg.hours, ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[w.start.weekday()])
        assert time.fromisoformat(span[0]) <= w.start.time() and w.end.time() <= time.fromisoformat(span[1])
    # two overlapping windows name a time once
    twice = load_record(salon(booking__windows=[["09:00", "12:00"], ["10:00", "13:00"]])).config
    assert starts(day_windows(twice, TUE)) == ["09:00", "10:00", "11:00", "12:00"]


def test_has_bookable_window_needs_room_for_one_whole_appointment():
    assert has_bookable_window(load_record(salon()).config)
    r = salon(booking__windows=[["08:00", "12:00"]])
    for d in r["config"]["hours"]:
        r["config"]["hours"][d] = ["11:15", "20:00"] if r["config"]["hours"][d] else None
    assert not has_bookable_window(load_record(r).config)                       # 45 minutes left: no 60-minute appointment
    assert MIN_CLIPPED_SLOT <= timedelta(minutes=45)                            # ... although an arrival window would remain
    r["config"]["booking"]["location_mode"] = "auto"
    assert has_bookable_window(load_record(r).config)
    r["config"]["booking"].update(location_mode="business_site", slot_minutes=30)
    assert has_bookable_window(load_record(r).config)


@pytest.mark.parametrize("day", [date(2026, 3, 8), date(2026, 11, 1), date(2027, 3, 14)])
def test_daylight_saving_days_keep_the_clock_times(day):
    r = salon()
    r["config"]["hours"]["sun"] = ["09:00", "18:00"]
    cfg = load_record(r).config
    assert starts(day_windows(cfg, day)) == ["09:00", "10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00"]
    assert [w.slot_id[11:] for w in day_windows(cfg, day)][:2] == ["09:00-10:00", "10:00-11:00"]


def test_labels():
    s, e = datetime(2026, 12, 2, 10, 0, tzinfo=TZ), datetime(2026, 12, 2, 11, 0, tzinfo=TZ)
    assert label(s, e, exact=True) == "Wednesday Dec 2 at 10 AM"
    assert label(s.replace(minute=30), e, exact=True) == "Wednesday Dec 2 at 10:30 AM"
    assert label(s.replace(hour=9), e.replace(hour=12)) == "Wednesday Dec 2, 9 AM to 12 PM"       # an arrival window, as always
    cfg = load_record(salon()).config
    assert label_for(cfg, s, e) == "Wednesday Dec 2 at 10 AM"
    # a booking made as an arrival window before the owner chose keeps its window wording
    assert not is_exact_slot(cfg, s.replace(hour=9), e.replace(hour=12))
    assert label_for(cfg, s.replace(hour=9), e.replace(hour=12)) == "Wednesday Dec 2, 9 AM to 12 PM"
    assert label_for(cfg_of("demo-hvac"), s, e) == "Wednesday Dec 2, 10 AM to 11 AM" == label_for(None, s, e)
    row = {"start_at": s.isoformat(), "end_at": e.isoformat()}
    assert row_label(row, cfg) == "Wednesday Dec 2 at 10 AM" and row_label(row, cfg_of("demo-salon")) == "Wednesday Dec 2, 10 AM to 11 AM"


@pytest.mark.parametrize("slug,patch", [("demo-hvac", {}), ("demo-realty", {}), ("demo-salon", {}), ("demo-groomer", {}),
                                        ("demo-salon", {"booking__location_mode": "customer_site"}),
                                        ("demo-hvac", {"booking__location_mode": "business_site", "booking__slot_minutes": 30})])
def test_arrival_windows_are_untouched_for_everyone_else(slug, patch):
    cfg = cfg_of(slug, **patch)
    slots = FakeCalendar().availability("t", cfg, MON_10, limit=50)
    assert slots and all("exact" not in s and " to " in s["label"] and " at " not in s["label"] for s in slots)
    wins = {f"{a}-{b}" for a, b in cfg.booking.windows}
    spans = set()
    for s in slots:
        st, en = datetime.fromisoformat(s["start"]), datetime.fromisoformat(s["end"])
        spans.add(f"{st:%H:%M}-{en:%H:%M}")
        assert s["label"] == label(st, en)
    assert spans & wins or all(any(a <= sp[:5] and sp[6:] <= b for a, b in cfg.booking.windows) for sp in spans)
    assert all(not w.exact for w in candidate_windows(cfg, MON_10))
    tools = json.dumps(brain.tools(cfg, "voice"))
    assert '"time"' not in tools and "exact start time" not in brain.system_prompt(cfg, "voice")


# --- every real provider: one appointment per time ------------------------------------------------------------------------

@pytest.mark.parametrize("provider", REAL)
def test_providers_offer_exact_times_and_block_only_what_overlaps(provider, tmp_path):
    env = make_env(provider, tmp_path, salon())
    slots = env.hub.availability(env.tid, env.cfg, MON_10, limit=400)
    assert [s["slot_id"] for s in slots[:3]] == ["2026-10-12T12:00-13:00", "2026-10-12T13:00-14:00", "2026-10-12T14:00-15:00"]
    assert slots[0]["label"] == "Monday Oct 12 at 12 PM" and all(s.get("exact") for s in slots)
    assert [s["slot_id"] for s in slots] == [w.slot_id for w in candidate_windows(env.cfg, MON_10)]
    assert [s["slot_id"] for s in slots] == [s["slot_id"] for s in FakeCalendar().availability("x", env.cfg, MON_10, limit=400)]
    # the owner has something from 13:30 to 14:15 on Tuesday: 13:00 and 14:00 are gone, 12:00 and 15:00 stay
    env.busy(datetime(2026, 10, 13, 13, 30, tzinfo=TZ), datetime(2026, 10, 13, 14, 15, tzinfo=TZ))
    tue = [s["slot_id"][11:16] for s in env.hub.availability(env.tid, env.cfg, MON_10, limit=400) if s["slot_id"].startswith("2026-10-13")]
    assert tue == ["09:00", "10:00", "11:00", "12:00", "15:00", "16:00"]
    # we book 10:00: that time is taken for the next caller (max_per_window is 3 and does not apply), the others are not
    who = {"name": "Maya Cohen", "phone": "+13125550140", "address": "", "job_type": "Haircut", "urgency": "normal", "notes": ""}
    booked = env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T10:00-11:00", dict(who))
    assert booked["ok"] and booked["label"] == "Tuesday Oct 13 at 10 AM"
    assert datetime.fromisoformat(booked["end"]) - datetime.fromisoformat(booked["start"]) == timedelta(hours=1)
    assert env.cfg.booking.max_per_window == 3
    again = env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T10:00-11:00", dict(who, phone="+13125550141"))
    assert again == {"ok": False, "reason": "slot_unavailable"}
    tue = [s["slot_id"][11:16] for s in env.hub.availability(env.tid, env.cfg, MON_10, limit=400) if s["slot_id"].startswith("2026-10-13")]
    assert tue == ["09:00", "11:00", "12:00", "15:00", "16:00"]
    assert len(env.created()) == 1     # one event, with the appointment's own start and end (the slot's, checked above)
    # one booking per number per day still holds; another number books another time
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T11:00-12:00", dict(who))["reason"] == "duplicate"
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T11:00-12:00", dict(who, phone="+13125550142"))["ok"]


@pytest.mark.parametrize("provider", REAL)
def test_a_time_offered_at_the_lead_time_limit_is_still_bookable_two_minutes_later(provider, tmp_path):
    env = make_env(provider, tmp_path, salon())
    first = env.hub.availability(env.tid, env.cfg, MON_10)[0]
    assert first["slot_id"] == "2026-10-12T12:00-13:00"                 # exactly 2 h ahead
    who = {"name": "Maya Cohen", "phone": "+13125550143", "job_type": "Haircut"}
    assert first["slot_id"] not in [s["slot_id"] for s in env.hub.availability(env.tid, env.cfg, MON_10 + timedelta(minutes=2), limit=50)]
    assert env.hub.book(env.tid, env.cfg, MON_10 + timedelta(minutes=2), first["slot_id"], dict(who))["ok"]
    late = env.hub.book(env.tid, env.cfg, MON_10 + OFFER_HOLD + timedelta(minutes=61), "2026-10-12T13:00-14:00", dict(who, phone="+13125550144"))
    assert late["reason"] == "slot_unavailable"


@pytest.mark.parametrize("provider", REAL)
def test_a_booked_appointment_can_be_moved_to_another_exact_time(provider, tmp_path):
    env = make_env(provider, tmp_path, salon())
    who = {"name": "Maya Cohen", "phone": "+13125550145", "job_type": "Haircut"}
    a = env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T10:00-11:00", dict(who))
    moved = env.hub.reschedule(env.tid, env.cfg, MON_10, a["event_id"], "2026-10-13T15:00-16:00", dict(who))
    assert moved["ok"] and moved["label"] == "Tuesday Oct 13 at 3 PM"
    free = [s["slot_id"][11:16] for s in env.hub.availability(env.tid, env.cfg, MON_10, limit=400) if s["slot_id"].startswith("2026-10-13")]
    assert "10:00" in free and "15:00" not in free


@pytest.mark.parametrize("provider", REAL)
def test_parallel_appointments_fill_a_time_up_to_the_owners_number(provider, tmp_path):
    """booking.max_parallel = 2 (two chairs): a start time is offered until two of OUR appointments overlap it. An event the
    owner put on the calendar still blocks its time completely: we cannot know which chair it occupies."""
    env = make_env(provider, tmp_path, salon(booking__max_parallel=2))
    who = lambda n: {"name": f"Caller {n}", "phone": f"+1312555016{n}", "job_type": "Haircut"}   # noqa: E731
    tue = lambda: [s["slot_id"][11:16] for s in env.hub.availability(env.tid, env.cfg, MON_10, limit=400)   # noqa: E731
                   if s["slot_id"].startswith("2026-10-13")]
    ten = "2026-10-13T10:00-11:00"
    assert env.hub.book(env.tid, env.cfg, MON_10, ten, who(1))["ok"]
    assert "10:00" in tue(), "one of two taken: still offered"
    assert env.hub.book(env.tid, env.cfg, MON_10, ten, who(2))["ok"]
    assert tue() == ["09:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00"], "two of two: full"
    assert env.hub.book(env.tid, env.cfg, MON_10, ten, who(3)) == {"ok": False, "reason": "slot_unavailable"}
    # the owner's own event at 14:00-15:00 blocks that time although both chairs are free of our bookings
    env.busy(datetime(2026, 10, 13, 14, 0, tzinfo=TZ), datetime(2026, 10, 13, 15, 0, tzinfo=TZ))
    assert tue() == ["09:00", "11:00", "12:00", "13:00", "15:00", "16:00"]
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T14:00-15:00", who(4))["reason"] == "slot_unavailable"
    # a cancelled appointment frees its place
    first = next(r for r in env.hub.provider(env.cfg).ledger(env.tid) if r["slot_id"] == ten)
    assert env.hub.cancel(env.tid, env.cfg, first["event_id"], "test", MON_10)["ok"]
    assert "10:00" in tue()
    # the same caller still cannot book twice on one day
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T11:00-12:00", who(2))["reason"] == "duplicate"


def test_parallel_appointments_with_half_hour_slots_count_what_overlaps(tmp_path):
    env = make_env("fake", tmp_path, salon(booking__max_parallel=2, booking__slot_minutes=30))
    who = lambda n: {"name": f"Caller {n}", "phone": f"+1312555017{n}", "job_type": "Haircut"}   # noqa: E731
    for n in (1, 2):
        assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T10:00-10:30", who(n))["ok"]
    free = [s["slot_id"][11:16] for s in env.hub.availability(env.tid, env.cfg, MON_10, limit=400) if s["slot_id"].startswith("2026-10-13")]
    assert "10:00" not in free and "09:30" in free and "10:30" in free


def test_the_simulator_calendar_follows_max_parallel():
    cfg = load_record(salon(booking__max_parallel=2)).config
    cal = FakeCalendar()
    sid = "2026-10-13T10:00-11:00"
    assert cal.book("t", cfg, MON_10, sid, {"phone": "+13125550181"})["ok"] and cal.book("t", cfg, MON_10, sid, {"phone": "+13125550182"})["ok"]
    assert cal.book("t", cfg, MON_10, sid, {"phone": "+13125550183"})["reason"] == "slot_unavailable"
    one = load_record(salon()).config
    cal2 = FakeCalendar()
    assert cal2.book("t", one, MON_10, sid, {"phone": "+13125550181"})["ok"]
    assert cal2.book("t", one, MON_10, sid, {"phone": "+13125550182"})["reason"] == "slot_unavailable"


def test_max_parallel_changes_nothing_for_arrival_windows(tmp_path):
    env = make_env("fake", tmp_path, salon(booking__location_mode="auto", booking__max_parallel=5, booking__max_per_window=1))
    who = {"name": "A", "phone": "+13125550190", "job_type": "Haircut"}
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T09:00-12:00", dict(who))["ok"]
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T09:00-12:00", dict(who, phone="+13125550191"))["reason"] == "slot_unavailable"


def test_bookings_made_as_arrival_windows_before_the_choice_still_count(tmp_path):
    env = make_env("fake", tmp_path, salon(booking__location_mode="auto", booking__max_per_window=2))   # arrival windows
    who = {"name": "A", "phone": "+13125550150", "job_type": "Haircut"}
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T09:00-12:00", dict(who))["ok"]
    exact_cfg = load_record(salon(booking__max_per_window=2)).config                      # the owner then chose "at my business"
    tue = lambda: [s["slot_id"][11:16] for s in env.hub.availability(env.tid, exact_cfg, MON_10, limit=400)   # noqa: E731
                   if s["slot_id"].startswith("2026-10-13")]
    assert tue()[:4] == ["09:00", "10:00", "11:00", "12:00"]              # one window booking: the morning is not full yet
    assert env.hub.book(env.tid, env.cfg, MON_10, "2026-10-13T09:00-12:00", dict(who, phone="+13125550151"))["ok"]
    assert tue()[0] == "12:00"                                            # two (max_per_window): the whole morning is full
    # and back: an exact appointment counts against the arrival window it falls in
    assert env.hub.book(env.tid, exact_cfg, MON_10, "2026-10-13T12:00-13:00", dict(who, phone="+13125550152"))["ok"]
    assert env.hub.book(env.tid, exact_cfg, MON_10, "2026-10-13T13:00-14:00", dict(who, phone="+13125550153"))["ok"]
    assert "2026-10-13T12:00-17:00" not in [s["slot_id"] for s in env.hub.availability(env.tid, env.cfg, MON_10, limit=50)]


# --- which times are offered ---------------------------------------------------------------------------------------------

def slot(day: str, hhmm: str) -> dict:
    h, m = map(int, hhmm.split(":"))
    s = datetime.fromisoformat(f"{day}T{hhmm}:00-05:00")
    return {"slot_id": f"{day}T{hhmm}-{h + 1:02d}:{m:02d}", "start": s.isoformat(), "end": (s + timedelta(hours=1)).isoformat(), "label": hhmm}


def test_a_morning_and_an_afternoon_time_are_offered_not_three_in_a_row():
    free = [slot("2026-10-12", h) for h in ("12:00", "13:00", "14:00")] + \
           [slot("2026-10-13", h) for h in ("09:00", "10:00", "11:00", "12:00", "13:00")] + [slot("2026-10-14", "15:00")]
    ids = lambda picked: [s["slot_id"][:16] for s in picked]   # noqa: E731
    assert ids(pick_exact(free)) == ["2026-10-12T12:00", "2026-10-13T09:00", "2026-10-13T12:00"]
    assert ids(pick_exact(free[3:])) == ["2026-10-13T09:00", "2026-10-13T12:00", "2026-10-14T15:00"]
    # a time was asked for: that time and its nearest neighbour on the first day, then the nearest on the next day
    assert ids(pick_exact(free[3:], time(13, 0))) == ["2026-10-13T13:00", "2026-10-13T12:00", "2026-10-14T15:00"]
    assert ids(pick_exact(free[3:], time(9, 30))) == ["2026-10-13T09:00", "2026-10-13T10:00", "2026-10-14T15:00"]
    assert ids(pick_exact(free[3:], time(17, 0), limit=2)) == ["2026-10-13T13:00", "2026-10-14T15:00"]
    assert pick_exact([]) == [] and pick_exact([], time(9, 0)) == []


@pytest.mark.parametrize("value,expected", [("15:00", time(15, 0)), ("9:30", time(9, 30)), ("3 PM", time(15, 0)), ("3:30pm", time(15, 30)),
                                            ("12 am", time(0, 0)), ("12 p.m.", time(12, 0)), ("9am", time(9, 0)), ("09:00", time(9, 0)),
                                            (None, None), ("", None), ("afternoon", None), ("25:00", None), ("13 pm", None), ("9:75", None)])
def test_the_time_argument(value, expected):
    assert _clock(value) == expected


# --- the conversation -----------------------------------------------------------------------------------------------------

def test_the_caller_is_offered_and_booked_an_exact_time(tmp_path):
    eng, t = engine(tmp_path, salon())
    c = eng.convo(t, "voice", "+13125550160", "c1")
    out = run(eng, t, c, "get_availability", {"job_type": "Haircut", "date_from": None, "time": None})
    assert [s["label"] for s in out["slots"]] == ["Monday Oct 12 at 12 PM", "Tuesday Oct 13 at 9 AM", "Tuesday Oct 13 at 12 PM"]
    assert "Exact start times" in out["note"] and "never as a range" in out["note"]
    # "is 3 PM on Wednesday possible?"
    asked = run(eng, t, c, "get_availability", {"job_type": "Haircut", "date_from": "2026-10-14", "time": "15:00"})
    assert [s["label"] for s in asked["slots"]] == ["Wednesday Oct 14 at 3 PM", "Wednesday Oct 14 at 2 PM", "Thursday Oct 15 at 3 PM"]
    actions: list = []
    booked = run(eng, t, c, "book_slot", {"slot_id": asked["slots"][0]["slot_id"], "name": "Maya Cohen", "phone": None,
                                          "job_type": "Haircut", "urgency": "normal", "notes": None}, actions=actions)
    assert booked == {"ok": True, "label": "Wednesday Oct 14 at 3 PM"}
    assert c.booking["exact"] and c.booking["start"].startswith("2026-10-14T15:00") and c.booking["end"].startswith("2026-10-14T16:00")
    assert actions[0]["summary"] == "New booking: Haircut Wednesday Oct 14 at 3 PM"
    [row] = eng.store.select("bookings", tenant_id=t.id)
    assert row["start_at"].startswith("2026-10-14T15:00") and row["end_at"].startswith("2026-10-14T16:00")
    # the owner's e-mail and text, the caller's confirmation text and "your next appointment" all say the exact time
    lead = lead_from(c)
    assert lead["booking_label"] == "Wednesday Oct 14 at 3 PM"
    subject, text, html, sms = T.lead_alert(t.config.business.name, "booking", lead, T.labels(t.config))
    assert "Booked: Wednesday Oct 14 at 3 PM" in text and "Wednesday Oct 14 at 3 PM" in sms and " to 4 PM" not in text + html + sms
    assert "you're booked for Wednesday Oct 14 at 3 PM." in confirmation_text(t, c.booking)
    assert row_label(row, t.config) == "Wednesday Oct 14 at 3 PM"
    # the time is taken for the next caller
    c2 = eng.convo(t, "voice", "+13125550161", "c2")
    again = run(eng, t, c2, "get_availability", {"job_type": "Haircut", "date_from": "2026-10-14", "time": "15:00"})
    assert "Wednesday Oct 14 at 3 PM" not in [s["label"] for s in again["slots"]]
    assert [s["label"] for s in again["slots"]][:2] == ["Wednesday Oct 14 at 2 PM", "Wednesday Oct 14 at 4 PM"]


def test_an_arrival_window_account_reads_the_first_three_windows_as_before(tmp_path):
    eng, t = engine(tmp_path, salon(booking__location_mode="auto"))
    c = eng.convo(t, "voice", "+13125550162", "c1")
    out = run(eng, t, c, "get_availability", {"job_type": "Haircut", "date_from": None})
    assert out == {"ok": True, "slots": [
        {"slot_id": "2026-10-12T12:00-17:00", "label": "Monday Oct 12, 12 PM to 5 PM"},
        {"slot_id": "2026-10-13T09:00-12:00", "label": "Tuesday Oct 13, 9 AM to 12 PM"},
        {"slot_id": "2026-10-13T12:00-17:00", "label": "Tuesday Oct 13, 12 PM to 5 PM"}]}
    booked = run(eng, t, c, "book_slot", {"slot_id": "2026-10-13T09:00-12:00", "name": "Maya Cohen", "phone": None,
                                          "job_type": "Haircut", "urgency": "normal", "notes": None})
    assert booked == {"ok": True, "label": "Tuesday Oct 13, 9 AM to 12 PM"} and "exact" not in c.booking
    assert lead_from(c)["booking_label"] == "Tuesday Oct 13, 9 AM to 12 PM"


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_the_prompt_and_tools_of_an_exact_time_account(channel):
    cfg = load_record(salon()).config
    p = brain.system_prompt(cfg, channel)
    assert ("Appointments are at the business. Never ask the caller for a ZIP code or an address. Appointments have an exact "
            "start time and last about 60 minutes: offer and confirm times exactly as get_availability labels them (for "
            "example \"Wednesday at 10 AM\"), never as a range or a window.") in p
    avail = next(x for x in brain.tools(cfg, channel) if x["name"] == "get_availability")
    assert list(avail["input_schema"]["properties"]) == ["job_type", "date_from", "time"] == avail["input_schema"]["required"]
    assert "last about 30 minutes" in brain.system_prompt(load_record(salon(booking__slot_minutes=30)).config, channel)
    assert "last about 30 minutes" in brain.system_prompt(cfg_of("demo-coach"), channel)       # the default
    # a business that takes messages only never hears about times
    off = load_record(salon(booking__enabled=False)).config
    assert "exact start time" not in brain.system_prompt(off, channel)
    # phone appointments: the confirmation says when the business calls
    assert 'and say the time (for example "will call you at 10 AM")' in brain.system_prompt(cfg_of("demo-coach"), channel)


def test_a_phone_appointment_is_confirmed_with_the_time_of_the_call(tmp_path):
    sim = harness.build(tmp_path, general=True, clock=harness.FakeClock(MON_10))
    call = sim.call("demo-coach")
    call.start()
    said = [call.say(line).text for line in ("Hi, I'd like to book an intro call", "The first one works", "My name is Dana Wu",
                                             "Yes, that's the best number")]
    assert " at 1 PM" in said[0] and "PM to" not in said[0]         # the coach's windows: 09-12 / 13-17
    assert "You're all set for Monday Oct 12 at 1 PM. Summit Business Coaching will call you at" in said[-1], said
    tenant = sim.tenant("demo-coach")
    [b] = sim.store.select("bookings", tenant_id=tenant.id)
    assert b["start_at"].startswith("2026-10-12T13:00") and b["end_at"].startswith("2026-10-12T13:30")   # 30 minutes by default
    call.hangup(20)


# --- video: the e-mail address the link goes to ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,email", [
    ("maya.cohen@gmail.com", "maya.cohen@gmail.com"), (" Maya.Cohen@Gmail.com. ", "maya.cohen@gmail.com"),
    ("m_c+salon@mail.example.co.uk", "m_c+salon@mail.example.co.uk"), ("<maya@example.com>", "maya@example.com"),
    ("maya at gmail dot com", None), ("maya@gmail", None), ("maya@@gmail.com", None), ("maya@.com", None), ("@gmail.com", None),
    ("maya..cohen@gmail.com", None), ("maya@gmail..com", None), ("maya cohen@gmail.com", None), ("my email is maya@gmail.com", None),
    ("maya@-gmail.com", None), ("", None), (None, None), ("a" * 250 + "@x.com", None),
])
def test_valid_email(text, email):
    assert guard.valid_email(text) == email


def test_an_email_address_reaches_the_model_in_one_piece():
    assert guard.as_data("it's ana.ruiz@example.com") == "it's ana.ruiz@example.com"
    assert guard.as_data("ana@mail.example.com or see evil.com/x") == "ana@mail.example.com or see [link the customer sent: evil.com/x]"
    assert guard.as_data("www.evil.com") == "[link the customer sent: www.evil.com]"


def video_booking(tmp_path, email, phone="+13125550170"):
    eng, t = engine(tmp_path, raw("demo-tutor"))
    c = eng.convo(t, "voice", phone, "c1")
    out = run(eng, t, c, "get_availability", {"job_type": "Trial lesson", "date_from": None, "time": None})
    actions: list = []
    res = run(eng, t, c, "book_slot", {"slot_id": out["slots"][0]["slot_id"], "name": "Ana Ruiz", "phone": None, "email": email,
                                       "job_type": "Trial lesson", "urgency": "normal", "notes": None}, actions=actions)
    return eng, t, c, res, actions


def test_the_email_address_is_kept_with_a_video_booking(tmp_path):
    eng, t, c, res, _ = video_booking(tmp_path, "Ana.Ruiz@Example.com")
    assert res == {"ok": True, "label": "Monday Oct 12 at 1 PM", "email": "ana.ruiz@example.com",
                   "note": "Say the business will send the video call link to that e-mail address before the appointment."}
    assert c.booking["email"] == "ana.ruiz@example.com" and c.booking["address"] == "Video call: ana.ruiz@example.com"
    [row] = eng.store.select("bookings", tenant_id=t.id)
    assert row["address"] == "Video call: ana.ruiz@example.com"
    # the calendar event
    summary, description = event_text(eng.calendar.events(t.id)[-1]["details"], t.config)
    assert summary == "Video call: Trial lesson: Ana Ruiz"
    assert description.startswith("Video call: send the video call link to ana.ruiz@example.com before the booked time.")
    assert "E-mail: ana.ruiz@example.com" in description and "Address" not in description
    # the owner's alert
    lead = lead_from(c)
    assert lead["email"] == lead["link_email"] == "ana.ruiz@example.com"
    subject, text, html, sms = T.lead_alert(t.config.business.name, "booking", lead, T.labels(t.config))
    assert "Email: ana.ruiz@example.com" in text and "Appointment: Video call: send the link to ana.ruiz@example.com" in text
    assert "Send the customer the video call link at ana.ruiz@example.com before the booked time." in html
    assert "Booked: Monday Oct 12 at 1 PM" in text


def test_a_caller_may_decline_and_still_book(tmp_path):
    eng, t, c, res, _ = video_booking(tmp_path, None)
    assert res == {"ok": True, "label": "Monday Oct 12 at 1 PM",
                   "note": "Say the business will send them the video call link before the appointment."}
    assert "email" not in c.booking and c.booking["address"] == "Video call"
    summary, description = event_text(eng.calendar.events(t.id)[-1]["details"], t.config)
    assert description.startswith("Video call: send the customer the video call link before the booked time.") and "E-mail" not in description
    lead = lead_from(c)
    subject, text, html, sms = T.lead_alert(t.config.business.name, "booking", lead, T.labels(t.config))
    assert "Appointment: Video call: send the customer the link" in text and "Email:" not in text
    assert "The caller did not give an e-mail address." in html


@pytest.mark.parametrize("bad", ["ana at example dot com", "ana@example", "ana ruiz@example.com", "none of your business"])
def test_a_malformed_address_is_asked_again_and_never_stored(tmp_path, bad):
    eng, t, c, res, actions = video_booking(tmp_path, bad)
    assert res["ok"] is False and res["reason"] == "invalid_email" and "spell it" in res["note"]
    assert c.booking is None and actions == [] and eng.store.select("bookings", tenant_id=t.id) == []
    assert "email" not in c.collected
    ok = run(eng, t, c, "book_slot", {"slot_id": next(iter(c.offered)), "name": "Ana Ruiz", "phone": None, "email": "ana@example.com",
                                      "job_type": "Trial lesson", "urgency": "normal", "notes": None})
    assert ok["ok"] and ok["email"] == "ana@example.com"


def test_the_email_is_only_a_video_thing(tmp_path):
    # a phone appointment or one at the business ignores an e-mail argument (their tools do not have it)
    for r in (raw("demo-coach"), salon()):
        eng, t = engine(tmp_path / r["slug"] / ("x" + r["config"]["booking"]["location_mode"]), r)
        c = eng.convo(t, "voice", "+17135550171", "c1")
        out = run(eng, t, c, "get_availability", {"job_type": t.config.booking.job_types[0], "date_from": None, "time": None})
        res = run(eng, t, c, "book_slot", {"slot_id": out["slots"][0]["slot_id"], "name": "Dana Wu", "phone": None, "email": "not an email",
                                           "job_type": t.config.booking.job_types[0], "urgency": "normal", "notes": None})
        assert res["ok"] and "email" not in c.booking
        assert "email" not in json.dumps([x for x in brain.tools(t.config, "voice") if x["name"] == "book_slot"])


def test_a_moved_video_appointment_keeps_its_email(tmp_path):
    r = raw("demo-tutor", booking__self_service=True)
    eng, t = engine(tmp_path, r)
    c = eng.convo(t, "voice", "+13125550172", "c1")
    out = run(eng, t, c, "get_availability", {"job_type": "Trial lesson", "date_from": None, "time": None})
    run(eng, t, c, "book_slot", {"slot_id": out["slots"][0]["slot_id"], "name": "Ana Ruiz", "phone": None, "email": "ana@example.com",
                                 "job_type": "Trial lesson", "urgency": "normal", "notes": None})
    found = run(eng, t, c, "find_my_booking", {"phone": None, "name": None})
    assert found["bookings"][0]["label"] == "Monday Oct 12 at 1 PM"
    target = out["slots"][1]["slot_id"]
    moved = run(eng, t, c, "reschedule_booking", {"booking_id": "B1", "slot_id": target})
    assert moved == {"ok": True, "label": "Tuesday Oct 13 at 9 AM"}
    summary, description = event_text(eng.calendar.events(t.id)[-1]["details"], t.config)
    assert "send the video call link to ana@example.com" in description and "E-mail: ana@example.com" in description
    assert c.booking["exact"] and c.booking["label"] == "Tuesday Oct 13 at 9 AM"
