"""Apple iCloud Calendar (CalDAV): busy time, recurring events, DST, booking, credentials and the portal endpoints.

Everything runs against tests/fake_caldav.py (httpx.MockTransport). No network, and nothing here proves behaviour of
the real iCloud service; the shared provider rules (windows, hours, lead time, capacity, duplicate guard, cancel,
reconnect, engine fallback) run for Apple in tests/test_b5_calendar_contract.py and test_booking_slots_inside_hours.py.

    cd runtime && .venv/bin/python -m pytest -q tests/test_apple_calendar.py
"""
from __future__ import annotations

import copy
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app import crypto, golive
from app.calendar import CalendarAuthError, CalendarError, build_hub
from app.calendar import ical
from app.calendar.apple import AppleCredentials, booking_uid, mask_account, normalize_app_password
from app.calendar.caldav import CalDavClient
from app.conversation import Engine
from app.llm import LLMClient
from app.main import create_app
from app.notify import templates
from app.notify.routes import SIM_ADMIN_TOKEN, build_services, router
from app.store import JsonStore
from app.tenants import load_record, validate_config
from sim import harness

from conftest import REAL_APPLE_CALENDAR_ON
from fake_caldav import ACCOUNT, APP_PASSWORD, APPLE_ID, HOME, HOME_HOST, FakeCalDav, ics
from test_b5_calendar_contract import DETAILS, OAUTH_ENV, make_env
from test_b5_support import MON_9, FakeUpstream

NY = ZoneInfo("America/New_York")
CHI = ZoneInfo("America/Chicago")
UTC = timezone.utc


def at(y, mo, d, h=0, mi=0, tz=NY) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=tz)


def busy(objects, start, end, tz=NY):
    return ical.busy_intervals(objects, start, end, tz)


def local(pairs, tz=NY):
    return [(s.astimezone(tz).strftime("%Y-%m-%d %H:%M"), e.astimezone(tz).strftime("%Y-%m-%d %H:%M")) for s, e in pairs]


# --- iCalendar: what counts as busy ------------------------------------------------------------------------------------

def test_weekly_event_keeps_its_wall_clock_time_across_the_dst_change():
    """Every Monday 9-10 AM New York. The clocks go back on Sunday 2026-11-01: 9 AM is 13:00 UTC before, 14:00 UTC after."""
    ev = ics("weekly", "DTSTART;TZID=America/New_York:20261005T090000\nDTEND;TZID=America/New_York:20261005T100000\n"
                       "RRULE:FREQ=WEEKLY;BYDAY=MO")
    got = busy([ev], at(2026, 10, 25), at(2026, 11, 10))
    assert local(got) == [("2026-10-26 09:00", "2026-10-26 10:00"), ("2026-11-02 09:00", "2026-11-02 10:00"),
                          ("2026-11-09 09:00", "2026-11-09 10:00")]
    assert [s.astimezone(UTC).hour for s, _ in got] == [13, 14, 14]


def test_spring_forward_too():
    ev = ics("daily", "DTSTART;TZID=America/New_York:20270312T080000\nDURATION:PT1H\nRRULE:FREQ=DAILY;COUNT=4")
    got = busy([ev], at(2027, 3, 12), at(2027, 3, 16))  # clocks go forward on Sunday 2027-03-14
    assert [s.astimezone(NY).strftime("%d %H:%M") for s, _ in got] == ["12 08:00", "13 08:00", "14 08:00", "15 08:00"]
    assert [s.astimezone(UTC).hour for s, _ in got] == [13, 13, 12, 12]
    assert all(e - s == timedelta(hours=1) for s, e in got)


def test_exdate_and_a_moved_and_a_cancelled_instance():
    ev = ics("standup",
             "DTSTART;TZID=America/New_York:20261005T090000\nDTEND;TZID=America/New_York:20261005T093000\n"
             "RRULE:FREQ=WEEKLY;BYDAY=MO\nEXDATE;TZID=America/New_York:20261012T090000\n"
             "--\n"   # 19 Oct moved to the afternoon
             "RECURRENCE-ID;TZID=America/New_York:20261019T090000\nDTSTART;TZID=America/New_York:20261019T150000\n"
             "DTEND;TZID=America/New_York:20261019T153000\n"
             "--\n"   # 26 Oct cancelled
             "RECURRENCE-ID;TZID=America/New_York:20261026T090000\nDTSTART;TZID=America/New_York:20261026T090000\n"
             "DTEND;TZID=America/New_York:20261026T093000\nSTATUS:CANCELLED")
    got = local(busy([ev], at(2026, 10, 5), at(2026, 11, 3)))
    assert got == [("2026-10-05 09:00", "2026-10-05 09:30"), ("2026-10-19 15:00", "2026-10-19 15:30"),
                   ("2026-11-02 09:00", "2026-11-02 09:30")]


def test_until_in_utc_count_interval_and_rdate():
    until = ics("u", "DTSTART;TZID=America/New_York:20261001T170000\nDURATION:PT30M\n"
                     "RRULE:FREQ=DAILY;UNTIL=20261003T210000Z")       # 21:00Z = 17:00 EDT: the 3rd is the last one
    assert [s for s, _ in local(busy([until], at(2026, 9, 30), at(2026, 10, 10)))] == \
        ["2026-10-01 17:00", "2026-10-02 17:00", "2026-10-03 17:00"]
    every_other = ics("i", "DTSTART;TZID=America/New_York:20261001T100000\nDURATION:PT1H\nRRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=3\n"
                           "RDATE;TZID=America/New_York:20261007T120000")
    assert [s for s, _ in local(busy([every_other], at(2026, 10, 1), at(2026, 12, 1)))] == \
        ["2026-10-01 10:00", "2026-10-07 12:00", "2026-10-15 10:00", "2026-10-29 10:00"]
    monthly = ics("m", "DTSTART;TZID=America/New_York:20260106T090000\nDURATION:PT2H\nRRULE:FREQ=MONTHLY;BYDAY=1TU")
    assert [s for s, _ in local(busy([monthly], at(2026, 10, 1), at(2026, 12, 31)))] == \
        ["2026-10-06 09:00", "2026-11-03 09:00", "2026-12-01 09:00"]


def test_an_instance_that_started_before_the_range_still_counts():
    night = ics("n", "DTSTART;TZID=America/New_York:20261001T220000\nDTEND;TZID=America/New_York:20261002T060000\nRRULE:FREQ=DAILY")
    got = local(busy([night], at(2026, 10, 10, 1), at(2026, 10, 10, 3)))
    assert got == [("2026-10-09 22:00", "2026-10-10 06:00")]


