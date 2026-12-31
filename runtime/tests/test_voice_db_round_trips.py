"""Database round trips of a voice turn (latency work 2026-12-31).

Live calls made about 17 sequential database requests per voice turn, 4 of them before the first spoken sentence.
Now: the state of a call in progress is answered from this process (every change is still written to the database),
both spend counters are one request, a state write does not read first, and the turn is written once.
"""
from __future__ import annotations

import json
import threading
import httpx
import pytest

from app.conversation import Engine
from app.llm import LLMClient, LLMError
from app.store import JsonStore, StateStore, StoreError, SupabaseStore
from sim import harness

SID = "CAround"
OPS = ("select", "select_in", "insert", "update", "update_if", "delete")


def said(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}


ZIP = said("Sure, I can help with that. What ZIP code is the home in?")


def build(tmp_path, script=None, slug="demo-hvac", sid=SID, **env):
    sim = harness.build(tmp_path, llm=LLMClient(harness.sim_settings(tmp_path), script=script or [ZIP] * 6, mode="mock"),
                        general=True, **env)
    tenant = sim.tenant(slug)
    start(sim, tenant, sid)
    return sim, tenant


def start(sim, tenant, sid, caller=harness.CALLER):
    sim.twilio.start_call(tenant.twilio_number, caller, sid)
    sim.rt.flow.notice_heard(tenant, sid, sim.rt.now())


def count(store) -> list[tuple[str, str]]:
    """Every call that reaches the store from now on, in order: (operation, table)."""
    seen: list[tuple[str, str]] = []
    me = threading.current_thread()
    for name in OPS:
        def wrapped(*a, _orig=getattr(store, name), _name=name, **k):
            if threading.current_thread() is me:      # this thread only: the delivery queue has its own writes
                seen.append((_name, a[0]))
            return _orig(*a, **k)
        setattr(store, name, wrapped)
    return seen


def stored(sim, tenant, sid=SID) -> dict:
    return sim.store.select("runtime_state", key=f"convo:{tenant.id}:voice:{sid}")[0]["value"]


def texts(raw: dict) -> list[str]:
    return [t["text"] for t in raw["transcript"]]


# --- the count --------------------------------------------------------------------------------------------------------
def test_a_voice_turn_reads_once_before_the_first_sentence_and_writes_the_turn_once(tmp_path):
    sim, tenant = build(tmp_path)
    flow = sim.rt.flow
    flow.turn(tenant, SID, harness.CALLER, "Hello", sim.rt.now(), on_sentence=lambda s: None)   # the day's counters exist
    seen = count(sim.store)
    before: list[int] = []
    flow.turn(tenant, SID, harness.CALLER, "My AC stopped cooling", sim.rt.now(), on_sentence=lambda s: before.append(len(seen)))
    assert before[0] == 1 and seen[0] == ("select_in", "runtime_state")       # the two spend counters, one request
    assert seen == [("select_in", "runtime_state"),                           # budget check (always from the database)
                    ("select_in", "runtime_state"), ("update", "runtime_state"), ("update", "runtime_state"),  # spend
                    ("update", "runtime_state"),                              # the conversation, once
                    ("update_if", "calls")]                                   # the call row (transcript, outcome)
    raw = stored(sim, tenant)
    assert texts(raw)[-2:] == ["My AC stopped cooling", "Sure, I can help with that. What ZIP code is the home in?"]
    assert sim.store.select("calls", call_sid=SID)[0]["transcript"] == raw["transcript"]


def test_without_the_cache_every_read_goes_to_the_database_and_handle_saves_itself(tmp_path):
    sim, tenant = build(tmp_path, VOICE_STATE_CACHE="0")
    assert sim.rt.settings.voice_state_cache is False
    sim.rt.flow.turn(tenant, SID, harness.CALLER, "Hello", sim.rt.now())
    seen = count(sim.store)
    sim.rt.flow.turn(tenant, SID, harness.CALLER, "My AC stopped cooling", sim.rt.now())
    assert seen.count(("select", "runtime_state")) == 3 and seen.count(("update", "runtime_state")) == 4
    assert not sim.rt.engine._live
    assert texts(stored(sim, tenant))[-1].endswith("What ZIP code is the home in?")


