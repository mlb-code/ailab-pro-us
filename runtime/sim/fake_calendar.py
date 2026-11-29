"""Fake calendar for the simulator (SQLite, in memory by default).

Applies the booking rules from SPEC 6.4 so the simulator behaves like the real providers
(the slots come from the same function the providers use, `app.calendar.base.candidate_windows`):
- slots only inside `booking.windows` AND the opening hours of the day (a window partly outside
  the hours is clipped to them), only on days the business is open,
- at least `lead_time_hours` from now (a slot offered a moment ago stays bookable for
  `OFFER_HOLD`), at most `max_per_window` bookings per window,
- a booking must use a slot id that availability returns right now,
- one booking per phone number per local day (duplicate guard).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import date, datetime, timedelta, timezone

from app.calendar.base import OFFER_HOLD, candidate_windows, label
from app.tenants import TenantConfig


class FakeCalendar:
    def __init__(self, path: str = ":memory:"):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._db.execute("""create table if not exists events (
            id text primary key, tenant_id text, slot_id text, local_day text,
            start_at text, end_at text, phone text, details text, created_at text)""")

    # --- availability -----------------------------------------------------------
    def _count(self, tenant_id: str, slot_id: str) -> int:
        return self._db.execute("select count(*) from events where tenant_id=? and slot_id=?",
                                (tenant_id, slot_id)).fetchone()[0]

    def availability(self, tenant_id: str, cfg: TenantConfig, now: datetime,
                     date_from: date | None = None, limit: int = 6) -> list[dict]:
        return self._available(tenant_id, cfg, now, date_from, limit)

    def _available(self, tenant_id: str, cfg: TenantConfig, now: datetime, date_from: date | None, limit: int,
                   hold: timedelta = timedelta(0)) -> list[dict]:
        out: list[dict] = []
        for w in candidate_windows(cfg, now, date_from, hold):
            if self._count(tenant_id, w.slot_id) >= (cfg.booking.max_parallel if w.exact else cfg.booking.max_per_window):
                continue  # an exact appointment (tenants.exact_times): booking.max_parallel per start time (default 1)
            out.append({"slot_id": w.slot_id, "start": w.start.isoformat(), "end": w.end.isoformat(),
                        "label": label(w.start, w.end, w.exact), **({"exact": True} if w.exact else {})})
            if len(out) >= limit:
                break
        return out

    # --- booking ---------------------------------------------------------------
    def book(self, tenant_id: str, cfg: TenantConfig, now: datetime, slot_id: str, details: dict) -> dict:
        with self._lock:
            slots = {s["slot_id"]: s for s in self._available(tenant_id, cfg, now, None, 500, OFFER_HOLD)}
            slot = slots.get(slot_id)
            if not slot:
                return {"ok": False, "reason": "slot_unavailable"}
            phone = details.get("phone", "")
            local_day = slot_id[:10]
            dup = self._db.execute("select 1 from events where tenant_id=? and phone=? and local_day=?",
                                   (tenant_id, phone, local_day)).fetchone()
            if phone and dup:
                return {"ok": False, "reason": "duplicate"}
            event_id = "fake-" + uuid.uuid4().hex[:12]
            desc = dict(details, booked_by="Booked by AI receptionist")
            self._db.execute("insert into events values (?,?,?,?,?,?,?,?,?)",
                             (event_id, tenant_id, slot_id, local_day, slot["start"], slot["end"], phone,
                              json.dumps(desc), datetime.now(timezone.utc).isoformat()))
            self._db.commit()
            return {"ok": True, "event_id": event_id, "start": slot["start"], "end": slot["end"], "label": slot["label"]}

    def cancel(self, tenant_id: str, cfg: TenantConfig, event_id: str, reason: str = "", now: datetime | None = None) -> dict:
        with self._lock:
            n = self._db.execute("delete from events where tenant_id=? and id=?", (tenant_id, event_id)).rowcount
            self._db.commit()
        return {"ok": True} if n else {"ok": False, "reason": "not_found"}

    def reschedule(self, tenant_id: str, cfg: TenantConfig, now: datetime, event_id: str, slot_id: str,
                   details: dict) -> dict:
        """Same contract as `app.calendar.base.CalendarProvider.reschedule`: book the new slot, then drop the old one."""
        with self._lock:
            old = self._db.execute("select slot_id, phone, local_day from events where tenant_id=? and id=?",
                                   (tenant_id, event_id)).fetchone()
        if not old:
            return {"ok": False, "reason": "not_found"}
        if old[0] == slot_id:
            return {"ok": False, "reason": "same_slot"}
        with self._lock:  # the old visit must not trip the one-per-day guard: park it while booking
            self._db.execute("update events set local_day='moving' where id=?", (event_id,))
        res = self.book(tenant_id, cfg, now, slot_id, details)
        with self._lock:
            if res.get("ok"):
                self._db.execute("delete from events where id=?", (event_id,))
            else:
                self._db.execute("update events set local_day=? where id=?", (old[2], event_id))
            self._db.commit()
        return res

    def events(self, tenant_id: str) -> list[dict]:
        rows = self._db.execute("select id, slot_id, start_at, end_at, phone, details from events where tenant_id=? "
                                "order by start_at", (tenant_id,)).fetchall()
        return [{"id": r[0], "slot_id": r[1], "start": r[2], "end": r[3], "phone": r[4], "details": json.loads(r[5])}
                for r in rows]

