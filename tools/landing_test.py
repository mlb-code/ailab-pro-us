"""Landing reviews rule test. Stdlib only.

The "What clients say" section renders only with >= 2 approved reviews (consent: true) in site/_content/reviews.json;
no empty "your review here" placeholders, ever. The "What a call sounds like" Sample strip was removed on 2026-11-25
(owner: too much text; it repeated the interactive demo), so it must not come back by accident.

usage: python3 tools/landing_test.py      exit 0 = all checks pass
"""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_landing as bl  # noqa: E402

REVIEW = {'name': 'Pat Doe', 'business': 'Doe Heating', 'city': 'Austin, TX', 'text': 'Answers every call.',
          'source_url': 'https://example.com/review/1', 'date': '2026-11-01', 'consent': True, 'rating': 5}
failures = []


def page_with(reviews):
    c = bl.Ctx()
    orig = bl.load
    def patched(p):
        data = orig(p)
        if os.path.basename(p) == 'reviews.json':
            data = copy.deepcopy(data)
            data['reviews'] = reviews
        return data
    bl.load = patched
    try:
        pages, _ = bl.build(c)
    finally:
        bl.load = orig
    return pages


def check(name, cond):
    print(('ok    ' if cond else 'FAIL  ') + name)
    if not cond:
        failures.append(name)


r2 = [REVIEW, dict(REVIEW, name='Lee Roe', source_url='https://example.com/review/2')]
cases = [
    ('0 reviews', [], False),
    ('1 approved review', [REVIEW], False),
    ('2 reviews, one without consent', [REVIEW, dict(r2[1], consent=False)], False),
    ('2 approved reviews', r2, True),
]
for label, reviews, shown in cases:
    pages = page_with(reviews)
    # The home page (/) is the AI Lab Pro house page since 2026-11-23 (no reviews); the full page with reviews is /home-services/.
    for rel in ('home-services/index.html', 'real-estate/index.html'):
        h = pages[rel]
        check(f'{label}: {rel} no Sample-call strip (removed 2026-11-25)', 'id="sample-calls"' not in h and 'rv--sample' not in h)
        check(f'{label}: {rel} reviews section {"present" if shown else "absent"}', ('id="reviews"' in h) == shown)
        check(f'{label}: {rel} no review placeholders', 'Your review here' not in h and 'rv--open' not in h)
        if shown:
            check(f'{label}: {rel} both reviews rendered', 'Pat Doe' in h and 'Lee Roe' in h)

try:
    page_with([dict(REVIEW, text='')])
    check('consented review with a missing field stops the build', False)
except SystemExit:
    check('consented review with a missing field stops the build', True)

# Pricing v1.1 (owner decision 2026-10-25): plan B never renders while rules.plan_b_enabled is false, and every
# coming-soon item appears only inside a labelled coming-soon block, never with a buy/quote button.
import json, re  # noqa: E402
pb = json.load(open(os.path.join(bl.ROOT, 'config', 'pricebook.json'), encoding='utf-8'))
pages = page_with([])
check('plan B is off in the price book', pb['rules']['plan_b_enabled'] is False)
b_amounts = {bl.money(i['plan_b_monthly_cents']) for i in pb['items'] if i.get('plan_b_monthly_cents') and i['plan_b_monthly_cents'] != i['monthly_cents']}
a_amounts = {bl.money(i[k]) for i in pb['items'] for k in ('setup_cents', 'monthly_cents') if isinstance(i.get(k), int)}
b_only = sorted(b_amounts - a_amounts)
soon = [i for i in pb['items'] if i.get('availability') == 'coming_soon']
for rel, h in pages.items():
    if not rel.endswith('.html'):
        continue
    vis = re.sub(r'<(script|style)\b.*?</\1>', '', h, flags=re.S)
    hits = [x for x in b_only if re.search(re.escape(x) + r'(?![\d,])', vis)]
    check(f'{rel}: no plan B price on the page {hits if hits else ""}', not hits)
    check(f'{rel}: no plan B wording ($0 setup, 12-month minimum)', not re.search(r'\$0 setup|12-month (plan|minimum)', vis, re.I))
    blocks = ''.join(re.findall(r'<(?:table|div) class="[^"]*"[^>]*data-coming-soon.*?</(?:table|div)>', vis, flags=re.S))
    outside = vis
    for blk in re.findall(r'<(?:table|div) class="[^"]*"[^>]*data-coming-soon.*?</(?:table|div)>', vis, flags=re.S):
        outside = outside.replace(blk, '')
    for i in soon:
        name = bl.esc(i['name'])
        if name in vis:
            check(f'{rel}: {i["code"]} shown only inside a coming-soon block', name in blocks and name not in outside)
    check(f'{rel}: no quote link for a coming-soon code', not any(f'offer={i["code"]}' in vis for i in soon))

# House brand (2026-11-23): / is the AI Lab Pro home, /firstring/ the FirstRing product page with the purchase path.
house, fr = pages['index.html'], pages['firstring/index.html']
vis = lambda h: re.sub(r'<[^>]+>', ' ', re.sub(r'<(script|style)\b.*?</\1>', '', h, flags=re.S))
ctx = bl.Ctx()
check('/firstring/ title carries "AI Receptionist for Small Businesses"', 'AI Receptionist for Small Businesses' in re.search(r'<title>(.*?)</title>', fr).group(1))
check('/ still says "AI receptionist for small businesses"', 'ai receptionist for small businesses' in vis(house).lower())
check('/ hero button leads to /firstring/', re.search(r'<section class="hero hero--house">.*?class="btn btn--primary" href="/firstring/"', house, re.S) is not None)
check('/firstring/ plan buttons keep the home-services niche', 'href="/start/?plan=FR_PRO&amp;niche=home_services" data-ev="trial_start" data-plan="FR_PRO"' in fr)
check('/firstring/ keeps the demo widget', 'data-demo-data' in fr)
_hero = re.search(r'<section class="hero hero--house">.*?</section>', house, re.S).group(0)
check('/ yellow FirstRing tile: "From <lowest>/mo" + "Start free trial" to the plans on the page',
      re.search(r'<article class="t t--sun feat.*?From <b class="num">' + re.escape(ctx.tokens['from_price']) + r'</b>/mo.*?href="#pricing">Start free trial</a>', _hero, re.S) is not None)
check('/ above the fold: "Meet FirstRing" button only once', _hero.count('>Meet FirstRing</a>') == 1)
# Audiences (2026-11-28): the yellow FirstRing tile names who it is for, trades first, each a link to its own page
_for = re.search(r'<p class="feat__for small">(.*?)</p>', _hero, re.S)
_for_links = re.findall(r'href="([^"]+)"', _for.group(1)) if _for else []
# /business/ ships dark (brand.json general_business.page_public false): the tile shows the two audiences; with the switch on, three
_want = ['/home-services/', '/real-estate/'] + (['/business/'] if ctx.brand['general_business']['page_public'] is True else [])
check(f'/ FirstRing tile links the audience pages of this build ({len(_want)}), home services first ({_for_links})',
      _for_links == _want and all(f'{u.strip("/")}/index.html' in pages for u in _for_links))
check('/ and /firstring/ in the sitemap', all(f'{ctx.site_url}{p}</loc>' in pages['sitemap.xml'] for p in ('/', '/firstring/')))
for rel, h in (('index.html', house), ('firstring/index.html', fr)):
    v = vis(h)
    check(f'{rel}: no client names', not re.search(r'Samsung|Haier', v))
    check(f'{rel}: no live-texting claim', not re.search(r'text-back|texts? (you|the caller) back|SMS', v, re.I))
    check(f'{rel}: no em dash in page copy outside the demo disclaimer', '—' not in v.replace(ctx.brand['disclaimers']['demo'], ''))

