"""The owner's lead e-mail, from the notification e-mails of 26.11-03.12 (test calls on the demo line).

The alert is delivered on the queue thread (hooks_b56), which rebuilt the lead from the alert alone: only the summary
survived, so the e-mail said "Unknown caller" / "General inquiry" / Address "-" next to a summary that named the caller,
the problem and the town. A booking row came back in UTC and was labelled in UTC (6 PM to 10 PM for a 12 PM to 4 PM
window). A hang-up went out as "New lead", an urgent alert said only "Possible life-safety emergency reported", and a
call-back number the caller gave was only in the summary text."""
from __future__ import annotations

import json

import pytest
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app import _stubs_b56, guard, hooks_b56
from app.conversation import EMERGENCY_SUMMARY, Engine
from app.llm import LLMClient
from app.notify import templates as T
from app.notify.core import lead_from
from app.store import JsonStore, StateStore
from app.tenants import load_record
from sim import harness
from sim.fake_calendar import FakeCalendar

MON_9 = datetime(2026, 10, 12, 9, 0, tzinfo=ZoneInfo("America/Chicago"))
CALLER = "+17135550142"


def tool(name: str, inp: dict, tid: str = "t1") -> dict:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def resp(*blocks: dict) -> dict:
    stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
    return {"content": list(blocks), "stop_reason": stop}


def setup(tmp_path, demo_raw, script=()):
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    state = StateStore(store, memory_fallback=True)
    hooks_b56.queue_for(store, state, autostart=False)  # drained by hand
    t = store.upsert_tenant(load_record(json.loads(json.dumps(demo_raw))))
    eng = Engine(store, LLMClient(settings, script=list(script), mode="mock"), FakeCalendar(), settings)
    return store, state, t, eng


def deliver(store, state, t, actions, ref):
    """What production does with a turn's actions: audit + queue, then the queue thread sends the e-mail."""
    for a in actions:
        if a.get("type") == "alert":
            _stubs_b56.owner_alert(store, state, t, a, f"{ref}:{a['kind']}")
    hooks_b56.queue_for(store, state).drain()
    return [e["payload"] for e in store.select("events") if e["type"] == "email.outbox"]


# --- 1. name, job type and address come from the same take_message call as the summary ---------------------------------

def test_queued_lead_alert_shows_the_name_job_and_address_of_the_message(tmp_path, demo_raw):
    script = [resp(tool("take_message", {"summary": "Caller John Carter, air conditioner stopped cooling, Katy, Texas.",
                                         "urgency": "normal", "name": "John Carter",
                                         "address": "1200 Pin Oak Rd, Katy, TX 77494", "job_type": "AC repair",
                                         "callback_phone": None})),
              resp(text("I've passed your message to the team."))]
    store, state, t, eng = setup(tmp_path, demo_raw, script)
    res = eng.handle(t, "voice", CALLER, "My AC stopped cooling, this is John Carter in Katy", "CA1", MON_9)
    [mail] = deliver(store, state, t, res.actions, "CA1")
    assert mail["subject"] == "New lead: AC repair · John Carter · Katy"
    assert "Name: John Carter" in mail["text"] and "Job: AC repair" in mail["text"]
    assert "Address: 1200 Pin Oak Rd, Katy, TX 77494" in mail["text"] and f"Phone: {CALLER}" in mail["text"]
    assert "Unknown caller" not in mail["text"] and "General inquiry" not in mail["text"]


def test_queued_alert_with_no_saved_conversation_still_goes_out(tmp_path, demo_raw):
    store, state, t, _ = setup(tmp_path, demo_raw)
    [mail] = deliver(store, state, t, [{"type": "alert", "kind": "lead", "summary": "AC broken", "contact": CALLER,
                                        "channel": "sms", "convo_id": "SMgone"}], "SMgone")
    assert mail["subject"] == "New lead: General inquiry · Unknown caller · -"


