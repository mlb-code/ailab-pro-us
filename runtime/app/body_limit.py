"""Bounded request bodies.

The runtime runs as one uvicorn worker: a request body read without a limit (or with quadratic `bytes +=` growth) lets a
single large unauthenticated POST hold the event loop and every live call with it. Every reader of a raw body goes
through this module:

- `read_limited(receive, limit, declared)`: an ASGI receive loop that collects chunks in a list, stops as soon as more
  than `limit` bytes arrived and refuses a declared Content-Length over the limit before reading anything.
- `request_body(request, limit)`: the same for a Starlette `Request` inside a route (`request.stream()`).
- `BodyLimitMiddleware`: a runtime-wide ceiling for every HTTP request (`Settings.max_request_body_bytes`), so routes
  that call `request.json()` / `request.form()` are bounded too. Over the limit = 413, nothing passed to the app.

The Twilio webhooks have their own, smaller limit (`Settings.max_webhook_body_bytes`), applied by
`app.twilio_auth.TwilioSignatureMiddleware` before the signature check.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from starlette.exceptions import HTTPException

# Twilio's webhook bodies are a few KB (a long speech result is still far below this). Settings.max_webhook_body_bytes.
DEFAULT_WEBHOOK_BODY_BYTES = 64 * 1024
# Every other request (admin JSON, chat, reviews): Settings.max_request_body_bytes.
DEFAULT_REQUEST_BODY_BYTES = 1024 * 1024


class BodyTooLarge(HTTPException):
    """413. An HTTPException, so a route that reads its body through `request_body` answers 413 without extra code."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail="request body too large")


def declared_length(scope: dict[str, Any]) -> int | None:
    """The request's Content-Length header (None when absent or unreadable)."""
    for k, v in scope.get("headers", []):
        if k.lower() == b"content-length":
            try:
                n = int(v.decode("latin-1").strip())
            except ValueError:
                return None
            return n if n >= 0 else None
    return None


async def read_limited(receive: Callable[[], Awaitable[dict[str, Any]]], limit: int,
                       declared: int | None = None) -> bytes:
    """The whole body, or BodyTooLarge as soon as it is known to exceed `limit` bytes (nothing more is read)."""
    if declared is not None and declared > limit:
        raise BodyTooLarge()
    chunks: list[bytes] = []
    size = 0
    more = True
    while more:
        msg = await receive()
        if msg.get("type") == "http.disconnect":
            break
        chunk = msg.get("body", b"") or b""
        size += len(chunk)
        if size > limit:
            raise BodyTooLarge()
        if chunk:
            chunks.append(chunk)
        more = bool(msg.get("more_body", False))
    return b"".join(chunks)


async def request_body(request: Any, limit: int) -> bytes:
    """`await request.body()` with a ceiling: BodyTooLarge (413) past `limit` bytes, checked on Content-Length first."""
    declared = declared_length(request.scope)
    if declared is not None and declared > limit:
        raise BodyTooLarge()
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise BodyTooLarge()
        if chunk:
            chunks.append(chunk)
    return b"".join(chunks)


async def send_413(send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"text/plain"), (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": b"request body too large"})


class BodyLimitMiddleware:
    """Runtime-wide ceiling on HTTP request bodies (WebSockets are not touched)."""

    def __init__(self, app, settings) -> None:
        self.app = app
        self.limit = int(getattr(settings, "max_request_body_bytes", DEFAULT_REQUEST_BODY_BYTES))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.limit <= 0:
            return await self.app(scope, receive, send)
        declared = declared_length(scope)
        if declared is not None and declared > self.limit:
            return await send_413(send)
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            msg = await receive()
            if msg.get("type") == "http.request":
                received += len(msg.get("body", b"") or b"")
                if received > self.limit:
                    raise BodyTooLarge()
            return msg

        async def tracking_send(msg):
            nonlocal started
            if msg.get("type") == "http.response.start":
                started = True
            await send(msg)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except BodyTooLarge:
            if not started:
                await send_413(send)
