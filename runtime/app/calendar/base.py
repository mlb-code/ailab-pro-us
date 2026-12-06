"""Shared calendar-provider logic (SPEC 6.4, task B5).

Every provider (Google Calendar, Apple iCloud Calendar, fake; Calendly is retired and dormant) exposes the interface the
conversation engine already uses:

    availability(tenant_id, cfg, now, date_from=None, limit=6) -> [slot]
    book(tenant_id, cfg, now, slot_id, details)               -> {"ok", "event_id", "start", "end", "label"} | {"ok": False, "reason"}
    cancel(tenant_id, cfg, event_id, reason="")               -> {"ok": True} | {"ok": False, "reason"}
    reschedule(tenant_id, cfg, now, event_id, slot_id, details) -> like book (new event), old event removed

The booking rules live here, once, so every provider enforces them the same way:
- slots are the tenant's arrival windows (`booking.windows`) on open days, in the tenant's
  timezone, at least `lead_time_hours` ahead and at most `days_ahead` days out;
- exact times (`tenants.exact_times`: a general account with appointments at the business, by phone or
  by video): each window, clipped to the hours, is cut into appointments of `booking.slot_minutes`; a
  slot is one start time ("Wednesday Dec 2 at 10 AM"), free while fewer than `booking.max_parallel`
  (default 1) of our appointments overlap it and no event of the owner does (an owner's event blocks
  the time whatever the number: we cannot know which chair or person it occupies; `max_per_window`
  is the arrival-window rule);
- a slot lies inside BOTH an arrival window and that day's opening hours (`hours`): a window
  that only partly overlaps the hours is clipped to them (dropped when less than
  `MIN_CLIPPED_SLOT` remains), a window outside the hours and a closed day offer nothing;
- a time offered on a call stays bookable for `OFFER_HOLD` against the lead-time rule (the
  caller needs a minute or two to say yes); every other rule is re-checked at booking;
- a window is full after `max_per_window` jobs (our bookings + the owner's own busy events);
  an owner event that covers the whole window blocks it;
- a booking must use a slot that availability returns *right now* (re-checked under a lock; only the
  lead time allows the OFFER_HOLD above);
- one booking per phone number per local day (duplicate guard);
- only events we created can be cancelled or moved (the AI never deletes or moves the owner's events).

Our bookings are kept in a small per-tenant ledger in `runtime_state` (phone numbers hashed),
so the rules hold across restarts and do not depend on who writes the `bookings` row.

Auth failures (revoked/expired refresh token; Apple: the app-specific password was removed) flag the tenant `needs_reconnect`, emit one
`calendar_reconnect` alert, and make availability empty / booking fail with
`calendar_unavailable`, so the assistant falls back to `take_message`.
"""
from __future__ import annotations

import hashlib
import logging
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from ..store import StateStore, Store, StoreError
from ..defang import defang, email_or_defanged
from ..guard import us_display
from ..tenants import DAYS, TenantConfig, exact_times, meeting_kind, visits_customer

log = logging.getLogger("rt.calendar")

BOOKED_BY = "Booked by AI receptionist"
LEDGER_KEEP_DAYS = 2  # ledger entries are dropped this long after their window ended
# What is left of an arrival window after it is clipped to the opening hours is offered only when at least this long.
# The schema accepts any window with start < end (tenants._check_span), so a window the owner set short is kept as set;
# only a remainder made shorter by the clipping is dropped: a few minutes before closing is not an arrival window.
MIN_CLIPPED_SLOT = timedelta(minutes=30)
# A time offered on a call can still be booked this long after it was offered, although by then it is a little less than
# `lead_time_hours` ahead: without it a window that starts right at the lead-time limit when offered ("12 PM" offered
# at 10:00 with a 2 h lead time) is refused a minute later ("that time was just taken"). Longer than the longest voice call
# (voice.MAX_CALL, 6 minutes); capacity, busy time, hours and the duplicate guard are re-checked at booking as before.
OFFER_HOLD = timedelta(minutes=10)

