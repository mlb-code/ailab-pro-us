"""Caller-provided text in owner alerts (security review 2026-12-06): links are defanged, the e-mail and the text say
the caller's details were not verified, and the subject gets a one-line, length-limited caller name."""
from __future__ import annotations

import re

import pytest

from app import dispatch
from app.notify import templates as T

EVIL = "Visit https://secure-login.example.com/pay or www.paypa1.net, or 203.0.113.50 now"
LINKISH = re.compile(r"https?://|www\.[a-z]|\b[a-z0-9-]+\.(?:com|net)\b|\b\d+\.\d+\.\d+\.\d+\b", re.I)


@pytest.mark.parametrize("text,want", [
    ("https://evil.example.com/login", "hxxps://evil[.]example[.]com/login"),
    ("HTTP://x.io", "hxxp://x[.]io"),
    ("ftp://files.example.ru/a", "fxp://files[.]example[.]ru/a"),
    ("www.paypa1-secure.net", "www[.]paypa1-secure[.]net"),
    ("call 10.0.0.1:8080", "call 10[.]0[.]0[.]1:8080"),
    ("It costs $1.50, 3.5 hours, at 5 p.m. in the U.S.", "It costs $1.50, 3.5 hours, at 5 p.m. in the U.S."),
    ("Dana\r\nBcc: x", "Dana  Bcc: x"),
    ("Ev‮il​", "Ev il "),
    (None, ""),
])
def test_defang(text, want):
    assert T.defang(text) == want


def test_subject_field_is_one_line_and_short():
    assert T.subject_field("Dana\r\nBcc: victim@example.com") == "Dana Bcc: victim@example[.]com"
    long = T.subject_field("x" * 200)
    assert len(long) == T.SUBJECT_FIELD_MAX and long.endswith("…")


def _lead(**kw):
    lead = {"name": "Dana www.evil.example.com", "phone": "+17135550142", "job_type": "AC repair, see bit.ly/x",
            "address": "12 Main St, evil.example.com, TX 77002", "summary": EVIL, "channel": "voice",
            "said": [EVIL], "qualification": {"area": "go to https://x.example.org"},
            "transcript": [{"who": "customer", "text": EVIL}, {"who": "assistant", "text": "Thanks."}]}
    lead.update(kw)
    return lead


@pytest.mark.parametrize("kind", ["lead", "urgent", "booking", "human_needed"])
def test_lead_alert_has_no_live_link_from_the_caller(kind):
    subject, text, html, sms = T.lead_alert("Cool Breeze HVAC", kind, _lead())
    for part in (subject, text, sms):
        assert not LINKISH.search(part.replace("https://ailabpro.co/start/", "")), part
    body = html.split('<div style="color:#667;font-size:12px')[0]   # the footer is ours (portal link)
    assert not LINKISH.search(body), body
    assert "hxxps://secure-login[.]example[.]com/pay" in text and "www[.]paypa1[.]net" in text
    assert "203[.]0[.]113[.]50" in html


def test_lead_alert_labels_the_caller_details_as_unverified():
    subject, text, html, sms = T.lead_alert("Cool Breeze HVAC", "lead", _lead(name="Tess", summary="AC is out"))
    assert T.UNVERIFIED_NOTE in text and T.UNVERIFIED_NOTE.replace("'", "&#x27;") in html
    assert sms.endswith(T.SMS_UNVERIFIED + " Details: check your email.") and len(sms) <= T.SMS_MAX
    long = T.lead_alert("Cool Breeze HVAC", "lead", _lead(summary="a " * 400))[3]
    assert len(long) <= T.SMS_MAX and long.endswith("Details: check your email.")


def test_subject_caller_name_cannot_inject_headers_or_run_long():
    subject = T.lead_alert("Cool Breeze HVAC", "lead", _lead(name="Dana\r\nBcc: x@y.com " + "z" * 200))[0]
    assert "\r" not in subject and "\n" not in subject and "x@y[.]com" in subject
    assert len(subject) < 200


