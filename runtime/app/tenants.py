"""Tenant config (SPEC 6.6): pydantic model, JSON schema, readable validation errors.

`tenant_schema.json` is generated from `TenantConfig` so the two never drift:
    python -m app.tenants --write-schema      # regenerate
    python -m app.tenants --check-schema      # exit 1 on drift (also covered by tests)

Validation happens twice on purpose: the JSON schema (used by the admin JSON editor in B7)
and the pydantic model (used by the runtime, adds cross-field checks such as open < close).
"""
from __future__ import annotations

import json
import sys
from datetime import time
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SCHEMA_PATH = Path(__file__).resolve().parent / "tenant_schema.json"

E164 = Annotated[str, Field(pattern=r"^\+[1-9]\d{7,14}$", description="Phone number in E.164, e.g. +17135550100")]
HHMM = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="24h time HH:MM")]
ZIP = Annotated[str, Field(pattern=r"^\d{5}$")]
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _check_span(span: list[str] | tuple[str, str] | None, where: str) -> None:
    if span is None:
        return
    if time.fromisoformat(span[0]) >= time.fromisoformat(span[1]):
        raise ValueError(f"{where}: opening time {span[0]} must be before closing time {span[1]}")


class Business(_Strict):
    name: str = Field(min_length=1, max_length=120)
    # Optional name used only in outbound SMS (10DLC: reviewers expect the registered brand in every text). Voice and
    # e-mail keep `name`. Absent/null = SMS use `name` too. See `sms_business_name`.
    sms_display_name: str | None = Field(default=None, min_length=1, max_length=80,
                                         description="Name shown in outbound SMS instead of `name` (absent or null = `name`)")
    # Offered niches only. A stored config with a retired niche (health care, removed 2026-10-12: no HIPAA BAAs) fails
    # validation -> TenantConfigError -> safe mode (message + text-back, admin alert), never a crash.
    # "general" (2026-11-28) = any other business that needs a receptionist (salon, bookkeeper, photographer, insurance
    # agency...): a neutral script built from `trade` and the tenant's own settings, no trade wording. See brain.is_general.
    niche: Literal["home_services", "real_estate", "general"]
    trade: str = Field(default="", max_length=60,
                       description="The kind of business in a few words, e.g. 'HVAC', 'hair salon'; used in the prompt")
    timezone: str
    service_area_zips: list[ZIP] = Field(default_factory=list, max_length=500,
                                         description="Empty list = no ZIP restriction")
    # Cities, counties or neighborhoods the client typed in the setup checklist next to (or instead of) ZIP codes.
    # Used in the prompt only (no hard check: a place name cannot be matched reliably against what a caller says).
    service_area_places: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        default_factory=list, max_length=50, description="Cities / counties / neighborhoods served (prompt only)")
    main_phone: E164

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone {v!r} (use an IANA name like 'America/Chicago')") from None
        return v


class Voice(_Strict):
    # The owner's choice of receptionist voice: a key of voices.json (app.voices resolves it to the ElevenLabs id). None,
    # or a key the catalogue does not have = the default voice. Never a voice id: only lower-case keys are accepted.
    voice_key: str | None = Field(default=None, max_length=20, pattern=r"^[a-z]+$",
                                  description="Receptionist voice chosen by the owner (a key of voices.json); empty = the default voice")
    # A voice set by hand for one tenant (an Amazon Polly voice or an ElevenLabs id). The default value is not a choice:
    # with it the catalogue voice speaks, and this Polly voice only reads <Say> lines (app.voices).
    tts_voice: str = "Polly.Joanna-Neural"
    greeting: str = Field(default="", max_length=400, description="Empty = generated from business name")
    languages: list[Literal["en", "es"]] = Field(default_factory=lambda: ["en"], min_length=1)
    # ADD-ES: the Spanish voice (Amazon Polly neural or an ElevenLabs voice id) and an optional Spanish greeting. Used
    # only when "es" is in `languages`; the call notice is always added in Spanish too (`voice.greeting_es`).
    tts_voice_es: str = Field(default="Polly.Lupe-Neural", description="TTS voice for Spanish turns (ADD-ES)")
    greeting_es: str = Field(default="", max_length=400,
                             description="Spanish greeting spoken after the English one when ADD-ES is on (empty = generated)")
    # FirstRing plans (2026-11-25): the customer's own choice in the portal ("Answer in Spanish too" switched off). Kept
    # across plan changes: Pro/Business switch Spanish on unless this is true; Starter never has it (app.plans.apply).
    spanish_off: bool = Field(default=False, description="The customer switched Spanish off in the portal (remembered across plan changes)")

    @field_validator("languages")
    @classmethod
    def _english_first(cls, v: list[str]) -> list[str]:
        if "en" not in v:
            raise ValueError("'en' must always be enabled ('es' requires the ADD-ES add-on)")
        return v