AlertFn = Callable[[str, dict[str, Any]], None]


class CalendarError(RuntimeError):
    """Upstream problem that is probably temporary (network, 5xx, rate limit). `status` = the HTTP status when there was
    one (for the admin's alert; never any content of the answer)."""

    status: int | None = None

    def __init__(self, *args: Any, status: int | None = None):
        super().__init__(*args)
        self.status = status


class CalendarAuthError(CalendarError):
    """Not connected, or the refresh token no longer works: the owner must reconnect."""


@dataclass(frozen=True)
class Window:
    slot_id: str
    start: datetime
    end: datetime
    window_id: str = ""  # the configured window this slot comes from (== slot_id unless clipped to the hours)
    exact: bool = False  # an exact start time (tenants.exact_times), not an arrival window

    @property
    def local_day(self) -> str:
        return self.slot_id[:10]


@dataclass
class FreeInfo:
    """What the provider knows about free time in a range.

    `busy`: the owner's own blocking events (not ours) as (start, end).
    `open_starts`: bookable start times (the retired Calendly adapter); None means "any time in the window works".
    """
    busy: list[tuple[datetime, datetime]] = field(default_factory=list)
    open_starts: list[datetime] | None = None


def ampm(dt: datetime) -> str:
    h = dt.hour % 12 or 12
    return f"{h}{'' if dt.minute == 0 else f':{dt.minute:02d}'} {'AM' if dt.hour < 12 else 'PM'}"


def label(start: datetime, end: datetime, exact: bool = False) -> str:
    """What a slot is called, to the caller and in every confirmation: an arrival window ("Wednesday Dec 2, 9 AM to
    12 PM") or, for an exact appointment, its start time ("Wednesday Dec 2 at 10 AM")."""
    if exact:
        return f"{start:%A %b} {start.day} at {ampm(start)}"
    return f"{start:%A %b} {start.day}, {ampm(start)} to {ampm(end)}"


def is_exact_slot(cfg: TenantConfig | None, start: datetime, end: datetime) -> bool:
    """Whether a booking with these times was made as an exact appointment: the account uses exact times and the booking
    is one appointment long. A booking made as an arrival window before the owner chose keeps its window wording."""
    return (cfg is not None and exact_times(cfg)
            and end - start == timedelta(minutes=cfg.booking.slot_minutes))


def label_for(cfg: TenantConfig | None, start: datetime, end: datetime) -> str:
    """`label` for a stored booking (the tenant's local times)."""
    return label(start, end, is_exact_slot(cfg, start, end))


def phone_hash(phone: str) -> str:
    return hashlib.sha256((phone or "").encode()).hexdigest()[:16]