# --- nothing is lost --------------------------------------------------------------------------------------------------
def test_the_database_holds_every_turn_and_a_restart_continues_the_call(tmp_path):
    sim, tenant = build(tmp_path)
    for line in ("Hello", "My AC stopped cooling"):
        sim.rt.flow.turn(tenant, SID, harness.CALLER, line, sim.rt.now())
        raw = stored(sim, tenant)
        assert raw == sim.rt.engine.find_convo(tenant, "voice", SID).to_dict() and texts(raw)[-2] == line
    again = harness.build(tmp_path, llm=LLMClient(harness.sim_settings(tmp_path), script=[ZIP], mode="mock"), seed=False)
    assert not again.rt.engine._live                                          # a new process: nothing in memory
    c = again.rt.engine.find_convo(tenant, "voice", SID)
    assert texts(c.to_dict()) == texts(raw) and c.meta["turns"] == 2
    again.rt.flow.turn(tenant, SID, harness.CALLER, "It is 78701", again.rt.now())
    assert again.rt.engine.find_convo(tenant, "voice", SID).meta["turns"] == 3


def test_a_hang_up_in_the_middle_of_a_turn_keeps_the_turn(tmp_path):
    sim, tenant = build(tmp_path)
    flow, mock = sim.rt.flow, sim.rt.engine.llm.mock
    thinking, go = threading.Event(), threading.Event()
    respond = mock.respond

    def slow(request):
        thinking.set()
        assert go.wait(5)
        return respond(request)
    mock.respond = slow
    turn = threading.Thread(target=flow.turn, args=(tenant, SID, harness.CALLER, "My AC stopped cooling", sim.rt.now()))
    turn.start()
    assert thinking.wait(5)
    out: dict = {}
    end = threading.Thread(target=lambda: out.update(flow.finalize(tenant, SID, sim.rt.now())))   # the caller hung up
    end.start()
    end.join(0.2)
    assert end.is_alive()                                # the hang-up waits for the turn: it never sees half a turn
    go.set()
    turn.join(5), end.join(5)
    assert not turn.is_alive() and not end.is_alive() and sim.rt.drain(5)
    raw = stored(sim, tenant)
    assert raw["meta"]["finalized"] and "My AC stopped cooling" in texts(raw) and raw["outcome"] == out["outcome"]
    assert sim.store.select("calls", call_sid=SID)[0]["transcript"] == raw["transcript"]
    assert not sim.rt.engine._live                       # the call is over: nothing of it stays in memory
    assert [a["kind"] for a in sim.rt.alert_log] == ["lead"]       # the owner's "caller hung up" alert, once
    assert flow.finalize(tenant, SID, sim.rt.now()) == {}          # a second status callback changes nothing


def test_a_failed_model_call_is_saved_like_any_turn(tmp_path):
    sim, tenant = build(tmp_path)

    def broken(request):
        raise LLMError("down")
    sim.rt.engine.llm.mock.respond = broken
    seen = count(sim.store)
    turn = sim.rt.flow.turn(tenant, SID, harness.CALLER, "My AC stopped cooling", sim.rt.now())
    assert "trouble" in turn.reply and ("update_if", "calls") in seen
    raw = stored(sim, tenant)
    assert texts(raw)[-2:] == ["My AC stopped cooling", turn.reply] and raw["outcome"] == "message"
    assert raw == sim.rt.engine.find_convo(tenant, "voice", SID).to_dict()


def test_a_tool_that_fails_is_saved_like_any_turn(tmp_path):
    book = {"content": [{"type": "tool_use", "id": "toolu_x", "name": "check_availability", "input": {"day": "not a day"}}],
            "stop_reason": "tool_use"}
    sim, tenant = build(tmp_path, [book, said("Sorry, which day works for you?")])
    turn = sim.rt.flow.turn(tenant, SID, harness.CALLER, "Can someone come out?", sim.rt.now())
    raw = stored(sim, tenant)
    assert turn.reply and texts(raw)[-1] == turn.reply.split("One moment. ")[-1] or texts(raw)[-1] == turn.reply
    assert raw == sim.rt.engine.find_convo(tenant, "voice", SID).to_dict()


