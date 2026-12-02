#!/usr/bin/env python3
"""Render the Facebook post cards and lint the post bank. Stdlib + Node/Playwright (already a dev dependency).

usage:
  python3 social/bank/render.py              lint posts.json, then render every card to social/bank/img/slot-NN.png
  python3 social/bank/render.py --slot 7     render one card
  python3 social/bank/render.py --check      lint only (no browser): rules below, images exist, PNGs <= 400 KB
  python3 social/bank/render.py --self-test  the lint rules against made-up bad posts
  python3 social/bank/render.py --page-art   the page's cover and profile picture (social/cover.html, profile.html)

Cards come from social/bank/card.html (design "Workday", the site's design since 2026-11-25); text from posts.json ("card":
kicker, num, num_label, title with one *accent* word, sub, optional theme); colors, fonts, brand name and domain from
config/brand.json (landing_theme, fonts.landing_css). Same rendering method as tools/build_landing.py (OG images). The fonts
come from Google Fonts like every page of the site; a card is not written when they did not load (no fallback-font cards).

Lint (2026-12-01): kinds, 40-120 words, ends with an ailabpro.co link, every ailabpro.co link is a page in site/ (and its
#anchor an id on it), banned claims (FTC words; texting is switched off, so no texting promise anywhere; the legal "AI
assistant" wording; retired offers), every dollar amount and cents figure from the price book's products still sold
(FirstRing plans, the website and its extras; retired setup-fee items, founding prices and bundles are not), plan name +
price + minutes pairs, trial days and minutes, the money-back days, unique first 60 characters (the poster's "already
posted" key), also against every retired opening in retired.json, image = social/bank/img/slot-NN.png of its own slot,
card field lengths.
"""
import base64
import html
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SITE = os.path.join(ROOT, 'site')
POSTS = os.path.join(HERE, 'posts.json')
RETIRED = os.path.join(HERE, 'retired.json')
IMG = os.path.join(HERE, 'img')
MAX_BYTES = 400 * 1024
KEY_LEN = 60  # = social/fb_post.py KEY_LEN
KINDS = {'tip', 'stat', 'how-it-works', 'faq', 'product', 'story-sample', 'website', 'review', 'myth-fact', 'real-estate'}
# main tile color per kind (card.html .th-*); "card": {"theme": ...} overrides
THEMES = {'product': 'blue', 'how-it-works': 'blue', 'real-estate': 'blue', 'faq': 'ink', 'myth-fact': 'ink', 'stat': 'ink',
          'review': 'ink', 'tip': 'white', 'website': 'white', 'story-sample': 'white'}
# FTC / claims / brand rules (see social/bank/README.he.md). Case-insensitive substrings.
BANNED = ['hipaa', 'tcpa compliant', 'tcpa-compliant', 'compliant', 'guaranteed', 'guarantee you', 'testimonial',
          'dental', 'dentist', 'patient', 'israel', 'hebrew', 'best in', '#1', 'world-class', 'revolution',
          # legal review 2026-11-27: "virtual assistant" alone could be a remote human; callers hear "an AI assistant"
          'virtual assistant',
          # retired offers (price book v2.0 / v2.1): setup-fee receptionist, founding price, bundles, the old guarantee
          'founding', 'bundle', 'satisfaction guarantee', 'review-request', '14-day']
# Texting is switched off (brand.json texting.enabled = false, the runtime's SMS_ENABLED) until US carrier registration:
# no post may say the receptionist texts anyone. Website buttons that open the visitor's own messages app are not our
# texting, and "write the text" is the website copywriting, so these exact phrases are allowed; any other "text" /
# "texts" / "texting" / "SMS" fails.
TEXT_OK = ['click-to-text', 'call and text buttons', 'call or text button', 'written down as text', 'write the text']
TEXT_RX = re.compile(r'\b(?:text(?:s|ed|ing)?|sms|text-?back)\b', re.I)
EMOJI_RX = re.compile('[\U0001F300-\U0001FAFF☀-➿]')
URL_RX = re.compile(r'https://ailabpro\.co(/[^\s#]*)?(#[A-Za-z0-9_-]+)?')
PLAN_RX = re.compile(r'(?<!Lab )\b(Starter|Plus|Pro|Business)\b(?: plan)?(?: is| at| costs|:)? \$(\d[\d,]*)(?:/mo| a month)?'
                     r'(?:(?: with|,| for| and)(?: up to)? ([\d,]+) (?:voice )?minutes)?')


