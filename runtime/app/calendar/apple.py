"""Apple iCloud Calendar provider (CalDAV, `caldav.icloud.com`).

Apple offers no OAuth for calendars. The owner creates an **app-specific password** in their Apple Account and enters
it, with their Apple Account e-mail, in the portal form. What that means, stated plainly (the portal and the privacy
page say the same): Apple does not limit an app-specific password to the calendar, so the limit is ours. This module
is the only place that reads the password, and it only ever sends it to Apple's calendar service (`app.calendar.caldav`
refuses every other host).

Credentials:
- stored encrypted exactly like the OAuth tokens: AES-256-GCM with `CRED_KEY`, bound to tenant + provider "apple",
  through `store.put_credential` (`private.tenant_credentials`);
- never logged, never returned by an endpoint, never shown again in the portal: `public_status` gives only a masked
  account ("a…@icloud.com") and calendar names;
- `disconnect` deletes the stored record.

Busy time comes from a `calendar-query` REPORT with a time-range; recurring events, all-day events, "show as free"
events and time zones are handled in `app.calendar.ical`. A booking is one PUT of an `.ics` whose UID is derived from
the tenant, the slot and the caller, so a retry can never create a second event.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .. import crypto
from ..store import StateStore, Store
from ..tenants import TenantConfig
from . import ical
from .base import AlertFn, CalendarAuthError, CalendarError, CalendarProvider, FreeInfo, event_text
from .caldav import ICLOUD_ROOT, ICLOUD_SUFFIX, CalDavClient, CalendarInfo

log = logging.getLogger("rt.calendar.apple")

PROVIDER = "apple"
WRITE_CHECK_TITLE = "Calendar connection test (safe to delete)"
WRITE_CHECK_NOTE = "Created and removed automatically while connecting your AI receptionist. If you still see it, you can delete it."
ERROR_ALERT_KIND = "calendar_error"   # admin-only alert: step + HTTP status, once per tenant per day
EMAIL_RX = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
# Apple's app-specific passwords: 16 lower-case letters shown in four groups (abcd-efgh-ijkl-mnop).
APP_PASSWORD_RX = re.compile(r"^[a-z]{4}-[a-z]{4}-[a-z]{4}-[a-z]{4}$")


def normalize_app_password(raw: str) -> str | None:
    """The canonical xxxx-xxxx-xxxx-xxxx form, or None when the text is not an app-specific password (for example
    the regular Apple Account password, which we never want to receive, store or send)."""
    s = re.sub(r"[\s-]+", "", str(raw or "")).lower()
    if not re.fullmatch(r"[a-z]{16}", s):
        return None
    return "-".join(s[i:i + 4] for i in range(0, 16, 4))


def mask_account(email: str) -> str:
    """"anna.lee@icloud.com" -> "a…@icloud.com": enough for the owner to recognise the account, no more."""
    local, _, domain = str(email or "").partition("@")
    return f"{local[:1]}…@{domain}" if local and domain else "…"


class AppleCredentials:
    """Encrypted storage of one Apple connection per tenant. Plaintext never leaves this class and the provider."""

    def __init__(self, store: Store, cred_key: str):
        self.store = store
        self.cred_key = cred_key

    def save(self, tenant_id: str, record: dict[str, Any]) -> None:
        if not record.get("apple_id") or not record.get("app_password") or not record.get("calendar_url"):
            raise CalendarAuthError("incomplete Apple connection")
        cipher = crypto.encrypt(self.cred_key, json.dumps(record), tenant_id, PROVIDER)
        self.store.put_credential(tenant_id, PROVIDER, cipher, None)

    def load(self, tenant_id: str) -> dict[str, Any] | None:
        cipher = self.store.get_credential(tenant_id, PROVIDER)
        if not cipher:
            return None
        try:
            rec = json.loads(crypto.decrypt(self.cred_key, cipher, tenant_id, PROVIDER))
        except (crypto.CryptoError, ValueError):
            raise CalendarAuthError("stored Apple connection cannot be decrypted") from None
        return rec if isinstance(rec, dict) and rec.get("app_password") else None

    def delete(self, tenant_id: str) -> None:
        self.store.delete_credential(tenant_id, PROVIDER)

    def public_status(self, tenant_id: str) -> dict[str, Any]:
        """What the portal may show. No password, no full e-mail, no calendar URL."""
        try:
            rec = self.load(tenant_id)
        except CalendarAuthError:
            rec = None
        if not rec:
            return {"connected": False}
        return {"connected": True, "account": mask_account(rec["apple_id"]),
                "calendar": {"id": rec.get("calendar_id", ""), "name": rec.get("calendar_name", "")},
                "calendars": [{"id": c["id"], "name": c["name"]} for c in rec.get("calendars") or []],
                "connected_at": rec.get("connected_at")}


def booking_uid(tenant_id: str, slot_id: str, details: dict[str, Any]) -> str:
    """Stable per booking: the same tenant + slot + caller always gives the same UID (so a retry is the same event);
    another caller in the same window gets another one."""
    who = "|".join(str(details.get(k) or "") for k in ("phone", "name", "address"))
    digest = hashlib.sha256(f"{tenant_id}|{slot_id}|{who}".encode()).hexdigest()[:32]
    return f"{ical.OUR_UID_PREFIX}{digest}"


class AppleCalendarProvider(CalendarProvider):
    name = PROVIDER

    def __init__(self, store: Store, creds: AppleCredentials, state: StateStore | None = None,
                 alert: AlertFn | None = None, http: httpx.Client | None = None, root: str = ICLOUD_ROOT,
                 allowed_suffix: str = ICLOUD_SUFFIX):
        super().__init__(store, state, alert)
        self.creds = creds
        self.dav = CalDavClient(http, root, allowed_suffix)

    # --- connection management (used by the /calendar/apple/* endpoints) ----------------------------------------------
    @staticmethod
    def _usable(calendars: list[CalendarInfo]) -> list[CalendarInfo]:
        return [c for c in calendars if c.writable]

    def connect(self, tenant_id: str, apple_id: str, app_password: str, calendar_id: str | None = None,
                now: datetime | None = None) -> dict[str, Any]:
        """Test the sign-in against Apple, pick a calendar (the first writable event calendar unless one is named),
        prove it can be read, then store the connection. Raises CalendarAuthError / CalendarError / LookupError
        ("no_calendars" | "unknown_calendar"); nothing is stored unless every step worked."""
        now = now or datetime.now(timezone.utc)
        _home, found = self.dav.discover(apple_id, app_password)
        usable = self._usable(found)
        if not usable:
            raise LookupError("no_calendars")
        chosen = next((c for c in usable if c.id == calendar_id), None) if calendar_id else usable[0]
        if chosen is None:
            raise LookupError("unknown_calendar")
        self.dav.events(chosen.url, apple_id, app_password, now, now + timedelta(days=1))  # the calendar answers
        self._write_check(chosen.url, apple_id, app_password, tenant_id, now)              # ... and takes our events
        self.creds.save(tenant_id, {
            "apple_id": apple_id, "app_password": app_password, "calendar_url": chosen.url, "calendar_id": chosen.id,
            "calendar_name": chosen.name, "calendars": [{"id": c.id, "name": c.name, "url": c.url} for c in usable],
            "connected_at": now.isoformat()})
        self.clear_reconnect(tenant_id)
        return self.creds.public_status(tenant_id)

    def _write_check(self, calendar_url: str, apple_id: str, app_password: str, tenant_id: str, now: datetime) -> None:
        """Create and delete one clearly named test event, so a calendar we cannot write to is found when the owner
        connects, not at a caller's first booking. The event lies in the past (yesterday, 5 minutes, no alarm), so it
        blocks nothing and reminds nobody even if the delete were to fail. LookupError("calendar_read_only") when Apple
        refuses the write; any other failure is the usual CalendarError / CalendarAuthError. Nothing is stored before
        this passes."""
        uid = f"{ical.OUR_UID_PREFIX}check-{hashlib.sha256(f'{tenant_id}|{now.isoformat()}'.encode()).hexdigest()[:24]}"
        start = (now - timedelta(days=1)).replace(microsecond=0)
        body = ical.event_ics(uid, WRITE_CHECK_TITLE, WRITE_CHECK_NOTE, "", start, start + timedelta(minutes=5), now)
        try:
            self.dav.put(calendar_url, apple_id, app_password, uid, body)
        except CalendarAuthError as exc:
            if exc.status == 401:
                raise
            raise LookupError("calendar_read_only") from None
        self.dav.delete(calendar_url, apple_id, app_password, uid)

    def test(self, tenant_id: str, now: datetime | None = None) -> dict[str, Any]:
        """Re-check the stored connection: sign-in, the chosen calendar still there, and readable."""
        now = now or datetime.now(timezone.utc)
        rec = self._record(tenant_id)
        _home, found = self.dav.discover(rec["apple_id"], rec["app_password"])
        if not any(c.url == rec["calendar_url"] and c.writable for c in found):
            raise LookupError("unknown_calendar")
        objects = self.dav.events(rec["calendar_url"], rec["apple_id"], rec["app_password"], now, now + timedelta(days=7))
        self.clear_reconnect(tenant_id)
        return dict(self.creds.public_status(tenant_id), events_next_7_days=len(objects))

    def choose_calendar(self, tenant_id: str, calendar_id: str, now: datetime | None = None) -> dict[str, Any]:
        rec = self._record(tenant_id)
        return self.connect(tenant_id, rec["apple_id"], rec["app_password"], calendar_id, now)

    def disconnect(self, tenant_id: str) -> None:
        self.creds.delete(tenant_id)
        self.clear_reconnect(tenant_id)

    # --- provider hooks ----------------------------------------------------------------------------------------------
    def _record(self, tenant_id: str) -> dict[str, Any]:
        rec = self.creds.load(tenant_id)
        if rec is None:
            raise CalendarAuthError("apple calendar is not connected")
        return rec

    def _report(self, tenant_id: str, step: str, exc: CalendarError) -> None:
        """A failure on a connected account: one admin event every time, and the admin's alert e-mail the first time per
        tenant per day (never the customer's). Only the step, the HTTP status and the kind of error: no credentials, no
        calendar content, no text from Apple's answer."""
        status = getattr(exc, "status", None)
        info = {"provider": PROVIDER, "step": step, "status": status,
                "error": "auth" if isinstance(exc, CalendarAuthError) else "unexpected" if getattr(exc, "unexpected", False) else "upstream"}
        try:
            self.store.for_tenant(tenant_id).log_event("calendar.error", info)
            day = datetime.now(timezone.utc).date().isoformat()
            key = f"cal:{tenant_id}:apple_error_alert"
            # a refused sign-in or a calendar that is gone already has its own alert (flag_reconnect: the owner's e-mail with
            # the steps, and the admin's "Calendar disconnected"); everything else gets this admin-only one
            if not isinstance(exc, CalendarAuthError) and self.state.get(key) != day:
                self.state.put(key, day, tenant_id)
                if self.alert:
                    self.alert(tenant_id, {"type": "alert", "kind": ERROR_ALERT_KIND, "provider": PROVIDER, "step": step, "status": status,
                                           "summary": f"Apple Calendar {step} failed ({'HTTP ' + str(status) if status else 'no HTTP status'}, "
                                                      f"{info['error']}). Callers are asked for a message instead of being booked."})
        except Exception:  # noqa: BLE001 - reporting must never break the fallback to taking a message
            log.exception("apple calendar error report failed")

    def _safely(self, tenant_id: str, step: str, fn: Any) -> Any:
        """Run one step against Apple. Whatever goes wrong becomes a CalendarError (so the engine takes a message and
        never says "you're booked") and is reported to the admin."""
        try:
            return fn()
        except CalendarError as exc:
            if not (isinstance(exc, CalendarAuthError) and exc.status is None and "not connected" in str(exc)):
                self._report(tenant_id, step, exc)   # (a tenant that never connected is not a failure of a connection)
            raise
        except Exception as exc:  # noqa: BLE001 - an answer we did not foresee (parsing, a missing field)
            err = CalendarError(f"apple {step}: unexpected {type(exc).__name__}")
            err.unexpected = True  # type: ignore[attr-defined]
            self._report(tenant_id, step, err)
            raise err from None

    def _free_info(self, tenant_id, cfg: TenantConfig, start, end, now):
        def run():
            rec = self._record(tenant_id)
            objects = self.dav.events(rec["calendar_url"], rec["apple_id"], rec["app_password"], start, end)
            return FreeInfo(busy=ical.busy_intervals(objects, start, end, ZoneInfo(cfg.business.timezone)))
        return self._safely(tenant_id, "availability", run)

    def _create_event(self, tenant_id, cfg: TenantConfig, slot, details):
        return self._safely(tenant_id, "booking", lambda: self._create(tenant_id, cfg, slot, details))

    def _create(self, tenant_id, cfg: TenantConfig, slot, details):
        rec = self._record(tenant_id)
        summary, description = event_text(details, cfg)
        uid = booking_uid(tenant_id, slot["slot_id"], details)
        body = ical.event_ics(uid, summary, description, str(details.get("address") or ""),
                              datetime.fromisoformat(slot["start"]), datetime.fromisoformat(slot["end"]),
                              datetime.now(timezone.utc))
        self.dav.put(rec["calendar_url"], rec["apple_id"], rec["app_password"], uid, body)
        return uid

    def _delete_event(self, tenant_id, cfg: TenantConfig, event_id, reason):
        if not event_id.startswith(ical.OUR_UID_PREFIX):
            raise CalendarError("not an event the receptionist created")

        def run():
            rec = self._record(tenant_id)
            self.dav.delete(rec["calendar_url"], rec["apple_id"], rec["app_password"], event_id)
        self._safely(tenant_id, "cancel", run)