# Shorter pages (2026-11-25, owner: "too much text"): details live in closed folds, never deleted. Each fold is a native
# <details> (closed in the HTML) with a heading and a gist; the ids that links point to still exist; FAQ markup intact.
for rel, ids in (('home-services/index.html', ('how-it-answers', 'after-you-pay', 'included', 'tools', 'trust', 'demo', 'pricing', 'faq', 'how')),
                 ('real-estate/index.html', ('how-it-answers', 'after-you-pay', 'included', 'tools', 'trust', 'demo', 'pricing', 'faq', 'how')),
                 ('website/index.html', ('included', 'extras', 'trust', 'pages', 'pricing', 'bundle', 'faq', 'how'))):
    h = pages[rel]
    for i in ids:
        check(f'{rel}: id="{i}" exists', f'id="{i}"' in h)
    folds = re.findall(r'<details class="fold[^"]*"[^>]*>', h)
    check(f'{rel}: folds present and closed in the HTML ({len(folds)})', len(folds) >= 2 and not any(' open' in f for f in folds))
    check(f'{rel}: every fold has a heading and a gist', h.count('<details class="fold') == h.count('class="fold__t"') == h.count('class="fold__gist"'))
    v = vis(h)
    check(f'{rel}: Built with Claude / not affiliated disclosure on the page', 'not affiliated with Anthropic' in v)
    check(f'{rel}: no em dash in page copy outside the demo disclaimer', '—' not in v.replace(ctx.brand['disclaimers']['demo'], ''))
    ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', h, re.S).group(1))
    faq = next(x for x in ld['@graph'] if x['@type'] == 'FAQPage')
    check(f'{rel}: FAQPage JSON-LD matches the visible FAQ ({len(faq["mainEntity"])})', all(bl.esc(q['name']) in h for q in faq['mainEntity']))
for rel in ('home-services/index.html', 'real-estate/index.html'):
    h = pages[rel]
    check(f'{rel}: texting described as switched off (SMS is off at launch)', 'Text messages are switched off for now' in h)
    check(f'{rel}: no texting promise to callers (text-back / text alerts)', not re.search(r'(?i)text-back|text alerts|once business texting is live', vis(h)))
check('/real-estate/: never says "receptionist"', 'receptionist' not in vis(pages['real-estate/index.html']).lower())

# FirstRing monthly plans (owner decision 2026-11-25; four since 2026-11-29): the price book's packages on every FirstRing page, Pro
# highlighted, one "Start free trial" button per package to /start/?plan=<CODE> with the trial_start event, the trial/cancel
# line and the refund-policy link under them; no setup-fee, deposit, quote or founding wording; JSON-LD offers = plans.
plans = pb['plans']
sub_ = pb['rules']['subscription']
check('brand.json analytics declares the trial_start event', 'trial_start' in ctx.brand['analytics']['events'])
NICHE_OF = {'index.html': None, 'firstring/index.html': 'home_services', 'home-services/index.html': 'home_services', 'real-estate/index.html': 'real_estate',
            'business/index.html': 'general'}
for rel, niche in NICHE_OF.items():
    h = pages[rel]
    blk = re.search(r'<section class="section" id="pricing">.*?</section>', h, re.S)
    check(f'{rel}: pricing block present', blk is not None)
    if not blk:
        continue
    b = blk.group(0)
    cards = re.findall(r'<li class="plan( plan--pop)?" id="plan-[a-z-]+">(.*?</a>)\n</li>', b, re.S)
    check(f'{rel}: one card per plan of the price book ({len(cards)})', len(cards) == len(plans) == len(sub_['plan_codes']) == 4)
    check(f'{rel}: heading counts the plans ("{bl.count_word(len(plans))} plans.")', f'<h2>{bl.count_word(len(plans))} plans.' in b)
    check(f'{rel}: the bill promise right under the plans', f'<p class="plans__promise">{bl.esc(sub_["texts"]["bill_promise"])}</p>' in b)
    check(f'{rel}: Plus = Starter with more minutes', 'Everything in Starter, with more minutes</li>' in b)
    check(f'{rel}: no yearly-billing copy while rules.subscription.annual is off',
          sub_['annual']['enabled'] or (bl.esc(sub_['annual']['text']) not in h and '12 months for the price of 10' not in h))
    for (pop, body), p in zip(cards, plans):
        check(f'{rel}: {p["code"]} card shows {p["name"]} at {bl.money(p["monthly_cents"])}/mo with {p["included_usage"]["voice_minutes"]:,} minutes',
              f'>{p["name"]}</h3>' in body and f'<b class="num">{bl.money(p["monthly_cents"])}</b><span>/mo</span>' in body
              and f'<b class="num">{p["included_usage"]["voice_minutes"]:,}</b> voice minutes a month' in body)
        href = '/start/?plan=' + p['code'] + ('&amp;niche=' + niche if niche and rel != 'index.html' else '')
        check(f'{rel}: {p["code"]} button "Start free trial" -> {href} (trial_start)',
              f'href="{href}" data-ev="trial_start" data-plan="{p["code"]}">Start free trial</a>' in body)
        check(f'{rel}: {p["code"]} highlighted only if it has the badge', bool(pop) == bool(p.get('badge')) and (p.get('badge', '') in body))
        days = p['go_live_business_days']
        check(f'{rel}: {p["code"]} go-live line', f'Live in {days} business day' in body)
    check(f'{rel}: Pro is the highlighted plan', re.search(r'<li class="plan plan--pop" id="plan-fr-pro">', b) is not None)
    check(f'{rel}: trial + cancel line under the plans', bl.esc(sub_['texts']['trial']) in b and bl.esc(sub_['texts']['cancel']) in b
          and f'{sub_["trial_days"]}-day free trial</li><li>Cancel anytime</li>' in b)
    check(f'{rel}: refund policy linked next to the pricing', 'href="/legal/refund/">Refund policy</a>' in b)
    pf = pb['plan_features']
    if niche == 'real_estate':
        check(f'{rel}: no on-call dispatch on the real-estate plans', bl.esc(pf['dispatch']['label']) not in b
              and bl.esc(pf['crm_link']['label_by_niche']['real_estate']) in b and 'Follow Up Boss' in b)
    elif niche == 'general':
        check(f'{rel}: no on-call dispatch, no "visits" on the general-business plans', bl.esc(pf['dispatch']['label']) not in b
              and 'on-call' not in b and 'visits' not in b and 'Books appointments into your calendar' in b)
    else:
        check(f'{rel}: Business plan lists on-call dispatch', bl.esc(pf['dispatch']['label']) in b)
    ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', h, re.S).group(1))
    offers = [o for x in ld['@graph'] if x.get('@type') == 'SoftwareApplication' for o in x.get('offers', [])]   # product type since 2027-01-01 (was Service)
    check(f'{rel}: JSON-LD offers = the monthly plans', sorted(float(o['price']) for o in offers) == sorted(p['monthly_cents'] / 100 for p in plans)
          and all(o['priceSpecification']['referenceQuantity']['unitCode'] == 'MON' for o in offers))
for rel in ('index.html', 'firstring/index.html', 'home-services/index.html', 'real-estate/index.html', 'business/index.html', 'demo/index.html'):
    v = vis(pages[rel])
    bad = re.findall(r'(?i)deposit|fixed quote|written quote|custom quote|see my price|founding|10 business days|\$[\d,]+ setup|setup fee(?<!no setup fee)'
                     r'|receptionist \+ website|bundle', re.sub(r'(?i)no setup fee', '', v))
    check(f'{rel}: no setup-fee / deposit / quote / bundle / founding wording {sorted(set(bad)) if bad else ""}', not bad)
    check(f'{rel}: no retired setup price on the page', not any(bl.money(i['setup_cents']) in v for i in pb['items'] if i['code'] in ('RCP', 'BNDL')))
    check(f'{rel}: no add-on prices for FirstRing', not any(f'{bl.money(i["setup_cents"])} + {bl.money(i["monthly_cents"])}/mo' in v
                                                          for i in pb['items'] if i.get('retired') and i.get('setup_cents')))
    check(f'{rel}: "From {ctx.tokens["from_price"]}/mo" price line', f'From {ctx.tokens["from_price"]} /mo' in re.sub(r'\s+', ' ', v) or
          f'From {ctx.tokens["from_price"]}/mo' in re.sub(r'\s+', ' ', v))
    check(f'{rel}: footer links the Refund Policy', 'href="/legal/refund/">Refund Policy</a>' in pages[rel])