def load():
    with open(POSTS, encoding='utf-8') as fh:
        return json.load(fh)


def brand():
    with open(os.path.join(ROOT, 'config', 'brand.json'), encoding='utf-8') as fh:
        return json.load(fh)


def pricebook():
    with open(os.path.join(ROOT, 'config', 'pricebook.json'), encoding='utf-8') as fh:
        return json.load(fh)


def norm(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def key(s):
    """The poster's "already posted" key (social/fb_post.py key())."""
    return norm(s)[:KEY_LEN]


def retired_keys():
    try:
        with open(RETIRED, encoding='utf-8') as fh:
            return {r['key']: r for r in json.load(fh)['openings']}
    except OSError:
        return {}


def sold(pb):
    """Price-book items still sold: available, not retired, not a retired FirstRing code, not unmarketed."""
    gone = set((pb['rules'].get('subscription') or {}).get('retired_codes') or [])
    return [i for i in pb['items'] if i.get('availability') == 'available' and not i.get('retired')
            and i['code'] not in gone and i.get('marketed') is not False]


def allowed_dollars(pb=None):
    """Whole-dollar amounts a post may print: the FirstRing plans' monthly prices and the setup / monthly prices of the
    items still sold (the website and its extras). Retired setup-fee items, founding prices and bundles are not allowed."""
    pb = pb or pricebook()
    cents = {pl['monthly_cents'] for pl in pb.get('plans', [])}
    for i in sold(pb):
        for k in ('setup_cents', 'monthly_cents'):
            if i.get(k):
                cents.add(i[k])
    return {c // 100 for c in cents if c % 100 == 0}


def per_minute_cents(pb=None):
    """The arithmetic a post may show: cents per included minute of each plan (monthly price / minutes, rounded or cut:
    '49 cents a minute'), and the share of the plan an N-minute call uses (N = 1..10), in cents ('$1.47')."""
    pb = pb or pricebook()
    per_min, per_call = set(), set()
    for pl in pb.get('plans', []):
        m, mins = pl['monthly_cents'], pl['included_usage']['voice_minutes']
        per_min.update({round(m / mins), m // mins})
        per_call.update(round(m * n / mins) for n in range(1, 11))
    return per_min, per_call


def words(msg):
    return len(re.findall(r"[A-Za-z0-9$%][\w$%,.'’–-]*", msg))


def page_ids(path):
    """(exists, ids) for a site path like /firstring/ ('' = the home page)."""
    p = path or '/'
    f = os.path.join(SITE, p.strip('/'), 'index.html') if p.endswith('/') else os.path.join(SITE, p.strip('/'))
    if not os.path.isfile(f):
        return False, set()
    with open(f, encoding='utf-8') as fh:
        return True, set(re.findall(r'\sid="([^"]+)"', fh.read()))


def check_links(tag, m, errs, cache):
    for path, anchor in URL_RX.findall(m):
        if path not in cache:
            cache[path] = page_ids(path)
        ok, ids = cache[path]
        if not ok:
            errs.append(f'{tag}: link https://ailabpro.co{path} is not a page in site/')
        elif anchor and anchor[1:] not in ids:
            errs.append(f'{tag}: link https://ailabpro.co{path}{anchor}: no id="{anchor[1:]}" on that page')


def check_facts(tag, text, pb, errs):
    plans = {pl['name']: pl for pl in pb.get('plans', [])}
    sub = pb['rules'].get('subscription') or {}
    for name, amt, mins in PLAN_RX.findall(text):
        pl = plans[name]
        if int(amt.replace(',', '')) * 100 != pl['monthly_cents']:
            errs.append(f'{tag}: {name} is ${pl["monthly_cents"] // 100}/mo in the price book, not ${amt}')
        if mins and int(mins.replace(',', '')) != pl['included_usage']['voice_minutes']:
            errs.append(f'{tag}: {name} includes {pl["included_usage"]["voice_minutes"]:,} minutes, not {mins}')
    for d in re.findall(r'\b(\d+)-day (?:free )?trial', text, re.I):
        if int(d) != sub.get('trial_days'):
            errs.append(f'{tag}: the free trial is {sub.get("trial_days")} days, not {d}')
    for n in re.findall(r'\btrial\b[^.\n]{0,60}?\b(\d+) (?:free )?minutes', text, re.I):
        if int(n) != sub.get('trial_minutes'):
            errs.append(f'{tag}: the trial includes {sub.get("trial_minutes")} minutes, not {n}')
    mb = (pb.get('refund_rules', {}).get('subscription') or {}).get('money_back_days')
    for d in re.findall(r'\b(\d+)-day money-back', text, re.I):
        if int(d) != mb:
            errs.append(f'{tag}: the money-back window is {mb} days, not {d}')
    if re.search(r'\bsetup fees?\b', text, re.I) and not re.search(r'\bno setup fee\b', text, re.I):
        errs.append(f'{tag}: FirstRing has no setup fee; only "no setup fee" may be said')


def check_card(tag, p, errs):
    c = p.get('card') or {}
    if not c.get('title'):
        errs.append(f'{tag}: card without a title')
        return
    if c['title'].count('*') not in (0, 2):
        errs.append(f'{tag}: card title takes at most one *accent* word or phrase')
    if len(c['title'].replace('*', '')) > 64:
        errs.append(f'{tag}: card title over 64 characters (a headline must read at feed size)')
    if len(c.get('kicker', '')) > 44:
        errs.append(f'{tag}: card kicker over 44 characters')
    if len(c.get('sub', '')) > 80:
        errs.append(f'{tag}: card sub line over 80 characters')
    if len(c.get('num', '')) > 7:
        errs.append(f'{tag}: card num over 7 characters')
    if len(c.get('num_label', '')) > 40:
        errs.append(f'{tag}: card num_label over 40 characters')
    if c.get('num_label') and not c.get('num'):
        errs.append(f'{tag}: card num_label without num')
    if c.get('theme') and c['theme'] not in ('blue', 'ink', 'white'):
        errs.append(f'{tag}: card theme must be blue, ink or white')


def lint(data, check_images=True, pb=None, retired=None):
    errs = []
    pb = pb or pricebook()
    retired = retired_keys() if retired is None else retired
    posts = data['posts']
    slots = [p['slot'] for p in posts]
    if sorted(slots) != list(range(1, len(posts) + 1)):
        errs.append(f'slots must be 1..{len(posts)} without gaps: {slots}')
    ids = [p.get('id') for p in posts]
    if len(set(ids)) != len(ids):
        errs.append('post ids must be unique')
    dollars = allowed_dollars(pb)
    per_min, per_call = per_minute_cents(pb)
    site = brand()['site_url']
    seen = {}
    links = {}
    for p in posts:
        tag = f"slot {p['slot']}"
        m = p['message']
        cardtxt = ' | '.join(str(v) for k, v in (p.get('card') or {}).items() if k != 'theme')
        both = m + ' \n' + cardtxt
        if p['kind'] not in KINDS:
            errs.append(f'{tag}: unknown kind {p["kind"]}')
        if not 40 <= words(m) <= 120:
            errs.append(f'{tag}: {words(m)} words (40-120)')
        if not m.rstrip().split()[-1].startswith(site):
            errs.append(f'{tag}: must end with a {site} link')
        check_links(tag, m, errs, links)
        if len(re.findall(r'(?<!\w)#\w', m)) > 2:
            errs.append(f'{tag}: more than 2 hashtags')
        if EMOJI_RX.findall(both):
            errs.append(f'{tag}: no emojis (the bank never used them)')
        low = both.lower()
        for b in BANNED:
            if b in low:
                errs.append(f'{tag}: banned phrase "{b}"')
        rest = low
        for ok in TEXT_OK:
            rest = rest.replace(ok, ' ')
        for t in sorted(set(x.lower() for x in TEXT_RX.findall(rest))):
            errs.append(f'{tag}: "{t}": texting is switched off, no post may promise or mention texting')
        for whole, cents in re.findall(r'\$(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d\d))?', both):
            if cents:
                if int(whole.replace(',', '')) * 100 + int(cents) not in per_call:
                    errs.append(f'{tag}: ${whole}.{cents} is not a plan price per call (price book arithmetic)')
            elif int(whole.replace(',', '')) not in dollars:
                errs.append(f'{tag}: ${whole} is not a price of a plan or product still sold (price book)')
        for c in re.findall(r'\b(\d+)(?:¢| cents)', both):
            if int(c) not in per_min:
                errs.append(f'{tag}: {c} cents is not a plan price per included minute (price book arithmetic)')
        check_facts(tag, both, pb, errs)
        if p['kind'] == 'stat' and not re.search(r'survey|report|FCC|CFR|source', m, re.I):
            errs.append(f'{tag}: a stat post must name its source')
        k = key(m)
        if len(norm(m)) < KEY_LEN:
            errs.append(f'{tag}: message shorter than {KEY_LEN} characters (the poster matches on them)')
        if k in seen:
            errs.append(f'{tag}: first {KEY_LEN} characters repeat slot {seen[k]} (the poster matches on them)')
        seen[k] = p['slot']
        if k in retired:
            errs.append(f'{tag}: first {KEY_LEN} characters equal a retired post ({retired[k].get("id")}) that may be on '
                        f'the page: the poster would take it as already posted')
        want = f'social/bank/img/slot-{p["slot"]:02d}.png'
        if p.get('image') != want:
            errs.append(f'{tag}: image must be {want}')
        if not p.get('card'):
            errs.append(f'{tag}: no "card" to render the image from')
        else:
            check_card(tag, p, errs)
        if p.get('skip') and not p.get('skip_note'):
            errs.append(f'{tag}: a held post ("skip") needs a "skip_note" saying why')
        if p.get('image') and check_images:
            path = os.path.join(ROOT, p['image'])
            if not os.path.exists(path):
                errs.append(f'{tag}: image missing: {p["image"]}')
            elif os.path.getsize(path) > MAX_BYTES:
                errs.append(f'{tag}: {p["image"]} is over 400 KB')
    return errs


NOBREAK_RX = re.compile(r'([A-Za-z0-9$]+(?:-[A-Za-z0-9]+)+)')


def smart(s):
    """Typographic quotes for the card image: "x" -> “x”, it's -> it’s."""
    s = re.sub(r'(^|[\s(*])"', '\\1“', s or '')
    return s.replace('"', '”').replace("'", '’')


def card_html(tpl, b, card, kind, gem):
    th = b['landing_theme']
    card = {k: (smart(v) if k in ('kicker', 'title', 'sub', 'num_label') else v) for k, v in card.items()}
    title = html.escape(card['title'])
    title = NOBREAK_RX.sub(r'<span class="nw">\1</span>', title)   # "one-truck" never breaks at its hyphen
    title = re.sub(r'\*([^*]+)\*', r'<em>\1</em>', title, count=1)
    theme = card.get('theme') or THEMES.get(kind, 'blue')
    cls = ['has-num' if card.get('num') else '', 'side-blue' if theme == 'ink' else '']
    vals = {'FONT': html.escape(b['fonts'].get('landing_css') or b['fonts']['google_css']), 'BG': th['bg'], 'CARD': th['card'],
            'INK': th['ink'], 'INK2': th['ink_2'], 'MUTED': th['muted'], 'LINE': th['line'], 'BLUE': th['blue'],
            'SUN': th['sun'], 'THEME': theme, 'BODYCLASS': ' '.join(c for c in cls if c),
            'KICKER': html.escape(card.get('kicker', '')), 'NUM': html.escape(card.get('num', '')),
            'NUMLABEL': html.escape(card.get('num_label', '')), 'TITLE': title, 'SUB': html.escape(card.get('sub', '')),
            'GEM': gem, 'BRAND': html.escape(b['name']), 'DOMAIN': html.escape(b['domain'])}
    return re.sub(r'\{\{([A-Z0-9]+)\}\}', lambda m: vals[m.group(1)], tpl)


RENDER_JS = r'''
import { chromium } from 'playwright';
import fs from 'node:fs';
const jobs = JSON.parse(fs.readFileSync(0, 'utf8'));
const b = await chromium.launch();
const p = await b.newPage({ viewport: { width: 1200, height: 630 } });
for (const j of jobs) {
  await p.setContent(j.html, { waitUntil: 'networkidle' });
  await p.evaluate(() => document.fonts.ready);
  const fonts = await p.evaluate(() => ['Bricolage Grotesque', 'Inter'].every(n => [...document.fonts].some(f => f.family.replace(/"/g, '') === n && f.status === 'loaded')));
  if (!fonts) { console.log('FONTS ' + j.out + ' (the brand fonts did not load: card not written)'); continue; }
  const r = await p.evaluate(() => window.fitCard());
  if (r.bad.length) { console.log('OVERFLOW ' + j.out + ' (' + r.bad.join(', ') + ')'); continue; }
  await p.screenshot({ path: j.out });
  console.log('card: ' + j.out + (r.h1 < 88 ? ' (headline ' + r.h1 + 'px)' : ''));
}
await b.close();
'''


def render(posts):
    b = brand()
    with open(os.path.join(HERE, 'card.html'), encoding='utf-8') as fh:
        tpl = fh.read()
    with open(os.path.join(SITE, 'assets', 'gem-128.png'), 'rb') as fh:
        gem = 'data:image/png;base64,' + base64.b64encode(fh.read()).decode()
    os.makedirs(IMG, exist_ok=True)
    jobs = [{'html': card_html(tpl, b, p['card'], p['kind'], gem), 'out': os.path.join(ROOT, p['image'])}
            for p in posts if p.get('card') and p.get('image', '').startswith('social/bank/img/')]
    if not jobs:
        print('render: nothing to render')
        return 0
    r = subprocess.run(['node', '--input-type=module', '-e', RENDER_JS], input=json.dumps(jobs), cwd=ROOT,
                       capture_output=True, text=True)
    print(r.stdout.strip())
    if r.returncode != 0:
        print('render: failed (run `make install`?):\n' + r.stderr[-800:])
        return 1
    return 1 if re.search(r'^(OVERFLOW|FONTS) ', r.stdout, re.M) else 0


PAGE_ART_JS = r'''
import { chromium } from 'playwright';
import { pathToFileURL } from 'node:url';
const jobs = JSON.parse(process.argv[1]);
const b = await chromium.launch();
for (const j of jobs) {
  const p = await b.newPage({ viewport: { width: j.w, height: j.h } });
  await p.goto(pathToFileURL(j.src).href, { waitUntil: 'networkidle' });
  await p.evaluate(() => document.fonts.ready);
  await p.screenshot({ path: j.out });
  console.log('page art: ' + j.out);
  await p.close();
}
await b.close();
'''


def page_art():
    """The page's cover (social/cover.html -> social/fb-cover.png) and profile picture (profile.html -> fb-profile.png)."""
    soc = os.path.dirname(HERE)
    jobs = [{'src': os.path.join(soc, 'cover.html'), 'out': os.path.join(soc, 'fb-cover.png'), 'w': 1640, 'h': 624},
            {'src': os.path.join(soc, 'profile.html'), 'out': os.path.join(soc, 'fb-profile.png'), 'w': 1024, 'h': 1024}]
    r = subprocess.run(['node', '--input-type=module', '-e', PAGE_ART_JS, json.dumps(jobs)], cwd=ROOT, capture_output=True, text=True)
    print(r.stdout.strip() or r.stderr[-800:])
    return r.returncode


def self_test():
    """Each made-up bad post must raise its error; the good one must pass."""
    pb = pricebook()
    good = {'slot': 1, 'id': 'x-1', 'kind': 'product', 'image': 'social/bank/img/slot-01.png',
            'card': {'kicker': 'FirstRing', 'num': '$49', 'num_label': 'a month', 'title': 'Calls *answered*.'},
            'message': ('FirstRing answers the calls you can\'t take. Starter is $49 a month with 100 minutes, and every '
                        'plan starts with a 7-day free trial. Callers hear that they are speaking with an AI assistant. '
                        'No setup fee and no contract. See the plans: https://ailabpro.co/firstring/#pricing')}
    cases = [
        ({}, None),
        ({'message': good['message'].replace('$49 a month', '$500 a month')}, '$500 is not a price'),
        ({'message': good['message'].replace('$49 a month with 100', '$99 a month with 100')}, 'Starter is $49/mo'),
        ({'message': good['message'].replace('with 100 minutes', 'with 400 minutes')}, 'Starter includes 100 minutes'),
        ({'message': good['message'].replace('7-day', '10-day')}, 'the free trial is 7 days'),
        ({'message': good['message'].replace('7-day', '14-day')}, 'banned phrase "14-day"'),
        ({'message': good['message'].replace('Callers hear', 'It will text you back and callers hear')}, 'texting is switched off'),
        ({'message': good['message'].replace('Callers hear', 'You get an SMS and callers hear')}, 'texting is switched off'),
        ({'message': good['message'].replace('an AI assistant', 'a virtual assistant')}, 'banned phrase "virtual assistant"'),
        ({'message': good['message'].replace('No setup fee', 'A small setup fee')}, 'no setup fee'),
        ({'message': good['message'].replace('$49 a month', '$2,450 a month')}, '$2,450 is not a price'),
        ({'message': good['message'].replace('/firstring/#pricing', '/nope/')}, 'is not a page'),
        ({'message': good['message'].replace('#pricing', '#nope')}, 'no id="nope"'),
        ({'image': 'social/bank/img/slot-02.png'}, 'image must be'),
        ({'message': good['message'].replace('Starter is', 'It is 61 cents a minute. Starter is')}, '61 cents is not'),
        ({'message': good['message'].replace('Starter is', 'A call is $1.23. Starter is')}, '$1.23 is not'),
        ({'card': {'title': 'Calls *answered* and *booked*.'}}, 'at most one *accent*'),
        ({'skip': True}, 'needs a "skip_note"'),
        ({'message': good['message'].replace('Starter is', 'Starter, from the price book, is 49 cents a minute and Starter is')}, None),
    ]
    bad = 0
    for change, want in cases:
        p = dict(good, **change)
        errs = lint({'posts': [p]}, check_images=False, pb=pb, retired={})
        hit = any(want in e for e in errs) if want else not errs
        if not hit:
            bad += 1
            print(f'self-test FAIL: {change} -> wanted {want!r}, got {errs}')
    errs = lint({'posts': [good]}, check_images=False, pb=pb, retired={key(good['message']): {'id': 'old'}})
    if not any('retired post' in e for e in errs):
        bad += 1
        print('self-test FAIL: a retired opening was not caught')
    print(f'render.py --self-test: {len(cases) + 1 - bad}/{len(cases) + 1} ok')
    return 1 if bad else 0


def main(argv):
    if '--self-test' in argv:
        return self_test()
    if '--page-art' in argv:
        return page_art()
    data = load()
    if '--check' in argv:
        errs = lint(data)
        for e in errs:
            print('ERROR ' + e)
        held = sum(1 for p in data['posts'] if p.get('skip'))
        print(f'posts.json: {len(data["posts"])} posts ({held} held), {len(errs)} errors')
        return 1 if errs else 0
    errs = lint(data, check_images=False)
    if errs:
        for e in errs:
            print('ERROR ' + e)
        return 1
    posts = data['posts']
    if '--slot' in argv:
        n = int(argv[argv.index('--slot') + 1])
        posts = [p for p in posts if p['slot'] == n]
    rc = render(posts)
    for p in posts:
        path = os.path.join(ROOT, p.get('image', ''))
        if p.get('card') and os.path.exists(path) and os.path.getsize(path) > MAX_BYTES:
            print(f'ERROR {p["image"]} is {os.path.getsize(path) // 1024} KB (max 400)')
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