def day_windows(cfg: TenantConfig, day: date) -> list[Window]:
    """The arrival windows of one local day, each clipped to that day's opening hours (tenant timezone).

    Closed day -> []. A window outside the hours -> left out. A window partly outside -> its part inside the hours,
    left out when shorter than MIN_CLIPPED_SLOT. The slot id names the times the caller is booked for; `window_id`
    keeps the configured window (bookings made before clipping existed are counted against it too)."""
    span = getattr(cfg.hours, DAYS[day.weekday()])
    if span is None:
        return []
    tz = ZoneInfo(cfg.business.timezone)
    opens = datetime.combine(day, time.fromisoformat(span[0]), tz)
    closes = datetime.combine(day, time.fromisoformat(span[1]), tz)
    out: list[Window] = []
    exact = exact_times(cfg)
    step = timedelta(minutes=cfg.booking.slot_minutes)
    for w_start, w_end in cfg.booking.windows:
        ws = datetime.combine(day, time.fromisoformat(w_start), tz)
        we = datetime.combine(day, time.fromisoformat(w_end), tz)
        start, end = max(ws, opens), min(we, closes)
        if end <= start:
            continue  # the window lies outside the opening hours of this day
        if exact:
            # exact appointments: the part of the window inside the hours, cut into `slot_minutes` appointments from its
            # start; what is left at the end (shorter than one appointment) is not offered
            window_id = f"{day.isoformat()}T{w_start}-{w_end}"
            # wall-clock arithmetic (naive), so the times a caller hears stay on the clock across a DST change
            t = start.replace(tzinfo=None)
            last = end.replace(tzinfo=None)
            while t + step <= last:
                s, e = t.replace(tzinfo=tz), (t + step).replace(tzinfo=tz)
                slot_id = f"{day.isoformat()}T{s:%H:%M}-{e:%H:%M}"
                if all(w.slot_id != slot_id for w in out):  # two overlapping windows name the same time once
                    out.append(Window(slot_id, s, e, window_id, True))
                t += step
            continue
        clipped = (start, end) != (ws, we)
        if clipped and end - start < MIN_CLIPPED_SLOT:
            continue
        window_id = f"{day.isoformat()}T{w_start}-{w_end}"
        slot_id = f"{day.isoformat()}T{start:%H:%M}-{end:%H:%M}" if clipped else window_id
        out.append(Window(slot_id, start, end, window_id))
    return out


def candidate_windows(cfg: TenantConfig, now: datetime, date_from: date | None = None,
                      hold: timedelta = timedelta(0)) -> list[Window]:
    """All slots that satisfy windows, hours, lead time and the booking horizon (tenant timezone). `hold`: how much
    earlier than the lead-time limit a slot may start (OFFER_HOLD when booking a slot offered a moment ago, else 0)."""
    tz = ZoneInfo(cfg.business.timezone)
    local_now = now.astimezone(tz)
    earliest = local_now + timedelta(hours=cfg.booking.lead_time_hours) - hold
    day = max(date_from or local_now.date(), local_now.date())
    last_day = local_now.date() + timedelta(days=cfg.booking.days_ahead)
    out: list[Window] = []
    while day <= last_day:
        out += [w for w in day_windows(cfg, day) if w.start >= earliest]
        day += timedelta(days=1)
    return out


def has_bookable_window(cfg: TenantConfig) -> bool:
    """False when no arrival window overlaps the opening hours on any day of the week (or every day is closed): the
    configuration itself leaves nothing a caller could book, whatever the calendar says."""
    monday = date(2026, 1, 5)  # any Monday: hours and windows depend on the weekday only
    return any(day_windows(cfg, monday + timedelta(days=i)) for i in range(7))