class Hours(_Strict):
    mon: tuple[HHMM, HHMM] | None = None
    tue: tuple[HHMM, HHMM] | None = None
    wed: tuple[HHMM, HHMM] | None = None
    thu: tuple[HHMM, HHMM] | None = None
    fri: tuple[HHMM, HHMM] | None = None
    sat: tuple[HHMM, HHMM] | None = None
    sun: tuple[HHMM, HHMM] | None = None

    @model_validator(mode="after")
    def _spans(self) -> "Hours":
        for d in DAYS:
            _check_span(getattr(self, d), f"hours.{d}")
        return self


class AfterHours(_Strict):
    mode: Literal["book_next_day", "message_only", "emergency_dial"] = "book_next_day"


class Booking(_Strict):
    # "calendly" is accepted only so configs stored before 2026-11-29 still validate; it is no longer offered and,
    # with no Calendly client configured, behaves as "no calendar connected" (the assistant takes a message).
    provider: Literal["google", "apple", "calendly", "fake"] = Field(
        default="google", description="google = Google Calendar (OAuth); apple = Apple iCloud Calendar (CalDAV); "
                                      "calendly = retired, kept for stored configs")
    calendar_id: str = "primary"
    windows: list[tuple[HHMM, HHMM]] = Field(min_length=1, max_length=8)
    lead_time_hours: float = Field(default=2, ge=0, le=168)
    max_per_window: int = Field(default=3, ge=1, le=50)
    days_ahead: int = Field(default=7, ge=1, le=30)
    job_types: list[str] = Field(min_length=1, max_length=30)
    booking_link: str | None = Field(default=None, description="Public self-booking link used in text-back")
    # 2026-11-25: the client may choose "take messages only, no booking" in the setup checklist instead of connecting a
    # calendar. False = the assistant never offers times or books; every caller becomes a message for the team.
    enabled: bool = Field(default=True, description="False = take messages only, never book (no calendar connected)")
    # Appointment manager (2026-10-23), off until switched on per tenant: callers move or cancel a booking the assistant
    # made (only bookings made for the caller's own number), and a returning caller is greeted by name.
    self_service: bool = Field(default=False, description="Callers can move or cancel a booking the assistant made")
    recognize_callers: bool = Field(default=False, description="Greet a returning caller by name and mention their next "
                                    "booking (bookings and calls of the last 90 days only)")
    # General accounts only (business.niche == "general"; ignored for the other niches, which always visit the
    # customer): where an appointment takes place. It decides whether the caller is ever asked for a ZIP or an address.
    # "auto" = at the customer's place when a service area is configured (ZIP codes or places), otherwise at the business.
    # 2026-11-29, the owner's choice: "phone" = the business calls the customer at the booked time (the receptionist
    # confirms the number to call); "video" = a video call, the business sends the link. "remote" (phone or video, not
    # said which) is kept unchanged for the tenants that already have it.
    location_mode: Literal["auto", "customer_site", "business_site", "remote", "phone", "video"] = Field(
        default="auto", description="General accounts: where appointments happen. customer_site = the caller's address "
                                    "is asked; business_site / remote (phone or video) / phone (the business calls the "
                                    "customer) / video (the business sends a link) = never; auto = customer_site only "
                                    "when a service area is set")
    # 2026-11-29 (owner decision after the live test: a salon caller was offered "9 AM to 12 PM" for a haircut). A general
    # account whose appointments are at the business, by phone or by video (location_mode business_site / phone / video /
    # remote; see `exact_times`) is offered and booked an exact start time, not an arrival window: every `windows` entry,
    # clipped to the opening hours, is cut into appointments of this many minutes. Not used by any other account.
    slot_minutes: int = Field(default=30, ge=15, le=240, description="General accounts with appointments at the business, "
                              "by phone or by video: length of one appointment in minutes (exact start times are offered)")
    # How many appointments the business can take at the same time (two chairs, three advisers): the owner's setting. A
    # start time is offered while fewer than this many of OUR bookings overlap it. An event the owner put on the calendar
    # still blocks its time completely: we cannot know which chair or person it occupies. Exact-time accounts only.
    max_parallel: int = Field(default=1, ge=1, le=20, description="Exact-time accounts: how many appointments can run at the "
                              "same time (our bookings; the owner's own calendar events always block their time)")

    @model_validator(mode="after")
    def _windows(self) -> "Booking":
        for i, w in enumerate(self.windows):
            _check_span(w, f"booking.windows[{i}]")
        return self


