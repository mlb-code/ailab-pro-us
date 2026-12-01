"""Checks config/carriers.json (the call-forwarding data per phone company) and config/forwarding.json. Stdlib only.

  - carriers.json validates against config/carriers.schema.json;
  - the main companies are all there, each with sources checked within the 30 days up to the file's date (its last check);
  - grades and wording agree: a code may be worded as certain only when it was read on the company's own page (graded
    official; copy review 2026-12-01: a search snippet of that page is not enough); anything else, and where the company
    publishes nothing (official_silent), is "try this" (certain false) and the flow relies on the check;
  - a company that cannot do "Only calls I miss" never tells the customer to use "Only calls I miss";
  - every code can only be a feature code (starts with * or #): filled with a number it can never be a plain phone number;
  - customer copy never says "conditional" or "provider";
  - the short lists and the lookup names point at real entries.

usage: python3 tools/carriers_test.py      exit 0 = all checks pass
"""
import json
from datetime import date
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from schema_lite import validate  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = ['verizon', 'att', 'tmobile', 'xfinity_mobile', 'spectrum_mobile', 'metro', 'mint', 'cricket']
BANNED = re.compile(r'\bconditional\b|\bproviders?\b', re.I)


def load(name):
    with open(os.path.join(ROOT, 'config', name), encoding='utf-8') as fh:
        return json.load(fh)


def codes_of(mode):
    out = []
    for k in ('code', 'retry', 'combined', 'alt_code'):
        if mode.get(k):
            out.append((k, mode[k]))
    out += [('more', c) for c in mode.get('more') or []] + [('off', c) for c in mode.get('off') or []]
    return out


def customer_strings(doc):
    """Every string a customer can read (codes' internal notes, carrier notes and sources are not customer copy)."""
    for c in doc['carriers']:
        yield c['key'] + '.label', c['label']
        if c.get('portal'):
            for k in ('label', 'who'):
                yield f"{c['key']}.portal.{k}", c['portal'][k]
            yield c['key'] + '.portal.path', c['portal']['path']['text']
        for mk in ('missed', 'all'):
            m = c[mk]
            for k in ('why',):
                if m.get(k):
                    yield f"{c['key']}.{mk}.{k}", m[k]
            for k in ('hears', 'off_text'):
                if m.get(k):
                    yield f"{c['key']}.{mk}.{k}", m[k]['text']
            for k in ('steps', 'android_steps'):
                for i, line in enumerate((m.get(k) or {}).get('lines', [])):
                    yield f"{c['key']}.{mk}.{k}[{i}]", line
            for k, code in codes_of(m):
                if code.get('label'):
                    yield f"{c['key']}.{mk}.{k}.label", code['label']
    lv = doc['iphone']['live_voicemail']
    yield 'iphone.live_voicemail.why', lv['why']
    yield 'iphone.live_voicemail.older', lv['older']
    for i, s in enumerate(lv['steps']):
        yield f'iphone.live_voicemail.steps[{i}]', s


