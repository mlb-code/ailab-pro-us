"""A fake CalDAV server shaped like iCloud's, for offline tests (helpers only, no tests in this module).

What it copies from the real service (public CalDAV behaviour, RFC 4791 / RFC 6638 as iCloud applies it):
- discovery in three steps: `PROPFIND /` (current-user-principal) -> `PROPFIND /<account>/principal/`
  (calendar-home-set, an ABSOLUTE url on a partition host with an explicit :443) -> `PROPFIND Depth:1` on the home;
- the home also lists collections that are not event calendars (inbox, outbox, notification, a Reminders list with
  VTODO only, a read-only subscribed calendar);
- HTTP Basic sign-in; 401 for a wrong or revoked app-specific password;
- `calendar-query` REPORT with a time-range returns whole calendar objects: a recurring event comes back as its master
  VEVENT (with RRULE) plus its overrides, NOT expanded, whenever one instance may fall in the range;
- `PUT` with `If-None-Match: *` -> 201, or 412 when the resource exists; `DELETE` -> 204 / 404.

It is NOT the real service: nothing in this repository has run against iCloud itself (runtime/README.md, Calendars).
"""
from __future__ import annotations

import base64
import re
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import unquote
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

import httpx
from icalendar import Calendar

ROOT_HOST = "caldav.icloud.com"
HOME_HOST = "p42-caldav.icloud.com"
ACCOUNT = "10203040506"
APPLE_ID = "dana.owner@icloud.com"
APP_PASSWORD = "abcd-efgh-ijkl-mnop"
HOME = f"/{ACCOUNT}/calendars/"
MS = '<?xml version="1.0" encoding="UTF-8"?><multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'


def _resp(href: str, props: str) -> str:
    return (f"<response><href>{escape(href)}</href><propstat><prop>{props}</prop>"
            "<status>HTTP/1.1 200 OK</status></propstat></response>")


def ics(uid: str, body: str, tzdef: str = "") -> str:
    """A calendar object from VEVENT property lines (one or more VEVENTs separated by a line `--`)."""
    events = "".join(f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20261001T000000Z\r\n"
                     + "\r\n".join(x.strip() for x in part.strip().splitlines()) + "\r\nEND:VEVENT\r\n"
                     for part in body.split("--"))
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Apple Inc.//iOS 26.0//EN\r\n{tzdef}{events}END:VCALENDAR\r\n"