class PriceItem(_Strict):
    name: str = Field(min_length=1, max_length=80)
    price_usd: float = Field(ge=0, le=100000)
    note: str = Field(default="", max_length=160)


class Pricing(_Strict):
    mode: Literal["none", "listed"] = "none"
    items: list[PriceItem] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def _listed_needs_items(self) -> "Pricing":
        if self.mode == "listed" and not self.items:
            raise ValueError("pricing.mode 'listed' needs at least one item in pricing.items")
        return self


class FaqItem(_Strict):
    q: str = Field(min_length=1, max_length=300)
    a: str = Field(min_length=1, max_length=600)


class Emergency(_Strict):
    # Optional: an empty list is a valid choice ("no urgent words"). Such a tenant has no urgent path of its own; the
    # built-in 911 line for danger to life (guard.LIFE_SAFETY) still runs for everyone. Matched on whole words
    # (guard.keyword_hit), not as substrings.
    keywords: list[str] = Field(default_factory=list, max_length=40)
    dial: E164 | None = None
    # When the 911 line is said (it can never be switched off). "words" = on fire / smoke / gas / sparks wording, as home
    # services and real estate always had. "present_danger" = only when the caller describes danger happening now (to
    # them or someone present), so "smoky eye makeup" or "we had a fire last month" at a salon or an insurance agency do
    # not trigger it. Absent / null = by account type: words for home_services and real_estate, present_danger for general.
    life_safety: Literal["words", "present_danger"] | None = Field(
        default=None, description="When the 911 line is said: words (fire / smoke / gas wording) or present_danger (only "
                                  "danger happening now). null = words for home_services and real_estate, present_danger "
                                  "for general. The 911 line itself cannot be switched off")


class Handoff(_Strict):
    mode: Literal["dial", "message"] = "message"
    number: E164 | None = None
    hours: Literal["business", "always"] = "business"

    @model_validator(mode="after")
    def _dial_needs_number(self) -> "Handoff":
        if self.mode == "dial" and not self.number:
            raise ValueError("handoff.mode 'dial' needs handoff.number")
        return self


DISPATCH_MAX_CONTACTS = 5
DISPATCH_MAX_LEGS = 3


class DispatchContact(_Strict):
    """A person on the client's own staff who can take urgent calls (ADD-DISPATCH)."""
    id: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,20}$")]
    name: str = Field(min_length=1, max_length=60)
    phone: E164
    role: Literal["tech", "manager"] = "tech"
    # When the client confirmed in the portal that this person agreed to receive on-call alerts (written opt-in,
    # also logged in sms_consent as consent_type 'staff_alerts'). None = no alerts (calls can still be transferred).
    alerts_opt_in_at: str | None = Field(default=None, max_length=40)