def test_all_day_events_free_events_and_cancelled_events():
    blocked = ics("vac", "DTSTART;VALUE=DATE:20261013\nDTEND;VALUE=DATE:20261015\nSUMMARY:Vacation")
    birthday = ics("bday", "DTSTART;VALUE=DATE:20261013\nDTEND;VALUE=DATE:20261014\nTRANSP:TRANSPARENT\nRRULE:FREQ=YEARLY")
    free = ics("free", "DTSTART:20261013T140000Z\nDTEND:20261013T150000Z\nTRANSP:TRANSPARENT")
    cancelled = ics("gone", "DTSTART:20261013T160000Z\nDTEND:20261013T170000Z\nSTATUS:CANCELLED")
    got = busy([blocked, birthday, free, cancelled], at(2026, 10, 12, tz=CHI), at(2026, 10, 17, tz=CHI), CHI)
    # all-day = local midnight to local midnight in the TENANT's zone (Chicago), two whole days
    assert local(got, CHI) == [("2026-10-13 00:00", "2026-10-15 00:00")]
    one_day = ics("d", "DTSTART;VALUE=DATE:20261101")            # no DTEND: one day, and that day has 25 hours
    (s, e), = busy([one_day], at(2026, 10, 30), at(2026, 11, 5))
    assert (s, e) == (at(2026, 11, 1), at(2026, 11, 2)) and e.astimezone(UTC) - s.astimezone(UTC) == timedelta(hours=25)


def test_floating_utc_and_other_zone_times():
    floating = ics("f", "DTSTART:20261013T090000\nDTEND:20261013T100000")                      # the tenant's own clock
    zulu = ics("z", "DTSTART:20261013T180000Z\nDTEND:20261013T190000Z")
    la = ics("la", "DTSTART;TZID=America/Los_Angeles:20261013T070000\nDTEND;TZID=America/Los_Angeles:20261013T080000")
    got = local(busy([floating, zulu, la], at(2026, 10, 13), at(2026, 10, 14)))
    assert got == [("2026-10-13 09:00", "2026-10-13 10:00"), ("2026-10-13 10:00", "2026-10-13 11:00"),
                   ("2026-10-13 14:00", "2026-10-13 15:00")]


def test_a_zone_defined_only_by_its_vtimezone():
    tzdef = ("BEGIN:VTIMEZONE\r\nTZID:Shop Time\r\nBEGIN:STANDARD\r\nDTSTART:19700101T000000\r\nTZOFFSETFROM:-0500\r\n"
             "TZOFFSETTO:-0500\r\nTZNAME:EST\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n")
    ev = ics("custom", "DTSTART;TZID=Shop Time:20261013T090000\nDTEND;TZID=Shop Time:20261013T100000", tzdef)
    (s, e), = busy([ev], at(2026, 10, 13), at(2026, 10, 14))
    assert s.astimezone(UTC) == datetime(2026, 10, 13, 14, 0, tzinfo=UTC) and e - s == timedelta(hours=1)