class FakeCalDav:
    def __init__(self, tz: str = "America/Chicago"):
        self.tz = ZoneInfo(tz)
        self.accounts = {APPLE_ID: APP_PASSWORD}
        self.revoked = False
        self.down = False
        self.requests: list[httpx.Request] = []
        # path -> calendar. `objects`: resource name -> iCalendar text.
        self.calendars: dict[str, dict] = {
            f"{HOME}home/": {"name": "Home", "comps": ["VEVENT"], "writable": True, "objects": {}},
            f"{HOME}work/": {"name": "Work", "comps": ["VEVENT"], "writable": True, "objects": {}},
            f"{HOME}tasks/": {"name": "Reminders", "comps": ["VTODO"], "writable": True, "objects": {}},
            f"{HOME}holidays/": {"name": "US Holidays", "comps": ["VEVENT"], "writable": False, "objects": {}},
        }
        self.reject_partial = False      # True: 400 for a partial calendar-data request (the client must fall back)
        self.lose_next_put_reply = False  # True: the next PUT is stored, then the connection "times out"
        self.put_status = None           # an HTTP status every PUT answers with (e.g. 403, 507, 418), nothing stored
        self.delete_status = None        # ... every DELETE
        self.report_status = None        # ... every REPORT
        self.garbage_report = False      # True: REPORT answers 207 with a body that is not a multistatus document
        self.puts = 0
        self.seq = 0

    # --- helpers for tests ---------------------------------------------------------------------------------------
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport())

    def add(self, text: str, calendar: str = "home") -> str:
        self.seq += 1
        name = f"owner-{self.seq}.ics"
        self.calendars[f"{HOME}{calendar}/"]["objects"][name] = text
        return name

    def owner_busy(self, start: datetime, end: datetime, calendar: str = "home") -> str:
        z = lambda d: d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
        return self.add(ics(f"owner-{self.seq + 1}@icloud", f"DTSTART:{z(start)}\nDTEND:{z(end)}\nSUMMARY:Owner block"),
                        calendar)

    def created(self, calendar: str = "home") -> list[dict]:
        """Events the receptionist wrote, parsed back (unfolded, unescaped)."""
        out = []
        for name, text in self.calendars[f"{HOME}{calendar}/"]["objects"].items():
            if name.startswith("owner-"):
                continue
            ev = Calendar.from_ical(text).walk("VEVENT")[0]
            out.append({"resource": name, "uid": str(ev["UID"]), "summary": str(ev.get("SUMMARY")),
                        "description": str(ev.get("DESCRIPTION")), "location": str(ev.get("LOCATION") or ""),
                        "start": ev.decoded("DTSTART").isoformat(), "end": ev.decoded("DTEND").isoformat(),
                        "transp": str(ev.get("TRANSP") or ""), "raw": text})
        return out

    # --- server --------------------------------------------------------------------------------------------------
    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            return httpx.Response(503)
        auth = request.headers.get("authorization", "")
        try:
            user, _, pw = base64.b64decode(auth.removeprefix("Basic ")).decode().partition(":")
        except Exception:  # noqa: BLE001
            user = pw = ""
        if self.revoked or not auth.startswith("Basic ") or self.accounts.get(user) != pw:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Basic realm="MobileMe"'})
        path, method, host = unquote(request.url.path), request.method, request.url.host
        if method == "PROPFIND":
            return self._propfind(host, path, request)
        if host != HOME_HOST:
            return httpx.Response(404)
        cal_path = next((p for p in self.calendars if path.startswith(p)), None)
        if cal_path is None:
            return httpx.Response(404)
        cal, name = self.calendars[cal_path], path[len(cal_path):]
        if method == "REPORT" and not name:
            if self.report_status:
                return httpx.Response(self.report_status)
            if self.garbage_report:
                return httpx.Response(207, content=b"<html><body>Service notice</body></html>", headers={"Content-Type": "text/html"})
            return self._report(cal_path, cal, request)
        if method == "PUT" and name and self.put_status:
            return httpx.Response(self.put_status)
        if method == "DELETE" and name and self.delete_status:
            return httpx.Response(self.delete_status)
        if method == "PUT" and name:
            if not cal["writable"]:
                return httpx.Response(403)
            if request.headers.get("if-none-match") == "*" and name in cal["objects"]:
                return httpx.Response(412)
            created = name not in cal["objects"]
            cal["objects"][name] = request.content.decode()
            self.puts += 1
            if self.lose_next_put_reply:
                self.lose_next_put_reply = False
                raise httpx.ReadTimeout("the reply never arrived", request=request)
            return httpx.Response(201 if created else 204, headers={"ETag": f'"{self.puts}"'})
        if method == "DELETE" and name:
            if not cal["writable"]:
                return httpx.Response(403)
            return httpx.Response(204 if cal["objects"].pop(name, None) is not None else 404)
        return httpx.Response(405)

    def _propfind(self, host: str, path: str, request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        depth = request.headers.get("depth", "0")
        principal = f"/{ACCOUNT}/principal/"
        if host == ROOT_HOST and path == "/" and "current-user-principal" in body:
            xml = _resp("/", f"<current-user-principal><href>{principal}</href></current-user-principal>")
        elif host == ROOT_HOST and path == principal and "calendar-home-set" in body:
            xml = _resp(principal, f"<C:calendar-home-set><href>https://{HOME_HOST}:443{HOME}</href></C:calendar-home-set>")
        elif host == HOME_HOST and path == HOME and depth == "1":
            xml = _resp(HOME, "<resourcetype><collection/></resourcetype>")
            for name in ("inbox", "outbox", "notification"):
                xml += _resp(f"{HOME}{name}/", "<resourcetype><collection/></resourcetype>")
            for p, c in self.calendars.items():
                comps = "".join(f'<C:comp name="{x}"/>' for x in c["comps"])
                privs = "<privilege><read/></privilege>" + ("<privilege><write/></privilege><privilege><write-content/></privilege>"
                                                            if c["writable"] else "")
                xml += _resp(p, "<resourcetype><collection/><C:calendar/></resourcetype>"
                                f"<displayname>{escape(c['name'])}</displayname>"
                                f"<C:supported-calendar-component-set>{comps}</C:supported-calendar-component-set>"
                                f"<current-user-privilege-set>{privs}</current-user-privilege-set>")
        else:
            return httpx.Response(404)
        return httpx.Response(207, content=(MS + xml + "</multistatus>").encode(),
                              headers={"Content-Type": "text/xml; charset=UTF-8"})

    def _may_match(self, text: str, lo: datetime, hi: datetime) -> bool:
        """Server-side time-range filter: a recurring master matches when it starts before the range ends."""
        for ev in Calendar.from_ical(text).walk("VEVENT"):
            s = ev.decoded("DTSTART")
            if not isinstance(s, datetime):
                s = datetime.combine(s, time(0), self.tz)
            elif s.tzinfo is None:
                s = s.replace(tzinfo=self.tz)
            if ev.get("RRULE") is not None:
                if s < hi:
                    return True
                continue
            if ev.get("DTEND") is not None:
                e = ev.decoded("DTEND")
                if not isinstance(e, datetime):
                    e = datetime.combine(e, time(0), self.tz)
                elif e.tzinfo is None:
                    e = e.replace(tzinfo=self.tz)
            else:
                e = s + (timedelta(days=1) if isinstance(ev.decoded("DTSTART"), date)
                         and not isinstance(ev.decoded("DTSTART"), datetime) else timedelta(0))
            if s < hi and e > lo:
                return True
        return False

    def _report(self, cal_path: str, cal: dict, request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        if "calendar-query" not in body or request.headers.get("depth") != "1":
            return httpx.Response(400)
        if self.reject_partial and "<c:comp name=" in body:
            return httpx.Response(400)
        m = re.search(r'time-range start="(\d{8}T\d{6}Z)" end="(\d{8}T\d{6}Z)"', body)
        if not m:
            return httpx.Response(400)
        lo, hi = (datetime.strptime(x, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) for x in m.groups())
        xml = ""
        for name, text in cal["objects"].items():
            if self._may_match(text, lo, hi):
                xml += _resp(f"{cal_path}{name}", f'<getetag>"e-{name}"</getetag><C:calendar-data>{escape(text)}</C:calendar-data>')
        return httpx.Response(207, content=(MS + xml + "</multistatus>").encode(),
                              headers={"Content-Type": "text/xml; charset=UTF-8"})