def test_recording_objection_still_sends_no_details_from_the_saved_conversation(tmp_path, demo_raw):
    store, state, t, eng = setup(tmp_path, demo_raw, [resp(text("Sure. What's your name?"))])
    eng.handle(t, "voice", CALLER, "My furnace is out, I'm Dana at 12 Oak St, Houston TX 77002", "CA2", MON_9)
    c = eng.find_convo(t, "voice", "CA2")
    c.collect(name="Dana", address="12 Oak St, Houston, TX 77002", job_type="Furnace repair")
    eng.save_convo(c)
    res = eng.handle(t, "voice", CALLER, "I don't want to be recorded", "CA2", MON_9)
    [mail] = deliver(store, state, t, res.actions, "CA2")
    assert f"Phone: {CALLER}" in mail["text"]
    assert "12 Oak St" not in mail["text"] and "Furnace" not in mail["text"] and "furnace" not in mail["text"]


# --- 2. the booked time in the business's time zone ----------------------------------------------------------------------

def test_booking_row_in_utc_is_shown_in_the_business_time_zone(tmp_path, demo_raw):
    store, state, t, _ = setup(tmp_path, demo_raw)
    # what the database returns for a 12 PM to 4 PM window in Houston (CST = UTC-6)
    store.for_tenant(t.id).insert("bookings", {"customer_name": "John Carter", "contact_e164": CALLER,
                                               "address": "1200 Pin Oak Rd, Katy, TX 77494", "job_type": "AC repair",
                                               "start_at": "2026-11-27T18:00:00+00:00",
                                               "end_at": "2026-11-27T22:00:00+00:00", "status": "confirmed"})
    [mail] = deliver(store, state, t, [{"type": "alert", "kind": "booking", "contact": CALLER, "channel": "voice",
                                        "summary": "New booking: AC repair Friday Nov 27, 12 PM to 4 PM",
                                        "convo_id": "CA3"}], "CA3")
    assert "Booked: Friday Nov 27, 12 PM to 4 PM" in mail["text"] and "6 PM" not in mail["text"]


def test_booking_label_without_a_config_keeps_the_stored_offset():
    convo = SimpleNamespace(booking={"start": "2026-11-27T12:00:00-06:00", "end": "2026-11-27T16:00:00-06:00"},
                            message={}, contact=CALLER, channel="voice", transcript=[])
    assert lead_from(convo)["booking_label"] == "Friday Nov 27, 12 PM to 4 PM"


# --- 3. the caller's number and a different call-back number -------------------------------------------------------------

def test_a_callback_number_in_the_summary_gets_its_own_row():
    lead = lead_from(SimpleNamespace(message={"summary": "AC not cooling. Please call back at (713) 555-0123."},
                                     contact="+18323070813", channel="voice", transcript=[]))
    assert lead["phone"] == "+18323070813" and lead["callback_phone"] == "+17135550123"
    _s, text_, html_, _sms = T.lead_alert("Copperleaf", "lead", lead)
    assert "Phone: +18323070813\nCallback number: (713) 555-0123\n" in text_ and "Callback number" in html_


def test_no_callback_row_when_it_is_the_caller_id_or_missing():
    same = lead_from(SimpleNamespace(message={"summary": "Call me back at 713-555-0142."}, contact=CALLER,
                                     channel="voice", transcript=[]))
    none = lead_from(SimpleNamespace(message={"summary": "AC not cooling"}, contact=CALLER, channel="voice",
                                     transcript=[]))
    assert "callback_phone" not in same and "callback_phone" not in none
    assert "Callback number" not in T.lead_alert("Copperleaf", "lead", same)[1]


# --- 4. a hang-up is a missed call ---------------------------------------------------------------------------------------

def test_hang_up_alert_is_a_missed_call(tmp_path):
    sim = harness.build(tmp_path)
    rt_state = sim.client.app.state.rt.state
    q = hooks_b56.queue_for(sim.store, rt_state)
    q.autostart = False
    q.stop()
    number = sim.store.select("tenants", slug="demo-hvac")[0]["twilio_number"]
    sim.twilio.start_call(number, CALLER, "CAhang")
    sim.twilio.say(number, CALLER, "CAhang", "Hi, I have a question")
    sim.twilio.status(number, CALLER, "CAhang", "completed", 20)
    assert sim.rt.drain(5)
    [lead] = [a for a in sim.rt.alert_log if a["kind"] == "lead"]
    assert lead["missed"] is True and lead["summary"].startswith("Caller hung up before finishing")
    q.drain()
    mails = [e["payload"] for e in sim.store.select("events") if e["type"] == "email.outbox"]
    [mail] = [m for m in mails if "Caller hung up" in m["text"]]
    assert mail["subject"].startswith("Missed call: ") and "New lead" not in mail["subject"]
    assert f"Phone: {CALLER}" in mail["text"]