def test_server_expanded_instances_our_own_events_and_broken_objects():
    expanded = [ics("exp", f"RECURRENCE-ID:202610{d}T130000Z\nDTSTART:202610{d}T130000Z\nDTEND:202610{d}T140000Z")
                for d in ("12", "19")]
    ours = ics(ical.OUR_UID_PREFIX + "abc", "DTSTART:20261013T130000Z\nDTEND:20261013T170000Z")
    tagged = ics("other-uid", f"DTSTART:20261014T130000Z\nDTEND:20261014T170000Z\n{ical.OUR_TAG}:1")
    got = busy([*expanded, ours, tagged, "this is not a calendar", b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"],
               at(2026, 10, 10), at(2026, 10, 25))
    assert [s.astimezone(UTC).day for s, _ in got] == [12, 19]


def test_a_runaway_rule_cannot_exhaust_the_server():
    every_second = ics("s", "DTSTART:20200101T000000Z\nDURATION:PT1S\nRRULE:FREQ=SECONDLY")
    forever = ics("d", "DTSTART:19700101T120000Z\nDURATION:PT1H\nRRULE:FREQ=DAILY")
    got = busy([every_second, forever], at(2026, 10, 13), at(2026, 10, 15))
    assert len(got) == 2 and all(e - s == timedelta(hours=1) for s, e in got)   # the daily one, twice; never millions


def test_event_ics_is_utc_escaped_folded_and_readable_again():
    start = datetime(2026, 11, 2, 8, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
    text = ical.event_ics("frbooking-1", "AC repair: Dana; Miller, Jr.", "Line one\nNotes: " + "x" * 200 + " é", "2100 Rice Blvd, Houston",
                          start, start + timedelta(hours=4), datetime(2026, 10, 31, tzinfo=UTC))
    assert "DTSTART:20261102T160000Z" in text and "DTEND:20261102T200000Z" in text and "TZID" not in text
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    from icalendar import Calendar
    ev = Calendar.from_ical(text).walk("VEVENT")[0]
    assert str(ev["SUMMARY"]) == "AC repair: Dana; Miller, Jr." and str(ev["LOCATION"]) == "2100 Rice Blvd, Houston"
    assert str(ev["DESCRIPTION"]) == "Line one\nNotes: " + "x" * 200 + " é"
    assert ev.decoded("DTSTART") == start and str(ev["TRANSP"]) == "OPAQUE"
    with pytest.raises(ValueError):
        ical.event_ics("u", "s", "d", "", datetime(2026, 1, 1), datetime(2026, 1, 1, 1), start)


# --- CalDAV discovery --------------------------------------------------------------------------------------------------

def test_discovery_finds_the_event_calendars_on_the_partition_host():
    dav = FakeCalDav()
    home, cals = CalDavClient(dav.client()).discover(APPLE_ID, APP_PASSWORD)
    assert home == f"https://{HOME_HOST}:443{HOME}"
    assert [(c.name, c.writable) for c in cals] == [("Home", True), ("Work", True), ("US Holidays", False)]  # no Reminders
    assert all(c.url.startswith(f"https://{HOME_HOST}{HOME}") and c.url.endswith("/") and len(c.id) == 16 and ACCOUNT not in c.id
               for c in cals)
    assert [r.method for r in dav.requests] == ["PROPFIND"] * 3
    assert all(r.headers["authorization"].startswith("Basic ") and APP_PASSWORD not in str(r.url) for r in dav.requests)


def test_wrong_password_is_an_auth_error_and_outage_is_temporary():
    dav = FakeCalDav()
    with pytest.raises(CalendarAuthError):
        CalDavClient(dav.client()).discover(APPLE_ID, "zzzz-zzzz-zzzz-zzzz")
    dav.down = True
    with pytest.raises(CalendarError) as exc:
        CalDavClient(dav.client()).discover(APPLE_ID, APP_PASSWORD)
    assert not isinstance(exc.value, CalendarAuthError)


@pytest.mark.parametrize("target", ["https://evil.example/steal/", "http://caldav.icloud.com/1/", "https://icloud.com.evil.example/x/",
                                    "https://user:pw@caldav.icloud.com/x/"])
def test_the_password_is_never_sent_outside_the_calendar_service(target):
    """A response that points the client elsewhere (or a redirect) is refused before any request carries the password."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host != "caldav.icloud.com" or request.url.scheme != "https" or request.url.username:
            return httpx.Response(207, content=b"<multistatus xmlns='DAV:'/>")
        if len(seen) == 1:
            return httpx.Response(207, content=(
                "<multistatus xmlns='DAV:'><response><href>/</href><propstat><prop><current-user-principal>"
                f"<href>{target}</href></current-user-principal></prop><status>HTTP/1.1 200 OK</status></propstat>"
                "</response></multistatus>").encode())
        return httpx.Response(404)
    client = CalDavClient(httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(CalendarError):
        client.discover(APPLE_ID, APP_PASSWORD)
    assert len(seen) == 1 and seen[0].url.host == "caldav.icloud.com"
    seen.clear()
    redirecting = CalDavClient(httpx.Client(transport=httpx.MockTransport(
        lambda r: (seen.append(r), httpx.Response(302, headers={"Location": target}))[1])))
    with pytest.raises(CalendarError):
        redirecting.discover(APPLE_ID, APP_PASSWORD)
    assert len(seen) == 1


def test_a_response_with_a_doctype_or_too_large_is_refused():
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><multistatus xmlns="DAV:">&a;</multistatus>'
    for body in (bomb, b"<multistatus xmlns='DAV:'>" + b" " * (9 * 1024 * 1024) + b"</multistatus>", b"not xml"):
        c = CalDavClient(httpx.Client(transport=httpx.MockTransport(lambda r, b=body: httpx.Response(207, content=b))))
        with pytest.raises(CalendarError):
            c.discover(APPLE_ID, APP_PASSWORD)


def test_report_asks_only_for_busy_time_properties_and_falls_back_to_whole_objects():
    dav = FakeCalDav()
    dav.owner_busy(at(2026, 10, 13, 9), at(2026, 10, 13, 10))
    url = f"https://{HOME_HOST}:443{HOME}home/"
    c = CalDavClient(dav.client())
    assert len(c.events(url, APPLE_ID, APP_PASSWORD, at(2026, 10, 13), at(2026, 10, 14))) == 1
    body = dav.requests[-1].content.decode()
    assert dav.requests[-1].method == "REPORT" and dav.requests[-1].headers["depth"] == "1"
    assert 'time-range start="20261013T040000Z" end="20261014T040000Z"' in body
    for wanted in ("DTSTART", "DTEND", "RRULE", "EXDATE", "RECURRENCE-ID", "TRANSP", "STATUS"):
        assert f'<c:prop name="{wanted}"/>' in body
    for never in ("SUMMARY", "DESCRIPTION", "LOCATION", "ATTENDEE", "ORGANIZER"):
        assert never not in body
    dav.reject_partial = True
    n = len(dav.requests)
    assert len(c.events(url, APPLE_ID, APP_PASSWORD, at(2026, 10, 13), at(2026, 10, 14))) == 1
    assert len(dav.requests) == n + 2 and "<c:calendar-data/>" in dav.requests[-1].content.decode()


# --- the provider against the fake server ----------------------------------------------------------------------------------

def test_recurring_all_day_and_free_events_shape_what_is_offered(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw)                       # Chicago, windows 08-12 and 12-16, Mon 2026-10-12 09:00
    dav = e.up.dav
    dav.add(ics("crew", "DTSTART;TZID=America/Chicago:20260901T080000\nDTEND;TZID=America/Chicago:20260901T120000\n"
                        "RRULE:FREQ=WEEKLY;BYDAY=TU"))             # every Tuesday morning, set up weeks ago
    dav.add(ics("off", "DTSTART;VALUE=DATE:20261014\nDTEND;VALUE=DATE:20261015\nSUMMARY:Day off"))     # Wednesday, busy
    dav.add(ics("bday", "DTSTART;VALUE=DATE:20261015\nDTEND;VALUE=DATE:20261016\nTRANSP:TRANSPARENT"))  # Thursday, free
    dav.add(ics("fyi", "DTSTART:20261016T130000Z\nDTEND:20261016T170000Z\nTRANSP:TRANSPARENT"))         # Friday 8-12, free
    ids = [s["slot_id"] for s in e.hub.availability(e.tid, e.cfg, MON_9, limit=100)]
    assert "2026-10-13T08:00-12:00" not in ids and "2026-10-13T12:00-16:00" in ids       # Tuesday morning is taken
    assert not [i for i in ids if i.startswith("2026-10-14")]                           # the day off blocks both windows
    assert {"2026-10-15T08:00-12:00", "2026-10-15T12:00-16:00", "2026-10-16T08:00-12:00"} <= set(ids)
    assert not e.hub.needs_reconnect(e.tid, e.cfg)


def test_one_owner_event_counts_once_against_the_window_capacity(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw, max_per_window=2)
    tz = ZoneInfo(e.cfg.business.timezone)
    e.busy(datetime(2026, 10, 13, 9, 0, tzinfo=tz), datetime(2026, 10, 13, 10, 0, tzinfo=tz))
    slot = "2026-10-13T08:00-12:00"
    assert e.hub.book(e.tid, e.cfg, MON_9, slot, dict(DETAILS))["ok"]                    # 1 owner event + 1 of ours = full
    assert slot not in [s["slot_id"] for s in e.hub.availability(e.tid, e.cfg, MON_9, limit=100)]
    assert len(e.created()) == 1      # our own event came back in the REPORT and was not counted a second time


def test_booking_writes_one_utc_event_with_every_detail_into_the_chosen_calendar(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw, tz="America/Los_Angeles")
    now = datetime(2026, 10, 31, 20, 0, tzinfo=UTC)
    res = e.hub.book(e.tid, e.cfg, now, "2026-11-02T08:00-12:00", dict(DETAILS))        # the Monday after the clocks go back
    assert res["ok"] and res["event_id"].startswith(ical.OUR_UID_PREFIX)
    (ev,) = e.up.dav.created("home")
    assert ev["resource"] == res["event_id"] + ".ics" and ev["uid"] == res["event_id"]
    assert ev["start"] == "2026-11-02T16:00:00+00:00" and ev["end"] == "2026-11-02T20:00:00+00:00"   # 8 AM-noon PST
    assert ev["summary"] == "AC repair: Dana Miller" and ev["location"] == DETAILS["address"] and ev["transp"] == "OPAQUE"
    for v in ("Dana Miller", "+17135550123", "2100 Rice Blvd, Houston, TX 77005", "Blowing warm air", "Booked by AI receptionist"):
        assert v in ev["description"]
    assert e.up.dav.created("work") == []
    put = next(r for r in e.up.dav.requests if r.method == "PUT")
    assert put.headers["if-none-match"] == "*" and put.headers["content-type"].startswith("text/calendar")


def test_a_retry_after_a_lost_reply_leaves_exactly_one_event(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw)
    e.up.dav.lose_next_put_reply = True          # Apple stored the event, the answer timed out on the way back
    res = e.hub.book(e.tid, e.cfg, MON_9, "2026-10-13T08:00-12:00", dict(DETAILS))
    assert res["ok"] and len(e.created()) == 1 and e.up.dav.puts == 2   # the connect-time write check + this one booking
    assert [r.method for r in e.up.dav.requests].count("PUT") == 3            # (the check) + the lost one + the second try: 412 "already there"
    assert len([r for r in e.hub.apple.ledger(e.tid) if r["status"] == "booked"]) == 1


def test_the_uid_is_stable_per_booking_and_differs_per_caller_slot_and_tenant():
    a = booking_uid("t1", "2026-10-13T08:00-12:00", DETAILS)
    assert a == booking_uid("t1", "2026-10-13T08:00-12:00", dict(DETAILS, notes="other notes")) and a.startswith(ical.OUR_UID_PREFIX)
    assert len({a, booking_uid("t2", "2026-10-13T08:00-12:00", DETAILS), booking_uid("t1", "2026-10-13T12:00-16:00", DETAILS),
                booking_uid("t1", "2026-10-13T08:00-12:00", dict(DETAILS, phone="+17135550999"))}) == 4
    assert "+1713" not in a and "Dana" not in a


def test_cancel_and_reschedule_remove_only_our_event(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw)
    owner = e.up.dav.owner_busy(MON_9 + timedelta(days=3), MON_9 + timedelta(days=3, hours=1))
    first = e.hub.book(e.tid, e.cfg, MON_9, "2026-10-13T08:00-12:00", dict(DETAILS))
    moved = e.hub.reschedule(e.tid, e.cfg, MON_9, first["event_id"], "2026-10-14T12:00-16:00", dict(DETAILS))
    assert moved["ok"] and moved["event_id"] != first["event_id"]
    assert [x["uid"] for x in e.created()] == [moved["event_id"]]
    assert e.hub.cancel(e.tid, e.cfg, moved["event_id"], now=MON_9) == {"ok": True} and e.created() == []
    assert owner in e.up.dav.calendars[f"{HOME}home/"]["objects"]
    with pytest.raises(CalendarError):
        e.hub.apple._delete_event(e.tid, e.cfg, owner.removesuffix(".ics"), "x")


def test_a_read_only_or_deleted_calendar_asks_the_owner_to_reconnect(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw)
    e.up.dav.calendars[f"{HOME}home/"]["writable"] = False
    assert e.hub.book(e.tid, e.cfg, MON_9, "2026-10-13T08:00-12:00", dict(DETAILS)) == {"ok": False, "reason": "calendar_unavailable"}
    assert e.hub.needs_reconnect(e.tid, e.cfg) and [a["provider"] for _, a in e.alerts] == ["apple"]
    assert e.alerts[0][1]["summary"].startswith("Apple calendar disconnected")
    subject, text, _html, sms = templates.calendar_owner("Cool Breeze", "apple")
    assert "Apple Calendar" in subject and "app-specific password" in text and "Apple Calendar" in sms


def test_connect_picks_the_first_writable_calendar_or_the_one_named(tmp_path, demo_raw):
    e = make_env("fake", tmp_path, demo_raw)
    dav, apple = e.up.dav, e.hub.apple
    dav.calendars = {f"{HOME}holidays/": dav.calendars[f"{HOME}holidays/"], f"{HOME}tasks/": dav.calendars[f"{HOME}tasks/"],
                     f"{HOME}work/": dav.calendars[f"{HOME}work/"], f"{HOME}home/": dav.calendars[f"{HOME}home/"]}
    st = apple.connect(e.tid, APPLE_ID, APP_PASSWORD, now=MON_9)
    assert st["calendar"]["name"] == "Work" and [c["name"] for c in st["calendars"]] == ["Work", "Home"]
    home_id = next(c["id"] for c in st["calendars"] if c["name"] == "Home")
    assert apple.choose_calendar(e.tid, home_id, now=MON_9)["calendar"]["name"] == "Home"
    with pytest.raises(LookupError, match="unknown_calendar"):
        apple.choose_calendar(e.tid, "not-a-calendar", now=MON_9)
    assert apple.test(e.tid, now=MON_9)["events_next_7_days"] == 0
    for path in (f"{HOME}work/", f"{HOME}home/"):
        dav.calendars[path]["writable"] = False
    with pytest.raises(LookupError, match="no_calendars"):
        apple.connect(e.tid, APPLE_ID, APP_PASSWORD, now=MON_9)
    assert apple.creds.public_status(e.tid)["calendar"]["name"] == "Home"      # a failed attempt changes nothing stored


# --- credentials -------------------------------------------------------------------------------------------------------

def test_password_format_and_account_mask():
    assert normalize_app_password("abcd-efgh-ijkl-mnop") == "abcd-efgh-ijkl-mnop"
    assert normalize_app_password(" ABCD efgh ijkl-mnop ") == "abcd-efgh-ijkl-mnop" == normalize_app_password("abcdefghijklmnop")
    for not_one in ("", "MyApplePassw0rd!", "abcd-efgh-ijkl", "abcd-efgh-ijkl-mno1", "abcd-efgh-ijkl-mnop-qrst", None):
        assert normalize_app_password(not_one) is None
    assert mask_account("dana.owner@icloud.com") == "d…@icloud.com" and mask_account("x@me.com") == "x…@me.com"
    assert mask_account("") == "…" == mask_account("not-an-email")


def test_the_stored_connection_is_encrypted_bound_to_the_tenant_and_never_exposed(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw)
    cipher = e.store.get_credential(e.tid, "apple")
    assert cipher.startswith("v1.") and APP_PASSWORD not in cipher and "icloud" not in cipher and "dana" not in cipher
    on_disk = "".join(p.read_text() for p in tmp_path.rglob("*.json"))
    assert APP_PASSWORD not in on_disk and APPLE_ID not in on_disk and ACCOUNT not in on_disk
    key = harness.sim_settings(tmp_path).cred_key
    rec = json.loads(crypto.decrypt(key, cipher, e.tid, "apple"))
    assert rec["app_password"] == APP_PASSWORD and rec["apple_id"] == APPLE_ID and rec["calendar_name"] == "Home"
    for other in (("another-tenant", "apple"), (e.tid, "google")):
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt(key, cipher, *other)
    status = e.hub.apple.creds.public_status(e.tid)
    assert status["account"] == "d…@icloud.com" and status["calendar"]["name"] == "Home"
    blob = json.dumps(status)
    assert APP_PASSWORD not in blob and APPLE_ID not in blob and "http" not in blob and ACCOUNT not in blob
    e.hub.apple.disconnect(e.tid)
    assert e.store.get_credential(e.tid, "apple") is None and e.store.select("tenant_credentials") == []
    assert e.hub.apple.creds.public_status(e.tid) == {"connected": False}
    assert e.hub.availability(e.tid, e.cfg, MON_9) == [] and e.hub.needs_reconnect(e.tid, e.cfg)


def test_an_unreadable_stored_record_means_not_connected(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw)
    other = AppleCredentials(e.store, crypto.base64.b64encode(b"k" * 32).decode())    # another CRED_KEY
    assert other.public_status(e.tid) == {"connected": False}
    with pytest.raises(CalendarAuthError):
        other.load(e.tid)


# --- portal endpoints --------------------------------------------------------------------------------------------------

AUTH = {"Authorization": f"Bearer {SIM_ADMIN_TOKEN}"}


@pytest.fixture
def web(tmp_path, demo_raw):
    settings = harness.sim_settings(tmp_path, PUBLIC_BASE_URL="https://rt.example.test")
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(demo_raw))
    up = FakeUpstream()
    app = create_app(settings, store)
    app.include_router(router)
    app.state.b56 = build_services(settings, store, env=dict(OAUTH_ENV), http=up.client())
    return TestClient(app), app.state.b56, tenant, up


def post(client, action, **body):
    return client.post(f"/calendar/apple/{action}", json=body, headers=AUTH)


def test_endpoints_need_the_admin_token_and_a_known_tenant(web):
    client, svc, tenant, up = web
    assert client.post("/calendar/apple/status", json={"tenant_id": tenant.id}).status_code == 401
    assert client.post("/calendar/apple/connect", json={"tenant_id": tenant.id}, headers={"Authorization": "Bearer x"}).status_code == 401
    assert post(client, "status", tenant_id="nobody").status_code == 404
    assert post(client, "explode", tenant_id=tenant.id).status_code == 404
    assert client.post("/calendar/apple/status", content=b"[1]", headers={**AUTH, "Content-Type": "application/json"}).status_code == 400
    assert up.dav.requests == []


def test_connect_test_choose_and_disconnect_over_http(web, caplog):
    client, svc, tenant, up = web
    caplog.set_level(logging.DEBUG)
    assert post(client, "status", tenant_id=tenant.id).json() == {"ok": True, "connected": False}
    assert post(client, "test", tenant_id=tenant.id).json() == {"ok": False, "error": "not_connected"}
    r = post(client, "connect", tenant_id=tenant.id, apple_id=" Dana.Owner@iCloud.com ", app_password="ABCD efgh-ijkl mnop")
    body = r.json()
    assert r.status_code == 200 and body["ok"] and body["connected"] and body["account"] == "d…@icloud.com"
    assert body["calendar"]["name"] == "Home" and [c["name"] for c in body["calendars"]] == ["Home", "Work"]
    assert set(body) == {"ok", "connected", "account", "calendar", "calendars", "connected_at"}
    assert post(client, "status", tenant_id=tenant.id).json()["account"] == "d…@icloud.com"
    work = next(c["id"] for c in body["calendars"] if c["name"] == "Work")
    assert post(client, "calendar", tenant_id=tenant.id, calendar_id=work).json()["calendar"]["name"] == "Work"
    assert post(client, "calendar", tenant_id=tenant.id, calendar_id="nope").json() == {"ok": False, "error": "unknown_calendar"}
    up.dav.owner_busy(datetime.now(UTC) + timedelta(days=1), datetime.now(UTC) + timedelta(days=1, hours=1), "work")
    assert post(client, "test", tenant_id=tenant.id).json()["events_next_7_days"] == 1
    events = [e for e in svc.store.for_tenant(tenant.id).select("events") if e["type"].startswith("calendar.")]
    assert [e["type"] for e in events] == ["calendar.connected", "calendar.connected"]
    assert post(client, "disconnect", tenant_id=tenant.id).json() == {"ok": True, "connected": False}
    assert svc.store.get_credential(tenant.id, "apple") is None
    assert post(client, "status", tenant_id=tenant.id).json() == {"ok": True, "connected": False}
    # nothing the owner typed is in a response, a log line, an event or the store
    everything = caplog.text + json.dumps(svc.store.for_tenant(tenant.id).select("events")) + r.text
    for secret in (APP_PASSWORD, "abcdefghijklmnop", "ABCD efgh", APPLE_ID, "Dana.Owner", ACCOUNT, "icloud.com/"):
        assert secret not in everything


def test_httpx_request_lines_for_icloud_are_not_logged(caplog):
    """The request line would show Apple's account number (it is in the calendar path); other hosts log as before."""
    import logging as _logging
    caplog.set_level(_logging.INFO, logger="httpx")
    dav = FakeCalDav()
    dav.owner_busy(at(2026, 10, 13, 9), at(2026, 10, 13, 10))
    c = CalDavClient(dav.client())
    _home, cals = c.discover(APPLE_ID, APP_PASSWORD)
    c.events(cals[0].url, APPLE_ID, APP_PASSWORD, at(2026, 10, 13), at(2026, 10, 14))
    c.put(cals[0].url, APPLE_ID, APP_PASSWORD, "frbooking-x", ical.event_ics("frbooking-x", "s", "d", "", at(2026, 10, 13, 9), at(2026, 10, 13, 10), at(2026, 10, 1)))
    assert len(dav.requests) == 5 and "icloud" not in caplog.text and ACCOUNT not in caplog.text
    httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))).get("https://example.test/ping")
    assert "https://example.test/ping" in caplog.text