# Meta Pixel (2026-12-31): every generated page's footer links "Your Privacy Choices", and the Privacy Policy has that anchor
check('every page footer links Your Privacy Choices',
      all('href="/legal/privacy/#your-privacy-choices">Your Privacy Choices</a>' in h for r, h in pages.items() if r.endswith('.html')))
check('Privacy Policy has the your-privacy-choices anchor, once',
      open(os.path.join(bl.SITE, 'legal', 'privacy', 'index.html'), encoding='utf-8').read().count('id="your-privacy-choices"') == 1)
check('/real-estate/: product name "FirstRing AI Lead Assistant" on the pricing block', 'Pricing · FirstRing AI Lead Assistant' in pages['real-estate/index.html'])
check('/demo/ buttons lead to the plans (no offer=RCP link)', 'offer=RCP' not in pages['demo/index.html'] and '/firstring/#pricing' in pages['demo/index.html'])
web = pages['website/index.html']
check('/website/: WEB price card kept, bundle card replaced by "Add FirstRing from ..."', 'offer=WEB' in web and 'offer=BNDL' not in web
      and f'Add FirstRing from {ctx.tokens["from_price"]}/mo' in web and 'href="/firstring/#pricing"' in web)
check('/ home page has a contact email (mailto) for the payment provider review', f'href="mailto:{ctx.brand["support_email"]}"' in house)

def pages_with_brand(mut):
    orig = bl.load
    def patched(p):
        data = orig(p)
        if os.path.abspath(p) == os.path.join(bl.ROOT, 'config', 'brand.json'):
            data = copy.deepcopy(data)
            mut(data)
        return data
    bl.load = patched
    try:
        return bl.build(bl.Ctx())[0]
    finally:
        bl.load = orig


# Other businesses (/business/, 2026-11-28): the general account type. Own page, own sign-up parameter (niche=general),
# in the sitemap with its canonical and OG image; no trade framing; an honest "not for" list; no marketing to the
# professions held until counsel reviews their call rules; setup by chat only when brand.json setup_agent.enabled is true.
gen = pages['business/index.html']
gv = vis(gen)
gen_c = json.load(open(os.path.join(bl.CONTENT, 'general.json'), encoding='utf-8'))
# Shipped dark (brand.json general_business.page_public false, 2026-11-28): the page builds (sign-up by direct link works),
# but noindex, not in the sitemap, and no page links to it. The ON state is checked below with the switch flipped in memory.
# Public since 2026-12-03 (the owner's approval): the shipped state is ON; both states stay checked below in memory.
check('brand.json general_business.page_public is on (shipped state since 2026-12-03)', ctx.brand['general_business']['page_public'] is True)
dark = pages_with_brand(lambda b: b['general_business'].update(page_public=False))   # the dark state, whatever brand.json says
check('dark: /business/ not in the sitemap', '/business/' not in dark['sitemap.xml'])
check('dark: /business/ carries noindex', '<meta name="robots" content="noindex, nofollow">' in dark['business/index.html'])
_linking = sorted(rel for rel, h in dark.items() if rel.endswith('.html') and 'href="/business/"' in h)
check(f'dark: no page links to /business/ ({_linking})', not _linking)
check('dark: the footer still lists the two audiences', all('>For home services</a>' in h and '>For real estate agents</a>' in h and '>For other businesses</a>' not in h
                                                          for rel, h in dark.items() if rel.endswith('.html')))
check('sign-up with niche=general does not depend on the switch (signup.js never reads page_public)',
      'page_public' not in open(os.path.join(bl.SITE, 'start', 'assets', 'signup.js'), encoding='utf-8').read())
check('/business/ canonical + og:url', f'<link rel="canonical" href="{ctx.site_url}/business/">' in gen and f'<meta property="og:url" content="{ctx.site_url}/business/">' in gen)
check('/business/ OG image exists', 'content="' + ctx.site_url + '/assets/og/business.png"' in gen and os.path.exists(os.path.join(bl.SITE, 'assets', 'og', 'business.png')))
check('/business/ in tools/urls-landing.txt (overflow gate)', 'http://localhost:8787/business/' in open(os.path.join(bl.ROOT, 'tools', 'urls-landing.txt')).read().split())
_starts = re.findall(r'href="(/start/\?[^"]*)"', gen)
check(f'/business/ every sign-up link carries niche=general ({len(_starts)})', len(_starts) == len(plans) and all('&amp;niche=general' in u for u in _starts))
check('/business/ main buttons lead to the plans on the page', re.search(r'<section class="hero">.*?class="btn btn--primary" href="#pricing">Start free trial</a>', gen, re.S) is not None)
check('/business/ keeps the demo widget', 'data-demo-data' in gen and 'data-niche="general"' in gen)
check('/business/ no trade framing (technician, dispatch, on-call, service call, job site)',
      not re.search(r'(?i)technician|dispatch|on-call|service call|job site|something.s broken', gv))
_addr = next(a_ for q_, a_ in bl.faq_items(ctx, gen_c['faq'], sizes=(6,)) if 'address' in q_)
check('/business/ ZIP / address only in the "Will it ask my callers for an address?" answer',
      'go to your customers' in _addr and not re.search(r'ZIP|service area|service address', gv.replace(bl.esc(_addr).replace('&#x27;', "'"), '').replace(_addr, '')))
check('/business/ never names the professions held for counsel (insurance, mortgage, accounting)',
      not re.search(r'(?i)insurance agen|insurance|mortgage|loan officer|accountant|bookkeep|tax prep|cpa\b', gv.replace('Sales tax', '')))
for x in ('Medical and dental', 'Therapy', 'Law firms', 'Veterinary', 'Debt collection', 'personal phone line', 'several locations'):
    check(f'/business/ "not a fit yet" names: {x}', x in re.search(r'id="not-for".*?</div>', gen, re.S).group(0))
check('/business/ links the home-services and real-estate pages', 'href="/home-services/"' in gen and 'href="/real-estate/"' in gen)
check('/business/ no texting promise', not re.search(r'(?i)text-back|texts? (you|the caller|callers) |text alerts|SMS', gv))
check('/business/ no em dash outside the demo disclaimer', '—' not in gv.replace(ctx.brand['disclaimers']['demo'], ''))
check('/business/ Built with Claude / not affiliated disclosure', 'not affiliated with Anthropic' in gv)
_ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', gen, re.S).group(1))
_faq = next(x for x in _ld['@graph'] if x['@type'] == 'FAQPage')
check(f'/business/ FAQPage JSON-LD matches the visible FAQ ({len(_faq["mainEntity"])})', all(bl.esc(q['name']) in gen for q in _faq['mainEntity']))

# Apple Calendar kill switch (brand.json apple_calendar.enabled; tools/apple_flag.py). On (shipped): Google Calendar and Apple
# Calendar (iCloud). Off: no generated page, legal page or published price book names Apple; nothing else changes.
import apple_flag  # noqa: E402
check('brand.json apple_calendar.enabled is an explicit true/false', isinstance((ctx.brand.get('apple_calendar') or {}).get('enabled'), bool))
def _legal_with(flag):
    orig = bl.load
    def patched(p):
        data = orig(p)
        if os.path.abspath(p) == os.path.join(bl.ROOT, 'config', 'brand.json'):
            data = copy.deepcopy(data); data['apple_calendar']['enabled'] = flag
        return data
    bl.load = patched
    try:
        return bl.stamp_legal(bl.Ctx())
    finally:
        bl.load = orig
a_off = pages_with_brand(lambda b: b['apple_calendar'].update(enabled=False))
a_on = pages_with_brand(lambda b: b['apple_calendar'].update(enabled=True))
l_off, l_on = _legal_with(False), _legal_with(True)
_html = lambda d: {k: v for k, v in d.items() if k.endswith('.html')}
check('apple off: no landing page names Apple or iCloud', not any(apple_flag.leftovers(v) for v in _html(a_off).values()))
check('apple off: no legal page names Apple or iCloud', not any(apple_flag.leftovers(v) for v in l_off.values()))
check('apple on: the landing pages offer Apple Calendar (iCloud)', sum('Apple Calendar (iCloud)' in v for v in _html(a_on).values()) >= 4)
check('apple off: the plan card says Google Calendar only', 'Appointments booked into your Google Calendar</' in a_off['firstring/index.html']
      and 'Appointments booked into your Google Calendar or Apple Calendar (iCloud)' in a_on['firstring/index.html'])