class DispatchShift(_Strict):
    """One row of the weekly on-call grid: on `day`, from `start` to `end` (local time; end <= start = runs past
    midnight into the next day), try `contacts` in this order."""
    day: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    start: HHMM
    end: HHMM
    contacts: list[Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,20}$")]] = Field(min_length=1, max_length=DISPATCH_MAX_CONTACTS)


class Dispatch(_Strict):
    """ADD-DISPATCH: warm transfer of urgent calls to the on-call technician, then alerts if nobody accepts."""
    enabled: bool = False
    daytime_too: bool = Field(default=False, description="Also for urgent calls while open (handoff.number first)")
    callback_minutes: int = Field(default=15, ge=5, le=120, description="Promised call-back window when nobody accepts")
    sms_alerts: bool = Field(default=False, description="Staff alerts by SMS (also needs DISPATCH_SMS_ALERTS=1); "
                                                        "otherwise alerts are voice calls")
    contacts: list[DispatchContact] = Field(default_factory=list, max_length=DISPATCH_MAX_CONTACTS)
    schedule: list[DispatchShift] = Field(default_factory=list, max_length=28)

    @model_validator(mode="after")
    def _refs(self) -> "Dispatch":
        ids = [c.id for c in self.contacts]
        if len(set(ids)) != len(ids):
            raise ValueError("dispatch.contacts: every contact needs a different id")
        phones = [c.phone for c in self.contacts]
        if len(set(phones)) != len(phones):
            raise ValueError("dispatch.contacts: the same phone number is listed twice")
        for i, s in enumerate(self.schedule):
            for ref in s.contacts:
                if ref not in ids:
                    raise ValueError(f"dispatch.schedule[{i}]: unknown contact {ref!r}")
        if self.enabled and not self.contacts:
            raise ValueError("dispatch.enabled needs at least one contact")
        return self


class Notify(_Strict):
    sms: list[E164] = Field(default_factory=list, max_length=5)
    email: list[Annotated[str, Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]] = Field(default_factory=list, max_length=5)
    daily_summary: HHMM | None = "19:00"

    @model_validator(mode="after")
    def _someone(self) -> "Notify":
        if not self.sms and not self.email:
            raise ValueError("notify needs at least one SMS number or email to send lead alerts to")
        return self


class Zapier(_Strict):
    webhook_url: Annotated[str, Field(pattern=r"^https://")] | None = None
    events: list[Literal["lead.created", "booking.created", "call.completed", "booking.rescheduled",
                         "booking.cancelled"]] = Field(
        default_factory=lambda: ["lead.created", "booking.created"])


# Profession rules the receptionist enforces on calls (2026-11-28), chosen per tenant in `guard.rules`. Each id is one
# entry of guard.PROFESSION_RULES: a short hard rule in the prompt plus a check on every reply before the caller hears
# it. Real-estate accounts always run "fair_housing" (their own wording, unchanged); listing it there changes nothing.
ProfessionRule = Literal["fair_housing", "lending", "insurance", "tax_financial", "legal"]
PROFESSION_RULE_IDS = ("fair_housing", "lending", "insurance", "tax_financial", "legal")


