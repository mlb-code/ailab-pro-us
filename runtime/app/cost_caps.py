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
A missing or unreadable state store never blocks a call (fail open): these caps limit cost, they must not silence a line.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger("rt.cost_caps")

DEFAULT_TENANT_USD = 15.0
DEFAULT_GLOBAL_USD = 75.0
DEFAULT_MM_CALLS = 40
REASON = "twilio_budget"


@dataclass(frozen=True)
class Caps:
    tenant_usd: float = DEFAULT_TENANT_USD
    global_usd: float = DEFAULT_GLOBAL_USD
    mm_calls_per_day: int = DEFAULT_MM_CALLS


def _num(v: Any, default: float, lo: float = 0.0, hi: float = 10_000.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return min(max(x, lo), hi)


def from_env(env: dict[str, str] | None = None) -> Caps:
    e = os.environ if env is None else env
    return Caps(tenant_usd=_num(e.get("TWILIO_DAILY_CAP_USD_TENANT", DEFAULT_TENANT_USD), DEFAULT_TENANT_USD),
                global_usd=_num(e.get("TWILIO_DAILY_CAP_USD_GLOBAL", DEFAULT_GLOBAL_USD), DEFAULT_GLOBAL_USD),
                mm_calls_per_day=int(_num(e.get("MESSAGE_MODE_CALLS_PER_DAY", DEFAULT_MM_CALLS), DEFAULT_MM_CALLS, 0, 100_000)))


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


def twilio_spent(state: Any, tenant: Any, now: datetime) -> tuple[float, float]:
    """(this tenant today in its time zone, everyone today UTC), in estimated Twilio USD."""
    from .notify.calllog import twilio_cost_key
    t = float(state.get(twilio_cost_key(tenant.id, local_day(tenant, now)), 0) or 0)
    g = float(state.get(global_key(utc_day(now)), 0) or 0)
    return t, g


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
    if caps.tenant_usd > 0 and t >= caps.tenant_usd:
        return "tenant"
    return ""


def cap_alert(state: Any, tenant: Any, which: str, now: datetime, caps: Caps) -> list[dict[str, Any]]:
    """The admin alert for a reached cap, once per cap per day ([] when already sent today)."""
    if which in ("tenant", "global"):
        day = local_day(tenant, now) if which == "tenant" else utc_day(now)
        flag = f"admin_twilio_cap:{which}:{tenant.id if which == 'tenant' else 'all'}:{day}"
        cap = caps.tenant_usd if which == "tenant" else caps.global_usd
        summary = (f"{which} Twilio daily cap reached (${cap:,.2f} estimated): new calls and texts get message mode "
                   "until tomorrow")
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