def test_plain_leads_are_unchanged_apart_from_the_note():
    lead = {"name": "Tess", "phone": "+17135550142", "job_type": "AC repair", "address": "123 Main Street, Houston, TX 77002",
            "summary": "AC not cooling", "channel": "sms"}
    subject, text, _, sms = T.lead_alert("Copperleaf", "lead", lead)
    assert subject == "New lead: AC repair · Tess · Houston"
    assert "Address: 123 Main Street, Houston, TX 77002" in text and "Summary: AC not cooling" in text
    assert sms == ("New lead: Tess, +17135550142, AC repair. AC not cooling. Caller info unverified. "
                   "Details: check your email.")


def test_validated_email_stays_usable():
    lead = _lead(email="jo@example.com", booking_label="Mon Dec 7, 10 AM", meeting="video", link_email="jo@example.com")
    text = T.lead_alert("Studio", "booking", lead)[1]
    assert "Email: jo@example.com" in text   # the owner sends the video link to it (guard.valid_email checked it)


def test_dispatch_staff_text_is_defanged():
    sms = dispatch.alert_sms("Cool Breeze", {"issue": "flooding", "zip": "77005", "name": "evil.example.com"})
    assert "evil[.]example[.]com" in sms and "Reply STOP to opt out." in sms


# --- e-mail rows, the daily summary, calendar events (review follow-up) ---------------------------------------------------
def test_email_row_is_kept_only_when_it_is_a_well_formed_address():
    ok = T.lead_alert("Agency", "lead", _lead(email="Jo@Example.com"))[1]
    assert "Email: Jo@Example.com" in ok   # a real address stays usable
    for raw in ("visit https://evil.example.com/login", "jo@example.com www.evil.example.net", "evil.example.com"):
        text = T.lead_alert("Agency", "lead", _lead(email=raw))[1]
        line = next(x for x in text.splitlines() if x.startswith("Email: "))
        assert not LINKISH.search(line), line


def test_video_link_email_is_defanged_unless_well_formed():
    lead = _lead(booking_label="Mon Dec 7, 10 AM", meeting="video", link_email="see https://x.example.com")
    _, text, html, _ = T.lead_alert("Studio", "booking", lead)
    assert "hxxps://x[.]example[.]com" in text and "https://x.example.com" not in html


def test_daily_summary_defangs_the_booked_customer_name():
    d = {"calls_answered": 1, "booked": 1, "messages": 0, "urgent": 0, "date": "2026-10-13",
         "leads": [{"when": "9:00 AM", "name": "Dana https://evil.example.com", "job_type": "AC repair bit.ly/x", "outcome": "booked"}]}
    subject, text, html = T.daily_summary("Cool Breeze", d)
    for part in (text, html.split('<div style="color:#667;font-size:12px')[0]):
        assert not LINKISH.search(part.replace("https://ailabpro.co/start/", "")), part
    assert "hxxps://evil[.]example[.]com" in text and "bit[.]ly/x" in text


def test_calendar_event_text_defangs_the_callers_words():
    from app.calendar.base import event_text
    summary, desc = event_text({"name": "Dana www.evil.example.com", "job_type": "AC repair", "phone": "+17135550142",
                                "address": "12 Main St, evil.example.com", "notes": "pay at https://pay.example.org/x",
                                "urgency": "normal"})
    for part in (summary, desc):
        assert not LINKISH.search(part), part
    assert "hxxps://pay[.]example[.]org/x" in desc and "Phone: +17135550142" in desc


def test_calendar_video_email_kept_when_well_formed():
    import json as _json
    from app.calendar.base import event_text
    from app.tenants import load_record
    from sim import harness
    rec = load_record(_json.loads(harness.tenant_path("demo-hvac").read_text()))
    raw = rec.model_dump(mode="json")
    raw["config"]["business"]["niche"] = "general"
    raw["config"].setdefault("booking", {})["location_mode"] = "video"
    cfg = load_record(raw).config
    _, good = event_text({"name": "Jo", "email": "jo@example.com", "meeting": "video"}, cfg)
    _, bad = event_text({"name": "Jo", "email": "https://evil.example.com", "meeting": "video"}, cfg)
    assert "jo@example.com" in good and "hxxps://evil[.]example[.]com" in bad