class Guard(_Strict):
    daily_budget_usd: float = Field(default=3, gt=0, le=100)
    blocklist: list[E164] = Field(default_factory=list, max_length=1000)
    max_replies_10min: int = Field(default=8, ge=1, le=100)
    max_replies_day: int = Field(default=30, ge=1, le=500)
    rules: list[ProfessionRule] = Field(
        default_factory=list, max_length=8,
        description="Profession rules enforced on calls: fair_housing (rentals, property management), lending (no rates, "
                    "APR or approvals), insurance (no coverage, binding or claim outcomes), tax_financial (no tax or "
                    "financial advice), legal (law-firm intake: facts only, no legal advice; injury details are kept; "
                    "set by an admin). Empty = the general rules only")

    @field_validator("rules")
    @classmethod
    def _unique_rules(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("guard.rules: each rule at most once")
        return v


# --- real-estate niche (Lead Assistant) ------------------------------------------------------------------------
# The screening questions the assistant asks, in the order the agent wants them. Every item is a question the brain may
# ask; nothing here is a protected class (fair housing: never race, color, religion, national origin, sex, familial
# status, disability; the brain is told so and `guard.check_reply` blocks steering language).
# 2026-11-27 (legal review): "motivation" (why a seller is moving) is retired (the answer invites protected
# characteristics). It stays a valid value in the schema so a config saved before still validates (the JSON schema runs
# first, in the runtime, the portal and update_tenant_settings), but it is dropped on load (RealEstate._drop_retired), so
# it is never asked, offered in the portal or saved.
SCREENING_QUESTIONS = ("intent", "area", "timeline", "price_range", "pre_approval", "property_address", "has_agent")
RETIRED_SCREENING = ("motivation",)
ScreeningQ = Literal["intent", "area", "timeline", "price_range", "pre_approval", "property_address", "motivation",
                     "has_agent"]
LeadIntent = Literal["buyer", "seller", "renter"]


class FollowUpBoss(_Strict):
    """Direct Follow Up Boss "Events" API (optional; the Zapier webhook works without it). The API key is stored
    encrypted like calendar tokens (credential provider `follow_up_boss`), never in this config."""
    enabled: bool = False
    source: str = Field(default="", max_length=60, description="Lead source shown in Follow Up Boss (empty = our brand name)")
    assigned_to: str = Field(default="", max_length=120, description="Optional agent e-mail or name to assign the lead to")


class RealEstate(_Strict):
    """Niche settings used only when business.niche == "real_estate"."""
    agent_name: str = Field(default="", max_length=80, description="The agent the assistant works for ('Jenna Harper'); empty = the brokerage only")
    screening: list[ScreeningQ] = Field(default_factory=lambda: list(SCREENING_QUESTIONS), max_length=8,
                                        description="Screening questions in the order to ask them (subset allowed)")
    renters: bool = Field(default=False, description="Also screen renters as leads (otherwise a renter gets a message to the team)")
    meetings: dict[LeadIntent | Literal["showing"], str] = Field(
        default_factory=dict, description="Meeting type (one of booking.job_types) per lead intent; empty = matched by name")
    follow_up_boss: FollowUpBoss = Field(default_factory=FollowUpBoss)

    @field_validator("screening", mode="before")
    @classmethod
    def _drop_retired(cls, v: Any) -> Any:
        return [q for q in v if q not in RETIRED_SCREENING] if isinstance(v, list) else v

    @field_validator("screening")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("real_estate.screening: each question at most once")
        return v


# --- ADD-CHAT: chat box on the client's own website ----------------------------------------------------------------
class Webchat(_Strict):
    enabled: bool = False
    allowed_origins: list[Annotated[str, Field(pattern=r"^https://[A-Za-z0-9.-]+(:\d{2,5})?$")]] = Field(
        default_factory=list, max_length=10, description="Exact https origins of the client's website(s) that may embed the chat")
    title: str = Field(default="", max_length=60, description="Header of the chat box (empty = business name)")
    max_messages_per_session: int = Field(default=30, ge=5, le=100)


# --- ADD-CRM: direct CRM links (credentials stored encrypted, never here) -------------------------------------------
class CrmLink(_Strict):
    enabled: bool = False
    events: list[Literal["lead.created", "booking.created"]] = Field(default_factory=lambda: ["lead.created", "booking.created"])


class Crm(_Strict):
    hubspot: CrmLink = Field(default_factory=CrmLink)
    jobber: CrmLink = Field(default_factory=CrmLink)


# --- ADD-REV: post-job review request (shipped DISABLED; see app.reviews) ------------------------------------------
class ReviewRequests(_Strict):
    enabled: bool = Field(default=False, description="Off until the 10DLC campaign covers review requests and the client confirmed consent wording")
    google_review_url: Annotated[str, Field(pattern=r"^https://")] | None = None
    delay_hours: float = Field(default=2, ge=0, le=72, description="Hours after 'job completed' before the one review text")


# --- FirstRing monthly plans (2026-11-25): written by the database from public.subscriptions, never by the client --------
class Plan(_Strict):
    """`config.plan` of a subscription tenant. Numbers (included minutes, trial cap, features) are NOT stored here:
    app.plans reads them from the price book by `code`."""
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{1,40}$")]
    status: Literal["trialing", "active", "past_due", "paused", "canceled"] = "active"
    trial_ends_at: str | None = Field(default=None, max_length=40)
    period_start: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}(T\d{4})?$")] | None = Field(
        default=None, description="Start of the current billing (or trial) period; usage is metered per period")
    period_end: str | None = Field(default=None, max_length=40)
    service: Literal["full", "message_only"] = Field(
        default="full", description="message_only = the line answers with a short message flow (no AI minutes)")
    service_reason: Literal["", "trial_ended", "canceled", "past_due", "paused"] = ""


