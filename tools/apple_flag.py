#!/usr/bin/env python3
"""Apple Calendar kill switch (config/brand.json apple_calendar.enabled; committed true since 2026-11-29).

On: customers are offered Google Calendar and Apple Calendar (iCloud) everywhere. Off: Apple is hidden from everything a
customer can read or reach, with this one config change plus the usual regenerate-and-publish
(`python3 tools/sync_config.py`, `python3 tools/build_landing.py`, `deno run -A --node-modules-dir=none tools/build_quote_fixtures.ts`,
`make assets`, then publish the site and deploy the Edge Functions and the runtime):

  * landing pages and legal pages (tools/build_landing.py): the copy below, the tool table row, the legal fragments
    (config/legal_apple_calendar.json holds the on and off text of every Apple passage of the legal pages);
  * the published copies of the price book (tools/sync_config.py): the same copy, and the tool leaves the lists;
  * the portal, the setup assistant, the calendar-apple Edge Function and the runtime read the flag from their copy of
    brand.json (portal-b.js, setup_engine.ts, calendar-apple/index.ts, runtime/app/calendar).

OFF_COPY is every customer-facing sentence part that names Apple Calendar, with what it says without it. A new sentence that
names Apple must be added here: with the flag off, the build fails if "Apple" or "iCloud" is left in any generated page.
The social post bank and the video script are not generated and are not covered.
"""
import copy
import json
import re

TOOL_KEY = 'icloud_calendar'
# (with Apple, without Apple): longest first, applied in order
OFF_COPY = [
    ('Appointments booked into your Google Calendar or Apple Calendar (iCloud)', 'Appointments booked into your Google Calendar'),
    ('Booking into 1 calendar: Google Calendar or Apple Calendar (iCloud)', 'Booking into 1 calendar: Google Calendar'),
    ('Booking into Google Calendar or Apple Calendar (iCloud) is included.', 'Booking into Google Calendar is included.'),
    ('into Google Calendar or Apple Calendar (iCloud)', 'into Google Calendar'),
    ('Google Calendar, Apple Calendar (iCloud) and most apps through Zapier', 'Google Calendar and most apps through Zapier'),
    ('Google Calendar, Apple Calendar (iCloud), Zapier included', 'Google Calendar, Zapier included'),
    ('(Google Calendar or Apple Calendar only)', '(Google Calendar only)'),
    ('from your Google Calendar or Apple Calendar,', 'from your Google Calendar,'),   # articles/plumbing-answering-service
    ('Google Calendar or Apple Calendar (iCloud)', 'Google Calendar'),
]
LEFT = re.compile(r'Apple|iCloud|icloud', re.I)


def enabled(brand):
    """True only when brand.json apple_calendar.enabled is true (a missing section = off)."""
    return (brand.get('apple_calendar') or {}).get('enabled') is True


def errors(brand):
    ac = brand.get('apple_calendar')
    if not (isinstance(ac, dict) and isinstance(ac.get('enabled'), bool)):
        return ['apple_calendar.enabled must be true or false']
    return []


def off_text(s):
    for a, b in OFF_COPY:
        s = s.replace(a, b)
    return s


def off_content(obj):
    """A content / price-book structure without Apple Calendar: the copy, the tool key in lists, its entries in dicts
    (integration_meta keeps the entry with no niches, the way a retired tool is hidden, so stored answers still read)."""
    if isinstance(obj, str):
        return off_text(obj)
    if isinstance(obj, list):
        return [off_content(x) for x in obj if x != TOOL_KEY]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == TOOL_KEY and isinstance(v, dict) and 'niches' in v:
                out[k] = {**copy.deepcopy(v), 'niches': [], 'note': 'Hidden: brand.json apple_calendar.enabled is false.'}
            elif k == TOOL_KEY and isinstance(v, str):
                out[k] = 'custom'      # not offered as a built-in connection while the switch is off
            else:
                out[k] = off_content(v)
        return out
    return obj


def off_pricebook_bytes(raw):
    """The published price-book copy with the switch off (same formatting as the source)."""
    return (json.dumps(off_content(json.loads(raw)), indent=2, ensure_ascii=False) + '\n').encode('utf-8')


def leftovers(text):
    """Customer-visible text that still names Apple (used on generated pages with the switch off)."""
    visible = re.sub(r'<!--.*?-->', ' ', text, flags=re.S)   # structured data and scripts count too; our own markers do not
    return sorted({m.group(0) for m in re.finditer(r'[^.<>]{0,60}(?:Apple Calendar|Apple Account|iCloud|icloud|account\.apple\.com|app-specific|Google, Apple,)[^.<>]{0,40}', visible)})


def legal_fragments(root):
    import os
    with open(os.path.join(root, 'config', 'legal_apple_calendar.json'), encoding='utf-8') as fh:
        return {k: v for k, v in json.load(fh).items() if not k.startswith('$')}


FRAG_RX = re.compile(r'(<!--apple_calendar:([a-z0-9_]+)-->)(.*?)(<!--/apple_calendar:\2-->)', re.S)


def stamp_legal(html, fragments, on):
    """Fill every <!--apple_calendar:name-->…<!--/apple_calendar:name--> of a legal page with the fragment's on / off text."""
    def fill(m):
        frag = fragments.get(m.group(2))
        if frag is None:
            raise SystemExit(f'apple_flag: legal fragment "{m.group(2)}" is not in config/legal_apple_calendar.json')
        return m.group(1) + frag['on' if on else 'off'] + m.group(4)
    return FRAG_RX.sub(fill, html)