def test_a_store_failure_at_the_end_of_a_turn_surfaces_and_the_next_turn_writes_everything(tmp_path):
    sim, tenant = build(tmp_path)
    update, fail = sim.store.update, [True]

    def flaky(table, row_id, patch):
        if table == "runtime_state" and isinstance(patch.get("value"), dict) and "transcript" in patch["value"] and fail[0]:
            raise StoreError("supabase PATCH -> 503")
        return update(table, row_id, patch)
    sim.store.update = flaky
    sim.rt.state.memory_fallback = False                                      # production: a store failure is not hidden
    with pytest.raises(StoreError):
        sim.rt.flow.turn(tenant, SID, harness.CALLER, "My AC stopped cooling", sim.rt.now())
    assert "My AC stopped cooling" not in texts(stored(sim, tenant))          # the database missed this turn
    fail[0] = False
    sim.rt.flow.turn(tenant, SID, harness.CALLER, "Are you there?", sim.rt.now())
    assert [t for t in texts(stored(sim, tenant)) if t in ("My AC stopped cooling", "Are you there?")] == [
        "My AC stopped cooling", "Are you there?"]                            # ...and has both now, in order


# --- two calls at once, and a change between calls ----------------------------------------------------------------------
def test_two_calls_for_one_tenant_at_once_do_not_mix(tmp_path):
    sim, tenant = build(tmp_path, sid="CAone")
    start(sim, tenant, "CAtwo", "+15125550188")
    flow, errors = sim.rt.flow, []

    def talk(sid, caller, lines):
        try:
            for line in lines:
                flow.turn(tenant, sid, caller, line, sim.rt.now())
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    a = threading.Thread(target=talk, args=("CAone", harness.CALLER, ["one a", "one b", "one c"]))
    b = threading.Thread(target=talk, args=("CAtwo", "+15125550188", ["two a", "two b", "two c"]))
    a.start(), b.start(), a.join(10), b.join(10)
    assert not errors
    for sid, mine, other in (("CAone", "one", "two"), ("CAtwo", "two", "one")):
        raw = stored(sim, tenant, sid)
        said_ = [t["text"] for t in raw["transcript"] if t["who"] == "customer"]
        assert said_ == [f"{mine} a", f"{mine} b", f"{mine} c"] and not any(other in t for t in texts(raw))
        assert raw == sim.rt.engine.find_convo(tenant, "voice", sid).to_dict() and raw["meta"]["turns"] == 3


def test_a_config_change_between_calls_is_used_by_the_next_call(tmp_path):
    sim, tenant = build(tmp_path)
    sim.rt.flow.turn(tenant, SID, harness.CALLER, "Hello", sim.rt.now())
    sim.rt.flow.finalize(tenant, SID, sim.rt.now())
    row = sim.store.select("tenants", id=tenant.id)[0]
    row["config"]["business"]["name"] = "Northwind Air"
    sim.store.update("tenants", tenant.id, {"config": row["config"]})
    twiml = sim.twilio.start_call(tenant.twilio_number, harness.CALLER, "CAnext")[1].text
    assert "Northwind Air" in twiml and tenant.config.business.name not in twiml


def test_the_budget_is_read_from_the_database_on_every_turn(tmp_path):
    """Billing is never answered from memory: a counter another writer raised stops the very next turn."""
    sim, tenant = build(tmp_path)
    flow = sim.rt.flow
    assert "ZIP" in flow.turn(tenant, SID, harness.CALLER, "My AC stopped cooling", sim.rt.now()).reply
    spend = [r for r in sim.store._read("runtime_state") if r["key"].startswith(f"spend:{tenant.id}:")]
    if spend:
        sim.store.update("runtime_state", spend[0]["id"], {"value": 10_000})
    else:
        from zoneinfo import ZoneInfo
        local = sim.rt.now().astimezone(ZoneInfo(tenant.config.business.timezone)).date().isoformat()
        sim.store.insert("runtime_state", {"key": f"spend:{tenant.id}:{local}", "tenant_id": tenant.id, "value": 10_000})
    turn = flow.turn(tenant, SID, harness.CALLER, "It is 78701", sim.rt.now())
    assert "ZIP" not in turn.reply and stored(sim, tenant)["outcome"] == "message"


# --- 911 does not wait on anything new ----------------------------------------------------------------------------------
def test_the_911_line_needs_none_of_the_new_reads(tmp_path):
    sim, tenant = build(tmp_path)

    def never(*a, **k):
        raise AssertionError("the emergency line must not wait for this")
    sim.store.select_in = never
    seen = count(sim.store)
    turn = sim.rt.flow.turn(tenant, SID, harness.CALLER, "I smell gas in the house", sim.rt.now())
    assert "911" in turn.reply and stored(sim, tenant)["outcome"] == "emergency"
    assert ("update_if", "calls") in seen                # and the turn is written like any other


