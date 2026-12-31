"""Daily Twilio cost caps and the message-mode call cap (cost review 2026-11-29).

1. Twilio dollars per day, per tenant and for the whole runtime. The spend is the estimate the call log already keeps
   (`notify.calllog`: billable minutes x `calllog.rates()["voice_per_min"]`, plus outbound SMS segments), counted per
   tenant per local day (`cost:twilio:<tenant>:<YYYY-MM-DD>`) and, since 2026-11-29, for everyone per UTC day
   (`cost:twilio:global:<YYYY-MM-DD>`). When either cap is reached, new calls and texts get the existing message-only
   flow (`app.message_mode`, reason `twilio_budget`): the caller leaves name, number and reason, no Claude, no
   ConversationRelay. One admin alert per cap per day (`admin_budget`).
     TWILIO_DAILY_CAP_USD_TENANT  default 15  (about 190 streamed minutes a day; Business = 1,000 minutes a month)
     TWILIO_DAILY_CAP_USD_GLOBAL  default 75  (every tenant together)
     0 = that cap is off.
2. Message-mode calls answered per tenant per day (any reason: plan minutes used up, trial over, cancelled, past due,
   paused, the Twilio cap). Past the cap the call is rejected (busy, no Twilio minutes) and the admin gets one alert a
   day. MESSAGE_MODE_CALLS_PER_DAY default 40, 0 = off.
3. Spend alert (owner decision 2026-12-01, launch period): one admin e-mail per UTC day when everyone's estimated Twilio
   spend today passes TWILIO_DAILY_ALERT_USD (default 10; 0 = off). Nothing is switched off by it; the caps above do that.
   Checked by the cron POST /jobs/tick (every 10 minutes), so the e-mail comes at most one tick after the crossing.
4. Call admission (security review 2026-12-06). The minutes of a call are only known at Twilio's status callback, so a
   burst of simultaneous calls used to be invisible to the caps above until every call had ended. Now:
   - every AI-answered call reserves its worst case (RESERVE_MINUTES x the voice rate) in the tenant and global
     Twilio counters when it is admitted; the status callback takes the reservation back and the call log adds the
     real minutes (`admit_call` / `release_call`);
   - a tenant has at most MAX_CONCURRENT_CALLS_PER_TENANT (default 5, 0 = off) AI-answered calls at the same time;
     past it the call is rejected (busy, no Twilio minutes) and the admin gets one alert a day;
   - the public demo line (brand.json demo.phone_e164, or DEMO_LINE_E164) has its own, smaller caps: Twilio
     DEMO_LINE_TWILIO_CAP_USD a day (default 3) and DEMO_LINE_MAX_CONCURRENT_CALLS (default 2), so traffic on the
     advertised number cannot drain the shared pool.
   A call slot whose status callback never came is freed after ACTIVE_STALE.
A missing or unreadable state store never blocks a call (fail open): these caps limit cost, they must not silence a line.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger("rt.cost_caps")

DEFAULT_TENANT_USD = 15.0
DEFAULT_GLOBAL_USD = 75.0
DEFAULT_MM_CALLS = 40
DEFAULT_ALERT_USD = 10.0
DEFAULT_MAX_CONCURRENT = 5
DEFAULT_DEMO_TENANT_USD = 3.0
DEFAULT_DEMO_MAX_CONCURRENT = 2
REASON = "twilio_budget"
# Worst case of one AI-answered call: app.voice.MAX_CALL (6 minutes) + 1 minute of Twilio's whole-minute rounding
RESERVE_MINUTES = 7
ACTIVE_STALE = timedelta(minutes=20)
_ADMIT_LOCK = threading.Lock()


@dataclass(frozen=True)
class Caps:
    tenant_usd: float = DEFAULT_TENANT_USD
    global_usd: float = DEFAULT_GLOBAL_USD
    mm_calls_per_day: int = DEFAULT_MM_CALLS
    alert_usd: float = DEFAULT_ALERT_USD
    max_concurrent_calls: int = DEFAULT_MAX_CONCURRENT
    demo_number: str = ""
    demo_tenant_usd: float = DEFAULT_DEMO_TENANT_USD
    demo_max_concurrent_calls: int = DEFAULT_DEMO_MAX_CONCURRENT


def _num(v: Any, default: float, lo: float = 0.0, hi: float = 10_000.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return min(max(x, lo), hi)


def from_env(env: dict[str, str] | None = None, demo_number: str = "") -> Caps:
    """The caps from the environment. `demo_number` = the public demo line (brand.json demo.phone_e164, passed by
    app.settings); DEMO_LINE_E164 overrides it."""
    e = os.environ if env is None else env
    return Caps(tenant_usd=_num(e.get("TWILIO_DAILY_CAP_USD_TENANT", DEFAULT_TENANT_USD), DEFAULT_TENANT_USD),
                global_usd=_num(e.get("TWILIO_DAILY_CAP_USD_GLOBAL", DEFAULT_GLOBAL_USD), DEFAULT_GLOBAL_USD),
                mm_calls_per_day=int(_num(e.get("MESSAGE_MODE_CALLS_PER_DAY", DEFAULT_MM_CALLS), DEFAULT_MM_CALLS, 0, 100_000)),
                alert_usd=_num(e.get("TWILIO_DAILY_ALERT_USD", DEFAULT_ALERT_USD), DEFAULT_ALERT_USD),
                max_concurrent_calls=int(_num(e.get("MAX_CONCURRENT_CALLS_PER_TENANT", DEFAULT_MAX_CONCURRENT),
                                              DEFAULT_MAX_CONCURRENT, 0, 1000)),
                demo_number=str(e.get("DEMO_LINE_E164") or demo_number or "").strip(),
                demo_tenant_usd=_num(e.get("DEMO_LINE_TWILIO_CAP_USD", DEFAULT_DEMO_TENANT_USD), DEFAULT_DEMO_TENANT_USD),
                demo_max_concurrent_calls=int(_num(e.get("DEMO_LINE_MAX_CONCURRENT_CALLS", DEFAULT_DEMO_MAX_CONCURRENT),
                                                   DEFAULT_DEMO_MAX_CONCURRENT, 0, 1000)))


def of(settings: Any = None) -> Caps:
    """The caps from the runtime settings (app.settings.Settings), else from the environment."""
    c = getattr(settings, "cost_caps", None)
    return c if isinstance(c, Caps) else from_env()


def global_key(day: str) -> str:
    from .notify.calllog import twilio_global_key
    return twilio_global_key(day)


def utc_day(now: datetime) -> str:
    return now.astimezone(timezone.utc).date().isoformat()


def local_day(tenant: Any, now: datetime) -> str:
    return now.astimezone(ZoneInfo(tenant.config.business.timezone)).date().isoformat()


def is_demo_line(tenant: Any, caps: Caps) -> bool:
    return bool(caps.demo_number) and getattr(tenant, "twilio_number", None) == caps.demo_number


def tenant_cap_usd(tenant: Any, caps: Caps) -> float:
    """This tenant's daily Twilio cap: the demo line has its own, smaller one (0 = the regular tenant cap)."""
    if is_demo_line(tenant, caps) and caps.demo_tenant_usd > 0:
        return caps.demo_tenant_usd if caps.tenant_usd <= 0 else min(caps.demo_tenant_usd, caps.tenant_usd)
    return caps.tenant_usd