check('apple off: the included list says "Booking into 1 calendar: Google Calendar"', 'Booking into 1 calendar: Google Calendar<' in a_off['home-services/index.html'])
check('apple off: the tool table has no Apple row and counts one tool less',
      'Google Calendar, Zapier included · 9 tools listed' in a_off['home-services/index.html'] and 'Google Calendar, Apple Calendar (iCloud), Zapier included · 10 tools listed' in a_on['home-services/index.html'])
check('apple off: Calendly is not brought back', not any('Calendly' in v for v in list(_html(a_off).values()) + list(l_off.values())))
check('apple: every OFF_COPY sentence part is really used by the on state',
      all(any(a in v for v in list(a_on.values()) + [json.dumps(bl.load(os.path.join(bl.ROOT, 'config', 'pricebook.json')), ensure_ascii=False)]) for a, _ in apple_flag.OFF_COPY))
check('apple on: Privacy Policy has section 4.2 and the Apple provider row; off: neither, and the rest is the same text',
      '4.2 Apple Calendar (iCloud)' in l_on['legal/privacy/index.html'] and 'Apple Calendar on iCloud (only when you connect it)' in l_on['legal/privacy/index.html']
      and '4.2' not in l_off['legal/privacy/index.html'] and apple_flag.FRAG_RX.sub('', l_on['legal/privacy/index.html']) == apple_flag.FRAG_RX.sub('', l_off['legal/privacy/index.html']))
check('apple off: Terms and Service Agreement list the third parties without Apple',
      'Twilio, Google, Zapier and your CRM' in l_off['legal/terms/index.html'] and 'Twilio, Google, Zapier, Anthropic and your CRM' in l_off['legal/service-agreement/index.html']
      and 'Twilio, Google, Apple, Zapier and your CRM' in l_on['legal/terms/index.html'])
_pb_off = json.loads(apple_flag.off_pricebook_bytes(json.dumps(ctx.pb).encode()))
check('apple off: the published price book has no Apple copy and hides the tool',
      'Apple' not in json.dumps({k: v for k, v in _pb_off.items() if k != 'integration_meta'}) and _pb_off['integration_meta']['icloud_calendar']['niches'] == []
      and _pb_off['integrations']['icloud_calendar'] == 'custom')

# Setup by chat (setup assistant): only with brand.json setup_agent.enabled true. Shipped (off): no page promises the chat.
CHAT_RX = re.compile(r'(?i)setup assistant|setup chat|set up by chat|by chat')
# owner decision 2026-11-29 (Meir): the switch may be on; the checks below test each state on its own build
check('brand.json setup_agent.enabled is an explicit true/false', isinstance(ctx.brand['setup_agent']['enabled'], bool))
off = pages_with_brand(lambda b: b['setup_agent'].update(enabled=False))   # the off state, whatever brand.json says
for rel, h in off.items():
    if rel.endswith('.html'):
        check(f'{rel}: no setup-by-chat promise with the flag off', not CHAT_RX.search(vis(h)))


# /business/ public (general_business.page_public true): the sitemap entry, indexable, the home tile's third link and the
# footer link on every page; nothing else changes, and its sign-up links still carry niche=general.
pub = pages_with_brand(lambda b: b['general_business'].update(page_public=True))
pg = pub['business/index.html']
check('public: /business/ in the sitemap', f'<loc>{ctx.site_url}/business/</loc>' in pub['sitemap.xml'])
check('public: /business/ indexable', '<meta name="robots" content="index, follow' in pg)
_phero = re.search(r'<section class="hero hero--house">.*?</section>', pub['index.html'], re.S).group(0)
_pfor = re.findall(r'href="([^"]+)"', re.search(r'<p class="feat__for small">(.*?)</p>', _phero, re.S).group(1))
check(f'public: / FirstRing tile links the three audience pages, home services first ({_pfor})', _pfor == ['/home-services/', '/real-estate/', '/business/'])
check('public: every page\'s footer links /business/', all('<li><a href="/business/">For other businesses</a></li>' in h for rel, h in pub.items() if rel.endswith('.html')))
check('public: /business/ sign-up links carry niche=general', len(re.findall(r'href="/start/\?[^"]*&amp;niche=general"', pg)) == len(plans))
_strip = lambda h: h.replace('<li><a href="/business/">For other businesses</a></li>', '').replace('<meta name="robots" content="index, follow, max-image-preview:large">', '<meta name="robots" content="noindex, nofollow">')
check('public: the switch changes only the links, the sitemap, the tile and the robots line',
      all(_strip(pub[rel]) == _strip(dark[rel]) for rel in dark if rel.endswith('.html') and rel != 'index.html')
      and re.sub(r'<p class="feat__for small">.*?</p>', '', _strip(pub['index.html']), flags=re.S) == re.sub(r'<p class="feat__for small">.*?</p>', '', _strip(dark['index.html']), flags=re.S))

on = pages_with_brand(lambda b: b['setup_agent'].update(enabled=True))
ov = vis(on['business/index.html'])
check('flag on: /business/ hero says set up by chat', 'Set up by chat in about 3 minutes.' in ov)
check('flag on: /business/ How it works says 3 min, and no page says 10 minutes of setup', '>3 min</span><h3>Set up by chat</h3>' in on['business/index.html'].replace('\n', '') and 'about 10 minutes' not in ov)
check('flag on: /business/ How it works has the chat step', '>Set up by chat</h3>' in on['business/index.html'] and 'Setup checklist</h3>' not in on['business/index.html'])
check('flag off: /business/ How it works = the shared steps (checklist)', 'Setup checklist</h3>' in off['business/index.html'] and '>Set up by chat</h3>' not in off['business/index.html'])
for rel in on:
    if rel.endswith('.html') and rel != 'business/index.html':
        check(f'flag on: {rel} unchanged by the flag (its switch-on copy is another branch)', on[rel] == pages[rel])

# Refund Policy page (2026-11-25): exists, stamped from the price book, linked from the other legal pages
rp = os.path.join(bl.SITE, 'legal', 'refund', 'index.html')
check('legal/refund/index.html exists', os.path.exists(rp))
if os.path.exists(rp):
    r = open(rp, encoding='utf-8').read()
    check('refund page: money-back guarantee text from the price book', bl.esc(pb['refund_rules']['subscription']['legal']) in r)
    check('refund page: free trial days from the price book', f'data-cfg="pricebook:rules.subscription.trial_days">{sub_["trial_days"]}<' in r)
    check('refund page: contact email', ctx.brand['support_email'] in r)
    for lp in ('terms', 'privacy', 'service-agreement'):
        check(f'legal/{lp}: links the Refund Policy', 'href="../refund/">Refund Policy</a>' in open(os.path.join(bl.SITE, 'legal', lp, 'index.html'), encoding='utf-8').read())
check('build_landing stamps the refund page', 'legal/refund/index.html' in bl.LEGAL_PAGES)