def test_every_utterance_reaches_the_engine_as_before(tmp_path):
    sim, tenant = build(tmp_path)
    got: list[str] = []
    handle = Engine.handle

    def spy(self, tenant, channel, contact, text, *a, **k):
        got.append(text)
        return handle(self, tenant, channel, contact, text, *a, **k)
    Engine.handle = spy
    try:
        for line in ("Hello", "", "I smell gas in the house"):
            sim.rt.flow.turn(tenant, SID, harness.CALLER, line, sim.rt.now())
    finally:
        Engine.handle = handle
    assert got == ["Hello", "", "I smell gas in the house"]
    assert [t["text"] for t in stored(sim, tenant)["transcript"] if t["who"] == "customer"] == ["Hello", "I smell gas in the house"]


# --- the pieces ---------------------------------------------------------------------------------------------------------
def test_a_state_write_does_not_read_first_once_the_row_is_known(tmp_path):
    store = JsonStore(tmp_path)
    state = StateStore(store)
    seen = count(store)
    state.put("k", 1)
    assert seen == [("select", "runtime_state"), ("insert", "runtime_state")]
    del seen[:]
    state.put("k", 2)
    assert seen == [("update", "runtime_state")] and state.get("k") == 2
    store.delete("runtime_state", key="k")               # retention removed the row: the write finds out and recovers
    del seen[:]
    state.put("k", 3)
    assert seen == [("update", "runtime_state"), ("select", "runtime_state"), ("insert", "runtime_state")]
    assert state.get("k") == 3 and len(store.select("runtime_state", key="k")) == 1
    other = StateStore(store)                            # another process wrote: a value is never remembered, only the id
    other.put("k", 4)
    assert state.get("k") == 4


def test_several_keys_are_read_in_one_request_and_counters_add_up_under_threads(tmp_path):
    store = JsonStore(tmp_path)
    state = StateStore(store)
    state.put("a", 1.5)
    seen = count(store)
    assert state.get_many(["a", "b"]) == {"a": 1.5} and seen == [("select_in", "runtime_state")]
    assert state.incr_many([("a", 0.5, None), ("b", 2, "t1")]) == {"a": 2.0, "b": 2.0}
    assert store.select("runtime_state", key="b")[0]["tenant_id"] == "t1"
    workers = [threading.Thread(target=lambda: [state.incr_many([("a", 1, None), ("b", 1, None)]) for _ in range(25)])
               for _ in range(4)]
    [w.start() for w in workers], [w.join(10) for w in workers]
    assert state.get_many(["a", "b"]) == {"a": 102.0, "b": 102.0}
    assert state.incr("a", 1) == 103.0                   # the single-key counter still agrees with it


def test_supabase_reads_several_keys_in_one_request_and_updates_a_tenant_row_in_one(tmp_path):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=[{"id": "r1", "key": "spend:t:2026-12-31", "value": 2}])
        mine = request.url.params.get("tenant_id") == "eq.t1"
        return httpx.Response(200, json=[{"id": "c1", "tenant_id": "t1"}] if mine else [])
    store = SupabaseStore("https://db.example", "key", transport=httpx.MockTransport(handler))
    assert StateStore(store).get_many(["spend:t:2026-12-31", 'odd"key']) == {"spend:t:2026-12-31": 2}
    assert len(calls) == 1 and calls[0].url.params["key"] == 'in.("spend:t:2026-12-31","odd\\"key")'
    del calls[:]
    assert store.for_tenant("t1").update("calls", "c1", {"outcome": "message"}) == {"id": "c1", "tenant_id": "t1"}
    assert [c.method for c in calls] == ["PATCH"] and dict(calls[0].url.params) == {"tenant_id": "eq.t1", "id": "eq.c1"}
    assert store.for_tenant("t2").update("calls", "c1", {"outcome": "message"}) is None      # not this tenant's row


def test_a_tenant_scope_still_cannot_touch_another_tenants_row(tmp_path):
    store = JsonStore(tmp_path)
    row = store.insert("calls", {"tenant_id": "t1", "call_sid": "CA1", "outcome": None})
    assert store.for_tenant("t2").update("calls", row["id"], {"outcome": "spam"}) is None
    assert store.select("calls", id=row["id"])[0]["outcome"] is None
    assert store.for_tenant("t1").update("calls", row["id"], {"outcome": "message"})["outcome"] == "message"
    with pytest.raises(StoreError):
        store.for_tenant("t1").update("calls", row["id"], {"tenant_id": "t2"})
    assert store.for_tenant("t1").update("tenants", "t2", {"active": False}) is None