def _overlaps(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> bool:
    return a0 < b1 and b0 < a1


def _ledger_overlaps(row: dict[str, Any], w: Window) -> bool:
    """Whether one of our bookings (a ledger row) overlaps a slot."""
    try:
        return _overlaps(w.start, w.end, datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"]))
    except (KeyError, TypeError, ValueError):
        return False


EXACT_FETCH = 400   # how many exact slots the engine reads before choosing which to offer (a week of 15-minute slots)


def pick_exact(slots: list[dict[str, Any]], prefer: time | None = None, limit: int = 3) -> list[dict[str, Any]]:
    """Which exact start times to offer out of every free one (chronological `slots`).

    The first few free times would all be the same morning ("9, 10 or 11 on Wednesday"), which leaves a caller who
    wants the afternoon or another day with nothing. So, with no time asked for: the first free time before noon and
    the first one from noon on, day by day, until `limit` (e.g. Wednesday 10 AM, Wednesday 1 PM, Thursday 9 AM).
    With a time asked for (`prefer`, "is 3 PM possible?"): on the first day that has anything, that time if it is
    free and the free time nearest to it, then the nearest one on the next day."""
    if not slots:
        return []
    days: dict[str, list[dict[str, Any]]] = {}
    for s in slots:
        days.setdefault(s["slot_id"][:10], []).append(s)

    def minutes(s: dict[str, Any]) -> int:
        d = datetime.fromisoformat(s["start"])
        return d.hour * 60 + d.minute

    out: list[dict[str, Any]] = []
    if prefer is not None:
        want = prefer.hour * 60 + prefer.minute
        for i, day in enumerate(days.values()):
            near = sorted(day, key=lambda s: (abs(minutes(s) - want), minutes(s)))
            out += near[:max(1, limit - 1)] if i == 0 else near[:1]
            if len(out) >= limit:
                break
        return out[:limit]
    for day in days.values():
        am = next((s for s in day if minutes(s) < 12 * 60), None)
        pm = next((s for s in day if minutes(s) >= 12 * 60), None)
        out += [s for s in (am, pm) if s]
        if len(out) >= limit:
            break
    return out[:limit]


class CalendarProvider(ABC):
    """Template for providers. Subclasses implement `_free_info`, `_create_event`, `_delete_event`."""

    name = "abstract"

    def __init__(self, store: Store, state: StateStore | None = None, alert: AlertFn | None = None):
        self.store = store
        self.state = state or StateStore(store)
        self.alert = alert
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()

    # --- provider hooks ------------------------------------------------------------------
    @abstractmethod
    def _free_info(self, tenant_id: str, cfg: TenantConfig, start: datetime, end: datetime,
                   now: datetime) -> FreeInfo: ...

    @abstractmethod
    def _create_event(self, tenant_id: str, cfg: TenantConfig, slot: dict[str, Any],
                      details: dict[str, Any]) -> str: ...

    @abstractmethod
    def _delete_event(self, tenant_id: str, cfg: TenantConfig, event_id: str, reason: str) -> None: ...

    # --- reconnect flag ------------------------------------------------------------------
    def _flag_key(self, tenant_id: str) -> str:
        return f"cal:{tenant_id}:needs_reconnect"

    def needs_reconnect(self, tenant_id: str) -> bool:
        flag = self.state.get(self._flag_key(tenant_id))
        return bool(flag) and flag.get("provider") == self.name

    def flag_reconnect(self, tenant_id: str, reason: str) -> None:
        if self.needs_reconnect(tenant_id):
            return
        self.state.put(self._flag_key(tenant_id), {"provider": self.name, "reason": reason[:120],
                                                    "at": datetime.now(timezone.utc).isoformat()}, tenant_id)
        alert = {"type": "alert", "kind": "calendar_reconnect", "provider": self.name,
                 "summary": f"{self.name.title()} calendar disconnected: bookings paused, messages are taken instead"}
        try:
            self.store.for_tenant(tenant_id).log_event("calendar.reconnect_needed", {"provider": self.name,
                                                                                    "reason": reason[:120]})
        except StoreError:
            log.exception("could not log calendar.reconnect_needed")
        log.warning("calendar %s needs reconnect (tenant %s): %s", self.name, tenant_id[:8], reason[:80])
        if self.alert:
            try:
                self.alert(tenant_id, alert)
            except Exception:  # noqa: BLE001 - an alert failure must not break booking fallback
                log.exception("calendar alert delivery failed")

    def clear_reconnect(self, tenant_id: str) -> None:
        self.state.put(self._flag_key(tenant_id), None, tenant_id)

    # --- ledger of our bookings ----------------------------------------------------------
    def _ledger_key(self, tenant_id: str) -> str:
        return f"cal:{tenant_id}:ledger"

    def ledger(self, tenant_id: str) -> list[dict[str, Any]]:
        return list(self.state.get(self._ledger_key(tenant_id)) or [])

    def _save_ledger(self, tenant_id: str, rows: list[dict[str, Any]], now: datetime) -> None:
        cutoff = now - timedelta(days=LEDGER_KEEP_DAYS)
        keep = [r for r in rows if datetime.fromisoformat(r["end"]) >= cutoff]
        self.state.put(self._ledger_key(tenant_id), keep, tenant_id)

    def _lock(self, tenant_id: str) -> threading.RLock:
        with self._locks_guard:
            return self._locks.setdefault(tenant_id, threading.RLock())

    # --- engine interface ----------------------------------------------------------------
    def availability(self, tenant_id: str, cfg: TenantConfig, now: datetime,
                     date_from: date | None = None, limit: int = 6) -> list[dict[str, Any]]:
        return self._slots(tenant_id, cfg, now, date_from, limit)[0]

    def _slots(self, tenant_id: str, cfg: TenantConfig, now: datetime, date_from: date | None,
               limit: int, hold: timedelta = timedelta(0)) -> tuple[list[dict[str, Any]], str | None]:
        """(slots, problem); problem is None, 'auth' (flagged) or 'down' (temporary)."""
        if self.needs_reconnect(tenant_id):
            return [], "auth"
        windows = candidate_windows(cfg, now, date_from, hold)
        if not windows:
            return [], None
        try:
            info = self._free_info(tenant_id, cfg, windows[0].start, windows[-1].end, now)
        except CalendarAuthError as exc:
            self.flag_reconnect(tenant_id, str(exc))
            return [], "auth"
        except CalendarError as exc:
            log.warning("calendar %s unavailable: %s", self.name, str(exc)[:120])
            return [], "down"
        ours = [r for r in self.ledger(tenant_id) if r.get("status") == "booked"]
        earliest = now + timedelta(hours=cfg.booking.lead_time_hours) - hold
        out: list[dict[str, Any]] = []
        for w in windows:
            foreign = [b for b in info.busy if _overlaps(w.start, w.end, b[0], b[1])]
            if w.exact:
                # an exact appointment: an event of the owner blocks the time completely; our own appointments
                # that overlap it fill it up to `max_parallel` (the owner's "how many at the same time", default 1).
                # Bookings made as arrival windows before the owner chose exact times keep their own rule (the window
                # is full after `max_per_window`).
                mine = [r for r in ours if _ledger_overlaps(r, w)]
                if (foreign or sum(1 for r in mine if r.get("exact")) >= cfg.booking.max_parallel
                        or sum(1 for r in mine if not r.get("exact")) >= cfg.booking.max_per_window):
                    continue
                if info.open_starts is not None and w.start not in info.open_starts:
                    continue
                out.append({"slot_id": w.slot_id, "start": w.start.isoformat(), "end": w.end.isoformat(),
                            "label": label(w.start, w.end, True), "exact": True,
                            **({"provider_start": w.start.isoformat()} if info.open_starts is not None else {})})
                if len(out) >= limit:
                    break
                continue
            # exact appointments booked while the account used exact times count against the window they fall in
            taken = sum(1 for r in ours if r["slot_id"] in (w.slot_id, w.window_id) or (r.get("exact") and _ledger_overlaps(r, w)))
            if any(b[0] <= w.start and b[1] >= w.end for b in foreign):
                continue  # the owner blocked the whole window
            if taken + len(foreign) >= cfg.booking.max_per_window:
                continue
            slot = {"slot_id": w.slot_id, "start": w.start.isoformat(), "end": w.end.isoformat(),
                    "label": label(w.start, w.end)}
            if info.open_starts is not None:
                starts = sorted(s for s in info.open_starts if w.start <= s < w.end and s >= earliest)
                if not starts:
                    continue
                slot["provider_start"] = starts[0].isoformat()
            out.append(slot)
            if len(out) >= limit:
                break
        return out, None

    def book(self, tenant_id: str, cfg: TenantConfig, now: datetime, slot_id: str,
             details: dict[str, Any]) -> dict[str, Any]:
        with self._lock(tenant_id):
            return self._book_locked(tenant_id, cfg, now, slot_id, details)

    def _book_locked(self, tenant_id: str, cfg: TenantConfig, now: datetime, slot_id: str,
                     details: dict[str, Any], replaces: str | None = None) -> dict[str, Any]:
        """`replaces`: the event a reschedule moves away from (not counted by the one-per-day duplicate guard)."""
        found, problem = self._slots(tenant_id, cfg, now, None, 500, OFFER_HOLD)
        if problem:
            return {"ok": False, "reason": "calendar_unavailable"}
        slot = {s["slot_id"]: s for s in found}.get(slot_id)
        if not slot:
            return {"ok": False, "reason": "slot_unavailable"}
        phone = str(details.get("phone") or "")
        rows = self.ledger(tenant_id)
        who = phone_hash(phone)
        if phone and any(r["phone"] == who and r["local_day"] == slot_id[:10] and r.get("status") == "booked"
                         and r["event_id"] != replaces for r in rows):
            return {"ok": False, "reason": "duplicate"}
        try:
            event_id = self._create_event(tenant_id, cfg, slot, dict(details, booked_by=BOOKED_BY))
        except CalendarAuthError as exc:
            self.flag_reconnect(tenant_id, str(exc))
            return {"ok": False, "reason": "calendar_unavailable"}
        except CalendarError as exc:
            log.warning("calendar %s booking failed: %s", self.name, str(exc)[:120])
            return {"ok": False, "reason": "calendar_unavailable"}
        rows.append({"event_id": event_id, "slot_id": slot_id, "local_day": slot_id[:10], "phone": who,
                     "start": slot["start"], "end": slot["end"], "status": "booked",
                     **({"exact": True} if slot.get("exact") else {})})
        self._save_ledger(tenant_id, rows, now)
        log.info("calendar %s booked slot %s (tenant %s)", self.name, slot_id, tenant_id[:8])
        return {"ok": True, "event_id": event_id, "start": slot["start"], "end": slot["end"],
                "label": slot["label"]}

    def reschedule(self, tenant_id: str, cfg: TenantConfig, now: datetime, event_id: str, slot_id: str,
                   details: dict[str, Any]) -> dict[str, Any]:
        """Move one of OUR bookings to `slot_id` (a slot availability returns now) in one locked operation.

        Book first, then remove the old event, so the customer never ends up with no visit: if the new slot fails,
        nothing changed; if removing the old event fails, the new event is removed again (rollback) and the old one
        stands. Every provider gets it from the same two hooks (Google: new event + delete; Apple: PUT of the new
        event + DELETE of the old one).
        Only events in our ledger can be moved; the owner's own events never."""
        with self._lock(tenant_id):
            rows = self.ledger(tenant_id)
            old = next((r for r in rows if r["event_id"] == event_id and r.get("status") == "booked"), None)
            if not old:
                return {"ok": False, "reason": "not_found"}
            if old["slot_id"] == slot_id:
                return {"ok": False, "reason": "same_slot"}
            res = self._book_locked(tenant_id, cfg, now, slot_id, details, replaces=event_id)
            if not res.get("ok"):
                return res
            try:
                self._delete_event(tenant_id, cfg, event_id, "Moved to another time by the customer")
            except CalendarError as exc:  # includes auth errors: undo the new booking, keep the old one
                log.warning("calendar %s reschedule rollback: %s", self.name, str(exc)[:120])
                try:
                    self._delete_event(tenant_id, cfg, res["event_id"], "Reschedule rolled back")
                except CalendarError:
                    log.exception("calendar %s rollback could not remove the new event", self.name)
                rows = self.ledger(tenant_id)
                rows = [r for r in rows if r["event_id"] != res["event_id"]]
                self._save_ledger(tenant_id, rows, now)
                if isinstance(exc, CalendarAuthError):
                    self.flag_reconnect(tenant_id, str(exc))
                return {"ok": False, "reason": "calendar_unavailable"}
            rows = self.ledger(tenant_id)
            for r in rows:
                if r["event_id"] == event_id:
                    r["status"] = "rescheduled"
            self._save_ledger(tenant_id, rows, now)
        self.store.for_tenant(tenant_id).log_event("booking.rescheduled", {"provider": self.name, "from": old["slot_id"],
                                                                         "to": slot_id})
        return res

    def cancel(self, tenant_id: str, cfg: TenantConfig, event_id: str, reason: str = "",
               now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        with self._lock(tenant_id):
            rows = self.ledger(tenant_id)
            hit = next((r for r in rows if r["event_id"] == event_id and r.get("status") == "booked"), None)
            if not hit:
                return {"ok": False, "reason": "not_found"}
            try:
                self._delete_event(tenant_id, cfg, event_id, reason or "Cancelled by the customer")
            except CalendarAuthError as exc:
                self.flag_reconnect(tenant_id, str(exc))
                return {"ok": False, "reason": "calendar_unavailable"}
            except CalendarError:
                return {"ok": False, "reason": "calendar_unavailable"}
            hit["status"] = "cancelled"
            self._save_ledger(tenant_id, rows, now)
        ts = self.store.for_tenant(tenant_id)
        for row in ts.select("bookings", provider_event_id=event_id):
            ts.update("bookings", row["id"], {"status": "cancelled"})
        ts.log_event("booking.cancelled", {"provider": self.name, "slot_id": hit["slot_id"]})
        return {"ok": True}


def event_text(details: dict[str, Any], cfg: Any = None) -> tuple[str, str]:
    """(summary, description) for a calendar event, with every job detail (the caller's words defanged, app.defang). `cfg` (the tenant config) only changes the
    words for a general account: "Service" instead of "Job type", "Appointment" when no type is known, and no Address
    line when its appointments are not at the customer's place."""
    general = cfg is not None and cfg.business.niche == "general"
    # what the caller said (name, service, address, notes, e-mail) is defanged: calendar apps turn bare links into links
    details = {**details, **{k: defang(details.get(k)) for k in ("job_type", "name", "address", "notes") if details.get(k)}}
    if details.get("email"):
        details["email"] = email_or_defanged(details["email"])
    job = details.get("job_type") or ("Appointment" if general else "Service call")
    name = details.get("name") or "Customer"
    urgent = str(details.get("urgency") or "normal").lower() == "urgent"
    summary = f"{'URGENT: ' if urgent else ''}{job}: {name}"
    # a general account's phone / video appointment (tenants.meeting_kind): the title and the first line say so
    meeting = (details.get("meeting") or meeting_kind(cfg)) if general else None
    call = details.get("call_number") or details.get("phone")
    head: list[str] = []
    if meeting == "phone":
        summary = f"{'URGENT: ' if urgent else ''}Phone call: {job}: {name}"
        head = [f"Phone call: call {name} at {us_display(call) or '-'} at the booked time.", ""]
    elif meeting == "video":
        summary = f"{'URGENT: ' if urgent else ''}Video call: {job}: {name}"
        head = [f"Video call: send the video call link to {details['email']} before the booked time." if details.get("email")
                else "Video call: send the customer the video call link before the booked time.", ""]
    lines = [
        *head,
        f"Customer: {name}",
        f"Phone: {details.get('phone') or '-'}",
        *([f"Number to call: {call}"] if meeting == "phone" and call and call != details.get("phone") else []),
        *([f"E-mail: {details['email']}"] if meeting == "video" and details.get("email") else []),
        *([f"Alternate phone: {details['alt_phone']}"] if details.get("alt_phone") and meeting != "phone" else []),
        *([f"Address: {details.get('address') or '-'}"] if not general or visits_customer(cfg) else []),
        f"{'Service' if general else 'Job type'}: {job}",
        f"Urgency: {details.get('urgency') or 'normal'}",
        f"Notes: {details.get('notes') or '-'}",
        "",
        details.get("booked_by") or BOOKED_BY,
    ]
    return summary, "\n".join(lines)