def max_concurrent(tenant: Any, caps: Caps) -> int:
    """AI-answered calls at the same time for this tenant (0 = no limit)."""
    if is_demo_line(tenant, caps) and caps.demo_max_concurrent_calls > 0:
        return caps.demo_max_concurrent_calls if caps.max_concurrent_calls <= 0 else \
            min(caps.demo_max_concurrent_calls, caps.max_concurrent_calls)
    return caps.max_concurrent_calls


def twilio_spent(state: Any, tenant: Any, now: datetime) -> tuple[float, float]:
    """(this tenant today in its time zone, everyone today UTC), in estimated Twilio USD."""
    from .notify.calllog import twilio_cost_key
    mine, everyone = twilio_cost_key(tenant.id, local_day(tenant, now)), global_key(utc_day(now))
    if not hasattr(state, "get_many"):
        return float(state.get(mine, 0) or 0), float(state.get(everyone, 0) or 0)
    have = state.get_many([mine, everyone])   # one request for both counters
    return float(have.get(mine, 0) or 0), float(have.get(everyone, 0) or 0)


def twilio_reason(state: Any, tenant: Any, now: datetime, caps: Caps) -> str:
    """'global' | 'tenant' | '' (under both caps, a cap is off, or the state cannot be read)."""
    if state is None:
        return ""
    try:
        t, g = twilio_spent(state, tenant, now)
    except Exception:  # noqa: BLE001 - a cost cap must never break a call
        log.warning("twilio cap: state not readable, not capping")
        return ""
    if caps.global_usd > 0 and g >= caps.global_usd:
        return "global"
    cap = tenant_cap_usd(tenant, caps)
    if cap > 0 and t >= cap:
        return "tenant"
    return ""