def test_the_memory_of_a_call_is_a_copy_and_expires(tmp_path, monkeypatch):
    sim, tenant = build(tmp_path)
    eng = sim.rt.engine
    sim.rt.flow.turn(tenant, SID, harness.CALLER, "Hello", sim.rt.now())
    c = eng.find_convo(tenant, "voice", SID)
    c.transcript.append({"who": "assistant", "text": "never saved"})
    c.meta["x"] = 1
    assert "never saved" not in texts(eng.find_convo(tenant, "voice", SID).to_dict())     # a change that is not saved is not seen
    assert "x" not in eng.find_convo(tenant, "voice", SID).meta
    import app.conversation as conv
    monkeypatch.setattr(conv, "LIVE_CALL_SECONDS", 0)
    seen = count(sim.store)
    eng.find_convo(tenant, "voice", SID)
    assert seen == [("select", "runtime_state")]                                          # too old: the database answers


# --- an alert is built from the database: the turn is there before it is handed over (review 2026-12-31) ----------------
MESSAGE = {"content": [{"type": "tool_use", "id": "toolu_m", "name": "take_message", "input": {
    "summary": "Caller John Carter, AC stopped cooling, Katy.", "urgency": "normal", "name": "John Carter",
    "address": "1200 Pin Oak Rd, Katy, TX 77494", "job_type": "AC repair", "callback_phone": None, "contact": None}}],
    "stop_reason": "tool_use"}
UTTER = "My AC stopped cooling, this is John Carter in Katy"


def test_the_turn_is_in_the_database_when_the_alert_is_handed_over(tmp_path):
    sim, tenant = build(tmp_path, [MESSAGE, said("I've passed your message to the team.")])
    at_deliver: list[dict] = []
    deliver = sim.rt.deliver

    def spy(tenant_, actions, ref):
        if any(a.get("type") == "alert" for a in actions):
            at_deliver.append({"convo": stored(sim, tenant), "call": sim.store.select("calls", call_sid=SID)[0]})
        return deliver(tenant_, actions, ref)
    sim.rt.deliver = spy
    sim.rt.flow.turn(tenant, SID, harness.CALLER, UTTER, sim.rt.now())
    [seen] = at_deliver
    assert seen["convo"]["message"]["name"] == "John Carter" and "Pin Oak" in json.dumps(seen["convo"])
    assert UTTER in texts(seen["convo"]) and texts(seen["convo"])[-1].endswith("I've passed your message to the team.")
    assert seen["call"]["transcript"] == seen["convo"]["transcript"] and seen["call"]["outcome"] == "message"


def test_what_the_delivery_queue_reads_for_the_alert_has_the_callers_details(tmp_path):
    from app import hooks_b56
    sim, tenant = build(tmp_path, [MESSAGE, said("I've passed your message to the team.")])
    read: list = []
    original = hooks_b56._convo_from_store

    def spy(store, tenant_, alert):
        c = original(store, tenant_, alert)
        if store is sim.store:   # the queue thread of an earlier test's store may still be delivering: not this call
            read.append((dict(c.message or {}), list(getattr(c, "said", []) or [])))
        return c
    hooks_b56._convo_from_store = spy
    update = sim.store.update

    def slow(table, row_id, patch):          # a slow database: the queue thread would win the race against a late save
        import time
        time.sleep(0.05)
        return update(table, row_id, patch)
    sim.store.update = slow
    try:
        sim.rt.flow.turn(tenant, SID, harness.CALLER, UTTER, sim.rt.now())
        assert sim.rt.drain(5)
        hooks_b56.queue_for(sim.store, sim.rt.state).drain()
    finally:
        hooks_b56._convo_from_store = original
    assert read and all(m.get("name") == "John Carter" for m, _ in read)


def test_a_crash_right_after_the_alert_is_handed_over_keeps_the_message(tmp_path):
    sim, tenant = build(tmp_path, [MESSAGE, said("I've passed your message to the team.")])

    def crash(*a, **k):
        raise RuntimeError("process died")
    import app.voice as voice
    after = voice.after_turn
    voice.after_turn = crash
    try:
        with pytest.raises(RuntimeError):
            sim.rt.flow.turn(tenant, SID, harness.CALLER, UTTER, sim.rt.now())
    finally:
        voice.after_turn = after
    again = harness.build(tmp_path, seed=False)          # the process comes back: only the database is left
    c = again.rt.engine.find_convo(tenant, "voice", SID)
    assert c.message["name"] == "John Carter" and c.outcome == "message" and UTTER in texts(c.to_dict())
    assert again.store.select("calls", call_sid=SID)[0]["outcome"] == "message"