# Fact pages (2027-01-01): /pricing/, /facts/, /about/. In the sitemap, indexable, linked from the nav / footer; the plans
# table says exactly what the price book says; the product is typed SoftwareApplication with one Offer per plan; the
# Organization data is filled from brand.json; robots.txt opens /start/ but not the admin or the questionnaire; and the
# three content files never type the product name, a price or a phrase these pages must not carry.
fp = page_with([])
_ld = lambda h: json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', h, re.S).group(1).replace('<\\/', '</'))['@graph']
_prod = ctx.pb['rules']['subscription']['product']
check('Ctx.product comes from the price book', ctx.product == _prod and ctx.tokens['product'] == _prod)
for path in ('/pricing/', '/facts/', '/about/'):
    rel = path.strip('/') + '/index.html'
    h = fp[rel]
    v = vis(h)
    check(f'{path} in the sitemap', f'<loc>{ctx.site_url}{path}</loc>' in fp['sitemap.xml'])
    check(f'{path} indexable, self-canonical, one h1', '<meta name="robots" content="index, follow' in h
          and f'<link rel="canonical" href="{ctx.site_url}{path}">' in h and len(re.findall(r'<h1\b', h)) == 1)
    check(f'{path} linked from the home page', f'href="{path}"' in fp['index.html'])
    check(f'{path}: no raw token left', not re.search(r'\{[a-z][a-z0-9_]*(?::[A-Z0-9_.-]+)?\}', v))
    banned = [w for w in ('HIPAA', 'guarantee you', 'never miss', 'testimonial', '#1', 'cheapest') if w.lower() in v.lower()]
    check(f'{path}: none of the wording these pages must not carry {banned if banned else ""}', not banned)
    g = _ld(h)
    org = next(x for x in g if x['@type'] == 'Organization')
    check(f'{path}: Organization data from brand.json (name, legal name, logo, e-mail, address, sameAs)',
          org['name'] == ctx.brand['name'] and org['legalName'] == ctx.brand['legal_entity']['name'] and org['logo'].startswith(ctx.site_url + '/assets/')
          and org['email'] == ctx.brand['support_email'] and org['address'] == ctx.brand['display_address']
          and org.get('sameAs', []) == [u for u in ctx.brand['social'].values() if isinstance(u, str) and u.startswith('https://')])
    raw = open(os.path.join(bl.CONTENT, path.strip('/') + '.json'), encoding='utf-8').read()
    check(f'{path}: its content file never types the product name (token {{product}})', _prod not in raw)
    check(f'{path}: its content file types no dollar amount', '$' not in raw.replace('"$comment"', ''))
check('org logo file exists', os.path.exists(os.path.join(bl.SITE, 'assets', 'gem.png')))
for path in ('/pricing/', '/facts/'):
    h = fp[path.strip('/') + '/index.html']
    tbl = re.search(r'<table class="ptable ptable--plans">.*?</table>', h, re.S)
    check(f'{path}: one plans table', bool(tbl) and h.count('<table class="ptable ptable--plans">') == 1)
    t_ = tbl.group(0) if tbl else ''
    for p in ctx.plans:
        check(f'{path}: {p["code"]} in the table with its price-book price and minutes',
              f'<th scope="col">{p["name"]}</th>' in t_ and f'<b class="num">{bl.money(p["monthly_cents"])}</b>' in t_
              and f'<td>{p["included_usage"]["voice_minutes"]:,}</td>' in t_)
    app = next((x for x in _ld(h) if x['@type'] == 'SoftwareApplication'), None)
    check(f'{path}: product data is a SoftwareApplication named "<product> by <brand>" with one Offer per plan',
          bool(app) and app['name'] == f'{_prod} by {ctx.brand["name"]}' and
          [o['price'] for o in app['offers']] == [f'{p["monthly_cents"] / 100:.2f}' for p in ctx.plans])
_pt = re.search(r'<table class="ptable ptable--plans">.*?</table>', fp['pricing/index.html'], re.S).group(0)
check('/pricing/: a trial button per plan to /start/?plan=<CODE>, with the trial event',
      all(f'href="/start/?plan={p["code"]}" data-ev="{bl.TRIAL_EV}" data-plan="{p["code"]}"' in _pt for p in ctx.plans))
check('/pricing/: each trial button has its own accessible name, which starts with the words on it and names the plan',
      all(f'data-plan="{p["code"]}" aria-label="{bl.esc(bl.TRIAL_CTA)}: {bl.esc(_prod)} {bl.esc(p["name"])}"' in _pt for p in ctx.plans)
      and len(set(re.findall(r'aria-label="([^"]*)"', _pt))) == len(ctx.plans))
check('/pricing/: every plan feature of the price book is a row', all(bl.esc(f['label']) in _pt for k, f in ctx.pb['plan_features'].items() if k != 'spanish'))
check('/facts/: message mode at 100% of minutes, as Terms 6.1 says', 'keeps answering in message mode until your next billing date' in vis(fp['facts/index.html'])
      and 'keeps answering in message mode' in open(os.path.join(bl.SITE, 'legal', 'terms', 'index.html'), encoding='utf-8').read())
check('/facts/: texting is not offered', 'Text messages (SMS). Not offered at launch' in vis(fp['facts/index.html']) and ctx.brand['texting']['enabled'] is False)
check('/facts/: the 90-day transcript period is the Privacy Policy\'s', '90 days, then deleted automatically' in vis(fp['facts/index.html'])
      and '90 days, then deleted automatically' in re.sub(r'<[^>]+>', '', open(os.path.join(bl.SITE, 'legal', 'privacy', 'index.html'), encoding='utf-8').read()))
for rel, h in fp.items():
    if rel.endswith('.html'):
        g = _ld(h)
        check(f'{rel}: no plan list is typed as a plain Service', not any(x['@type'] == 'Service' and isinstance(x.get('offers'), list) for x in g))
# ---- review round 2027-01-01: one product node, Offer anchors that exist, unique ids, table roles, the corrected facts
_apps = {rel: [x for x in _ld(h) if x['@type'] == 'SoftwareApplication'] for rel, h in fp.items() if rel.endswith('.html')}
_apps = {rel: v for rel, v in _apps.items() if v}
check(f'the product is declared on {len(_apps)} pages, once on each', len(_apps) >= 6 and all(len(v) == 1 for v in _apps.values()))
_core = lambda a: json.dumps({k: v for k, v in a.items() if k != 'offers'}, sort_keys=True)
check('every page declares the SAME product node (one @id, name, canonical url, description, category, audience)',
      len({_core(v[0]) for v in _apps.values()}) == 1)
_one = next(iter(_apps.values()))[0]
check('the product node: @id and url are the product page, the name is "<product> by <brand>"',
      _one.get('@id') == ctx.site_url + bl.PRODUCT_PATH + '#product' and _one['url'] == ctx.site_url + bl.PRODUCT_PATH
      and _one['name'] == f'{_prod} by {ctx.brand["name"]}' and 'aggregateRating' not in _one and 'review' not in _one)
for rel, v in _apps.items():
    page_url = ctx.site_url + '/' + rel[:-len('index.html')]
    urls = {o['url'] for o in v[0]['offers']}
    anchor = next(iter(urls)).partition('#')[2] if len(urls) == 1 else ''
    check(f'{rel}: every Offer points at the plans on this page, at an id that exists (#{anchor})',
          len(urls) == 1 and next(iter(urls)).startswith(page_url + '#') and bool(anchor) and fp[rel].count(f' id="{anchor}"') == 1)
for rel, h in fp.items():
    if rel.endswith('.html'):
        ids = re.findall(r'<[a-zA-Z][^>]*?\sid="([^"]*)"', h)
        dup = sorted({i for i in ids if ids.count(i) > 1})
        check(f'{rel}: no id is used twice{" (" + ", ".join(dup) + ")" if dup else ""}', not dup)
for rel in ('pricing/index.html', 'facts/index.html', 'about/index.html'):
    h = fp[rel]
    n_t = h.count('<table class="ptable ptable--facts"')
    check(f'{rel}: the stacked fact tables keep their table roles ({n_t})', n_t >= 1
          and h.count('<table class="ptable ptable--facts" role="table"><tbody role="rowgroup">') == n_t
          and all('<tr>' not in t and '<td>' not in t and t.count('<tr role="row">') == t.count('role="rowheader"') == t.count('<td role="cell">') >= 1
                  for t in re.findall(r'<table class="ptable ptable--facts".*?</table>', h, re.S)))
_fv = vis(fp['facts/index.html'])
_tm = re.sub(r'<[^>]+>', '', open(os.path.join(bl.SITE, 'legal', 'terms', 'index.html'), encoding='utf-8').read())
_pv = re.sub(r'<[^>]+>', '', open(os.path.join(bl.SITE, 'legal', 'privacy', 'index.html'), encoding='utf-8').read())
check('/facts/: passing a call to a person is described, not listed as "not offered"',
      'rings that number for 20 seconds' in _fv and 'Putting a call through to a person' not in _fv)
