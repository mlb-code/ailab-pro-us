"""A small CalDAV client (RFC 4791) for Apple iCloud Calendar. Standard library XML + httpx, nothing else.

Apple has no OAuth for calendars: the only supported way in is CalDAV with the Apple Account e-mail and an
app-specific password. What this client does, and nothing more:

    discover(user, password)                  current-user-principal -> calendar-home-set -> the event calendars
    events(calendar_url, user, password, a, b) `calendar-query` REPORT with a time-range: the calendar objects in [a, b)
    put(calendar_url, user, password, uid, ics)  create one event (PUT, If-None-Match: *), idempotent per UID
    delete(calendar_url, user, password, uid)    remove one event we created

Safety:
- every request goes over https to the configured CalDAV root host or to a host under `allowed_suffix`
  (iCloud answers the calendar home on a partition host such as pNN-caldav.icloud.com); any other URL is refused,
  so a hostile or broken response can never send the password somewhere else;
- the password travels only in the Authorization header of those requests. It is never put in a URL, an exception
  message or a log line;
- responses are size-capped and refused when they carry a DTD (no entity expansion);
- 401 -> `CalendarAuthError` (wrong or revoked app-specific password), 403 on a write -> `CalendarAuthError`
  (read-only calendar), 5xx / 429 / network -> `CalendarError` (temporary).
"""
from __future__ import annotations

import base64
import hashlib
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urljoin, urlsplit

import httpx

from .base import CalendarAuthError, CalendarError
from .oauth import REQUEST_TIMEOUT

ICLOUD_ROOT = "https://caldav.icloud.com"
ICLOUD_SUFFIX = ".icloud.com"