def cap_alert(state: Any, tenant: Any, which: str, now: datetime, caps: Caps) -> list[dict[str, Any]]:
    """The admin alert for a reached cap, once per cap per day ([] when already sent today)."""
    if which in ("tenant", "global"):
        day = local_day(tenant, now) if which == "tenant" else utc_day(now)
        flag = f"admin_twilio_cap:{which}:{tenant.id if which == 'tenant' else 'all'}:{day}"
        cap = tenant_cap_usd(tenant, caps) if which == "tenant" else caps.global_usd
        summary = (f"{which} Twilio daily cap reached (${cap:,.2f} estimated): new calls and texts get message mode "
                   "until tomorrow")
    elif which == "concurrent":
        day = local_day(tenant, now)
        flag = f"admin_concurrent_cap:{tenant.id}:{day}"
        summary = (f"concurrent call cap reached ({max_concurrent(tenant, caps)} calls at the same time): extra calls "
                   "were rejected (busy)")
    elif which == "mm_calls":
        day = local_day(tenant, now)
        flag = f"admin_mm_cap:{tenant.id}:{day}"
        summary = (f"message-mode call cap reached ({caps.mm_calls_per_day} calls today): more calls are rejected "
                   "(busy) until tomorrow")
    else:
        return []
    try:
        if state.get(flag):
            return []
        state.put(flag, True, tenant.id if which != "global" else None)
    except Exception:  # noqa: BLE001
        return []
    return [{"type": "alert", "kind": "admin_budget", "summary": summary, "tenant": tenant.slug}]


def mm_calls_key(tenant: Any, now: datetime) -> str:
    return f"mmcalls:{tenant.id}:{local_day(tenant, now)}"


def admit_message_call(state: Any, tenant: Any, now: datetime, caps: Caps) -> bool:
    """Count one answered message-mode call; False = over today's cap (reject it). Fail open on a state error."""
    if caps.mm_calls_per_day <= 0 or state is None:
        return True
    try:
        key = mm_calls_key(tenant, now)
        if float(state.get(key, 0) or 0) >= caps.mm_calls_per_day:
            return False
        state.incr(key, 1, tenant.id)
        return True
    except Exception:  # noqa: BLE001
        log.warning("message-mode call cap: state not writable, answering")
        return True


def spend_alert_due(state: Any, now: datetime, caps: Caps) -> float | None:
    """Everyone's estimated Twilio spend today (UTC) when it has passed caps.alert_usd and today's alert was not sent yet
    (the flag is set here, so the caller sends exactly one e-mail a day); None otherwise. Never raises."""
    if caps.alert_usd <= 0 or state is None:
        return None
    try:
        day = utc_day(now)
        spent = float(state.get(global_key(day), 0) or 0)
        flag = f"admin_twilio_spend_alert:{day}"
        if spent < caps.alert_usd or state.get(flag):
            return None
        state.put(flag, True, None)
        return spent
    except Exception:  # noqa: BLE001 - an alert must never break the tick
        log.warning("twilio spend alert: state not readable")
        return None


def spend_alert_text(spent: float, caps: Caps) -> str:
    caps_line = []
    if caps.tenant_usd > 0:
        caps_line.append(f"${caps.tenant_usd:,.2f} per client")
    if caps.global_usd > 0:
        caps_line.append(f"${caps.global_usd:,.2f} for everyone")
    return (f"Estimated Twilio spend today (UTC) is ${spent:,.2f}, past the alert level of ${caps.alert_usd:,.2f}. "
            "Nothing was switched off by this e-mail. "
            + (f"The daily caps that switch calls to message mode are {' and '.join(caps_line)}. " if caps_line else "The daily caps are off. ")
            + "Check today's calls in the admin.")


