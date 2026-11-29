"""The owner chooses the meeting type (2026-11-29): booking.location_mode "phone" and "video" for a general account.

phone = the business calls the customer at the booked time: no ZIP or address is asked, the receptionist reads back the
number it will be called on (the caller's own, or another one they give), the booking, the calendar event and the owner's
alert say "Phone call" with that number, and the confirmation says the business will call. video = no address either; the
business sends the link (we never create one). The legacy value "remote" (phone or video, not said which) and every other
mode keep their prompts and tools byte for byte (test_general_account.py pins the two older account types; the recorded
scenarios 72-73 and 80 pin "remote"). Scenarios 85-87 run the same flows end to end.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import brain, golive
from app.calendar import event_text
from app.conversation import Engine
from app.llm import LLMClient
from app.notify import templates as T
from app.notify.core import lead_from
from app.store import JsonStore
from app.tenants import SCHEMA_PATH, TenantConfigError, load_record, meeting_kind, visits_customer
from sim import harness
from sim.fake_calendar import FakeCalendar

MON_10 = datetime(2026, 10, 12, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
LOCATION_WORDS = re.compile(r"\bzip\b|\baddress\b", re.I)


def raw(slug: str, **patch) -> dict:
    r = json.loads(harness.tenant_path(slug).read_text())
    for path, value in patch.items():
        node = r["config"]
        *head, last = path.split("__")
        for k in head:
            node = node.setdefault(k, {})
        node[last] = value
    return r


def cfg_of(slug: str, **patch):
    return load_record(raw(slug, **patch)).config


def engine(tmp_path, slug: str, **patch):
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(raw(slug, **patch)))
    return Engine(store, LLMClient(settings, mode="mock"), FakeCalendar(), settings), tenant


def last_event(eng, t) -> dict:
    """The newest calendar event as the real providers write it (title, description, location; calendar.base.event_text)."""
    details = eng.calendar.events(t.id)[-1]["details"]
    summary, description = event_text(details, t.config)
    return {"summary": summary, "description": description, "location": details.get("address")}


def executor(eng, t, c, channel="voice"):
    return lambda name, args: eng._execute(t, eng.store.for_tenant(t.id), c, channel, MON_10, "open", [], name, args)


# --- config --------------------------------------------------------------------------------------------------------------

def test_phone_and_video_are_meeting_types_and_remote_is_kept():
    enum = json.loads(SCHEMA_PATH.read_text())["$defs"]["Booking"]["properties"]["location_mode"]["enum"]
    assert enum == ["auto", "customer_site", "business_site", "remote", "phone", "video"]
    assert meeting_kind(cfg_of("demo-coach")) == "phone" and meeting_kind(cfg_of("demo-tutor")) == "video"
    for slug, mode in (("demo-bookkeeper", "remote"), ("demo-salon", "business_site"), ("demo-groomer", "customer_site")):
        assert meeting_kind(cfg_of(slug, booking__location_mode=mode)) is None
    # trades and real estate always visit: the field means nothing there
    assert meeting_kind(cfg_of("demo-hvac", booking__location_mode="phone")) is None
    assert visits_customer(cfg_of("demo-hvac", booking__location_mode="phone"))
    assert not visits_customer(cfg_of("demo-coach")) and not visits_customer(cfg_of("demo-tutor"))
    with pytest.raises(TenantConfigError):
        cfg_of("demo-coach", booking__location_mode="zoom")


# --- what the model reads ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_phone_prompt_confirms_the_number_and_never_asks_for_a_location(channel):
    cfg = cfg_of("demo-coach")
    p = brain.system_prompt(cfg, channel)
    assert "Appointments are phone calls: Summit Business Coaching calls the customer at the booked time." in p
    assert "will call them at that number at the booked time" in p
    if channel == "chat":
        assert "get their name and the mobile number Summit Business Coaching should call" in p
    else:
        assert "read back the customer's number from the context and ask if it is the best one" in p
    assert "Never ask the caller for a ZIP code or an address." in p
    props = {t["name"]: t["input_schema"]["properties"] for t in brain.tools(cfg, channel)}
    assert "zip" not in props["get_availability"] and "address" not in props["book_slot"]
    assert "for the business to call" in props["book_slot"]["phone"]["description"] or channel == "chat"


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_video_prompt_says_the_business_sends_the_link(channel):
    p = brain.system_prompt(cfg_of("demo-tutor"), channel)
    assert "Appointments are video calls: Bright Path Tutoring sends the customer the link before the booked time." in p
    # owner decision 2026-11-29: the e-mail address the link goes to is asked and read back; a caller may decline
    assert ("ask for the e-mail address Bright Path Tutoring should send the video call link to and read it back to check it "
            "(if they prefer not to give one, go on without it)") in p
    assert "say Bright Path Tutoring will send the video call link (to that e-mail address, if they gave one) before the appointment" in p
    assert "should call" not in p and not LOCATION_WORDS.search(p.replace("Never ask the caller for a ZIP code or an address.", "")
                                                                .replace("e-mail address", "e-mail").replace("name, address, email", "")
                                                                .replace("(no name, no address)", ""))
    book = next(t for t in brain.tools(cfg_of("demo-tutor"), channel) if t["name"] == "book_slot")
    assert "email" in book["input_schema"]["properties"] and "email" in book["input_schema"]["required"]
    assert "email" not in json.dumps(next(t for t in brain.tools(cfg_of("demo-coach"), channel) if t["name"] == "book_slot"))


@pytest.mark.parametrize("mode", ["remote", "business_site", "customer_site", "auto"])
def test_the_other_modes_read_exactly_as_before(mode):
    """The phone / video wording appears only for those two modes; every other mode keeps its prompt and tools."""
    base = cfg_of("demo-coach", booking__location_mode=mode)
    for channel in ("voice", "sms", "chat"):
        p = brain.system_prompt(base, channel)
        assert "phone calls:" not in p and "video calls:" not in p and "read back" not in p and "should call" not in p
        tools = json.dumps(brain.tools(base, channel))
        assert "for the business to call" not in tools and "should call for the appointment" not in tools


def test_the_callers_number_is_in_the_context_only_for_phone_appointments(tmp_path):
    eng, t = engine(tmp_path, "demo-coach")
    c = eng.convo(t, "voice", harness.CALLER, "c1")
    ctx = eng._user_content(t, "voice", "hi", MON_10, "open", c)[0]["text"]
    assert "The customer's phone number is already known: (713) 555-0123." in ctx
    chat = eng._user_content(t, "chat", "hi", MON_10, "open", eng.convo(t, "chat", "web:abc", "c2"))[0]["text"]
    assert "The visitor's phone number is not known." in chat
    eng2, t2 = engine(tmp_path / "b", "demo-tutor")
    ctx2 = eng2._user_content(t2, "voice", "hi", MON_10, "open", eng2.convo(t2, "voice", harness.CALLER, "c3"))[0]["text"]
    assert ctx2.endswith("The customer's phone number is already known.")


# --- the tool executor -------------------------------------------------------------------------------------------------------

def test_phone_booking_keeps_the_callers_number_as_the_number_to_call(tmp_path):
    eng, t = engine(tmp_path, "demo-coach")
    c = eng.convo(t, "voice", harness.CALLER, "c1")
    ex = executor(eng, t, c)
    slots = ex("get_availability", {"job_type": "Intro call", "date_from": None})["slots"]
    out = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Dana Wu", "phone": None, "address": "1 Main St 60601",
                           "job_type": "Intro call", "urgency": "normal", "notes": "growth plan"})
    assert out["ok"] and out["call_number"] == "(713) 555-0123" and "will call them" in out["note"]
    assert c.booking["meeting"] == "phone" and c.booking["call_number"] == harness.CALLER
    row = eng.store.select("bookings", tenant_id=t.id)[0]
    assert row["address"] == "Phone call: (713) 555-0123" and row["contact_e164"] == harness.CALLER
    ev = last_event(eng, t)
    assert ev["summary"] == "Phone call: Intro call: Dana Wu" and ev["location"] == "Phone call: (713) 555-0123"
    assert ev["description"].startswith("Phone call: call Dana Wu at (713) 555-0123 at the booked time.")


def test_phone_booking_on_another_number(tmp_path):
    eng, t = engine(tmp_path, "demo-coach")
    c = eng.convo(t, "sms", harness.CALLER, "c1")
    ex = executor(eng, t, c, "sms")
    slots = ex("get_availability", {"job_type": "Coaching session", "date_from": None})["slots"]
    bad = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Sam Lee", "phone": "call me at home",
                           "job_type": "Coaching session"})
    assert bad == {"ok": False, "reason": "invalid_phone", "note": bad["note"]} and not c.booking
    out = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Sam Lee", "phone": "312-555-0199", "job_type": "Coaching session"})
    assert out["ok"] and out["call_number"] == "(312) 555-0199"
    assert c.booking["phone"] == harness.CALLER and c.booking["call_number"] == "+13125550199"
    assert eng.store.select("bookings", tenant_id=t.id)[0]["address"] == "Phone call: (312) 555-0199"
    desc = last_event(eng, t)["description"]
    assert "Number to call: +13125550199" in desc and "Phone: +17135550123" in desc and "Alternate phone" not in desc


def test_phone_booking_in_the_chat_box_uses_the_number_the_visitor_gave(tmp_path):
    eng, t = engine(tmp_path, "demo-coach")
    c = eng.convo(t, "chat", "web:abc", "c1")
    ex = executor(eng, t, c, "chat")
    slots = ex("get_availability", {"job_type": "Intro call", "date_from": None})["slots"]
    assert ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Ana", "phone": None, "job_type": "Intro call"})["reason"] == "phone_required"
    out = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Ana", "phone": "(312) 555-0144", "job_type": "Intro call"})
    assert out["ok"] and out["call_number"] == "(312) 555-0144" and c.booking["phone"] == "+13125550144"


def test_video_booking_says_video_call_and_keeps_no_address(tmp_path):
    eng, t = engine(tmp_path, "demo-tutor")
    c = eng.convo(t, "voice", harness.CALLER, "c1")
    ex = executor(eng, t, c)
    slots = ex("get_availability", {"job_type": "Trial lesson", "date_from": None})["slots"]
    out = ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Ana Ruiz", "phone": None, "address": "9 Elm St",
                           "job_type": "Trial lesson"})
    assert out["ok"] and "video call link" in out["note"] and "call_number" not in out
    assert eng.store.select("bookings", tenant_id=t.id)[0]["address"] == "Video call"
    ev = last_event(eng, t)
    assert ev["summary"] == "Video call: Trial lesson: Ana Ruiz" and ev["location"] == "Video call"
    assert ev["description"].startswith("Video call: send the customer the video call link before the booked time.")


def test_moving_a_phone_appointment_keeps_the_number_to_call(tmp_path):
    eng, t = engine(tmp_path, "demo-coach", booking__self_service=True)
    c = eng.convo(t, "sms", harness.CALLER, "c1")
    ex = executor(eng, t, c, "sms")
    slots = ex("get_availability", {"job_type": "Intro call", "date_from": None})["slots"]
    assert ex("book_slot", {"slot_id": slots[0]["slot_id"], "name": "Sam Lee", "phone": "312-555-0199", "job_type": "Intro call"})["ok"]
    c2 = eng.convo(t, "sms", harness.CALLER, "c2")
    ex2 = executor(eng, t, c2, "sms")
    found = ex2("find_my_booking", {"phone": None, "name": None})
    assert found["ok"]
    new = ex2("get_availability", {"job_type": "Intro call", "date_from": None})["slots"][-1]
    assert ex2("reschedule_booking", {"booking_id": found["bookings"][0]["booking_id"], "slot_id": new["slot_id"]})["ok"]
    rows = eng.store.select("bookings", tenant_id=t.id)
    assert {r["address"] for r in rows} == {"Phone call: (312) 555-0199"}
    assert len(eng.calendar.events(t.id)) == 1                     # moved, not doubled
    ev = last_event(eng, t)
    assert ev["summary"] == "Phone call: Intro call: Sam Lee" and "Number to call: +13125550199" in ev["description"]


# --- the owner's alert ---------------------------------------------------------------------------------------------------

def _booked_lead(meeting: str | None, call: str | None = None) -> dict:
    b = {"name": "Dana Wu", "phone": harness.CALLER, "address": "Phone call: (713) 555-0123", "job_type": "Intro call",
         "urgency": "normal", "start": "2026-10-12T13:00:00-05:00", "end": "2026-10-12T17:00:00-05:00",
         **({"meeting": meeting} if meeting else {}), **({"call_number": call} if call else {})}
    convo = type("C", (), {"booking": b, "message": None, "collected": {}, "meta": {}, "contact": harness.CALLER,
                           "channel": "voice", "transcript": [], "urgency": "normal"})()
    return lead_from(convo)


def test_owner_alert_of_a_phone_appointment_says_phone_call_and_the_number():
    lead = _booked_lead("phone", "+13125550199")
    subject, text, html_, sms = T.lead_alert("Summit Business Coaching", "booking", lead, T.labels(cfg_of("demo-coach")))
    assert "Appointment: Phone call: you call (312) 555-0199" in text and "Address" not in text
    assert "The AI receptionist booked a phone call on your calendar. Call the customer at (312) 555-0199 at the booked time." in html_
    assert ", phone call to (312) 555-0199" in sms and subject == "New lead: Intro call · Dana Wu"


def test_owner_alert_of_a_video_appointment_says_send_the_link():
    lead = _booked_lead("video")
    _s, text, html_, sms = T.lead_alert("Bright Path Tutoring", "booking", lead, T.labels(cfg_of("demo-tutor")))
    assert "Appointment: Video call: send the customer the link" in text and ", video call" in sms
    assert "booked a video call on your calendar. Send the customer the video call link before the booked time." in html_


def test_owner_alert_without_a_meeting_type_is_unchanged():
    lead = _booked_lead(None)
    _s, text, html_, sms = T.lead_alert("Salon", "booking", lead, T.labels(cfg_of("demo-salon")))
    assert "Appointment:" not in text and "phone call" not in sms.lower() and T.GENERAL_LABELS.booked_intro in html_


# --- go-live checks ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug", ["demo-coach", "demo-tutor"])
def test_golive_checks_pass_for_phone_and_video_appointments(slug, tmp_path):
    row = {**raw(slug), "status": "sandbox"}
    out = golive.run_checks(row, now=MON_10)
    assert out["passed"], [c for c in out["checks"] if not c["ok"]]
    said = " ".join(line for _step, line in golive._script(load_record(row).config, "60614"))
    assert not LOCATION_WORDS.search(said)