def test_wrong_input_is_refused_before_anything_reaches_apple(web):
    client, svc, tenant, up = web
    assert post(client, "connect", tenant_id=tenant.id, apple_id="not an email", app_password=APP_PASSWORD).json()["error"] == "bad_apple_id"
    for pw in ("MyRealApplePassw0rd!", "", "abcd-efgh-ijkl"):   # not an app-specific password: maybe the real Apple password
        assert post(client, "connect", tenant_id=tenant.id, apple_id=APPLE_ID, app_password=pw).json() == \
            {"ok": False, "error": "bad_password_format"}
    assert up.dav.requests == [] and svc.store.get_credential(tenant.id, "apple") is None


def test_refused_sign_ins_no_calendars_outage_and_the_attempt_limit(web):
    client, svc, tenant, up = web
    wrong = dict(tenant_id=tenant.id, apple_id=APPLE_ID, app_password="zzzz-zzzz-zzzz-zzzz")
    assert post(client, "connect", **wrong).json() == {"ok": False, "error": "auth_failed"}
    up.dav.down = True
    assert post(client, "connect", **dict(wrong, app_password=APP_PASSWORD)).json() == {"ok": False, "error": "apple_unreachable"}
    up.dav.down = False
    for cal in up.dav.calendars.values():
        cal["writable"] = False
    assert post(client, "connect", **dict(wrong, app_password=APP_PASSWORD)).json() == {"ok": False, "error": "no_calendars"}
    for cal in up.dav.calendars.values():
        cal["writable"] = True
    for _ in range(4):
        assert post(client, "connect", **wrong).json()["error"] == "auth_failed"
    n = len(up.dav.requests)
    assert post(client, "connect", **dict(wrong, app_password=APP_PASSWORD)).json() == {"ok": False, "error": "too_many_attempts"}
    assert len(up.dav.requests) == n and svc.store.get_credential(tenant.id, "apple") is None
    svc.state.put(f"cal:{tenant.id}:apple_failed", None, tenant.id)
    assert post(client, "connect", **dict(wrong, app_password=APP_PASSWORD)).json()["ok"]
    up.dav.revoked = True       # the owner removed the password in their Apple Account
    assert post(client, "test", tenant_id=tenant.id).json() == {"ok": False, "error": "auth_failed"}