# --- call admission: concurrent calls + worst-case reservation (item 4 above) ----------------------------------------------
def active_key(tenant: Any) -> str:
    return f"activecalls:{tenant.id}"


def reservation_key(tenant: Any, call_sid: str) -> str:
    return f"cost:resv:{tenant.id}:{call_sid}"


def reserve_usd() -> float:
    """The worst-case Twilio estimate of one AI-answered call (RESERVE_MINUTES at the call log's voice rate)."""
    from .notify.calllog import rates
    return round(RESERVE_MINUTES * rates()["voice_per_min"], 4)


def _adjust(state: Any, key: str, delta: float, tenant_id: str | None) -> None:
    """Add `delta` to a cost counter atomically (StateStore.incr holds the store's lock, the same lock the call log's own
    increments take), rounded and never below 0. Errors reach the caller, which fails open."""
    state.incr(key, delta, tenant_id, floor=0.0)


def _adjust_both(state: Any, mine: str, everyone: str, delta: float, tenant_id: str) -> None:
    """`_adjust` for the tenant's counter and the global one: one read for both (StateStore.incr_many), same lock."""
    if hasattr(state, "incr_many"):
        state.incr_many([(mine, delta, tenant_id), (everyone, delta, None)], floor=0.0)
    else:
        _adjust(state, mine, delta, tenant_id)
        _adjust(state, everyone, delta, None)


def admit_call(state: Any, tenant: Any, call_sid: str, now: datetime, caps: Caps, usd: float | None = None) -> str:
    """Admit one AI-answered call: '' = admitted (its slot taken and its worst case reserved in the tenant and global
    Twilio counters), 'concurrent' = this tenant already has max_concurrent() calls in progress (reject it). A Twilio
    retry of the same call is admitted again without a second reservation. Fail open on a state error."""
    if state is None:
        return ""
    from .notify.calllog import twilio_cost_key
    usd = reserve_usd() if usd is None else usd
    try:
        with _ADMIT_LOCK:
            raw = state.get(active_key(tenant)) or {}
            active = {sid: t for sid, t in (raw.items() if isinstance(raw, dict) else [])
                      if now - datetime.fromisoformat(t) < ACTIVE_STALE}
            if call_sid in active:
                return ""
            cap = max_concurrent(tenant, caps)
            if cap > 0 and len(active) >= cap:
                if active != raw:
                    state.put(active_key(tenant), active, tenant.id)
                return "concurrent"
            active[call_sid] = now.isoformat()
            # absent=True: each key was read just above; a row that exists is updated by its id, only a key with no
            # row is inserted without reading it a second time
            state.put(active_key(tenant), active, tenant.id, absent=True)
            if usd > 0 and not state.get(reservation_key(tenant, call_sid)):
                tday, uday = local_day(tenant, now), utc_day(now)
                _adjust_both(state, twilio_cost_key(tenant.id, tday), global_key(uday), usd, tenant.id)
                state.put(reservation_key(tenant, call_sid), {"usd": usd, "tenant_day": tday, "utc_day": uday},
                          tenant.id, absent=True)
        return ""
    except Exception:  # noqa: BLE001 - a cost cap must never break a call
        log.warning("call admission: state not readable, answering")
        return ""


def release_call(state: Any, tenant: Any, call_sid: str) -> None:
    """The call ended (Twilio's terminal status callback): free its slot and take its reservation back (the call log
    adds the real minutes). Idempotent; never raises."""
    if state is None or not call_sid:
        return
    from .notify.calllog import twilio_cost_key
    try:
        with _ADMIT_LOCK:
            active = state.get(active_key(tenant)) or {}
            if isinstance(active, dict) and call_sid in active:
                active.pop(call_sid, None)
                state.put(active_key(tenant), active, tenant.id)
            r = state.get(reservation_key(tenant, call_sid))
            if isinstance(r, dict) and not r.get("released"):
                usd = float(r.get("usd") or 0)
                _adjust_both(state, twilio_cost_key(tenant.id, r["tenant_day"]), global_key(r["utc_day"]), -usd, tenant.id)
                state.put(reservation_key(tenant, call_sid), {**r, "released": True}, tenant.id)
    except Exception:  # noqa: BLE001
        log.warning("call release: state not writable")
