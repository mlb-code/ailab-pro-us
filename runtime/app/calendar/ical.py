"""iCalendar helpers for the CalDAV provider (Apple iCloud Calendar).

`busy_intervals` turns the calendar objects a CalDAV `calendar-query` REPORT returns into the owner's busy time inside
a range. It reads ONLY what the busy-time check needs (UID, start, end/duration, recurrence, STATUS, TRANSP); titles,
notes, locations and attendees are parsed away and never kept, logged or sent anywhere.

Rules:
- `STATUS:CANCELLED` and `TRANSP:TRANSPARENT` ("show as free") events are not busy;
- an all-day event (`DTSTART;VALUE=DATE`) is busy from local midnight to local midnight in the tenant's timezone;
- a floating time (no TZID, no Z) is read in the tenant's timezone;
- recurring events are expanded here (RRULE, RDATE, EXDATE, and RECURRENCE-ID overrides: a moved or cancelled single
  instance), in the event's own wall-clock time, so "every Monday 9 AM" stays 9 AM across a DST change;
- a server that already expanded the instances (no RRULE, one VEVENT per instance) gives the same result;
- events the receptionist created (UID prefix `OUR_UID_PREFIX`) are left out: they are counted from our own ledger.

`event_ics` writes one booking as a VCALENDAR with a stable UID and UTC times (no VTIMEZONE needed, exact across DST).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any, Iterable

from dateutil import rrule as du_rrule
from icalendar import Calendar

OUR_UID_PREFIX = "frbooking-"
OUR_TAG = "X-AILAB-BOOKING"
MAX_OCCURRENCES = 100_000  # steps per recurring event: a daily event that started decades ago still reaches today
MAX_INSTANCES = 2000      # busy instances kept per event inside one range
_FAST = {"SECONDLY", "MINUTELY"}
_UNTIL = re.compile(r"(?:^|;)UNTIL=[^;]*", re.I)

Interval = tuple[datetime, datetime]


def _wall(value: Any, tz: tzinfo) -> tuple[datetime, tzinfo, bool] | None:
    """(naive wall-clock time, its zone, all_day) for a DTSTART / DTEND / RECURRENCE-ID / EXDATE value."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value, tz, False          # floating: the tenant's timezone
        return value.replace(tzinfo=None), value.tzinfo, False
    if isinstance(value, date):
        return datetime.combine(value, time(0)), tz, True
    return None


def _aware(naive: datetime, zone: tzinfo) -> datetime:
    return naive.replace(tzinfo=zone)


def _instant(value: Any, tz: tzinfo) -> datetime | None:
    w = _wall(value, tz)
    return _aware(w[0], w[1]).astimezone(timezone.utc) if w else None


def _values(prop: Any) -> list[Any]:
    """EXDATE / RDATE may be one property or several; each holds a list of dates."""
    out: list[Any] = []
    for p in (prop if isinstance(prop, list) else [prop] if prop is not None else []):
        for d in getattr(p, "dts", []) or []:
            v = getattr(d, "dt", None)
            if isinstance(v, tuple):         # RDATE with a PERIOD: its start
                v = v[0]
            if v is not None:
                out.append(v)
    return out


def _free(ev: Any) -> bool:
    return (str(ev.get("STATUS") or "").upper() == "CANCELLED"
            or str(ev.get("TRANSP") or "").upper() == "TRANSPARENT")


def _span(ev: Any, tz: tzinfo) -> tuple[datetime, tzinfo, bool, timedelta] | None:
    """(naive start, zone, all_day, length). All-day length is whole wall-clock days, a timed length is exact."""
    try:
        raw_start = ev.decoded("DTSTART")
    except (KeyError, ValueError):
        return None
    w = _wall(raw_start, tz)
    if w is None:
        return None
    start, zone, all_day = w
    length: timedelta | None = None
    try:
        if ev.get("DTEND") is not None:
            e = _wall(ev.decoded("DTEND"), tz)
            if e is not None:
                length = (e[0] - start) if all_day or e[2] else \
                    (_aware(e[0], e[1]).astimezone(timezone.utc) - _aware(start, zone).astimezone(timezone.utc))
        elif ev.get("DURATION") is not None:
            length = ev.decoded("DURATION")
    except (KeyError, ValueError, TypeError):
        length = None
    if length is None:
        length = timedelta(days=1) if all_day else timedelta(0)
    return start, zone, all_day, length


def _end(start_naive: datetime, zone: tzinfo, all_day: bool, length: timedelta) -> datetime:
    if all_day:
        return _aware(start_naive + length, zone)
    return (_aware(start_naive, zone).astimezone(timezone.utc) + length).astimezone(zone)


def _rule_text(ev: Any, zone: tzinfo, tz: tzinfo) -> tuple[str, bool] | None:
    """The RRULE as text with UNTIL rewritten to the event's wall clock (dateutil wants UNTIL and DTSTART alike)."""
    rule = ev.get("RRULE")
    if rule is None:
        return None
    if isinstance(rule, list):               # more than one RRULE is not allowed by RFC 5545; take the first
        rule = rule[0]
    text = rule.to_ical().decode()
    fast = str((rule.get("FREQ") or [""])[0]).upper() in _FAST
    until = (rule.get("UNTIL") or [None])[0]
    if until is not None:
        if isinstance(until, datetime):
            u = until.astimezone(zone).replace(tzinfo=None) if until.tzinfo else until
        else:
            u = datetime.combine(until, time(23, 59, 59))
        text = _UNTIL.sub("", text).strip(";") + f";UNTIL={u:%Y%m%dT%H%M%S}"
    return text, fast


