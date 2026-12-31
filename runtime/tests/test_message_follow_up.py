"""The owner ends up with the final message (review 2026-12-31).

The lead alert goes out once per conversation, but the message can change after it: a later question is added ("I'll add
that question to the message for the team."), or a call-back number turns out incomplete. One follow-up alert carries the
final message: at the end of a call, at once by text; never more than one, and none when nothing changed.
"""
from __future__ import annotations

import pytest

from app import guard, hooks_b56
from app.llm import LLMClient
from app.notify import templates as T
from sim import harness

from test_tester_call_fixes import CALLER, MON_10, engine, said, tool
from test_tester_two_calls import TUTOR, eden, leads, msg

FIRST = "Looking for tutoring lessons."
FINAL = "Looking for tutoring lessons. Also asks whether lessons can be on weekends."
ASK = "The team has your message, Eden. Is there anything else I can help with?"
ADD = "I'll add that question to the message for the team. Is there anything else I can help with?"


def call(tmp_path, script, lines, sid="CAfollow"):
    """A phone call to the salon demo account through the web app, then the hang-up; (lead alerts, owner mails, sim)."""
    sim = harness.build(tmp_path, llm=LLMClient(harness.sim_settings(tmp_path), script=script, mode="mock"), general=True)
    q = hooks_b56.queue_for(sim.store, sim.client.app.state.rt.state)
    q.autostart = False
    q.stop()
    number = sim.store.select("tenants", slug="demo-salon")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, sid)
    for line in lines:
        sim.twilio.say(number, harness.CALLER, sid, line)
    during = [a for a in sim.rt.alert_log if a["kind"] == "lead"]
    sim.twilio.status(number, harness.CALLER, sid, "completed", 40)
    assert sim.rt.drain(5)
    q.drain()
    alerts = [a for a in sim.rt.alert_log if a["kind"] == "lead"]
    mails = [e["payload"] for e in sim.store.select("events") if e["type"] == "email.outbox" and "Summary:" in e["payload"]["text"]]
    return during, alerts, mails, sim


def test_on_a_call_the_added_question_reaches_the_owner_in_one_follow_up_at_the_hang_up(tmp_path):
    during, alerts, mails, sim = call(tmp_path, [eden(), said(ASK), eden(FINAL), said(ADD), eden(FINAL + " And on Sundays."), said(ADD)],
                                      ["I'm Eden, looking for tutoring lessons", "Do you have lessons on weekends?", "And Sundays?"])
    assert [(a["summary"], a.get("updated")) for a in during] == [(FIRST, None)]            # nothing more while the call goes on
    assert [(a["summary"], a.get("updated")) for a in alerts] == [(FIRST, None), (FINAL + " And on Sundays.", True)]
    assert len(mails) == 2 and mails[0]["subject"].startswith("New lead: ")
    assert mails[1]["subject"].startswith("Updated message: ") and "Summary: " + FINAL + " And on Sundays." in mails[1]["text"]
    assert mails[1]["text"].startswith("Updated message: ") and mails[0]["text"].startswith("New lead: ")
    number = sim.store.select("tenants", slug="demo-salon")[0]["twilio_number"]
    sim.twilio.status(number, harness.CALLER, "CAfollow", "completed", 40)                    # a second status callback
    assert sim.rt.drain(5) and len([a for a in sim.rt.alert_log if a["kind"] == "lead"]) == 2


def test_nothing_is_sent_when_the_message_did_not_change(tmp_path):
    _, alerts, mails, _ = call(tmp_path, [eden(), said(ASK), eden("looking for tutoring lessons"), said(ADD)],
                               ["I'm Eden, looking for tutoring lessons", "That's all"])
    assert [(a["summary"], a.get("updated")) for a in alerts] == [(FIRST, None)] and len(mails) == 1


def test_an_incomplete_number_given_after_the_alert_reaches_the_owner_when_the_call_drops(tmp_path):
    _, alerts, mails, _ = call(tmp_path, [msg(None), said(ASK), msg("333999000"), said("Could you give me the full 10-digit number?")],
                               ["Tell them Dana Lee asked about Spanish lessons", "Actually call me back on 333999000"])
    line = "Asked about Spanish lessons. Caller gave an incomplete number: 333999000."
    assert [(a["summary"], a.get("updated")) for a in alerts] == [("Asked about Spanish lessons.", None), (line, True)]
    assert mails[1]["subject"].startswith("Updated message: ") and line in mails[1]["text"]


