"""The assistant answered half sentences ("I'd like to have some", "Per", "How long is": a tester's calls, 2026-12-30).
Stage 1: a voice prompt rule ("Go ahead." and wait). Stage 2, off by default (VOICE_FRAGMENT_HOLD_SECONDS): the relay
loop holds a short unfinished prompt for a moment and joins it with the next one. Words about danger are never held and
a held fragment is never lost.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import brain, guard, settings as settings_mod
from app.tenants import load_file
from app.voice import VoiceTurn
from app.voice_stream import FRAGMENT_MAX_HOLDS, RelaySession, looks_unfinished
from sim import harness

RULE = '- If the caller stops mid-sentence, say only "Go ahead." (or "Continúe.")'


# --- stage 1: the prompt --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("slug", ["demo-hvac", "demo-realty", "demo-salon", "demo-law", "demo-insurance"])
def test_every_voice_prompt_says_go_ahead_and_wait(slug):
    cfg = load_file(harness.tenant_path(slug)).config
    assert RULE in brain.system_prompt(cfg, "voice")
    for channel in ("sms", "chat"):
        assert "Go ahead." not in brain.system_prompt(cfg, channel)     # written text is not cut off by a pause
    for line in ("Go ahead.", "Continúe."):
        check = guard.check_reply(line, cfg, "voice")
        assert check.text == line and not check.violations              # the reply guard lets the two words through


# --- stage 2: what looks unfinished -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("said", ["I'd like to have some", "Per", "How long is", "per", "I need to", "What about the",
                                  "Do you have lessons for", "Quisiera una", "I’d", "and"])
def test_fragments(said):
    assert looks_unfinished(said)


@pytest.mark.parametrize("said", ["", "Yes", "No", "Dana Lee", "60614", "312 555 0142", "Spanish lessons", "Thank you",
                                  "How long is a lesson?", "I'd like to have some.", "Per hour?", "Okay", "Tomorrow morning",
                                  "I would like to know how long each one of the lessons is",   # long: a turn of its own
                                  "That's it", "Call me", "Yes I do"])
def test_whole_answers_are_not_held(said):
    assert not looks_unfinished(said)


def test_the_switch_is_off_by_default_and_bounded():
    assert settings_mod.load({"RUNTIME_MODE": "sim"}).voice_fragment_hold_s == 0.0
    assert settings_mod.load({"RUNTIME_MODE": "sim", "VOICE_FRAGMENT_HOLD_SECONDS": "0.9"}).voice_fragment_hold_s == 0.9
    assert settings_mod.load({"RUNTIME_MODE": "sim", "VOICE_FRAGMENT_HOLD_SECONDS": "30"}).voice_fragment_hold_s == 3.0
    assert settings_mod.load({"RUNTIME_MODE": "sim", "VOICE_FRAGMENT_HOLD_SECONDS": ""}).voice_fragment_hold_s == 0.0


# --- stage 2: the relay loop -------------------------------------------------------------------------------------------------
class FakeFlow:
    def __init__(self):
        self.turns: list[tuple[str, bool]] = []
        self.lost = self.finalized = 0

    def notice_heard(self, *_a):
        pass

    def note_interrupt(self, *_a):   # VoiceFlow.note_interrupt (2026-12-31): the count is saved under the call's lock
        pass

    def turn(self, _tenant, _sid, _caller, text, _now, sink=None):
        self.turns.append((text, sink is not None))
        return VoiceTurn(reply="Okay.", end=text == "bye")

    def relay_lost(self, *_a):
        self.lost += 1

    def finalize(self, *_a):
        self.finalized += 1


class FakeSocket:
    def __init__(self):
        self.sent: list[dict] = []
        self.closed = False

    async def send_text(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self, code=1000):
        self.closed = True


def session(tmp_path, hold: str = "0.2", slug: str = "demo-salon"):
    settings = harness.sim_settings(tmp_path, VOICE_FRAGMENT_HOLD_SECONDS=hold)
    noted: list[dict] = []
    rt = SimpleNamespace(settings=settings, flow=FakeFlow(), now=lambda: datetime.now(timezone.utc),
                         engine=SimpleNamespace(find_convo=lambda *_a: None, save_convo=noted.append))
    tenant = load_file(harness.tenant_path(slug))
    ws = FakeSocket()
    return RelaySession(rt, tenant, "CA1", ws), rt.flow, ws


def prompt(text: str, last: bool = True) -> dict:
    return {"type": "prompt", "voicePrompt": text, "last": last}


SETUP = {"type": "setup", "callSid": "CA1", "from": "+13125550177"}


def run(s: RelaySession, events: list, gaps: dict[int, float] | None = None) -> None:
    """Feed the events to the relay loop; `gaps[i]` = seconds to wait before event i."""
    async def go():
        async def feed():
            for i, e in enumerate(events):
                await asyncio.sleep((gaps or {}).get(i, 0))
                await s.queue.put(e)
        feeder = asyncio.create_task(feed())
        await asyncio.wait_for(s._loop(), 10)
        await feeder
    asyncio.run(go())


def test_off_by_default_every_prompt_is_its_own_turn(tmp_path):
    s, flow, _ws = session(tmp_path, hold="0")
    run(s, [SETUP, prompt("How long is"), prompt("a lesson?"), None], {2: 0.05, 3: 0.05})
    assert [t for t, _ in flow.turns] == ["How long is", "a lesson?"] and flow.lost == 1


@pytest.mark.parametrize("first, rest", [("I'd like to have some", "information about Spanish lessons"),
                                         ("Per", "hour or per lesson?"), ("How long is", "a lesson?")])
def test_a_fragment_from_the_calls_is_held_and_joined_with_what_follows(tmp_path, first, rest):
    s, flow, ws = session(tmp_path)
    run(s, [SETUP, prompt(first), prompt(rest), None], {2: 0.05, 3: 0.3})
    assert flow.turns == [(f"{first} {rest}", True)]
    assert [m["token"] for m in ws.sent if m["type"] == "text"] == ["Okay."]     # one answer, to the whole sentence


def test_a_fragment_with_nothing_after_it_is_not_lost(tmp_path):
    s, flow, _ws = session(tmp_path)
    run(s, [SETUP, prompt("How long is"), None], {2: 0.6})                       # longer than the hold
    assert flow.turns == [("How long is", True)] and flow.lost == 1


def test_a_fragment_is_processed_when_the_socket_closes_during_the_hold(tmp_path):
    s, flow, ws = session(tmp_path, hold="1.0")
    run(s, [SETUP, prompt("How long is"), None], {2: 0.05})
    assert flow.turns == [("How long is", False)] and flow.lost == 1             # kept; nothing spoken into a closed socket
    assert not [m for m in ws.sent if m["type"] == "text"]


def test_three_pieces_are_joined_and_the_wait_is_bounded(tmp_path):
    s, flow, _ws = session(tmp_path)
    run(s, [SETUP, prompt("I'd like to"), prompt("know about the"), prompt("price of a"), prompt("lesson"), None],
        {2: 0.05, 3: 0.05, 4: 0.05, 5: 0.4})
    assert FRAGMENT_MAX_HOLDS == 2
    assert [t for t, _ in flow.turns] == ["I'd like to know about the price of a", "lesson"]


@pytest.mark.parametrize("said", ["my husband collapsed and", "there is a fire in the", "someone has a gun and"])
def test_words_about_danger_are_never_held(tmp_path, said):
    s, flow, _ws = session(tmp_path, hold="1.0")
    assert looks_unfinished(said) and guard.present_danger(said)
    run(s, [SETUP, prompt(said), prompt("please hurry"), None], {2: 0.3, 3: 0.05})
    assert [t for t, _ in flow.turns] == [said, "please hurry"]                  # answered at once, not after the hold


def test_wording_accounts_do_not_hold_their_emergency_words_either(tmp_path):
    s, flow, _ws = session(tmp_path, hold="1.0", slug="demo-hvac")
    run(s, [SETUP, prompt("I smell gas in the"), prompt("basement"), None], {2: 0.3, 3: 0.05})
    assert [t for t, _ in flow.turns] == ["I smell gas in the", "basement"]


def test_a_whole_answer_is_not_delayed(tmp_path):
    s, flow, _ws = session(tmp_path, hold="1.0")
    run(s, [SETUP, prompt("Yes"), prompt("bye")], {2: 0.2})
    assert [t for t, _ in flow.turns] == ["Yes", "bye"] and flow.finalized == 1


def test_prompts_that_queued_up_are_joined_and_partial_prompts_and_interrupts_are_not(tmp_path):
    s, flow, _ws = session(tmp_path)
    s.queue.put_nowait(SETUP)
    for e in (prompt("Do you teach"), prompt("Do you teach Fr", last=False), {"type": "interrupt"},
              prompt("French on weekends?"), None):
        s.queue.put_nowait(e)                                                    # all waiting before the turn runs
    run(s, [])
    assert [t for t, _ in flow.turns] == ["Do you teach French on weekends?"] and flow.lost == 1


def test_silence_is_not_held(tmp_path):
    s, flow, _ws = session(tmp_path)
    run(s, [SETUP, None], {1: 1.3})                                              # VOICE_SILENCE_SECONDS=1 in the simulator
    assert flow.turns == [("", True)]
