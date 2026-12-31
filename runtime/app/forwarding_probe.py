"""Call forwarding: the automatic check call ("probe") and the carrier lookup (2026-11-29).

Instead of asking the owner to call their business from another phone, WE call the business number from one fixed number
of ours (the probe number) and watch whether that call comes back to the customer's own Twilio number.

    POST /forwarding/probe    {"tenant_id", "probe_id", "mode": "missed"|"all", "business_phone", "silent"?}   admin token (Edge
                              Function `forwarding`); dials only if the tenant's number still equals business_phone
    POST /forwarding/lookup   {"tenant_id"}                                                   admin token
    POST /voice/probe/answer  Twilio: the check call was ANSWERED by something else (voicemail or a person)
    POST /voice/probe/status  Twilio: the check call ended (no-answer / busy / failed / completed / canceled)
    /voice/incoming           calls `intercept` first: a call from the probe number never reaches the receptionist

Proof = an inbound call to the tenant's number whose caller is the probe number, while that tenant's check call is still
ringing. Twilio's ForwardedFrom is recorded as a second proof when the carrier sends it; the result never depends on it.
A phone system that replaces the caller with the business line itself counts too, for the same ringing window.

Outcomes (written to the checklist item by the database, public.runtime_forwarding_result):
    forwarded            the call came back to us                     -> Connected
    answered_elsewhere   voicemail or a person picked up first
    no_answer            it rang out and never reached us
    busy                 the line was busy and the call did not reach us
    failed               the call could not be placed
    blocked_number       we refuse to dial this number (not a US local number)
    manual               no call was placed (dry mode): the portal falls back to the manual test

SAFETY
  * A call is placed ONLY when FORWARDING_PROBE_LIVE=1, FORWARDING_PROBE_NUMBER is a US number of ours, the runtime is in
    production mode and has Twilio REST credentials. Anything else = dry mode: nothing reaches Twilio and the result is
    `manual`. FORWARDING_PROBE_DRY=drive (simulator, tests) keeps a dry probe "ringing" so the webhooks can be driven by hand.
  * Only US local numbers are dialled: +1, an area code of a US state or DC (app.area_codes), a normal exchange. Never
    toll-free, premium (900 / 976), N11 (911, 411, ...), Canada, the Caribbean, or any other country.
  * Rate limit per tenant here as well as in the database: a gap between checks and a cap per hour and per day. Each placed
    check adds PROBE_USD_ESTIMATE to the runtime-wide Twilio estimate (app.cost_caps); once TWILIO_DAILY_CAP_USD_GLOBAL is
    reached, no check call is placed that day (the result is `manual`).
  * The inbound leg is rejected (busy) before any call row, conversation or usage is created: the probe never reaches the
    AI and never counts against the customer's minutes. A call from the probe number with no check running is rejected too.
  * A ringing check is never started by the system on its own: silent re-checks are only for "every call" accounts
    (their phone does not ring) and come from the database's own list (runtime_forwarding_due).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from twilio.twiml.voice_response import VoiceResponse

from . import voices
from .area_codes import state_for_area
from .runtime_ctx import who
from .settings import REPO_DIR, brand

log = logging.getLogger("rt.forwarding")
router = APIRouter()

TWILIO_API = "https://api.twilio.com"
LOOKUP_API = "https://lookups.twilio.com"
_ON = ("1", "true", "yes", "on")
_US = re.compile(r"^\+1([2-9]\d{2})([2-9]\d{2})\d{4}$")
SPECIAL_EXCHANGES = ("976", "950", "958", "959")
# One placed check at most: an outbound US minute (billed only when something answers; TimeLimit 20 s). Added to the
# runtime-wide Twilio estimate of app.cost_caps, so checks count against the daily Twilio cap and never against minutes.
PROBE_USD_ESTIMATE = 0.02
OUTCOMES = ("forwarded", "answered_elsewhere", "no_answer", "busy", "failed", "blocked_number", "manual")
DEFAULTS = {"probe": {"ring_seconds_missed": 40, "ring_seconds_all": 12, "window_seconds": 75, "min_gap_seconds": 20,
                      "max_per_hour": 10, "max_per_day": 10, "answering_machine_detection": False,
                      "announcement": "This is an automatic check from {product}. No action is needed. Goodbye."},
            "lookup": {"enabled": False, "cache_days": 30}}


def config() -> dict[str, Any]:
    """forwarding.json: the synced copy next to the app (tools/sync_config.py), then config/forwarding.json, then defaults."""
    for path in (Path(__file__).resolve().parent / "forwarding.json", REPO_DIR / "config" / "forwarding.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {k: {**DEFAULTS.get(k, {}), **(data.get(k) or {})} for k in set(DEFAULTS) | set(data) if not k.startswith("$")}
        except (OSError, ValueError):
            continue
    return {k: dict(v) for k, v in DEFAULTS.items()}


def e164(v: Any) -> str:
    """US number as +1XXXXXXXXXX from E.164 or 10 / 11 digits ("" when it is not one)."""
    raw = str(v or "").strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 10:
        digits = "1" + digits
    return "+" + digits if len(digits) == 11 and digits.startswith("1") and not (raw.startswith("+") and not raw.startswith("+1")) else ""


def dialable(number: str) -> tuple[bool, str]:
    """May the probe dial this number? Only a US local number: a state / DC area code and a normal exchange."""
    m = _US.match(number or "")
    if not m:
        return False, "not_us"
    area, exchange = m.group(1), m.group(2)
    if state_for_area(area) is None:   # toll-free, premium 900, Canada, the Caribbean, territories, unassigned
        return False, "area_not_us_local"
    if exchange[1:] == "11" or exchange in SPECIAL_EXCHANGES:   # N11 service codes, 976 premium, carrier access and test codes
        return False, "special_exchange"
    if exchange == "555" and number.endswith("1212"):   # directory assistance (billed per call)
        return False, "special_exchange"
    return True, ""


def probe_number(env: dict[str, str] | None = None) -> str:
    n = e164((os.environ if env is None else env).get("FORWARDING_PROBE_NUMBER"))
    return n if n and dialable(n)[0] else ""


class TwilioCalls:
    """Twilio REST: place and end a call. `transport` = httpx.MockTransport in tests."""

    def __init__(self, account_sid: str, auth_token: str, transport: httpx.BaseTransport | None = None, timeout: float = 10.0):
        if not account_sid or not auth_token:
            raise RuntimeError("TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN are needed to place the check call")
        self.sid = account_sid
        self.http = httpx.Client(base_url=TWILIO_API, auth=(account_sid, auth_token), timeout=timeout, transport=transport)

    def create(self, *, to: str, from_: str, answer_url: str, status_url: str, ring_s: int, amd: bool) -> str:
        data = {"To": to, "From": from_, "Url": answer_url, "Method": "POST", "StatusCallback": status_url,
                "StatusCallbackMethod": "POST", "StatusCallbackEvent": "completed", "Timeout": str(int(ring_s)),
                "TimeLimit": "20"}   # an answered check call can never run longer than 20 seconds
        if amd:
            data["MachineDetection"] = "Enable"
        r = self.http.post(f"/2010-04-01/Accounts/{self.sid}/Calls.json", data=data)
        if r.status_code >= 400:
            raise RuntimeError(f"twilio calls -> {r.status_code}")
        return str(r.json().get("sid") or "")

    def hangup(self, call_sid: str) -> None:
        self.http.post(f"/2010-04-01/Accounts/{self.sid}/Calls/{call_sid}.json", data={"Status": "completed"})


class Prober:
    def __init__(self, store: Any, state: Any, settings: Any, *, env: dict[str, str] | None = None, calls: Any = None,
                 lookup_transport: httpx.BaseTransport | None = None):
        self.store, self.state, self.settings = store, state, settings
        self.env = dict(os.environ if env is None else env)
        self.cfg = config()
        self._calls = calls
        self._lookup_transport = lookup_transport
        self._lock = threading.Lock()

    # --- switches -------------------------------------------------------------------------------------
    @property
    def number(self) -> str:
        return probe_number(self.env)

    def live(self) -> bool:
        return bool((self.env.get("FORWARDING_PROBE_LIVE") or "").strip().lower() in _ON and self.number
                    and not getattr(self.settings, "is_sim", False)
                    and (self._calls is not None or (getattr(self.settings, "twilio_account_sid", "") and getattr(self.settings, "twilio_auth_token", "")))
                    and getattr(self.settings, "public_base_url", ""))

    def drive(self) -> bool:
        """Dry mode that keeps the probe ringing so tests and the simulator can post the webhooks themselves."""
        return not self.live() and (self.env.get("FORWARDING_PROBE_DRY") or "").strip().lower() == "drive" and bool(self.number)

    def calls(self) -> Any:
        if self._calls is None:
            self._calls = TwilioCalls(self.settings.twilio_account_sid, self.settings.twilio_auth_token)
        return self._calls

    # --- state ----------------------------------------------------------------------------------------
    def _get(self, tenant_id: str) -> dict[str, Any] | None:
        return self.state.get(f"fwdprobe:{tenant_id}")

    def _put(self, rec: dict[str, Any]) -> None:
        self.state.put(f"fwdprobe:{rec['tenant_id']}", rec, rec["tenant_id"])

    def _ringing(self, rec: dict[str, Any] | None, now: datetime) -> bool:
        if not rec or rec.get("status") != "ringing":
            return False
        return now - datetime.fromisoformat(rec["started_at"]) <= timedelta(seconds=int(self.cfg["probe"]["window_seconds"]))

    def _allowed(self, tenant_id: str, now: datetime) -> bool:
        p, key = self.cfg["probe"], f"fwdprobe:rate:{tenant_id}"
        times = [t for t in (self.state.get(key) or []) if now - datetime.fromisoformat(t) < timedelta(hours=24)]
        hour = [t for t in times if now - datetime.fromisoformat(t) < timedelta(hours=1)]
        if times and now - datetime.fromisoformat(times[-1]) < timedelta(seconds=int(p["min_gap_seconds"])):
            return False
        if len(hour) >= int(p["max_per_hour"]) or len(times) >= int(p["max_per_day"]):
            return False
        self.state.put(key, times + [now.isoformat()], tenant_id)
        return True

    def _over_global_cap(self, now: datetime) -> bool:
        from . import cost_caps
        try:
            caps = cost_caps.of(self.settings)
            spent = float(self.state.get(cost_caps.global_key(cost_caps.utc_day(now)), 0) or 0)
        except Exception:  # noqa: BLE001 - the cap limits cost; an unreadable state does not block a check
            return False
        return caps.global_usd > 0 and spent >= caps.global_usd

    def _add_cost(self, now: datetime) -> None:
        from . import cost_caps
        try:
            self.state.incr(cost_caps.global_key(cost_caps.utc_day(now)), PROBE_USD_ESTIMATE)
        except Exception:  # noqa: BLE001
            log.warning("forwarding probe: cost estimate not recorded")

    def _result(self, rec: dict[str, Any], outcome: str, detail: dict[str, Any] | None = None) -> None:
        try:
            self.store.forwarding_result(rec["tenant_id"], rec["probe_id"], outcome, detail or {})
        except Exception:  # noqa: BLE001 - the answer to Twilio must not fail because the database did
            log.exception("forwarding result could not be saved (tenant %s)", rec["tenant_id"][:8])
        if outcome != "ringing":
            try:
                self.store.for_tenant(rec["tenant_id"]).log_event("forwarding.probe", {"outcome": outcome, "mode": rec.get("mode"),
                                                                                       "silent": bool(rec.get("silent")), **(detail or {})})
            except Exception:  # noqa: BLE001
                log.exception("forwarding probe event could not be logged")

    def _finish(self, rec: dict[str, Any], outcome: str, now: datetime, detail: dict[str, Any] | None = None) -> None:
        with self._lock:
            cur = self._get(rec["tenant_id"])
            if not cur or cur.get("probe_id") != rec["probe_id"] or cur.get("status") == "done":
                return   # one result per check
            cur.update(status="done", outcome=outcome, finished_at=now.isoformat())
            self._put(cur)
        self._result(cur, outcome, detail)

    # --- start ----------------------------------------------------------------------------------------
    def start(self, tenant_row: dict[str, Any], probe_id: str, mode: str, now: datetime, silent: bool = False,
              checked: str | None = None) -> dict[str, Any]:
        """Place the check call for this tenant. -> {"mode": "auto" | "manual" | "blocked" | "limited", ...} for the portal.
        `checked` = the business number the database verified for this check (forwarding_check_begin /
        runtime_forwarding_due): when given, nothing is dialled unless the tenant's number is still exactly that one (the
        owner may change it between the check and this call). The HTTP route and the silent re-checks always pass it."""
        tenant_id = str(tenant_row["id"])
        cfg = tenant_row.get("config") or {}
        business = e164(((cfg.get("business") or {}).get("main_phone")))
        own = e164(tenant_row.get("twilio_number"))
        mode = "all" if mode == "all" else "missed"
        rec = {"tenant_id": tenant_id, "probe_id": probe_id, "mode": mode, "silent": bool(silent), "business": business,
               "started_at": now.isoformat(), "status": "requested"}
        ok, why = dialable(business)
        if ok and checked is not None and business != e164(checked):
            ok, why = False, "number_changed"
        if not ok or not own or business == own or business == self.number:
            rec["status"] = "done"
            self._put(rec)
            self._result(rec, "blocked_number", {"reason": why or "own_number"})
            return {"mode": "blocked"}
        if not (self.live() or self.drive()):
            rec["status"] = "done"
            self._put(rec)
            self._result(rec, "manual", {"reason": "dry_run"})
            return {"mode": "manual"}
        cur = self._get(tenant_id)
        if self._ringing(cur, now) or not self._allowed(tenant_id, now):
            return {"mode": "limited"}
        if self.live() and self._over_global_cap(now):   # the runtime-wide daily Twilio cap: no new check calls today
            rec["status"] = "done"
            self._put(rec)
            self._result(rec, "manual", {"reason": "cost_cap"})
            return {"mode": "manual"}
        p = self.cfg["probe"]
        ring_s = int(p["ring_seconds_all"] if mode == "all" else p["ring_seconds_missed"])
        base = str(getattr(self.settings, "public_base_url", "") or "").rstrip("/")
        try:
            sid = ("CAdry" + re.sub(r"[^0-9a-f]", "", probe_id)[:27]) if not self.live() else self.calls().create(
                to=business, from_=self.number, answer_url=f"{base}/voice/probe/answer", status_url=f"{base}/voice/probe/status",
                ring_s=ring_s, amd=bool(p.get("answering_machine_detection")))
        except Exception as exc:  # noqa: BLE001 - Twilio down or refusing: a clear result, never an exception to the portal
            log.warning("forwarding probe could not be placed (tenant %s): %s", tenant_id[:8], type(exc).__name__)
            rec["status"] = "done"
            self._put(rec)
            self._result(rec, "failed", {"reason": "place_error"})
            return {"mode": "auto", "placed": False}
        if self.live():
            self._add_cost(now)
        rec.update(status="ringing", sid=sid, ring_s=ring_s)
        self._put(rec)
        self.state.put(f"fwdprobe:sid:{sid}", tenant_id, tenant_id)
        self._result(rec, "ringing", {"from": self.number})
        return {"mode": "auto", "placed": True, "from": self.number, "ring_seconds": ring_s, "silent_ring": mode == "all"}

    # --- the call comes back --------------------------------------------------------------------------
    def intercept(self, tenant: Any, form: Any, now: datetime) -> str | None:
        """TwiML when this inbound call belongs to a check (it is rejected, nothing else happens), else None."""
        caller, number = e164(form.get("From")), self.number
        from_probe = bool(number) and caller == number
        if tenant is None:
            return _reject() if from_probe else None
        rec = self._get(tenant.id)
        ringing = self._ringing(rec, now)
        business = (rec or {}).get("business") or ""
        fwd = e164(form.get("ForwardedFrom"))
        if from_probe or (ringing and business and caller == business):
            if ringing:
                self._finish(rec, "forwarded", now, {"proof": {"caller_id": from_probe, "business_caller_id": not from_probe,
                                                               "forwarded_from": (fwd == business) if fwd else None}})
                self._hangup(rec)
            else:
                log.info("call from the probe number with no check running (tenant %s): rejected", tenant.id[:8])
            return _reject()
        return None

    def _hangup(self, rec: dict[str, Any]) -> None:
        sid = str(rec.get("sid") or "")
        if not sid or sid.startswith("CAdry") or not self.live():
            return

        def run() -> None:
            try:
                self.calls().hangup(sid)
            except Exception:  # noqa: BLE001 - Timeout / TimeLimit end the call anyway
                log.info("check call could not be ended early")
        threading.Thread(target=run, daemon=True).start()

    def _by_sid(self, sid: str) -> dict[str, Any] | None:
        tenant_id = self.state.get(f"fwdprobe:sid:{sid}") if sid else None
        rec = self._get(tenant_id) if tenant_id else None
        return rec if rec and rec.get("sid") == sid else None

    def answered(self, form: Any, now: datetime) -> str:
        """The check call was answered: by voicemail or by a person, not by us. One short sentence, then hang up."""
        rec = self._by_sid(str(form.get("CallSid") or ""))
        if rec:
            by = str(form.get("AnsweredBy") or "")[:40]
            self._finish(rec, "answered_elsewhere", now, {"answered_by": by} if by else None)
        vr = VoiceResponse()
        product = _product()
        vr.say(str(self.cfg["probe"]["announcement"]).replace("{product}", product), voice=voices.LEGACY_DEFAULT)
        vr.hangup()
        return str(vr)

    def status(self, form: Any, now: datetime) -> None:
        rec = self._by_sid(str(form.get("CallSid") or ""))
        st = str(form.get("CallStatus") or "")
        if not rec or st not in ("completed", "busy", "no-answer", "failed", "canceled"):
            return
        # a result already recorded (forwarded / answered) stays; otherwise the way the call ended is the result
        outcome = {"busy": "busy", "failed": "failed", "completed": "answered_elsewhere"}.get(st, "no_answer")
        self._finish(rec, outcome, now, {"call_status": st})

    # --- silent re-checks ("every call" accounts) -----------------------------------------------------
    def run_due(self, now: datetime, limit: int = 5) -> dict[str, int]:
        rep = {"started": 0, "skipped": 0}
        if not self.live():
            return rep
        for row in self.store.forwarding_due(limit) or []:
            tenant = (self.store.select("tenants", id=row.get("tenant_id")) or [None])[0]
            if not tenant or row.get("mode") != "all":
                rep["skipped"] += 1
                continue
            out = self.start(tenant, str(row.get("probe_id")), "all", now, silent=True, checked=str(row.get("business_phone") or ""))
            rep["started" if out.get("placed") else "skipped"] += 1
        return rep

    def sweep(self, tenant_id: str, now: datetime) -> None:
        """A check whose status callback never arrived ends as `failed` once its window is over."""
        rec = self._get(tenant_id)
        if rec and rec.get("status") == "ringing" and not self._ringing(rec, now):
            self._finish(rec, "failed", now, {"reason": "no_callback"})

    # --- carrier lookup -------------------------------------------------------------------------------
    def lookup(self, tenant_row: dict[str, Any], now: datetime) -> dict[str, Any]:
        """Twilio Lookup, Line Type Intelligence, for the tenant's business number. Cached per number; off unless
        forwarding.json lookup.enabled is true and the runtime is in production with Twilio credentials."""
        cfg = tenant_row.get("config") or {}
        number = e164((cfg.get("business") or {}).get("main_phone"))
        if not number or not dialable(number)[0]:
            return {"ok": True, "found": False, "source": "not_us"}
        key = f"fwdlookup:{who(number)}"
        cached = self.state.get(key)
        days = int(self.cfg["lookup"].get("cache_days") or 30)
        if cached and now - datetime.fromisoformat(cached["at"]) < timedelta(days=days):
            return {"ok": True, "found": bool(cached.get("line_type")), "source": "cache", **{k: cached.get(k) for k in ("line_type", "carrier_name")}}
        live = (self.cfg["lookup"].get("enabled") is True and not getattr(self.settings, "is_sim", False)
                and (self._lookup_transport is not None or (getattr(self.settings, "twilio_account_sid", "") and getattr(self.settings, "twilio_auth_token", ""))))
        if not live:
            return {"ok": True, "found": False, "source": "off"}
        try:
            with httpx.Client(base_url=LOOKUP_API, auth=(getattr(self.settings, "twilio_account_sid", "") or "AC", getattr(self.settings, "twilio_auth_token", "") or "x"),
                              timeout=6.0, transport=self._lookup_transport) as http:
                r = http.get(f"/v2/PhoneNumbers/{number}", params={"Fields": "line_type_intelligence"})
            info = (r.json().get("line_type_intelligence") or {}) if r.status_code < 400 else {}
        except (httpx.HTTPError, ValueError):
            info = {}
        if not info or info.get("error_code"):
            return {"ok": True, "found": False, "source": "error"}
        out = {"line_type": str(info.get("type") or "")[:40], "carrier_name": str(info.get("carrier_name") or "")[:120]}
        self.state.put(key, {**out, "at": now.isoformat()}, str(tenant_row["id"]))
        return {"ok": True, "found": bool(out["line_type"]), "source": "lookup", **out}


def _reject() -> str:
    vr = VoiceResponse()
    vr.reject(reason="busy")
    return str(vr)


def _product() -> str:
    try:
        from . import plans
        return str((plans._load().get("subscription") or {}).get("product") or brand().get("name") or "your receptionist")
    except Exception:  # noqa: BLE001
        return str(brand().get("name") or "your receptionist")


def prober_for(rt: Any) -> Prober:
    """One Prober per runtime (tests may set `rt.prober` themselves)."""
    p = getattr(rt, "prober", None)
    if p is None:
        p = Prober(rt.store, rt.state, rt.settings)
        try:
            rt.prober = p
        except Exception:  # noqa: BLE001
            pass
    return p


def intercept(rt: Any, tenant: Any, form: Any) -> str | None:
    """Called first by /voice/incoming. Never raises: a problem here must not stop a real call from being answered."""
    try:
        return prober_for(rt).intercept(tenant, form, rt.now())
    except Exception:  # noqa: BLE001
        log.exception("forwarding intercept failed")
        return None


def tick(rt: Any) -> dict[str, int] | str:
    """Part of /jobs/tick: silent re-checks that are due."""
    try:
        return prober_for(rt).run_due(rt.now())
    except Exception:  # noqa: BLE001
        log.exception("forwarding tick failed")
        return "error"


# --- routes ---------------------------------------------------------------------------------------------
def _rt(request: Request) -> Any:
    return request.app.state.rt


async def _admin_body(request: Request) -> tuple[Any, dict[str, Any] | None, JSONResponse | None]:
    from .notify.routes import require_admin, services  # local import: avoids a cycle

    if (denied := require_admin(request)) is not None:
        return None, None, denied
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return None, None, JSONResponse({"error": "bad request"}, status_code=400)
    rows = services(request.app).store.select("tenants", id=str(body.get("tenant_id") or "")) if body.get("tenant_id") else []
    if not rows:
        return None, None, JSONResponse({"error": "unknown tenant"}, status_code=404)
    return rows[0], body, None


@router.post("/forwarding/probe")
async def forwarding_probe(request: Request):
    tenant, body, denied = await _admin_body(request)
    if denied is not None:
        return denied
    probe_id = str(body.get("probe_id") or "")
    if not re.fullmatch(r"[0-9a-f-]{36}", probe_id):
        return JSONResponse({"error": "bad probe id"}, status_code=400)
    rt = _rt(request)
    p = prober_for(rt)
    await run_in_threadpool(p.sweep, str(tenant["id"]), rt.now())
    # the number the database checked: required (a request without it dials nothing)
    checked = str(body.get("business_phone") or "")
    return await run_in_threadpool(p.start, tenant, probe_id, str(body.get("mode") or "missed"), rt.now(), bool(body.get("silent")),
                                   checked)


@router.post("/forwarding/lookup")
async def forwarding_lookup(request: Request):
    tenant, _body, denied = await _admin_body(request)
    if denied is not None:
        return denied
    rt = _rt(request)
    return await run_in_threadpool(prober_for(rt).lookup, tenant, rt.now())


@router.post("/voice/probe/answer")
async def probe_answer(request: Request) -> Response:
    rt = _rt(request)
    form = await request.form()
    return Response(await run_in_threadpool(prober_for(rt).answered, form, rt.now()), media_type="application/xml")


@router.post("/voice/probe/status")
async def probe_status(request: Request) -> Response:
    rt = _rt(request)
    form = await request.form()
    await run_in_threadpool(prober_for(rt).status, form, rt.now())
    return Response(status_code=204)