def _closed_call(tmp_path, turns, tool=True, first_tool=None):
    """A phone call on demo-hvac with a scripted model: `turns` = (caller line, model reply); the last reply comes with
    end_conversation. Returns the owner's lead alert, the stored call and the alert e-mail."""
    script = [{"content": [{"type": "tool_use", "id": "t0", "name": first_tool[0], "input": first_tool[1]}],
               "stop_reason": "tool_use"}] if first_tool else []   # the model's first turn starts with this tool call
    for n, (_, reply) in enumerate(turns):
        last = n == len(turns) - 1
        content = [{"type": "text", "text": reply}]
        if last and tool:
            content.append({"type": "tool_use", "id": "end1", "name": "end_conversation", "input": {"outcome": "no_action"}})
        script.append({"content": content, "stop_reason": "tool_use" if last and tool else "end_turn"})
    script.append({"content": [], "stop_reason": "end_turn"})   # after the tool result the model writes nothing
    sim = harness.build(tmp_path, llm=LLMClient(harness.sim_settings(tmp_path), script=script, mode="mock"))
    q = hooks_b56.queue_for(sim.store, sim.client.app.state.rt.state)
    q.autostart = False
    q.stop()
    number = sim.store.select("tenants", slug="demo-hvac")[0]["twilio_number"]
    sim.twilio.start_call(number, CALLER, "CAdone")
    for line, _ in turns:
        heard = sim.twilio.say(number, CALLER, "CAdone", line).text
    assert ("<Hangup" in heard) is tool and turns[-1][1].split(". ")[-1] in heard   # with the tool the goodbye ends the call
    sim.twilio.status(number, CALLER, "CAdone", "completed", 40)
    assert sim.rt.drain(5)
    [lead] = [a for a in sim.rt.alert_log if a["kind"] == "lead"]
    [call] = sim.store.select("calls", call_sid="CAdone")
    q.drain()
    [mail] = [e["payload"] for e in sim.store.select("events")
              if e["type"] == "email.outbox" and "Summary:" in e["payload"]["text"]]
    return lead, call, mail


PRICE, PRICE_AGAIN = guard.TRADE_WORDING.price, guard.TRADE_WORDING.price_again
MISSED_SUMMARY = "Caller hung up before finishing; please call back"


def test_a_call_closed_after_the_caller_declined_the_price_follow_up_is_not_a_missed_call(tmp_path):
    """Live call 2026-12-29: the caller asked a price twice, said no to the follow-up, and the assistant said goodbye
    and closed the call (end_conversation). The owner is still told, but as what happened: no "Missed call", no "hung up
    before finishing", no "call them back"."""
    lead, call, mail = _closed_call(tmp_path, [
        ("How much is an AC repair?", PRICE),
        ("But how much does it cost?", PRICE),   # the repeat becomes the follow-up
        ("No. Thanks. I do not want to book anything right now.", "Understood, thanks for calling. Have a good night.")])
    assert [t["text"] for t in call["transcript"] if t["who"] == "assistant"][-2] == PRICE_AGAIN
    assert lead.get("closed") is True and "missed" not in lead
    assert lead["summary"] == "Caller asked about pricing and did not book or leave a message"
    assert call["outcome"] == "message" and call["summary"] == f"Message (normal): {lead['summary']}"
    assert mail["subject"].startswith("Call ended: General inquiry · Unknown caller") and f"Phone: {CALLER}" in mail["text"]
    for wrong in ("Missed call", "hung up", "call them back", "call back", "New lead"):
        assert wrong not in mail["subject"] + mail["text"], wrong