_voice = open(os.path.join(bl.ROOT, 'runtime', 'app', 'voice.py'), encoding='utf-8').read()
check('/facts/: the 20 seconds is the runtime\'s dial timeout', re.search(r'^DIAL_TIMEOUT_S = 20$', _voice, re.M) is not None)
for rel in ('facts/index.html', 'pricing/index.html'):
    check(f'{rel}: heavy days say both halves of Terms 6.1 fair use',
          'may answer further calls in message mode even if you have minutes left' in vis(fp[rel])
          and 'it may not answer new calls until the next day' in vis(fp[rel])
          and 'may answer further calls in message mode even if you have minutes left' in _tm
          and 'it may not answer new calls until the next day' in _tm)
check('/facts/: the 90 days are about numbers "on call records", and account deletion names its exceptions',
      "callers' numbers on call records" in _fv and "phone numbers on call records" in _pv
      and 'or sooner if you ask, except the billing, agreement and other records listed in the Privacy Policy, section 7' in _fv)
check('/facts/: the advertising / training sentence speaks about us', "We never use callers' information for advertising or to train an AI model." in _fv)
_fr_app = next(x for x in _ld(fp['firstring/index.html']) if x['@type'] == 'SoftwareApplication')
check('/firstring/ product data speaks about small businesses, not home services (its own page says small businesses)',
      'home service' not in json.dumps(_fr_app).lower() and 'HVAC' not in json.dumps(_fr_app))
check('every Offer says the minutes, the languages and the trial', all(
    f'{p["included_usage"]["voice_minutes"]:,} voice minutes a month' in o['description'] and 'English' in o['description']
    and f'{ctx.tokens["trial_days"]}-day free trial' in o['description'] for p, o in zip(ctx.plans, _fr_app['offers'])))
_rb = fp['robots.txt']
check('robots.txt: /start/ is open (sign-up page, noindex by its own meta tag), the admin, the questionnaire and /quote/ stay closed',
      'Disallow: /start/\n' not in _rb and all(f'Disallow: {d}\n' in _rb for d in ('/start/admin/', '/start/q/', '/quote/', '/_content/')))
for f_ in ('start/index.html', 'start/q/index.html', 'start/admin/index.html'):
    check(f'{f_} keeps its own noindex', '<meta name="robots" content="noindex,nofollow">' in open(os.path.join(bl.SITE, f_), encoding='utf-8').read())
_off = pages_with_brand(lambda b: b['apple_calendar'].__setitem__('enabled', False))
check('Apple Calendar switch off: the fact pages name no Apple', not any(bl.apple_flag.leftovers(_off[p.strip('/') + '/index.html']) for p in ('/pricing/', '/facts/', '/about/')))
# ---- on-call dispatch wording (2027-01): "up to 3 techs" is the runtime's DISPATCH_MAX_LEGS, home services only, the
# top plan only; the line under the /pricing/ table says what every plan does (one on-call number)
_legs = int(re.search(r'^DISPATCH_MAX_LEGS = (\d+)$', open(os.path.join(bl.ROOT, 'runtime', 'app', 'tenants.py'), encoding='utf-8').read(), re.M).group(1))
_dl = ctx.pb['plan_features']['dispatch']
check(f'the dispatch plan feature says "up to {_legs} techs", the runtime\'s DISPATCH_MAX_LEGS', f'up to {_legs} techs' in _dl['label'])
check('the dispatch plan feature is for home service companies only', _dl['niches'] == ['home_services'])
_dplans = [p['name'] for p in ctx.plans if 'dispatch' in p['features']]
_pv2 = vis(fp['pricing/index.html'])
check('/pricing/: the line under the plans table names the dispatch plan from the price book and the same number of techs',
      len(_dplans) == 1 and f'On every plan, an urgent call rings one on-call number if you give it one. The {_dplans[0]} plan adds a rotation of up to {_legs} techs for home service companies.' in _pv2)
check('/pricing/: that line comes right after the plans table', re.search(r'</table></div>\s*<p>On every plan, an urgent call rings one on-call number', fp['pricing/index.html']) is not None)
check('the new dispatch label is on the plan cards and the /pricing/ table, the old one nowhere',
      all(bl.esc(_dl['label']) in fp[r] for r in ('index.html', 'firstring/index.html', 'home-services/index.html', 'pricing/index.html'))
      and not any('night calls put through' in h for h in fp.values()))
# ---- articles (2027-01): the renderer is tested on the SAMPLE article (tools/fixtures/articles/, never published).
# With no file in site/_content/articles/ nothing about articles is online: no page, no footer link, no sitemap entry.
_n_live = len([n for n in os.listdir(bl.ARTICLES_DIR) if n.endswith('.json')]) if os.path.isdir(bl.ARTICLES_DIR) else 0
_live_art = [r for r in fp if r.startswith('articles/')]
check(f'live build: {_n_live} article file(s) -> {_n_live + 1 if _n_live else 0} article page(s)', len(_live_art) == (_n_live + 1 if _n_live else 0))
check('live build: the footer links /articles/ only when the list exists', all(('href="/articles/"' in h) == bool(_n_live) for r, h in fp.items() if r.endswith('.html')))
check('live build: the sitemap lists /articles/ only when the list exists', ('/articles/</loc>' in fp['sitemap.xml']) == bool(_n_live))
check('the sample article is not in site/_content (so it is never published)',
      not os.path.exists(os.path.join(bl.ARTICLES_DIR, 'sample-article.json')) and not os.path.exists(os.path.join(bl.SITE, 'articles', 'sample-article')))
_actx = bl.Ctx()
ap = bl.build(_actx, bl.ARTICLES_SAMPLE_DIR)[0]
_srcs = {n[:-5]: json.load(open(os.path.join(bl.ARTICLES_SAMPLE_DIR, n), encoding='utf-8')) for n in sorted(os.listdir(bl.ARTICLES_SAMPLE_DIR)) if n.endswith('.json')}
check('sample build: one sample article, marked as not published', list(_srcs) == ['sample-article'] and 'NOT PUBLISHED' in _srcs['sample-article']['$comment'])
_nolink = lambda h: h.replace('<li><a href="/articles/">Articles</a></li>', '')
check('sample build: every page that is not an article is the same but for the footer link',
      all(_nolink(ap[r]) == _nolink(h) for r, h in fp.items() if r.endswith('.html') and not r.startswith('articles/')))
check('sample build: the footer of every page links the list, in Resources, and the top nav does not',
      all('<li><a href="/facts/">Fact sheet</a></li><li><a href="/articles/">Articles</a></li>' in h
          and 'href="/articles/"' not in re.search(r'<nav class="nav__links".*?</nav>', h, re.S).group(0) for r, h in ap.items() if r.endswith('.html')))
_ids = lambda h: re.findall(r'<[a-zA-Z][^>]*?\sid="([^"]*)"', h)
_strip = lambda x: html_mod.unescape(re.sub(r'<[^>]+>', '', x))
import html as html_mod  # noqa: E402
_text = lambda t: bl.unrich(_actx, t)
_all_art = ['articles/index.html'] + [f'articles/{s_}/index.html' for s_ in _srcs]
check('sample build: the list and every article are built', all(r in ap for r in _all_art) and len([r for r in ap if r.startswith('articles/')]) == len(_all_art))
check('sample build: the sitemap lists the list and every article',
      all(f'<loc>{_actx.site_url}/{r[:-len("index.html")]}</loc>' in ap['sitemap.xml'] for r in _all_art))
