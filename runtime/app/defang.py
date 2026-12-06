"""Caller-provided text made safe to show to an owner (security review 2026-12-06).

Whatever a caller or chat visitor says can reach the owner's inbox, phone and calendar. HTML is escaped where it is HTML,
but mail, SMS and calendar apps still turn a bare "example.com" or "https://..." into a link, so a caller could plant a
phishing link in an alert or event that looks like it came from us. Caller-provided values are therefore "defanged"
(example[.]com, hxxps://). Used by the owner alerts (app.notify.templates), the daily summary, the on-call staff text
(app.dispatch) and calendar events (app.calendar.base).
"""
from __future__ import annotations

import re
from typing import Any

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f؜​-‏ -‮⁠-⁩﻿]")
_SCHEME = re.compile(r"\b(?:(https?)|ftp)(?=\s*:\s*/)", re.I)
_HOST = re.compile(r"\b(?:[^\W_](?:[\w-]{0,61}[^\W_])?\.)+[^\W\d_]{2,24}\b")
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
SUBJECT_FIELD_MAX = 60


def defang(text: Any) -> str:
    """Caller-provided text with links made inert: control and invisible direction characters removed, "http(s)" ->
    "hxxp(s)", "ftp" -> "fxp", and every dot of a host name or IPv4 address -> "[.]" (example[.]com, 10[.]0[.]0[.]1)."""
    out = _CONTROL.sub(" ", "" if text is None else str(text))
    out = _SCHEME.sub(lambda m: ("hxxps" if m.group(1).lower() == "https" else "hxxp") if m.group(1) else "fxp", out)
    out = _HOST.sub(lambda m: m.group(0).replace(".", "[.]"), out)
    return _IPV4.sub(lambda m: m.group(0).replace(".", "[.]"), out)


def subject_field(text: Any, limit: int = SUBJECT_FIELD_MAX) -> str:
    """A caller-provided value for an e-mail subject: defanged, one line (no control characters or line breaks, so no
    header injection), spaces collapsed, at most `limit` characters."""
    one = " ".join(defang(text).split())
    return one if len(one) <= limit else one[:limit - 1].rstrip() + "…"


def email_or_defanged(text: Any) -> str:
    """An e-mail address the caller gave: kept as is when it is exactly one well-formed address (guard.valid_email: the
    owner writes to it, e.g. the video call link), else defanged like any other caller text."""
    from .guard import valid_email
    raw = "" if text is None else str(text)
    return raw.strip() if valid_email(raw) else defang(raw)