def test_a_call_the_model_closed_without_taking_a_message_is_still_a_call_to_return(tmp_path):
    """Review of 2026-12-29: the alert is the safety net for a model that closes a call without take_message, so it must
    not say the caller wanted nothing."""
    lead, call, mail = _closed_call(tmp_path, [
        ("My water heater is leaking, can someone come tomorrow?", "I can help with that. May I have your name and address?"),
        ("Dana Miller, 12 Oak Street", "Thanks Dana. Goodbye.")])
    assert lead.get("missed") is True and "closed" not in lead and lead["summary"] == MISSED_SUMMARY
    assert call["summary"].startswith(f"Message (normal): {MISSED_SUMMARY}")
    assert mail["subject"].startswith("Missed call: ") and "Call ended" not in mail["subject"] + mail["text"]


def test_a_price_question_early_in_a_call_does_not_make_a_later_request_a_declined_call(tmp_path):
    lead, call, mail = _closed_call(tmp_path, [
        ("How much is an AC repair?", PRICE),
        ("Okay. My furnace also makes a loud noise, can someone come and look at it?", "Sure. What is your name?"),
        ("Dana Miller", "Thanks Dana. Goodbye.")])
    assert lead.get("missed") is True and "closed" not in lead and lead["summary"] == MISSED_SUMMARY
    assert mail["subject"].startswith("Missed call: ") and "Call ended" not in mail["subject"] + mail["text"]


def test_a_goodbye_without_the_tool_then_a_hang_up_is_the_same_declined_call(tmp_path):
    """The model said goodbye but did not call end_conversation, and the caller hung up."""
    turns = [("How much is an AC repair?", PRICE), ("But how much does it cost?", PRICE),
             ("No. Thanks. I do not want to book anything right now.", "Understood, thanks for calling. Have a good night.")]
    lead, call, mail = _closed_call(tmp_path, turns, tool=False)
    assert lead.get("closed") is True and "missed" not in lead
    assert lead["summary"] == "Caller asked about pricing and did not book or leave a message"
    assert mail["subject"].startswith("Call ended: ") and "Missed call" not in mail["subject"] + mail["text"]


@pytest.mark.parametrize("turns", [
    [("How much is an AC repair?", PRICE), ("But how much does it cost?", PRICE),
     ("No thanks", "Okay. Is there anything else I can help you with today?")],          # hung up on an open question
    [("How much is an AC repair?", PRICE), ("But how much does it cost?", PRICE),
     ("No. Just tell Mike that Dana called", "Will do. Goodbye.")],                       # a request inside the "no"
    [("My water heater is leaking, can someone come tomorrow?", "I can help. May I have your name?"),
     ("Dana Miller", "Thanks Dana. Goodbye.")],                                          # no price line at all
], ids=["open-question", "request", "no-price"])
def test_a_hang_up_without_the_tool_is_otherwise_still_a_missed_call(tmp_path, turns):
    lead, call, mail = _closed_call(tmp_path, turns, tool=False)
    assert lead.get("missed") is True and "closed" not in lead and lead["summary"] == MISSED_SUMMARY
    assert mail["subject"].startswith("Missed call: ")


def test_a_no_to_another_question_on_the_price_line_is_a_missed_call(tmp_path):
    """Review 2026-12-29: the "No" answers "Is the unit making any noise?", not an offer."""
    lead, call, mail = _closed_call(tmp_path, [
        ("My AC stopped working, how much to fix it?", f"{PRICE} Is the unit making any noise?"),
        ("No", "Okay. Goodbye.")], tool=False)
    assert lead.get("missed") is True and "closed" not in lead and lead["summary"] == MISSED_SUMMARY
    assert mail["subject"].startswith("Missed call: ")


def test_a_no_after_details_were_collected_is_a_missed_call(tmp_path):
    """Review 2026-12-29: a job and a ZIP were collected (get_availability) before the "no" to the booking offer."""
    turns = [("My AC is not cooling, I am in 77002. How much is it?", f"{PRICE} Want me to get a technician out?"),
             ("No thanks", "Okay. Goodbye.")]
    lead, call, mail = _closed_call(tmp_path, turns, tool=False,
                                    first_tool=("get_availability", {"job_type": "AC repair", "zip": "77002", "date_from": None}))
    assert lead.get("missed") is True and "closed" not in lead and lead["summary"] == MISSED_SUMMARY
    assert mail["subject"].startswith("Missed call: AC repair")
    lead, call, mail = _closed_call(tmp_path / "plain", turns, tool=False)   # the same call with nothing collected
    assert lead.get("closed") is True and mail["subject"].startswith("Call ended: ")