for rel in _all_art:
    h = ap[rel]
    url = _actx.site_url + '/' + rel[:-len('index.html')]
    check(f'{rel}: index, follow; canonical; OG image that exists',
          '<meta name="robots" content="index, follow, max-image-preview:large">' in h and f'<link rel="canonical" href="{url}">' in h
          and os.path.isfile(os.path.join(bl.SITE, re.search(r'og:image" content="' + re.escape(_actx.site_url) + r'/([^"]+)"', h).group(1))))
    check(f'{rel}: exactly one h1', len(re.findall(r'<h1[\s>]', h)) == 1)
    check(f'{rel}: no id is used twice', len(_ids(h)) == len(set(_ids(h))))
    check(f'{rel}: no raw token, no product name in two words', not re.findall(r'\{[a-z][a-z0-9_]*(?::[A-Z0-9_.-]+)?\}', vis(h)) and not bl.TWO_WORD_NAME_RX.search(h))
    check(f'{rel}: the JSON-LD parses and holds the Organization', any(x.get('@id') == _actx.site_url + '/#org' for x in _ld(h)))
    check(f'{rel}: same header, footer and measurement as the fact pages; no new script',
          bl.analytics(_actx) in h and '<header class="nav">' in h and '<footer class="footer">' in h
          and sorted(set(re.findall(r'<script[^>]*\ssrc="([^"?]*)', h))) == sorted(set(re.findall(r'<script[^>]*\ssrc="([^"?]*)', fp['facts/index.html']))))
    dead = bl.dead_links(ap, [rel])
    check(f'{rel}: every link to this site resolves{" (" + "; ".join(dead) + ")" if dead else ""}', not dead and len(bl.LOCAL_HREF_RX.findall(h)) > 10)
    check(f'{rel}: every #anchor on the page exists', all(a_ in _ids(h) for a_ in re.findall(r'href="#([^"]+)"', h)))
for slug, src in _srcs.items():
    rel = f'articles/{slug}/index.html'
    h = ap[rel]
    g = _ld(h)
    url = f'{_actx.site_url}/articles/{slug}/'
    art = next(x for x in g if x['@type'] == 'Article')
    main_ = re.search(r'<main id="main".*?</main>', h, re.S).group(0)
    check(f'{rel}: title tag, meta description and h1 come from the source',
          f'<title>{bl.esc(_actx.t(src["seo"]["title"]))}</title>' in h and f'<meta name="description" content="{bl.esc(_actx.t(src["seo"]["description"]))}">' in h
          and f'<h1>{bl.esc(_text(src["h1"]))}</h1>' in h)
    check(f'{rel}: Article data: headline = h1, the two dates, author and publisher = the Organization (no person)',
          art['headline'] == _text(src['h1']) and art['datePublished'] == src['published'] and art['dateModified'] == src['updated']
          and art['author'] == art['publisher'] == {'@id': _actx.site_url + '/#org'} and art['url'] == art['mainEntityOfPage'] == url
          and not any(x['@type'] == 'Person' for x in g))
    check(f'{rel}: og:type article with the two dates; both dates shown',
          '<meta property="og:type" content="article">' in h and f'article:published_time" content="{src["published"]}"' in h
          and f'article:modified_time" content="{src["updated"]}"' in h
          and f'<time datetime="{src["published"]}">{bl.long_date(src["published"])}</time>' in main_ and f'<time datetime="{src["updated"]}">' in main_)
    crumbs = next(x for x in g if x['@type'] == 'BreadcrumbList')['itemListElement']
    check(f'{rel}: breadcrumbs Home > Articles > this page', [(x['position'], x['item']) for x in crumbs] == [(1, _actx.site_url + '/'), (2, _actx.site_url + '/articles/'), (3, url)])
    check(f'{rel}: every section of the source is on the page, in order, with its id',
          re.findall(r'<section class="art__sec" id="([^"]+)"><h2>', h)[:len(src['sections'])] == [s_['id'] for s_ in src['sections']]
          and all(bl.esc(_text(s_['h2'])) in h for s_ in src['sections']))
    page_faq = [(_strip(q), _strip(a_)) for q, a_ in re.findall(r'<details><summary>(.*?)</summary><div><p>(.*?)</p></div></details>', main_, re.S)]
    ld_faq = [(x['name'], x['acceptedAnswer']['text']) for n in g if n['@type'] == 'FAQPage' for x in n['mainEntity']]
    check(f'{rel}: the FAQ in the data is the FAQ on the page, word for word ({len(page_faq)})',
          len(page_faq) == len(src['faq']) >= 1 and page_faq == ld_faq == [(_actx.t(f['q']), _text(f['a'])) for f in src['faq']])
    check(f'{rel}: every source is listed with its link and the date it was read',
          all(f'<a href="{bl.esc(s_["url"])}" rel="noopener">{bl.esc(_actx.t(s_["label"]))}</a>' in main_ and f'<time datetime="{s_["read"]}">' in main_ for s_ in src['sources'])
          and [x['url'] for x in art['citation']] == [s_['url'] for s_ in src['sources']])
    check(f'{rel}: every related page is linked', all(f'<a href="{bl.esc(x["href"])}">{bl.esc(_actx.t(x["label"]))}</a>' in main_ for x in src['links']))
    check(f'{rel}: tables sit in a scrolling frame and carry a name for screen readers',
          main_.count('<table class="ptable ptable--art">') == sum(1 for s_ in src['sections'] for b in s_['blocks'] if 'table' in b) >= 1
          and len(re.findall(r'<div class="tblwrap" role="region" aria-label="[^"]+" tabindex="0"><table class="ptable ptable--art"><caption class="sr-only">', main_)) == main_.count('ptable--art">'))
    raw = json.dumps(src, ensure_ascii=False)
    check(f'{slug}.json: the product name and our prices are never typed (tokens only)', _prod not in raw and '$' not in raw.replace('"$comment"', ''))
    check(f'{rel}: the product name and the prices on the page are the config\'s',
          f'{_prod} by {_actx.brand["name"]} starts at {_actx.tokens["from_price"]} a month' in vis(h)
          and all(f'<td>{bl.money(p["monthly_cents"])}</td>' in main_ for p in _actx.plans if p['code'] in ('FR_STARTER', 'FR_PRO', 'FR_BUSINESS')))
    check(f'articles/index.html: lists {slug} with its title, one line and date',
          f'<h2><a href="/articles/{slug}/">{bl.esc(_text(src["h1"]))}</a></h2><p>{bl.esc(_text(src.get("summary") or src["seo"]["description"]))}</p>' in ap['articles/index.html']
          and f'<time datetime="{src["published"]}">' in ap['articles/index.html'])
_coll = next(x for x in _ld(ap['articles/index.html']) if x['@type'] == 'CollectionPage')
check('articles/index.html: the list data points at every article', [x['@id'] for x in _coll['hasPart']] == [f'{_actx.site_url}/articles/{s_}/#article' for s_ in _srcs])