def _starts(ev: Any, start: datetime, zone: tzinfo, length: timedelta, lo: datetime, hi: datetime,
            tz: tzinfo) -> list[datetime]:
    """Naive wall-clock starts of every instance that can touch [lo, hi] (both aware)."""
    lo_n = lo.astimezone(zone).replace(tzinfo=None) - length - timedelta(days=1)
    hi_n = hi.astimezone(zone).replace(tzinfo=None) + timedelta(days=1)
    out: list[datetime] = []
    rt = _rule_text(ev, zone, tz)
    if rt is None:
        out.append(start)
    else:
        text, fast = rt
        try:
            rule = du_rrule.rrulestr(text, dtstart=start)
        except (ValueError, TypeError):
            rule = None
        if rule is None or fast:
            out.append(start)                # an unreadable or sub-hourly rule: the first instance only
        else:
            for i, occ in enumerate(rule):
                if i >= MAX_OCCURRENCES or occ > hi_n or len(out) >= MAX_INSTANCES:
                    break
                if occ >= lo_n:
                    out.append(occ)
    for v in _values(ev.get("RDATE")):
        w = _wall(v, tz)
        if w is not None:
            out.append(_aware(w[0], w[1]).astimezone(zone).replace(tzinfo=None) if not w[2] else w[0])
    gone = set()
    for v in _values(ev.get("EXDATE")):
        w = _wall(v, tz)
        if w is not None:
            gone.add(w[0].date() if w[2] else _aware(w[0], w[1]).astimezone(zone).replace(tzinfo=None))
    return sorted({s for s in out if lo_n <= s <= hi_n and s not in gone and s.date() not in gone})


def busy_intervals(objects: Iterable[str | bytes], start: datetime, end: datetime, tz: tzinfo,
                   skip_uid_prefix: str = OUR_UID_PREFIX) -> list[Interval]:
    """Busy (start, end) pairs, timezone-aware, that overlap [start, end). Unreadable objects are skipped."""
    masters: dict[str, list[Any]] = {}
    overrides: dict[str, list[Any]] = {}
    for n, blob in enumerate(objects):
        try:
            cal = Calendar.from_ical(blob)
        except Exception:  # noqa: BLE001 - one broken object must not hide the rest of the calendar
            continue
        for ev in cal.walk("VEVENT"):
            uid = str(ev.get("UID") or f"no-uid-{n}")
            if skip_uid_prefix and uid.startswith(skip_uid_prefix) or ev.get(OUR_TAG) is not None:
                continue
            (overrides if ev.get("RECURRENCE-ID") is not None else masters).setdefault(uid, []).append(ev)

    busy: list[Interval] = []

    def add(s: datetime, e: datetime) -> None:
        if e > s and s < end and e > start:
            busy.append((s, e))

    for uid in set(masters) | set(overrides):
        moved: set[datetime] = set()         # UTC instants of the instances an override replaces
        for ov in overrides.get(uid, []):
            try:
                rid = _instant(ov.decoded("RECURRENCE-ID"), tz)
            except (KeyError, ValueError):
                rid = None
            if rid is not None:
                moved.add(rid)
            sp = None if _free(ov) else _span(ov, tz)
            if sp is not None:
                add(_aware(sp[0], sp[1]), _end(*sp))
        for ev in masters.get(uid, []):
            sp = None if _free(ev) else _span(ev, tz)
            if sp is None:
                continue
            first, zone, all_day, length = sp
            for s in _starts(ev, first, zone, length, start, end, tz):
                s_aware = _aware(s, zone)
                if s_aware.astimezone(timezone.utc) in moved:
                    continue
                add(s_aware, _end(s, zone, all_day, length))
    return sorted(busy)


def _esc(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n") \
        .replace("\r", "\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545 3.1: lines of at most 75 octets, continuation lines start with one space."""
    raw = line.encode()
    if len(raw) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > (75 if not parts else 74):
            parts.append(cur)
            cur = b
        else:
            cur += b
    parts.append(cur)
    return "\r\n ".join(p.decode() for p in parts)


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def event_ics(uid: str, summary: str, description: str, location: str, start: datetime, end: datetime,
              stamp: datetime, prodid: str = "-//AI Receptionist//Booking//EN") -> str:
    """One booking as a complete calendar object. `start`/`end` must be timezone-aware."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("event times must be timezone-aware")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{prodid}", "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{_utc(stamp)}", f"DTSTART:{_utc(start)}", f"DTEND:{_utc(end)}",
        f"SUMMARY:{_esc(summary)}", f"DESCRIPTION:{_esc(description)}",
        *([f"LOCATION:{_esc(location)}"] if location else []),
        "STATUS:CONFIRMED", "TRANSP:OPAQUE", f"{OUR_TAG}:1",
        "END:VEVENT", "END:VCALENDAR",
    ]
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