def test_deep_health_lists_no_calendly(web):
    client, svc, tenant, up = web
    assert set(client.get("/health/deep", headers=AUTH).json()["calendar_oauth"]) == {"google"}


# --- the retired Calendly adapter, the schema and go-live ---------------------------------------------------------------

def test_calendly_is_dormant_without_a_configured_client(tmp_path, demo_raw):
    """Production has no Calendly client id: the adapter is not built. A stored config that still says "calendly" (the
    value a new account starts with until a calendar is connected) has no calendar: no slots, a booking attempt answers
    "calendar unavailable" so the assistant takes a message, and nobody gets a "reconnect Calendly" alert."""
    store = JsonStore(tmp_path)
    alerts: list = []
    hub = build_hub(store, harness.sim_settings(tmp_path), alert=lambda t, a: alerts.append(a), http=FakeUpstream().client(),
                    env={"GOOGLE_CALENDAR_CLIENT_ID": "g", "GOOGLE_CALENDAR_CLIENT_SECRET": "s"})
    assert set(hub.providers) == {"google", "apple", "fake"} and not hub.tokens.configured("calendly")
    raw = copy.deepcopy(demo_raw)
    raw["config"]["booking"]["provider"] = "calendly"
    t = store.upsert_tenant(load_record(raw))
    assert hub.availability(t.id, t.config, MON_9) == []
    assert hub.book(t.id, t.config, MON_9, "2026-10-13T08:00-12:00", dict(DETAILS)) == {"ok": False, "reason": "calendar_unavailable"}
    assert not hub.needs_reconnect(t.id, t.config) and alerts == []
    assert [e for e in store.for_tenant(t.id).select("events") if e["type"].startswith("calendar.")] == []