def _article_fails(mut):
    """True when the build refuses the sample article after `mut` changed it."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        a = copy.deepcopy(_srcs['sample-article'])
        mut(a)
        with open(os.path.join(d, 'sample-article.json'), 'w', encoding='utf-8') as fh:
            json.dump(a, fh)
        try:
            bl.build(bl.Ctx(), d)
            return False
        except SystemExit:
            return True


check('the build accepts the sample unchanged (the refusals below are real)', not _article_fails(lambda a: None))
check('the build refuses an article that writes the product name as two words', _article_fails(lambda a: a['sections'][0]['blocks'].append({'p': 'First Ring answers.'})))
check('the build refuses an unknown token', _article_fails(lambda a: a.__setitem__('lead', 'Costs {no_such_token}.')))
check('the build refuses a link to a page that does not exist', _article_fails(lambda a: a['sections'][0]['blocks'].append({'p': 'See [this](/no-such-page/).'})))
check('the build refuses a slug that is not the file name', _article_fails(lambda a: a.__setitem__('slug', 'other')))
check('the build refuses "updated" before "published"', _article_fails(lambda a: a.__setitem__('updated', '2026-01-01')))
check('the build refuses two sections with one id', _article_fails(lambda a: a['sections'][1].__setitem__('id', a['sections'][0]['id'])))
check('the build refuses a section id the template uses (faq)', _article_fails(lambda a: a['sections'][0].__setitem__('id', 'faq')))
check('the build refuses a source without the date it was read', _article_fails(lambda a: a['sources'][0].pop('read')))
check('the build refuses a [n] source mark with no such source', _article_fails(lambda a: a['sections'][0]['blocks'].append({'p': 'As found [9].'})))
check('the build refuses a source with its own text that hides the url or the read date',
      _article_fails(lambda a: a['sources'][0].__setitem__('text', 'A source, read some day.')))
check('the build refuses a table row of the wrong width', _article_fails(lambda a: a['sections'][2]['blocks'][1]['table']['rows'][0].pop()))
check('the build refuses an unknown block', _article_fails(lambda a: a['sections'][0]['blocks'].append({'html': '<b>x</b>'})))
check('article text is escaped: typed HTML is shown as text, never run',
      '&lt;script&gt;' in bl.rich(_actx, '<script>alert(1)</script>') and '<script' not in bl.rich(_actx, '[x](https://a.example/"onmouseover="y)'))
_urls_art = [u.strip() for u in open(os.path.join(bl.ROOT, 'tools', 'urls-articles.txt'), encoding='utf-8') if u.strip()]
check('the browser gate (tools/urls-articles.txt) covers the list and every sample article',
      sorted(_urls_art) == sorted('/__fixture__/_preview/' + r[:-len('index.html')] for r in _all_art))
# ---- published articles: the words on the page are the approved words (tools/fixtures/articles-expected/<slug>.txt)
_EXP = os.path.join(bl.ROOT, 'tools', 'fixtures', 'articles-expected')
_ws = lambda x: re.sub(r'\s+', ' ', x).strip()


def article_text(h):
    """The words of an article page, in reading order: the <article> without what the template adds (the crumb and
    the date line, marked data-tpl; table names for screen readers), inline tags dropped, block tags as spaces."""
    a = re.search(r'<article class="art">(.*?)</article>', h, re.S).group(1)
    a = re.sub(r'<p\b[^>]*\sdata-tpl>.*?</p>', ' ', a, flags=re.S)
    a = re.sub(r'<caption class="sr-only">.*?</caption>', ' ', a, flags=re.S)
    a = re.sub(r'</?(?:a|b|time|span)\b[^>]*>', '', a)
    return _ws(html_mod.unescape(re.sub(r'<[^>]+>', ' ', a)))


_live_slugs = sorted(n[:-5] for n in os.listdir(bl.ARTICLES_DIR) if n.endswith('.json')) if os.path.isdir(bl.ARTICLES_DIR) else []
check(f'published articles: {len(_live_slugs)}, each with its approved text on file',
      sorted(n[:-4] for n in os.listdir(_EXP) if n.endswith('.txt')) == _live_slugs)
for slug in _live_slugs:
    rel = f'articles/{slug}/index.html'
    h = fp[rel]
    exp = open(os.path.join(_EXP, slug + '.txt'), encoding='utf-8').read().split('\n')
    check(f'{rel}: the title tag and the meta description are the approved ones',
          exp[0].startswith('TITLE: ') and exp[1].startswith('DESCRIPTION: ') and f'<title>{bl.esc(exp[0][7:])}</title>' in h
          and f'<meta name="description" content="{bl.esc(exp[1][13:])}">' in h)
    want, got = _ws(' '.join(exp[2:])), article_text(h)
    if want != got:
        w_, g_ = want.split(' '), got.split(' ')
        i = next((k for k in range(min(len(w_), len(g_))) if w_[k] != g_[k]), min(len(w_), len(g_)))
        print(f'      first difference at word {i}: approved "{" ".join(w_[max(0, i - 6):i + 8])}" / page "{" ".join(g_[max(0, i - 6):i + 8])}"')
    check(f'{rel}: the words on the page are the approved text, word for word ({len(want.split())} words)', want == got and len(want.split()) > 500)
    check(f'{rel}: the product name on the page is the config\'s, typed nowhere in the source',
          _prod in got and _prod not in open(os.path.join(bl.ARTICLES_DIR, slug + '.json'), encoding='utf-8').read())
    check(f'{rel}: every [n] mark links to a source that is on the page',
          all(f'<li id="source-{n}">' in h for n in re.findall(r'class="art__ref" href="#source-(\d+)"', h)))
    check(f'{rel}: one h1, unique ids, FAQ data = FAQ on the page',
          len(re.findall(r'<h1[\s>]', h)) == 1 and len(_ids(h)) == len(set(_ids(h)))
          and [(x['name'], x['acceptedAnswer']['text']) for n in _ld(h) if n['@type'] == 'FAQPage' for x in n['mainEntity']]
          == [(_strip(q), _strip(a_)) for q, a_ in re.findall(r'<details><summary>(.*?)</summary><div><p>(.*?)</p></div></details>', h, re.S)] != [])
    check(f'{rel}: published {bl.long_date("2027-01-01")} (never a future date), in the sitemap, linked from the list',
          '<time datetime="2027-01-01">January 1, 2027</time>' in h and '2027-01-02' not in h and f'/articles/{slug}/</loc>' in fp['sitemap.xml'] and f'href="/articles/{slug}/"' in fp['articles/index.html'])
if _live_slugs:
    _off_a = pages_with_brand(lambda b: b['apple_calendar'].__setitem__('enabled', False))
    check('Apple Calendar switch off: no article names Apple', not any(bl.apple_flag.leftovers(h) for r, h in _off_a.items() if r.startswith('articles/')))
# ---- minute rounding (2027-01-02): /pricing/ and /facts/ say it, in a normal fact row, and the runtime does it
_round = 'Calls are counted in whole minutes, rounded up. A 90-second call uses 2 minutes.'
for rel in ('pricing/index.html', 'facts/index.html'):
    check(f'{rel}: says how call minutes are rounded, once, in a fact row (not small print)',
          vis(fp[rel]).count(_round) == 1 and f'<tr role="row"><th scope="row" role="rowheader">How minutes are counted</th><td role="cell">{_round}</td></tr>' in fp[rel])
check('the runtime counts a call in whole minutes, rounded up (90 seconds = 2)',
      'math.ceil(duration_s / 60)' in open(os.path.join(bl.ROOT, 'runtime', 'app', 'voice.py'), encoding='utf-8').read() and -(-90 // 60) == 2)
# owner-approved 2027-01-01: the cost article says how we count, in its own words; the runtime check above backs it
_round_art = 'We round each call up to a full minute, and every answered call counts, including spam and wrong numbers.'
check('the cost article says we round each call up to a full minute, once, and the runtime does (math.ceil in voice.py)',
      vis(fp.get('articles/ai-receptionist-cost/index.html', '')).count(_round_art) == 1
      and 'math.ceil(duration_s / 60)' in open(os.path.join(bl.ROOT, 'runtime', 'app', 'voice.py'), encoding='utf-8').read())
_fair = 'After many message-mode calls in one day, it may not answer new calls until the next day.'
for slug in ('ai-receptionist-cost', 'plumbing-answering-service'):
    check(f'articles/{slug}: the fair-use sentence is on the page, once',
          vis(fp.get(f'articles/{slug}/index.html', '')).count(_fair) == 1)
# ---- the shared closing band (owner decision 2027-01-02): never on an article page (/articles/<slug>/), which ends
# with its own closing section; on the list page and on every other generated page, exactly once
_band = 'class="section section--amber band"'
_is_article = lambda r: r.startswith('articles/') and r != 'articles/index.html'
for label, built in (('live', fp), ('sample', ap)):
    arts_ = [r for r in built if r.endswith('.html') and _is_article(r)]
    check(f'{label} build: no article page has the shared closing band ({len(arts_)})',
          len(arts_) >= 1 and not any(_band in built[r] or 'Try it free for' in vis(built[r]) for r in arts_))
    check(f'{label} build: the list page and every other page keep the band, once',
          all(built[r].count(_band) == 1 for r in built if r.endswith('.html') and not _is_article(r)))
for slug in _live_slugs:
    h = fp[f'articles/{slug}/index.html']
    check(f'articles/{slug}/: the article\'s own closing section is still there, after the FAQ and before the sources',
          re.search(r'<section class="art__sec" id="faq">.*<section class="art__sec" id="[a-z-]+"><h2>.*<section class="art__sec art__sources" id="sources">', h, re.S) is not None)

print(f'landing_test: {len(failures)} failed')
sys.exit(1 if failures else 0)