def test_an_alert_turn_costs_one_more_write_and_a_plain_turn_none(tmp_path):
    sim, tenant = build(tmp_path, [ZIP, MESSAGE, said("I've passed your message to the team."), ZIP])
    flow = sim.rt.flow
    flow.turn(tenant, SID, harness.CALLER, "Hello", sim.rt.now())
    convo, rows = [], []
    update, update_if = sim.store.update, sim.store.update_if

    def on_update(table, row_id, patch):
        if table == "runtime_state" and isinstance(patch.get("value"), dict) and "transcript" in patch["value"]:
            convo.append(len(patch["value"]["transcript"]))
        return update(table, row_id, patch)

    def on_update_if(table, row_id, expect, patch):
        if table == "calls" and "transcript" in patch:
            rows.append(len(patch["transcript"]))
        return update_if(table, row_id, expect, patch)
    sim.store.update, sim.store.update_if = on_update, on_update_if
    flow.turn(tenant, SID, harness.CALLER, UTTER, sim.rt.now())
    # the conversation: before the alert, by sms_outbound.after_turn (its own save, as always) and at the end;
    # the call row once, because it did not change after the alert
    assert len(convo) == 3 and len(rows) == 1
    del convo[:], rows[:]
    seen = count(sim.store)
    flow.turn(tenant, SID, harness.CALLER, "Thanks", sim.rt.now())
    assert len(convo) == 1 and len(rows) == 1      # a turn with nothing to hand over: one write each, as before
    assert len(seen) == 6


def test_a_reader_never_puts_a_row_into_memory(tmp_path):
    sim, tenant = build(tmp_path)
    sim.rt.flow.turn(tenant, SID, harness.CALLER, "Hello", sim.rt.now())
    again = harness.build(tmp_path, seed=False)          # after a restart nothing is in memory
    eng = again.rt.engine
    assert eng.find_convo(tenant, "voice", SID) is not None and eng.convo(tenant, "voice", harness.CALLER, SID)
    assert not eng._live                                 # ...and reading does not put anything there
    again.rt.flow.turn(tenant, SID, harness.CALLER, "My AC stopped cooling", again.rt.now())
    assert list(eng._live)                               # a save under the call's lock does


def test_the_turn_is_in_the_database_when_lead_created_is_emitted_on_a_held_alert(tmp_path):
    """Law-firm intake: the alert of this turn is held (no action), but after_turn emits lead.created and its CRM job
    reads the conversation from the database (review 2026-12-31): the turn is written before that too."""
    import app.voice as voice
    sim, tenant = build(tmp_path, [MESSAGE, said("Thanks John, the firm will call you.")], slug="demo-law")
    at_emit: list[dict] = []
    after = voice.after_turn

    def spy(rt, tenant_, c, now):
        at_emit.append({"outcome": c.outcome, "emitted": bool(c.meta.get("lead_emitted")), "convo": stored(sim, tenant)})
        return after(rt, tenant_, c, now)
    voice.after_turn = spy
    try:
        turn = sim.rt.flow.turn(tenant, SID, harness.CALLER, UTTER, sim.rt.now())
    finally:
        voice.after_turn = after
    assert not any(a.get("type") == "alert" for a in turn.actions)       # the alert is held for the answer
    [seen] = at_emit
    assert seen["outcome"] == "message" and not seen["emitted"]
    assert (seen["convo"].get("message") or {}).get("name") == "John Carter" and UTTER in texts(seen["convo"])


