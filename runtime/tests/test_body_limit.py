"""Bounded request bodies (app.body_limit): a large unauthenticated POST is refused before the signature check and
reading stops at the limit, so one request cannot hold the single uvicorn worker."""
from __future__ import annotations

import asyncio
import json

import pytest

from app import body_limit, settings as settings_mod
from sim import harness

LIMIT = body_limit.DEFAULT_WEBHOOK_BODY_BYTES


@pytest.fixture
def sim(tmp_path):
    return harness.build(tmp_path)


def _chunks(total: int, size: int = 8192):
    sent = 0
    while sent < total:
        n = min(size, total - sent)
        sent += n
        yield b"a" * n


# --- the reader ----------------------------------------------------------------------------------------------------------
def test_read_limited_collects_chunks_and_stops_at_the_limit():
    pulled = []

    async def receive():
        pulled.append(1)
        return {"type": "http.request", "body": b"x" * 1000, "more_body": True}

    with pytest.raises(body_limit.BodyTooLarge):
        asyncio.run(body_limit.read_limited(receive, 4500))
    assert len(pulled) == 5   # 5 x 1000 > 4500: nothing read after that

    msgs = iter([{"type": "http.request", "body": b"ab", "more_body": True},
                 {"type": "http.request", "body": b"cd", "more_body": False}])

    async def receive2():
        return next(msgs)
    assert asyncio.run(body_limit.read_limited(receive2, 4)) == b"abcd"   # exactly at the limit is fine


def test_read_limited_refuses_a_declared_length_without_reading():
    async def receive():
        raise AssertionError("must not read")
    with pytest.raises(body_limit.BodyTooLarge):
        asyncio.run(body_limit.read_limited(receive, 100, declared=101))


def test_declared_length_parsing():
    assert body_limit.declared_length({"headers": [(b"content-length", b"12")]}) == 12
    assert body_limit.declared_length({"headers": [(b"Content-Length", b"x")]}) is None
    assert body_limit.declared_length({"headers": []}) is None


def test_settings_limits_default_and_env():
    s = settings_mod.load({"RUNTIME_MODE": "sim"})
    assert (s.max_webhook_body_bytes, s.max_request_body_bytes) == (64 * 1024, 1024 * 1024)
    s = settings_mod.load({"RUNTIME_MODE": "sim", "MAX_WEBHOOK_BODY_BYTES": "32768", "MAX_REQUEST_BODY_BYTES": "nope"})
    assert (s.max_webhook_body_bytes, s.max_request_body_bytes) == (32768, 1024 * 1024)
    assert settings_mod.load({"RUNTIME_MODE": "sim", "MAX_WEBHOOK_BODY_BYTES": "10"}).max_webhook_body_bytes == LIMIT


# --- Twilio webhooks ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/sms/incoming", "/voice/incoming"])
def test_twilio_webhook_over_the_limit_is_413_before_the_signature_check(sim, path):
    r = sim.client.post(path, content=b"a" * (LIMIT + 1),
                        headers={"Content-Type": "application/x-www-form-urlencoded", "X-Twilio-Signature": "bogus"})
    assert r.status_code == 413


@pytest.mark.parametrize("path", ["/sms/incoming", "/voice/incoming"])
def test_twilio_webhook_chunked_without_content_length_is_413(sim, path):
    r = sim.client.post(path, content=_chunks(LIMIT * 4),
                        headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


def test_twilio_webhook_under_the_limit_still_checks_the_signature(sim):
    r = sim.client.post("/sms/incoming", content=b"From=%2B17135550100&Body=hi",
                        headers={"Content-Type": "application/x-www-form-urlencoded", "X-Twilio-Signature": "bogus"})
    assert r.status_code == 403
    assert sim.call().start().text   # a normal signed call is answered


# --- every other request ------------------------------------------------------------------------------------------------
def test_runtime_wide_ceiling_for_any_route(sim):
    big = body_limit.DEFAULT_REQUEST_BODY_BYTES + 1
    assert sim.client.post("/jobs/tick", content=b"a" * big).status_code == 413
    assert sim.client.post("/jobs/tick", content=b"{}").status_code in (401, 403)   # small: reaches the route
    from app.notify.routes import SIM_ADMIN_TOKEN
    admin = {"Authorization": f"Bearer {SIM_ADMIN_TOKEN}", "Content-Type": "application/json"}
    # no Content-Length (chunked): the route's own request.json() is cut off at the ceiling
    assert sim.client.post("/jobs/provision", content=_chunks(big + 10_000), headers=admin).status_code == 413
    assert sim.client.post("/jobs/provision", content=b'{"job_id": ""}', headers=admin).status_code == 400


def test_chat_and_demo_bodies_are_bounded(sim):
    big = json.dumps({"page": "x" * 20_000})
    assert sim.client.post("/chat/demo-hvac/session", content=big,
                           headers={"Content-Type": "application/json"}).status_code in (400, 404)
    r = sim.client.post("/demo/session", content=_chunks(200_000), headers={"Content-Type": "application/json"})
    assert r.status_code in (400, 403)


def test_review_route_body_is_bounded(sim):
    r = sim.client.post("/reviews/demo-hvac/job-completed", content=b"a" * 20_000,
                        headers={"Content-Type": "application/json"})
    assert r.status_code == 413