def test_schema_accepts_apple_and_still_reads_old_calendly_configs(demo_raw):
    cfg = copy.deepcopy(demo_raw["config"])
    for provider in ("apple", "google", "calendly", "fake"):
        cfg["booking"]["provider"] = provider
        assert validate_config(cfg).booking.provider == provider


def test_go_live_checks_the_apple_connection(tmp_path, demo_raw):
    e = make_env("apple", tmp_path, demo_raw)
    row = {"id": e.tid, "slug": e.tenant.slug, "twilio_number": "+17135551234", "status": "live",
           "config": json.loads(e.cfg.model_dump_json())}
    rep = golive.run_checks(row, now=MON_9, store=e.store)
    cal = next(c for c in rep["checks"] if c["name"] == "calendar_connected")
    assert cal["ok"] and cal["detail"] == "apple"
    e.hub.apple.disconnect(e.tid)
    rep = golive.run_checks(row, now=MON_9, store=e.store)
    assert "calendar_connected" in rep["failed"]
    row["config"]["booking"]["provider"] = "calendly"
    rep = golive.run_checks(row, now=MON_9, store=e.store)
    cal = next(c for c in rep["checks"] if c["name"] == "calendar_connected")
    assert not cal["ok"] and "Google Calendar or Apple Calendar" in cal["detail"]