class TenantConfig(_Strict):
    """`tenants.config` jsonb. Field names follow SPEC 6.6."""
    business: Business
    voice: Voice = Field(default_factory=Voice)
    hours: Hours
    after_hours: AfterHours = Field(default_factory=AfterHours)
    booking: Booking
    pricing: Pricing = Field(default_factory=Pricing)
    faq: list[FaqItem] = Field(default_factory=list, max_length=25)
    emergency: Emergency = Field(default_factory=Emergency)
    handoff: Handoff = Field(default_factory=Handoff)
    dispatch: Dispatch = Field(default_factory=Dispatch)
    notify: Notify
    zapier: Zapier = Field(default_factory=Zapier)
    guard: Guard = Field(default_factory=Guard)
    paused: bool = False
    real_estate: RealEstate = Field(default_factory=RealEstate)
    webchat: Webchat = Field(default_factory=Webchat)
    crm: Crm = Field(default_factory=Crm)
    review_requests: ReviewRequests = Field(default_factory=ReviewRequests)
    plan: Plan | None = Field(default=None, description="FirstRing monthly plan (set by the database; absent = quote client)")

    @model_validator(mode="after")
    def _meetings_are_job_types(self) -> "TenantConfig":
        bad = [f"{k}={v!r}" for k, v in self.real_estate.meetings.items() if v not in self.booking.job_types]
        if bad:
            raise ValueError(f"real_estate.meetings: not in booking.job_types: {', '.join(bad)}")
        return self


class TenantRecord(BaseModel):
    """A `tenants` row as the runtime sees it (other row columns such as created_at are ignored)."""
    model_config = ConfigDict(extra="ignore", frozen=True)
    id: str
    slug: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
    status: Literal["sandbox", "live", "paused"] = "sandbox"
    twilio_number: E164 | None = None
    client_id: str | None = None
    config: TenantConfig

    @property
    def active(self) -> bool:
        return self.status != "paused" and not self.config.paused


def visits_customer(cfg: "TenantConfig") -> bool:
    """Whether appointments happen at the customer's place, i.e. whether a ZIP / service address is ever asked for and
    the service area is enforced. Home services and real estate: always (unchanged). General accounts:
    `booking.location_mode`, with "auto" = only when a service area (ZIP codes or places) is configured."""
    b = cfg.business
    if b.niche != "general":
        return True
    mode = cfg.booking.location_mode
    if mode == "auto":
        return bool(b.service_area_zips or b.service_area_places)
    return mode == "customer_site"


def meeting_kind(cfg: "TenantConfig") -> Literal["phone", "video"] | None:
    """A general account whose appointments are a phone call ("phone": the business calls the customer at the booked
    time) or a video call ("video": the business sends the link); None for every other account and mode (the legacy
    "remote" = phone or video, not said which, keeps its behaviour)."""
    if cfg.business.niche != "general":
        return None
    mode = cfg.booking.location_mode
    return mode if mode in ("phone", "video") else None