def test_a_no_with_a_new_request_in_it_is_still_a_call_to_return(tmp_path):
    lead, call, mail = _closed_call(tmp_path, [
        ("How much is an AC repair?", PRICE),
        ("But how much does it cost?", PRICE),
        ("No, but can someone come tomorrow?", "Understood, thanks for calling. Goodbye.")])
    assert [t["text"] for t in call["transcript"] if t["who"] == "assistant"][-2] == PRICE_AGAIN
    assert lead.get("missed") is True and "closed" not in lead and lead["summary"] == MISSED_SUMMARY
    assert mail["subject"].startswith("Missed call: ") and "Call ended" not in mail["subject"] + mail["text"]


def test_only_a_plain_refusal_counts_as_declined():
    from app.conversation import plain_refusal
    for yes in ("No. Thanks. I do not want to book anything right now.", "No", "no thanks", "No thank you.", "Nope",
                "Not right now", "Not now, thanks", "That's okay", "That\u2019s ok, bye", "I'm good", "Never mind",
                "No, I don't want that", "No gracias", "No, gracias. Adiós."):
        assert plain_refusal(yes), yes
    for no in ("No, but can someone come tomorrow?", "No thanks, just have someone call me", "No, I need a plumber today",
               "No, I want a technician", "No, could you send someone", "No thanks, would you text me", "No, 5 pm is better",
               "No?", "No pero necesito un plomero", "No. Just tell Mike that Dana called",
               "Nope, it's an emergency though", "I'm good, the pipe burst though", "No thanks. Is anyone there today",
               "No \u2014 text me instead", "No, email me a quote", "No, I have a complaint about your technician",
               "That's okay, I'll wait for the technician you promised", "No, I'll call the other company",
               "no my heater is leaking and i gave you my address", "No gracias, ll\u00e1menme ma\u00f1ana", "no 5551234", "Yes please", "Okay", "", "Not sure", "Nobody told me the price",
               "No thanks I think I will look around a bit and maybe talk to my husband first and then decide later"):
        assert not plain_refusal(no), no


def test_the_closed_alert_text_and_its_condition():
    from app.conversation import Convo, declined_pricing
    cfg = load_record(json.loads(harness.tenant_path("demo-hvac").read_text())).config
    c = Convo(tenant_id="t", channel="voice", contact=CALLER, convo_id="c")
    c.transcript = [{"who": "assistant", "text": PRICE_AGAIN}, {"who": "customer", "text": "No thanks"},
                    {"who": "assistant", "text": "Goodbye."}]
    assert declined_pricing(c, cfg)                # a goodbye without end_conversation, then the caller hung up
    c.transcript[2]["text"] = "Okay. Is there anything else I can help with?"
    assert not declined_pricing(c, cfg)            # hung up on an open question: a call to return
    c.transcript.append({"who": "assistant", "text": "Goodbye."})
    assert not declined_pricing(c, cfg)
    c.meta["closed_by_assistant"] = True           # the assistant closed the call itself: whatever its closing turn said
    assert declined_pricing(c, cfg)
    c.transcript, c.meta = c.transcript[:2], {}
    assert declined_pricing(c, cfg)                # hung up right after the "no"
    c.transcript.append({"who": "assistant", "text": "Goodbye."})
    for line, ok in ((f"{PRICE} Want me to get a technician out?", True), (f"{PRICE} Is the unit making any noise?", False),
                     (f"{PRICE} {guard.CALLBACK_OFFERS[0]} {guard.CALLBACK_ASK}", True),
                     (f"{PRICE} Want me to book a visit, or is anyone hurt?", False),
                     (f"{PRICE_AGAIN} What is the address?", False), (PRICE_AGAIN, True)):
        c.transcript[0]["text"] = line
        assert declined_pricing(c, cfg) is ok, line
    for field_, value in (("collected", {"name": "Dana"}), ("meta", {**c.meta, "lead": {"intent": "buyer"}})):
        kept = getattr(c, field_)
        setattr(c, field_, value)
        assert not declined_pricing(c, cfg), field_   # details were given: someone to call back
        setattr(c, field_, kept)
    c.transcript[1]["text"] = "No thanks, just have someone call me"
    assert not declined_pricing(c, cfg)
    c.transcript[1]["text"] = "No thanks"
    c.transcript[0]["text"] = "We are closed on Sunday."
    assert not declined_pricing(c, cfg)
    c.transcript = c.transcript[1:]
    assert not declined_pricing(c, cfg)
    lead = {"phone": CALLER, "summary": "Caller asked about pricing and did not book or leave a message",
            "channel": "voice", "closed": True}
    subject, text, html_, sms = T.lead_alert("Copperleaf", "lead", lead)
    assert subject.startswith("Call ended: General inquiry · Unknown caller") and sms.startswith("Call ended: Unknown caller, ")
    assert T.CLOSED_INTRO in html_ and "took a new lead" not in html_ and "hung up" not in html_
    urgent = T.lead_alert("Copperleaf", "urgent", lead)   # the flag changes nothing for any other alert kind
    assert "Call ended" not in urgent[0] and T.CLOSED_INTRO not in urgent[2]