@pytest.mark.parametrize("channel", ["sms", "chat"])
def test_by_text_the_follow_up_goes_at_once_and_at_most_twice(tmp_path, channel):
    eng, t = engine(tmp_path, "demo-salon", [eden(), said(ASK), eden(FINAL), said(ADD), eden(FINAL + " And on Sundays."), said(ADD),
                                             eden(FINAL + " And on Sundays. Also holidays."), said(ADD),
                                             eden(FINAL + " And on Sundays. Also holidays."), said(ADD)], **TUTOR)
    [first] = leads(eng.handle(t, channel, CALLER, "I'm Eden, looking for tutoring lessons", "c1", MON_10).actions)
    [second] = leads(eng.handle(t, channel, CALLER, "Do you have lessons on weekends?", "c1", MON_10).actions)
    assert (first["summary"], first.get("updated")) == (FIRST, None) and (second["summary"], second.get("updated")) == (FINAL, True)
    # 2026-12-31: a later change is sent too, once more (it was: one follow-up per conversation, the later change was lost)
    [third] = leads(eng.handle(t, channel, CALLER, "And Sundays?", "c1", MON_10).actions)
    assert (third["summary"], third.get("updated")) == (FINAL + " And on Sundays.", True)
    assert not leads(eng.handle(t, channel, CALLER, "And holidays?", "c1", MON_10).actions)   # never a third follow-up
    assert not leads(eng.handle(t, channel, CALLER, "Thanks", "c1", MON_10).actions)
    assert not eng.follow_up(t, eng.convo(t, channel, CALLER, "c1"))


def test_on_a_call_the_engine_waits_for_the_end_and_then_sends_one(tmp_path):
    eng, t = engine(tmp_path, "demo-salon", [eden(), said(ASK), eden(FINAL), said(ADD)], **TUTOR)
    assert len(leads(eng.handle(t, "voice", CALLER, "I'm Eden, looking for tutoring lessons", "c1", MON_10).actions)) == 1
    assert not leads(eng.handle(t, "voice", CALLER, "Do you have lessons on weekends?", "c1", MON_10).actions)
    c = eng.convo(t, "voice", CALLER, "c1")
    [up] = eng.follow_up(t, c)
    assert up["kind"] == "lead" and up["updated"] is True and up["summary"] == FINAL and up["contact"] == CALLER
    assert eng.follow_up(t, c) == [] and eng.release_held(t, c) == []


@pytest.mark.parametrize("a,b,same", [("Looking for lessons.", "looking for lessons", True), ("Wants  a call\nback!", "Wants a call back", True),
                                      ("Looking for lessons.", "Looking for lessons. Also weekends.", False)])
def test_what_counts_as_a_change(a, b, same):
    from app.conversation import Engine as E
    assert (E._substance(a) == E._substance(b)) is same


def test_a_call_that_only_hung_up_or_was_closed_gets_no_follow_up(tmp_path):
    _, alerts, mails, _ = call(tmp_path, [said("Happy to help. What do you need?")], ["Hello, I have a question"])
    assert len(alerts) == 1 and alerts[0].get("missed") and not alerts[0].get("updated") and len(mails) == 1


def test_a_held_law_firm_message_keeps_its_order_and_gets_no_follow_up(tmp_path):
    """The firm's alert waits for the "already represented?" answer and goes out once, with the line, as before."""
    from test_legal_intake import FACTS, _message, _said
    sim = harness.build(tmp_path, llm=LLMClient(harness.sim_settings(tmp_path), script=[_message(), _said("Thanks Dana.")], mode="mock"), general=True)
    number = sim.store.select("tenants", slug="demo-law")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CAlawf")
    sim.twilio.say(number, harness.CALLER, "CAlawf", "I was rear-ended, I'm Dana Miller")
    assert not [a for a in sim.rt.alert_log if a["kind"] == "lead"]
    sim.twilio.status(number, harness.CALLER, "CAlawf", "completed", 30)
    assert sim.rt.drain(5)
    [lead] = [a for a in sim.rt.alert_log if a["kind"] == "lead"]
    assert lead["summary"] == FACTS + guard.LEGAL_REPRESENTED_NO_ANSWER and not lead.get("updated")


def test_the_only_new_words_are_the_heading(tmp_path):
    lead = {"name": "Eden", "phone": CALLER, "summary": FINAL, "channel": "voice", "urgency": "normal"}
    new, upd = T.lead_alert("Language Services", "lead", lead), T.lead_alert("Language Services", "lead", {**lead, "updated": True})
    assert new[0].startswith("New lead: ") and "The AI receptionist took a new lead for you." in new[2]
    assert upd[0] == new[0].replace("New lead", "Updated message") and upd[1] == new[1].replace("New lead", "Updated message")
    assert upd[3] == new[3].replace("New lead", "Updated message") and upd[3].startswith("Updated message: Eden")
    assert upd[2] == new[2].replace("New lead", "Updated message").replace("<p>The AI receptionist took a new lead for you.</p>", "")
    assert T.lead_alert("Language Services", "urgent", {**lead, "updated": True})[0].startswith("[URGENT] New lead")   # only the lead alert
