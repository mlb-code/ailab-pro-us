"""Endpoints for connecting a tenant's Apple iCloud Calendar (portal calendar step). Apple has no OAuth for calendars,
so there is no redirect: the portal form posts the Apple Account e-mail and an app-specific password to the Supabase
Edge Function `calendar-apple`, which checks that the signed-in client owns the tenant and forwards the request here.

    POST /calendar/apple/connect      {"tenant_id", "apple_id", "app_password", "calendar_id"?}  test the sign-in, store it
    POST /calendar/apple/test         {"tenant_id"}                       re-check the stored connection
    POST /calendar/apple/calendar     {"tenant_id", "calendar_id"}        book into another calendar of the same account
    POST /calendar/apple/disconnect   {"tenant_id"}                       delete the stored sign-in
    POST /calendar/apple/status       {"tenant_id"}                       what is connected (no network call)

All are admin / portal-backend only (Authorization: Bearer RUNTIME_ADMIN_TOKEN). Answers are
`{"ok": true, "connected", "account": "a…@icloud.com", "calendar": {"id", "name"}, "calendars": [{"id", "name"}]}` or
`{"ok": false, "error": <code>}` with a code the portal turns into a sentence:
    bad_apple_id | bad_password_format | auth_failed | no_calendars | unknown_calendar | apple_unreachable |
    too_many_attempts | not_connected | calendar_read_only (the write check at connect failed)

Anything unexpected from Apple while connecting (a status or a document we do not know, a parse error) ends in one of
these codes and NOTHING is stored: `AppleCalendarProvider.connect` saves only after every step, the write check included.

The password is never logged, never echoed and never returned: answers carry a masked account only. Log lines hold the
tenant id prefix and the error code, nothing the owner typed.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from .. import crypto
from ..store import StoreError
from .apple import EMAIL_RX, AppleCalendarProvider, normalize_app_password
from .base import CalendarAuthError, CalendarError

log = logging.getLogger("rt.calendar.apple")
router = APIRouter()

ACTIONS = ("connect", "test", "calendar", "disconnect", "status")
MAX_FAILED = 5            # refused sign-ins per tenant ...
FAILED_WINDOW_S = 900     # ... per 15 minutes (repeated wrong passwords can lock an Apple Account)


def _fail(code: str) -> dict[str, Any]:
    return {"ok": False, "error": code}


def _attempts(state: Any, tenant_id: str, now: float) -> list[float]:
    return [t for t in (state.get(f"cal:{tenant_id}:apple_failed") or []) if now - float(t) < FAILED_WINDOW_S]


@router.post("/calendar/apple/{action}")
async def apple_calendar(action: str, request: Request):
    from ..notify.routes import require_admin, services  # local import: avoids a cycle

    if (denied := require_admin(request)) is not None:
        return denied
    if action not in ACTIONS:
        return JSONResponse({"error": "unknown action"}, status_code=404)
    if not services(request.app).calendar.apple_enabled:   # kill switch (brand.json apple_calendar.enabled): nothing is read or sent
        return JSONResponse({"error": "not_available"}, status_code=404)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "bad request"}, status_code=400)
    tenant_id = str(body.get("tenant_id") or "")
    svc = services(request.app)
    if not tenant_id or not svc.store.select("tenants", id=tenant_id):
        return JSONResponse({"error": "unknown tenant"}, status_code=404)
    if not svc.settings.cred_key:
        return JSONResponse({"error": "credential storage not configured"}, status_code=503)
    # the CalDAV calls block (up to a few requests of 10 s each): keep them off the event loop that serves live calls
    return await run_in_threadpool(_run, svc, action, tenant_id, body)


def _run(svc: Any, action: str, tenant_id: str, body: dict[str, Any]) -> Any:
    apple: AppleCalendarProvider = svc.calendar.apple
    events = svc.store.for_tenant(tenant_id)

    if action == "status":
        return {"ok": True, **apple.creds.public_status(tenant_id)}
    if action == "disconnect":
        try:
            apple.disconnect(tenant_id)
        except StoreError:   # the database refused: say so, never report "disconnected" while the sign-in is still stored
            log.error("apple calendar disconnect (tenant %s): the stored sign-in could not be deleted", tenant_id[:8])
            return JSONResponse({"error": "storage_unavailable"}, status_code=503)
        events.log_event("calendar.disconnected", {"provider": "apple"})
        return {"ok": True, "connected": False}

    now = time.time()
    try:
        if action == "connect":
            apple_id = str(body.get("apple_id") or "").strip().lower()
            if not EMAIL_RX.match(apple_id) or len(apple_id) > 320:
                return _fail("bad_apple_id")
            password = normalize_app_password(str(body.get("app_password") or ""))
            if password is None:   # not an app-specific password (maybe the real Apple password): never sent to Apple
                return _fail("bad_password_format")
            failed = _attempts(svc.state, tenant_id, now)
            if len(failed) >= MAX_FAILED:
                return _fail("too_many_attempts")
            try:
                out = apple.connect(tenant_id, apple_id, password, str(body.get("calendar_id") or "") or None)
            except CalendarAuthError:
                svc.state.put(f"cal:{tenant_id}:apple_failed", failed + [now], tenant_id)
                raise
            svc.state.put(f"cal:{tenant_id}:apple_failed", None, tenant_id)
            events.log_event("calendar.connected", {"provider": "apple"})
            return {"ok": True, **out}
        if action == "calendar":
            out = apple.choose_calendar(tenant_id, str(body.get("calendar_id") or ""))
            events.log_event("calendar.connected", {"provider": "apple", "calendar_changed": True})
            return {"ok": True, **out}
        return {"ok": True, **apple.test(tenant_id)}
    except crypto.CryptoError:
        return JSONResponse({"error": "credential storage not configured"}, status_code=503)
    except LookupError as exc:
        if not (exc.args and exc.args[0] in ("no_calendars", "unknown_calendar", "calendar_read_only")):
            # (KeyError / IndexError are LookupErrors too: a field missing from Apple's answer is not "no calendars")
            log.error("apple calendar %s (tenant %s): unexpected %s", action, tenant_id[:8], type(exc).__name__)
            return _fail("apple_unreachable")
        code = str(exc.args[0])
        log.info("apple calendar %s (tenant %s): %s", action, tenant_id[:8], code)
        return _fail(code)
    except CalendarAuthError as exc:
        code = "not_connected" if "not connected" in str(exc) else "auth_failed"
        log.info("apple calendar %s (tenant %s): %s", action, tenant_id[:8], code)
        return _fail(code)
    except CalendarError as exc:
        log.warning("apple calendar %s (tenant %s): unreachable (%s)", action, tenant_id[:8], str(exc)[:80])
        return _fail("apple_unreachable")
    except Exception as exc:  # noqa: BLE001 - an answer from Apple we did not foresee: a clear error, nothing stored, no detail
        log.error("apple calendar %s (tenant %s): unexpected %s", action, tenant_id[:8], type(exc).__name__)
        return _fail("apple_unreachable")