def test_an_interrupt_note_never_overwrites_a_finalized_call(tmp_path):
    """RelaySession._note_interrupt read and saved the conversation without the call's lock (review 2026-12-31): a count
    read before the hang-up was saved after it and the conversation in the database was no longer finalized."""
    import time
    from types import SimpleNamespace
    from app.voice_stream import RelaySession
    sim, tenant = build(tmp_path, VOICE_STATE_CACHE="0")       # every read is a copy from the database, as with 2 processes
    eng, flow = sim.rt.engine, sim.rt.flow
    find = eng.find_convo
    reading = threading.Event()

    def slow_find(*a, **k):
        c = find(*a, **k)
        if threading.current_thread() is not threading.main_thread():
            reading.set()
            time.sleep(0.2)                                    # the interrupt holds an old copy while the call ends
        return c
    eng.find_convo = slow_find
    session = SimpleNamespace(rt=sim.rt, tenant=tenant, call_sid=SID)
    t = threading.Thread(target=RelaySession._note_interrupt, args=(session, {}))
    t.start()
    assert reading.wait(2)
    with flow._lock(SID):                                      # the hang-up: finalize marks the call and saves it
        c = find(tenant, "voice", SID)
        c.meta["finalized"] = True
        eng.save_convo(c)
    t.join(5)
    assert stored(sim, tenant)["meta"].get("finalized") is True


# --- the incoming-call webhook (post-launch small fixes, 2026-12-31) ----------------------------------------------

def test_the_incoming_call_webhook_makes_19_round_trips_before_the_notice(tmp_path):
    """Was 25: both Twilio spend counters are read in one request, the reservation adds to both after one read, and a
    key that was read a line earlier and has no row is inserted without a second read. Nothing is cached: the tenant,
    the caps, the spend and the concurrent-call slot are all still read from the database on every call."""
    sim = harness.build(tmp_path, general=True)
    tenant = sim.tenant("demo-hvac")
    seen: list[tuple[str, str]] = []
    for name in OPS:                                 # every thread: the webhook runs on the server's own
        def wrapped(*a, _orig=getattr(sim.store, name), _name=name, **k):
            seen.append((_name, a[0]))
            return _orig(*a, **k)
        setattr(sim.store, name, wrapped)
    sim.twilio.start_call(tenant.twilio_number, harness.CALLER, "CAfirst")
    assert len(seen) == 19, seen
    assert ("select", "tenants") in seen                                  # the tenant is read, not remembered
    assert seen.count(("select_in", "runtime_state")) == 2                # caps check, then the reservation
    keys = [r["key"] for r in sim.store.select("runtime_state")]
    assert len(keys) == len(set(keys))                                    # no key was inserted twice


def test_a_second_call_reserves_on_top_of_the_first_and_release_takes_both_back(tmp_path):
    from app import cost_caps
    from app.notify.calllog import twilio_cost_key
    sim = harness.build(tmp_path, general=True)
    tenant, state, now = sim.tenant("demo-hvac"), sim.rt.state, sim.rt.now()
    caps = cost_caps.Caps(max_concurrent_calls=5)
    mine = twilio_cost_key(tenant.id, cost_caps.local_day(tenant, now))
    everyone = cost_caps.global_key(cost_caps.utc_day(now))
    assert cost_caps.admit_call(state, tenant, "CA1", now, caps, usd=0.5) == ""
    assert cost_caps.admit_call(state, tenant, "CA2", now, caps, usd=0.5) == ""
    assert cost_caps.admit_call(state, tenant, "CA2", now, caps, usd=0.5) == ""     # a retry reserves nothing more
    assert cost_caps.twilio_spent(state, tenant, now) == (1.0, 1.0)
    assert sorted(state.get(cost_caps.active_key(tenant))) == ["CA1", "CA2"]
    cost_caps.release_call(state, tenant, "CA1")
    cost_caps.release_call(state, tenant, "CA1")                                    # idempotent
    assert cost_caps.twilio_spent(state, tenant, now) == (0.5, 0.5)
    state.put(mine, 0.2, tenant.id)                                                 # never below zero
    cost_caps.release_call(state, tenant, "CA2")
    assert state.get(mine) == 0.0 and state.get(everyone) == 0.0
    keys = [r["key"] for r in sim.store.select("runtime_state")]
    assert len(keys) == len(set(keys))


def test_a_put_marked_absent_still_updates_a_row_that_exists(tmp_path):
    state = StateStore(JsonStore(tmp_path / "s"))
    state.put("k", 1, None, absent=True)            # no row: inserted
    assert state.get("k") == 1
    state.put("k", 2, None, absent=True)            # the row is known: updated, never a second row
    other = StateStore(state.store)                 # another process that has not seen the key
    assert other.get("k") == 2
    other.put("k", 3, None, absent=True)            # its read remembered the row
    assert [r["value"] for r in state.store.select("runtime_state", key="k")] == [3]