def check(doc, schema, fwd):
    errs = ['schema: ' + e for e in validate(doc, schema)]
    if errs:
        return errs
    by_key = {}
    for c in doc['carriers']:
        if c['key'] in by_key:
            errs.append(f"duplicate key {c['key']}")
        by_key[c['key']] = c
    if 'other' not in by_key:
        errs.append('the generic entry "other" is missing')
    if sorted(doc['main_carriers']) != sorted(MAIN):
        errs.append(f'main_carriers must be exactly {MAIN}')
    for k in MAIN:
        c = by_key.get(k)
        if not c:
            errs.append(f'main company {k} is missing')
            continue
        if not c['sources']:
            errs.append(f'{k}: no sources')
        # the file's date is the last check; every source of a main company is from that check or one up to 30 days before it
        last = date.fromisoformat(doc['checked'])
        if any(not (0 <= (last - date.fromisoformat(s['checked'])).days <= 30) for s in c['sources']):
            errs.append(f"{k}: every source of a main company must be checked within the 30 days up to {doc['checked']}")
        if c['group'] != 'mobile' or c['dial_from'] != 'this_phone':
            errs.append(f'{k}: a main company is a mobile line dialled from the phone itself')
    for name, keys in doc['short_lists'].items():
        errs += [f'short_lists.{name}: unknown company {x}' for x in keys if x not in by_key]
    for c in doc['carriers']:
        key = c['key']
        hows = {s['how'] for s in c['sources']}
        if any(s['how'] != 'third_party' and not s['url'] for s in c['sources']):
            errs.append(f'{key}: an official source needs its URL')
        for mk in ('missed', 'all'):
            m = c[mk]
            if m['kind'] == 'code' and not (m.get('code') and m.get('off')):
                errs.append(f'{key}.{mk}: kind code needs code and off')
            if m['kind'] == 'steps' and not (m.get('steps') and m.get('off_text')):
                errs.append(f'{key}.{mk}: kind steps needs steps and off_text')
            if m['kind'] == 'none' and not m.get('why'):
                errs.append(f'{key}.{mk}: kind none needs why')
            if m['kind'] == 'steps' and not 1 <= len(m['steps']['lines']) <= 4:
                errs.append(f'{key}.{mk}: at most 4 steps (the e-mail adds the check as the last one)')
            for where, code in codes_of(m):
                d = code['dial']
                tag = f'{key}.{mk}.{where} {d}'
                if d[0] not in '*#':
                    errs.append(f'{tag}: a code must start with * or # (never a plain number)')
                if where in ('code', 'retry', 'more', 'combined', 'alt_code') and '{n}' not in d:
                    errs.append(f'{tag}: a code that turns forwarding on needs the number placeholder')
                if where == 'off' and '{n}' in d:
                    errs.append(f'{tag}: a code that turns forwarding off carries no number')
                if code['verified'] == 'unverified' and code['certain']:
                    errs.append(f'{tag}: unverified but worded as certain')
                if code['verified'] == 'official' and 'official_page_read' not in hows:
                    errs.append(f'{tag}: graded official without a source that was read on the page')
                if code['certain'] and code['verified'] != 'official':
                    errs.append(f'{tag}: certain needs the code read on the company\'s own page (graded official)')
                if m.get('official_silent') and code['certain']:
                    errs.append(f'{tag}: the company publishes no code, so it cannot be worded as certain')
        if c['missed']['kind'] == 'none' and c['all']['kind'] == 'none' and 'Only calls I miss' in c['all'].get('why', ''):
            errs.append(f'{key}: "Every call" points to "Only calls I miss", which this company cannot do either')
        if c['missed']['kind'] == 'none' and c['conditional']['value'] and not c.get('needs_help'):
            errs.append(f'{key}: says missed calls can be forwarded but has no way to do it')
        if c['dial_from'] == 'none' and (c['missed']['kind'] == 'code' or c['all']['kind'] == 'code'):
            errs.append(f'{key}: a code needs a phone to dial it from')
    for where, s in customer_strings(doc):
        if BANNED.search(s):
            errs.append(f'customer copy says a banned word at {where}: {s!r}')
        if re.search(r'\{(?!n\}|fmt\})', s):
            errs.append(f'unknown placeholder at {where}: {s!r}')
    # config/forwarding.json
    p, lk = (fwd.get(k) or {} for k in ('probe', 'lookup'))
    if sorted(k for k in fwd if not k.startswith('$')) != ['lookup', 'probe']:
        errs.append('forwarding.json holds probe and lookup only (the reminder and the monitor are database settings)')
    num = lambda v, lo, hi: isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi  # noqa: E731
    if not (num(p.get('ring_seconds_missed'), 20, 60) and num(p.get('ring_seconds_all'), 5, 30) and num(p.get('window_seconds'), 30, 180)):
        errs.append('forwarding.probe: ring_seconds_missed 20-60, ring_seconds_all 5-30, window_seconds 30-180')
    if p.get('window_seconds', 0) <= p.get('ring_seconds_missed', 0):
        errs.append('forwarding.probe.window_seconds must be longer than ring_seconds_missed')
    if not (num(p.get('max_per_hour'), 1, 20) and num(p.get('max_per_day'), 1, 50) and num(p.get('min_gap_seconds'), 5, 600)):
        errs.append('forwarding.probe: max_per_hour 1-20, max_per_day 1-50, min_gap_seconds 5-600')
    if not isinstance(p.get('answering_machine_detection'), bool) or '{product}' not in str(p.get('announcement')):
        errs.append('forwarding.probe: answering_machine_detection true/false and an announcement with {product}')
    if not isinstance(lk.get('enabled'), bool) or not num(lk.get('cache_days'), 1, 365):
        errs.append('forwarding.lookup: enabled true/false, cache_days 1-365')
    return errs


def self_test(doc, schema, fwd):
    """Each rule must really fire: break one thing at a time."""
    import copy
    def broken(fn):
        d = copy.deepcopy(doc)
        fn(d)
        return check(d, schema, fwd)
    car = lambda d, k: next(c for c in d['carriers'] if c['key'] == k)  # noqa: E731
    cases = {
        'unverified worded as certain': lambda d: car(d, 'metro')['missed']['code'].update(certain=True),
        'silent company worded as certain': lambda d: car(d, 'att')['missed']['code'].update(certain=True),
        'snippet-only code worded as certain': lambda d: car(d, 'tmobile')['missed']['code'].update(certain=True),
        'every call points to a missing option': lambda d: car(d, 'ooma')['all'].update(why='Use Only calls I miss for this phone system.'),
        'official without a read source': lambda d: car(d, 'tmobile')['missed']['code'].update(verified='official'),
        'plain number as a code': lambda d: car(d, 'verizon')['all']['code'].update(dial='1{n}'),
        'banned word': lambda d: car(d, 'ringcentral')['missed']['steps']['lines'].__setitem__(0, 'Ask your provider to do it.'),
        'missing main company': lambda d: d['carriers'].remove(car(d, 'mint')),
        'stale source': lambda d: car(d, 'verizon')['sources'][0].update(checked='2025-01-01'),
        'unknown short list entry': lambda d: d['short_lists']['mobile'].append('nobody'),
    }
    return [f'self-test: "{name}" was not caught' for name, fn in cases.items() if not broken(fn)]


def main():
    doc, schema, fwd = load('carriers.json'), load('carriers.schema.json'), load('forwarding.json')
    errs = check(doc, schema, fwd) + self_test(doc, schema, fwd)
    for e in errs:
        print('FAIL ' + e)
    n = sum(len(codes_of(c[m])) for c in doc['carriers'] for m in ('missed', 'all'))
    print(f"carriers_test: {len(doc['carriers'])} companies, {n} codes, {len(errs)} problem(s)")
    return 1 if errs else 0


if __name__ == '__main__':
    sys.exit(main())