def test_disconnect_never_reports_success_when_the_database_cannot_delete(web, monkeypatch):
    """A database from before migration 20261202100100 has no delete function: the answer is an error, not "disconnected"."""
    from app.store import StoreError
    client, svc, tenant, up = web
    assert post(client, "connect", tenant_id=tenant.id, apple_id=APPLE_ID, app_password=APP_PASSWORD).json()["ok"]

    def refuse(tenant_id, provider):
        raise StoreError("supabase POST /rest/v1/rpc/runtime_delete_credential -> 404 PGRST202")
    monkeypatch.setattr(svc.store, "delete_credential", refuse)
    r = post(client, "disconnect", tenant_id=tenant.id)
    assert r.status_code == 503 and r.json() == {"error": "storage_unavailable"}
    assert post(client, "status", tenant_id=tenant.id).json()["connected"] is True


# --- shipped without a test against real iCloud (2026-11-29): the kill switch, the write check, safe failure paths -------------

def connect_ok(client, tenant):
    r = post(client, "connect", tenant_id=tenant.id, apple_id=APPLE_ID, app_password=APP_PASSWORD).json()
    assert r["ok"] and r["connected"], r
    return r


def test_kill_switch_off_refuses_every_route_and_a_connected_tenant_takes_messages(web, demo_raw):
    client, svc, tenant, up = web
    connect_ok(client, tenant)
    cfg = load_record(dict(demo_raw, config=dict(demo_raw["config"], booking=dict(demo_raw["config"]["booking"], provider="apple")))).config
    assert svc.calendar.availability(tenant.id, cfg, MON_9, limit=3), "on: the connected calendar is read"
    svc.calendar.apple_enabled = False            # brand.json apple_calendar.enabled false (settings.apple_calendar_on)
    n = len(up.dav.requests)
    for action in ("connect", "test", "calendar", "disconnect", "status"):
        r = post(client, action, tenant_id=tenant.id, apple_id=APPLE_ID, app_password=APP_PASSWORD, calendar_id="x")
        assert r.status_code == 404 and r.json() == {"error": "not_available"}, action
    assert svc.calendar.availability(tenant.id, cfg, MON_9, limit=3) == []
    assert svc.calendar.book(tenant.id, cfg, MON_9, "2026-10-12T12:00-16:00", {"phone": "+17135550123"}) == {"ok": False, "reason": "calendar_unavailable"}
    assert len(up.dav.requests) == n, "nothing is sent to Apple while the switch is off"
    assert svc.store.get_credential(tenant.id, "apple"), "the stored sign-in is kept for when the switch is on again"
    # Google and the simulator's calendar are untouched
    assert svc.calendar.provider(load_record(demo_raw).config) is not None


def test_the_switch_follows_brand_json(monkeypatch, tmp_path, demo_raw):
    from app import settings as S
    from app.calendar import build_hub
    store, settings, real = JsonStore(tmp_path), harness.sim_settings(tmp_path), S.brand()
    for flag, want in ((True, True), (False, False), (None, False), ("yes", False)):
        fake = {k: v for k, v in real.items() if k != "apple_calendar"}
        if flag is not None:
            fake["apple_calendar"] = {"enabled": flag}
        monkeypatch.setattr(S, "brand", lambda fake=fake: fake)
        monkeypatch.setattr(S, "apple_calendar_on", REAL_APPLE_CALENDAR_ON)   # the real reader (conftest pins the switch on)
        assert S.apple_calendar_on() is want
        assert build_hub(store, settings).apple_enabled is want
    monkeypatch.undo()
    assert isinstance(S.brand()["apple_calendar"]["enabled"], bool), "the committed flag is an explicit true / false"


def test_connect_writes_and_removes_one_named_test_event(web):
    client, svc, tenant, up = web
    connect_ok(client, tenant)
    puts = [r for r in up.dav.requests if r.method == "PUT"]
    deletes = [r for r in up.dav.requests if r.method == "DELETE"]
    assert len(puts) == 1 and len(deletes) == 1 and puts[0].url == deletes[0].url
    body = puts[0].content.decode()
    assert "SUMMARY:Calendar connection test (safe to delete)" in body and "frbooking-check-" in str(puts[0].url)
    start = re.search(r"DTSTART:(\d{8}T\d{6}Z)", body).group(1)
    assert datetime.strptime(start, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) < datetime.now(timezone.utc), "in the past: blocks nothing"
    assert up.dav.created() == [], "nothing is left in the owner's calendar"
    assert APP_PASSWORD not in body and APPLE_ID not in body


@pytest.mark.parametrize("knob,value,code", [
    ("put_status", 403, "calendar_read_only"),      # Apple says the calendar is writable, then refuses the write
    ("put_status", 507, "apple_unreachable"),       # a status we do not know
    ("put_status", 418, "apple_unreachable"),
    ("delete_status", 500, "apple_unreachable"),    # written but not removable: cancellations would fail later
    ("report_status", 400, "apple_unreachable"),
    ("report_status", 302, "apple_unreachable"),
    ("garbage_report", True, "apple_unreachable"),  # 207 with a page that is not a calendar answer
])
def test_an_unexpected_answer_while_connecting_is_a_clear_error_and_nothing_is_saved(web, knob, value, code):
    client, svc, tenant, up = web
    setattr(up.dav, knob, value)
    r = post(client, "connect", tenant_id=tenant.id, apple_id=APPLE_ID, app_password=APP_PASSWORD)
    assert r.status_code == 200 and r.json() == {"ok": False, "error": code}
    assert svc.store.get_credential(tenant.id, "apple") is None, "nothing stored"
    assert post(client, "status", tenant_id=tenant.id).json() == {"ok": True, "connected": False}
    assert not [e for e in svc.store.for_tenant(tenant.id).select("events") if e["type"] == "calendar.connected"]


def test_an_exception_nobody_foresaw_while_connecting_is_still_a_clear_error(web, monkeypatch):
    client, svc, tenant, up = web
    monkeypatch.setattr(svc.calendar.apple.dav, "discover", lambda *a, **k: (_ for _ in ()).throw(KeyError("displayname")))
    r = post(client, "connect", tenant_id=tenant.id, apple_id=APPLE_ID, app_password=APP_PASSWORD)
    assert r.status_code == 200 and r.json() == {"ok": False, "error": "apple_unreachable"}
    assert svc.store.get_credential(tenant.id, "apple") is None