EXACT_TIME_MODES = ("business_site", "phone", "video", "remote")


def exact_times(cfg: "TenantConfig") -> bool:
    """Whether callers are offered an exact start time ("Wednesday at 10 AM") instead of an arrival window: a general
    account whose appointments happen at the business, by phone or by video (the owner chose it in `location_mode`).
    Arrival windows stay for trades and real estate, for `customer_site` (someone drives to the customer) and for `auto`
    (nothing chosen: exactly as before)."""
    return cfg.business.niche == "general" and cfg.booking.location_mode in EXACT_TIME_MODES


def sms_business_name(tenant: "TenantRecord | TenantConfig") -> str:
    """The business name every outbound SMS template uses: `business.sms_display_name` when set, else `business.name`."""
    b = (tenant.config if isinstance(tenant, TenantRecord) else tenant).business
    return (b.sms_display_name or "").strip() or b.name


class TenantConfigError(ValueError):
    """Invalid tenant config. `str(err)` is a readable, multi-line list of problems."""

    def __init__(self, problems: list[str], slug: str | None = None):
        self.problems = problems
        head = f"Invalid tenant config{f' for {slug!r}' if slug else ''} ({len(problems)} problem(s)):"
        super().__init__("\n".join([head, *[f"  - {p}" for p in problems]]))


def _loc(parts: Any) -> str:
    out = ""
    for p in parts:
        out += f"[{p}]" if isinstance(p, int) else (f".{p}" if out else str(p))
    return out or "(root)"


def json_schema() -> dict[str, Any]:
    schema = TenantConfig.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://ailab.pro/schemas/tenant-config.json"
    return schema


def _file_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_config(data: Any, slug: str | None = None) -> TenantConfig:
    """Validate against the JSON schema and the pydantic model; raise TenantConfigError."""
    problems: list[str] = []
    if not isinstance(data, dict):
        raise TenantConfigError(["config must be a JSON object"], slug)
    validator = jsonschema.Draft202012Validator(_file_schema())
    for err in sorted(validator.iter_errors(data), key=lambda e: list(map(str, e.absolute_path))):
        problems.append(f"{_loc(err.absolute_path)}: {err.message}")
    try:
        cfg = TenantConfig.model_validate(data)
    except ValidationError as exc:
        for e in exc.errors():
            msg = e["msg"].removeprefix("Value error, ")
            line = f"{_loc(e['loc'])}: {msg}"
            if line not in problems:
                problems.append(line)
        cfg = None
    if problems or cfg is None:
        raise TenantConfigError(problems, slug)
    if cfg.plan is not None:  # FirstRing plan: the plan's features (price book) win over the stored switches
        from .plans import apply
        cfg = apply(cfg)
    return cfg


def load_record(data: dict[str, Any]) -> TenantRecord:
    """Build a TenantRecord from a stored row; config errors are reported readably."""
    slug = data.get("slug") if isinstance(data, dict) else None
    cfg = validate_config((data or {}).get("config"), slug)
    try:
        return TenantRecord.model_validate({**data, "config": cfg})
    except ValidationError as exc:
        raise TenantConfigError([f"{_loc(e['loc'])}: {e['msg']}" for e in exc.errors()], slug) from None


def load_file(path: str | Path) -> TenantRecord:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as exc:
        raise TenantConfigError([f"{path}: not valid JSON ({exc})"]) from None
    return load_record(data)


def _main(argv: list[str]) -> int:
    if argv[:1] == ["--write-schema"]:
        SCHEMA_PATH.write_text(json.dumps(json_schema(), indent=2) + "\n", encoding="utf-8")
        print(f"wrote {SCHEMA_PATH}")
        return 0
    if argv[:1] == ["--check-schema"]:
        ok = _file_schema() == json_schema()
        print("tenant_schema.json is up to date" if ok else "tenant_schema.json drifted: run --write-schema")
        return 0 if ok else 1
    print("usage: python -m app.tenants --write-schema | --check-schema")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