class _NoCalDavUrls(logging.Filter):
    """httpx logs every request line at INFO ("HTTP Request: PUT https://pNN-caldav.icloud.com/<account number>/...").
    The path holds Apple's account number and the calendar's name, so these lines are kept out of the server log.
    (Credentials are never in a URL; this is about the identifier in the path.)"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            return ICLOUD_SUFFIX not in record.getMessage()
        except Exception:  # noqa: BLE001 - a log filter must never raise
            return True


logging.getLogger("httpx").addFilter(_NoCalDavUrls())
MAX_BODY = 8 * 1024 * 1024
MAX_REDIRECTS = 3

D = "{DAV:}"
C = "{urn:ietf:params:xml:ns:caldav}"
XML_HEAD = '<?xml version="1.0" encoding="utf-8"?>'
NS = 'xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"'

PRINCIPAL_BODY = f'{XML_HEAD}<d:propfind {NS}><d:prop><d:current-user-principal/></d:prop></d:propfind>'
HOME_BODY = f'{XML_HEAD}<d:propfind {NS}><d:prop><c:calendar-home-set/></d:prop></d:propfind>'
LIST_BODY = (f'{XML_HEAD}<d:propfind {NS}><d:prop><d:resourcetype/><d:displayname/>'
             '<c:supported-calendar-component-set/><d:current-user-privilege-set/></d:prop></d:propfind>')
# Data minimisation: ask only for the properties the busy-time check reads. A server that ignores the partial
# request and returns whole events is handled by app.calendar.ical, which reads the same properties and drops the rest.
BUSY_PROPS = ("UID", "DTSTART", "DTEND", "DURATION", "RRULE", "RDATE", "EXDATE", "RECURRENCE-ID", "STATUS", "TRANSP")
_PARTIAL = ('<c:calendar-data><c:comp name="VCALENDAR"><c:prop name="VERSION"/><c:comp name="VEVENT">'
            + "".join(f'<c:prop name="{p}"/>' for p in BUSY_PROPS)
            + '</c:comp><c:comp name="VTIMEZONE"/></c:comp></c:calendar-data>')


def _report_body(start: datetime, end: datetime, partial: bool) -> str:
    def z(dt: datetime) -> str:
        return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    data = _PARTIAL if partial else "<c:calendar-data/>"
    return (f'{XML_HEAD}<c:calendar-query {NS}><d:prop><d:getetag/>{data}</d:prop>'
            '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
            f'<c:time-range start="{z(start)}" end="{z(end)}"/>'
            '</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')


@dataclass(frozen=True)
class CalendarInfo:
    url: str
    name: str
    writable: bool

    @property
    def id(self) -> str:
        """Opaque, stable id for the portal (the URL itself holds Apple's account number and stays on the server)."""
        return hashlib.sha256(self.url.encode()).hexdigest()[:16]


class CalDavClient:
    def __init__(self, http: httpx.Client | None = None, root: str = ICLOUD_ROOT,
                 allowed_suffix: str = ICLOUD_SUFFIX):
        self.http = http or httpx.Client(timeout=REQUEST_TIMEOUT)
        self.root = root.rstrip("/") + "/"
        self.root_host = (urlsplit(self.root).hostname or "").lower()
        self.allowed_suffix = allowed_suffix.lower()

    # --- transport -------------------------------------------------------------------------------------------------
    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not host or parts.username or parts.password:
            return False
        return host == self.root_host or (bool(self.allowed_suffix) and host.endswith(self.allowed_suffix))

    def _send(self, method: str, url: str, user: str, password: str, *, body: str | None = None,
              headers: dict[str, str] | None = None) -> httpx.Response:
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        for _ in range(MAX_REDIRECTS + 1):
            if not self.allowed(url):
                raise CalendarError("caldav: refusing a request outside the calendar service")
            h = {"Authorization": f"Basic {token}", "User-Agent": "ai-receptionist-caldav/1", **(headers or {})}
            if body is not None:
                h.setdefault("Content-Type", "application/xml; charset=utf-8")
            try:
                resp = self.http.request(method, url, content=body.encode() if body is not None else None,
                                         headers=h, timeout=REQUEST_TIMEOUT, follow_redirects=False)
            except httpx.HTTPError as exc:
                raise CalendarError(f"caldav unreachable: {type(exc).__name__}") from None
            if resp.status_code in (301, 302, 307, 308) and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                continue
            if resp.status_code == 401:
                raise CalendarAuthError("caldav: sign-in refused (app-specific password wrong or revoked)", status=401)
            if resp.status_code >= 500 or resp.status_code == 429:
                raise CalendarError(f"caldav {method} -> {resp.status_code}", status=resp.status_code)
            if len(resp.content) > MAX_BODY:
                raise CalendarError("caldav: response too large")
            return resp
        raise CalendarError("caldav: too many redirects")

    @staticmethod
    def _xml(resp: httpx.Response) -> ET.Element:
        raw = resp.content
        if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw.upper():
            raise CalendarError("caldav: unexpected document type in the response")
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            raise CalendarError("caldav: unreadable response", status=resp.status_code) from None
        if root.tag != "{DAV:}multistatus":   # a 207 that is not a WebDAV answer (an error page, a notice): never read as "no events"
            raise CalendarError("caldav: unexpected document in the response", status=resp.status_code)
        return root

    def _propfind(self, url: str, user: str, password: str, body: str, depth: str) -> tuple[str, ET.Element]:
        resp = self._send("PROPFIND", url, user, password, body=body, headers={"Depth": depth})
        if resp.status_code == 403:
            raise CalendarAuthError("caldav: access denied", status=403)
        if resp.status_code != 207:
            raise CalendarError(f"caldav PROPFIND -> {resp.status_code}", status=resp.status_code)
        return str(resp.url), self._xml(resp)

    @staticmethod
    def _ok_props(response: ET.Element) -> list[ET.Element]:
        """The <prop> elements of the propstats that answered 200."""
        out = []
        for ps in response.findall(f"{D}propstat"):
            status = (ps.findtext(f"{D}status") or "200")
            if " 200" in status or status.strip() == "200":
                out += ps.findall(f"{D}prop")
        return out

    # --- discovery -------------------------------------------------------------------------------------------------
    def _href(self, base: str, root: ET.Element, prop: str) -> str:
        for resp in root.findall(f"{D}response"):
            for p in self._ok_props(resp):
                href = p.findtext(f"{prop}/{D}href")
                if href and href.strip():
                    url = urljoin(base, href.strip())
                    if not self.allowed(url):
                        raise CalendarError("caldav: the server pointed outside the calendar service")
                    return url
        raise CalendarError("caldav: the account has no calendar service")

    def discover(self, user: str, password: str) -> tuple[str, list[CalendarInfo]]:
        """(calendar home URL, event calendars). Calendars for reminders (VTODO only) are left out."""
        base, root = self._propfind(self.root, user, password, PRINCIPAL_BODY, "0")
        principal = self._href(base, root, f"{D}current-user-principal")
        base, root = self._propfind(principal, user, password, HOME_BODY, "0")
        home = self._href(base, root, f"{C}calendar-home-set")
        base, root = self._propfind(home, user, password, LIST_BODY, "1")
        out: list[CalendarInfo] = []
        for resp in root.findall(f"{D}response"):
            href = (resp.findtext(f"{D}href") or "").strip()
            props = self._ok_props(resp)
            if not href or not any(p.find(f"{D}resourcetype/{C}calendar") is not None for p in props):
                continue
            comps = [c.get("name", "").upper() for p in props
                     for c in p.findall(f"{C}supported-calendar-component-set/{C}comp")]
            if comps and "VEVENT" not in comps:
                continue
            privs = [child.tag for p in props for priv in p.findall(f"{D}current-user-privilege-set/{D}privilege")
                     for child in priv]
            writable = not privs or any(t in (f"{D}write", f"{D}write-content", f"{D}bind", f"{D}all") for t in privs)
            url = urljoin(base, href)
            if not url.endswith("/"):
                url += "/"
            if not self.allowed(url):
                continue
            name = next((p.findtext(f"{D}displayname") for p in props if p.findtext(f"{D}displayname")), None)
            out.append(CalendarInfo(url, (name or "Calendar").strip()[:120], writable))
        return home, out

    # --- events ----------------------------------------------------------------------------------------------------
    def events(self, calendar_url: str, user: str, password: str, start: datetime, end: datetime) -> list[str]:
        """The calendar objects (iCalendar text) with an event in [start, end)."""
        resp = None
        for partial in (True, False):
            resp = self._send("REPORT", calendar_url, user, password, body=_report_body(start, end, partial),
                              headers={"Depth": "1"})
            if resp.status_code == 207:
                break
            if resp.status_code in (403, 404):
                raise CalendarAuthError("caldav: the chosen calendar is gone or no longer shared with this account", status=resp.status_code)
            # a server that does not accept the partial calendar-data request: ask once more for whole objects
        if resp is None or resp.status_code != 207:
            raise CalendarError(f"caldav REPORT -> {resp.status_code if resp is not None else 'no response'}",
                                status=resp.status_code if resp is not None else None)
        root = self._xml(resp)
        out: list[str] = []
        for r in root.findall(f"{D}response"):
            for p in self._ok_props(r):
                data = p.findtext(f"{C}calendar-data")
                if data and "BEGIN:VCALENDAR" in data:
                    out.append(data)
        return out

    def _event_url(self, calendar_url: str, uid: str) -> str:
        base = calendar_url if calendar_url.endswith("/") else calendar_url + "/"
        return base + quote(uid, safe="") + ".ics"

    def put(self, calendar_url: str, user: str, password: str, uid: str, ics: str) -> None:
        """Create the event. The UID names the resource and `If-None-Match: *` refuses a second copy, so sending the
        same booking twice (a retry after a timeout) leaves exactly one event: 412 means it is already there."""
        url = self._event_url(calendar_url, uid)
        headers = {"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"}
        last: CalendarError | None = None
        for _attempt in (0, 1):
            try:
                resp = self._send("PUT", url, user, password, body=ics, headers=headers)
            except CalendarAuthError:
                raise
            except CalendarError as exc:   # network / 5xx: the write may or may not have landed; the retry is safe
                last = exc
                continue
            if resp.status_code in (200, 201, 204, 412):
                return
            if resp.status_code == 403:
                raise CalendarAuthError("caldav: the calendar is read-only for this account", status=403)
            if resp.status_code == 404:
                raise CalendarAuthError("caldav: the chosen calendar no longer exists", status=404)
            raise CalendarError(f"caldav PUT -> {resp.status_code}", status=resp.status_code)
        raise last or CalendarError("caldav PUT failed")

    def delete(self, calendar_url: str, user: str, password: str, uid: str) -> None:
        resp = self._send("DELETE", self._event_url(calendar_url, uid), user, password)
        if resp.status_code in (200, 204, 404, 410):
            return
        if resp.status_code == 403:
            raise CalendarAuthError("caldav: the calendar is read-only for this account", status=403)
        raise CalendarError(f"caldav DELETE -> {resp.status_code}", status=resp.status_code)