def apple_engine(tmp_path, demo_raw):
    """A connected Apple tenant behind the real conversation engine (mock model), with the alerts the hub raised."""
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    raw = json.loads(json.dumps(demo_raw))
    raw["config"]["booking"]["provider"] = "apple"
    tenant = store.upsert_tenant(load_record(raw))
    up = FakeUpstream()
    alerts: list = []
    hub = build_hub(store, settings, alert=lambda tid, a: alerts.append((tid, a)), http=up.client(), env=dict(OAUTH_ENV))
    assert hub.apple.connect(tenant.id, APPLE_ID, APP_PASSWORD, now=MON_9)["connected"]
    eng = Engine(store, LLMClient(settings, mode="mock"), hub, settings)
    return eng, tenant, up, alerts, store


@pytest.mark.parametrize("knob,value,status,kind", [("report_status", 500, 500, "upstream"), ("report_status", 418, 418, "upstream"),
                                                    ("garbage_report", True, 207, "upstream"), ("down", True, 503, "upstream")])
def test_a_failed_availability_lookup_takes_a_message_and_tells_the_admin_once_a_day(tmp_path, demo_raw, knob, value, status, kind):
    eng, tenant, up, alerts, store = apple_engine(tmp_path, demo_raw)
    setattr(up.dav, knob, value)
    said = [eng.handle(tenant, "voice", "+17135550123", line, "c1", MON_9).reply for line in
            ("My AC is blowing warm air, zip 77002", "My name is Dana Miller, 2100 Rice Blvd Houston 77002")]
    c = eng.find_convo(tenant, "voice", "c1")
    assert c.booking is None and c.message is not None and c.outcome == "message", said
    assert not re.search(r"all set|booked for|you're booked", " ".join(said), re.I), said
    events = [e for e in store.for_tenant(tenant.id).select("events") if e["type"] == "calendar.error"]
    assert events and events[0]["payload"] == {"provider": "apple", "step": "availability", "status": status, "error": kind}
    assert len(alerts) == 1 and alerts[0][0] == tenant.id
    a = alerts[0][1]
    assert a["kind"] == "calendar_error" and a["step"] == "availability" and a["status"] == status
    # a second caller the same day: another event, no second alert
    eng.handle(tenant, "voice", "+17135550124", "My AC is blowing warm air, zip 77002", "c2", MON_9)
    assert len([e for e in store.for_tenant(tenant.id).select("events") if e["type"] == "calendar.error"]) >= 2 and len(alerts) == 1
    # nothing secret or personal in what is logged or sent
    blob = json.dumps([e["payload"] for e in events]) + json.dumps([x[1] for x in alerts])
    assert APP_PASSWORD not in blob and APPLE_ID not in blob and "icloud" not in blob.lower() and "Dana" not in blob


@pytest.mark.parametrize("put_status,status", [(500, 500), (507, 507), (403, 403), (404, 404)])
def test_a_failed_booking_write_never_says_booked(tmp_path, demo_raw, put_status, status):
    eng, tenant, up, alerts, store = apple_engine(tmp_path, demo_raw)
    first = eng.handle(tenant, "voice", "+17135550123", "My AC is blowing warm air, zip 77002", "c1", MON_9)
    assert "get_availability" in [t["name"] for t in first.tool_calls]
    up.dav.put_status = put_status
    said = [eng.handle(tenant, "voice", "+17135550123", line, "c1", MON_9).reply for line in
            ("The first one works", "My name is Dana Miller", "2100 Rice Blvd Houston 77002")]
    c = eng.find_convo(tenant, "voice", "c1")
    assert c.booking is None and store.select("bookings", tenant_id=tenant.id) == [], said
    assert not re.search(r"all set|you're booked|is booked", " ".join(said), re.I), said
    ev = [e["payload"] for e in store.for_tenant(tenant.id).select("events") if e["type"] == "calendar.error"]
    assert ev and ev[-1]["step"] == "booking" and ev[-1]["status"] == status
    # an unknown status: the admin-only alert. A refused write (403 / 404): the reconnect alert the owner and the admin already get
    assert [a[1]["kind"] for a in alerts] == (["calendar_reconnect"] if put_status in (403, 404) else ["calendar_error"])
    assert up.dav.created() == []


def test_a_parsing_error_nobody_foresaw_is_reported_as_unexpected(tmp_path, demo_raw, monkeypatch):
    eng, tenant, up, alerts, store = apple_engine(tmp_path, demo_raw)
    from app.calendar import ical as ical_mod
    monkeypatch.setattr(ical_mod, "busy_intervals", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad RRULE")))
    assert eng.calendar.availability(tenant.id, tenant.config, MON_9) == []
    ev = [e["payload"] for e in store.for_tenant(tenant.id).select("events") if e["type"] == "calendar.error"]
    assert ev == [{"provider": "apple", "step": "availability", "status": None, "error": "unexpected"}]
    assert "bad RRULE" not in json.dumps(alerts) and "no HTTP status" in alerts[0][1]["summary"]


def test_a_tenant_that_never_connected_is_not_reported_as_a_failure(tmp_path, demo_raw):
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    raw = json.loads(json.dumps(demo_raw)); raw["config"]["booking"]["provider"] = "apple"
    tenant = store.upsert_tenant(load_record(raw))
    alerts: list = []
    hub = build_hub(store, settings, alert=lambda tid, a: alerts.append(a), http=FakeUpstream().client(), env=dict(OAUTH_ENV))
    assert hub.availability(tenant.id, tenant.config, MON_9) == []
    assert [a["kind"] for a in alerts] == ["calendar_reconnect"]
    assert not [e for e in store.for_tenant(tenant.id).select("events") if e["type"] == "calendar.error"]


def test_the_admin_alert_goes_to_the_admin_only_once_a_day_with_step_and_status(web):
    client, svc, tenant, up = web
    alert = {"type": "alert", "kind": "calendar_error", "provider": "apple", "step": "booking", "status": 507,
             "summary": "Apple Calendar booking failed (HTTP 507, upstream). Callers are asked for a message instead of being booked."}
    out = svc.notifier.calendar_alert(tenant, alert, MON_9)
    assert [r["channel"] for r in out] == ["admin_email"], out
    assert [r["channel"] for r in svc.notifier.calendar_alert(tenant, alert, MON_9)] == ["admin_email"]
    assert svc.notifier.calendar_alert(tenant, alert, MON_9)[0]["status"] == "duplicate"
    from app.notify import templates as T
    subject, text, html = T.admin_alert("calendar_error", "Cool Breeze", "demo-hvac", alert["summary"])
    assert subject == "Calendar error, callers leave messages: Cool Breeze" and "HTTP 507" in text and "booking" in text