def test_missed_call_wording_and_a_message_keeps_new_lead():
    lead = {"name": "John Carter", "phone": CALLER, "job_type": "AC repair", "summary": "Caller hung up before finishing; "
            "please call back", "channel": "voice", "missed": True}
    subject, _t, html_, sms = T.lead_alert("Copperleaf", "lead", lead)
    assert subject == "Missed call: AC repair · John Carter · -" and sms.startswith("Missed call: John Carter, ")
    assert "The caller hung up before finishing. Please call them back." in html_
    subject, _t, html_, sms = T.lead_alert("Copperleaf", "lead", {**lead, "missed": False})
    assert subject.startswith("New lead: ") and "took a new lead" in html_ and sms.startswith("New lead: ")
    assert T.lead_alert("Copperleaf", "urgent", lead)[0].startswith("[URGENT] New lead: ")  # only a plain lead changes


# --- 5. the urgent alert says what the caller said -----------------------------------------------------------------------

def test_urgent_alert_quotes_the_caller(tmp_path, demo_raw):
    store, state, t, eng = setup(tmp_path, demo_raw)
    res = eng.handle(t, "voice", CALLER, "There's a gas smell in my kitchen", "CA4", MON_9)
    urgent = [a for a in res.actions if a.get("type") == "alert" and a["kind"] == "urgent"]
    assert len(urgent) == 1 and urgent[0]["summary"] == EMERGENCY_SUMMARY  # when and whether it fires: unchanged
    [mail] = deliver(store, state, t, res.actions, "CA4")
    assert mail["subject"].startswith("[URGENT] ")
    assert f"Summary: {EMERGENCY_SUMMARY}\nCaller said: There's a gas smell in my kitchen" in mail["text"]


def test_urgent_alert_leaves_out_health_details():
    def said(*lines):
        lead = lead_from(SimpleNamespace(message={"summary": EMERGENCY_SUMMARY}, contact=CALLER, channel="voice",
                                         transcript=[], said=list(lines)))
        subject, text_, html_, _sms = T.lead_alert("Copperleaf", "urgent", lead)
        assert "Caller said" in html_
        return text_.split("Caller said: ", 1)[1].split("\n", 1)[0]
    assert said("My chest hurts and I can't breathe") == guard.HEALTH_NOTE
    assert said("My dad has asthma, there's smoke in the hallway") == f"There's smoke in the hallway. / {guard.HEALTH_NOTE}"
    assert said("He collapsed in the garage") == guard.HEALTH_NOTE
    assert said("There's a faint smell of gas") == "There's a faint smell of gas"  # not a health word
    assert said("Sparks are coming from the panel", "Sparks are coming from the panel") == "Sparks are coming from the panel"


def test_caller_lines_are_only_in_the_urgent_alert():
    lead = lead_from(SimpleNamespace(message={"summary": "AC not cooling"}, contact=CALLER, channel="voice",
                                     transcript=[], said=["one", "two", "three", "four"]))
    assert lead["said"] == ["two", "three", "four"]
    assert "Caller said" not in T.lead_alert("Copperleaf", "lead", lead)[1]
    assert "Caller said: two / three / four" in T.lead_alert("Copperleaf", "urgent", lead)[1]
