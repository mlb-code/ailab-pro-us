"""Paddle publish gate: the site may be published with the Paddle checkout ON only when every plan it sells has Paddle prices
that charge exactly what the price book says. Stdlib only.

The rule (the same in site/start/assets/signup.js paddleOn() and supabase/functions/_shared/paddle.ts paddleReady()):
  * brand.json payments.paddle.enabled is true and env picks the block: production = client_token + prices,
    sandbox = payments.paddle.sandbox (its own client_token + prices);
  * every SELLABLE plan (price book plans[] whose code is in rules.subscription.plan_codes and availability "available")
    has prices.<CODE>.trial and .paid = Paddle price ids (pri_...), and the block's monthly_cents equals the plan's
    monthly_cents and its trial_days equals rules.subscription.trial_days (the numbers the Paddle prices were created with);
  * while rules.subscription.annual.enabled: also prices.<CODE>.annual with annual_cents = the plan's annual_cents;
  * ids are unique and none is an old price (legacy_prices: kept only so webhooks of older subscriptions still map).
A price id that is set but was created for other numbers counts as missing: a stale id never charges a new price.

Why a gate and not a red build: the new prices (2026-11-29) need NEW Paddle prices that do not exist yet. The committed
state keeps Paddle switched on (production) with the new prices' ids empty: `make qa` stays green, the sign-up shows
"Card sign-up opens very soon" instead of a card form (nobody can be charged an old amount), and the Pages deploy
(.github/workflows/pages.yml) runs this gate in strict mode, so the new prices cannot go live until the ids are in.

usage:
  python3 tools/paddle_gate.py              strict: exit 1 with the list of missing prices when Paddle is on and not ready
  python3 tools/paddle_gate.py --report     the same list, exit 0 (make qa-fast prints it)
  python3 tools/paddle_gate.py --self-test  the rule on made-up configs
"""
import copy
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ID_RX = re.compile(r'^pri_[a-z0-9]{10,40}$')
TOKEN_PREFIX = {'production': 'live_', 'sandbox': 'test_'}
PRICE_KEYS = {'monthly_cents', 'trial_days', 'trial', 'paid', 'annual_cents', 'annual'}
LEGACY_KEYS = {'id', 'plan', 'kind', 'monthly_cents', 'trial_days', 'since', 'note'}


def load(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as fh:
        return json.load(fh)


def block(paddle):
    """(env, client_token, prices, legacy_prices) of the block the env picks."""
    env = paddle.get('env')
    src = paddle.get('sandbox') if env == 'sandbox' and isinstance(paddle.get('sandbox'), dict) else paddle
    return env, src.get('client_token') or '', src.get('prices') or {}, src.get('legacy_prices') or []


def sellable(pb):
    sub = (pb.get('rules') or {}).get('subscription') or {}
    codes = sub.get('plan_codes') or []
    return [p for p in pb.get('plans', []) if p.get('code') in codes and p.get('availability') == 'available']


def plan_problems(plan, entry, sub):
    """What is missing for one plan ([] = this plan can be sold through Paddle)."""
    code, out = plan['code'], []
    if not isinstance(entry, dict):
        return [f'{code}: no block payments.paddle.prices.{code}']
    for kind in ('trial', 'paid'):
        if not ID_RX.match(str(entry.get(kind) or '')):
            out.append(f'{code}: prices.{code}.{kind} is empty or not a Paddle price id (pri_...)')
    if entry.get('monthly_cents') != plan['monthly_cents']:
        out.append(f'{code}: prices.{code}.monthly_cents is {entry.get("monthly_cents")}, the price book says {plan["monthly_cents"]}: '
                   'the ids were made for another amount (create new Paddle prices)')
    if entry.get('trial_days') != sub.get('trial_days'):
        out.append(f'{code}: prices.{code}.trial_days is {entry.get("trial_days")}, the price book says {sub.get("trial_days")}: '
                   'the trial price was made with another trial (create a new one)')
    if (sub.get('annual') or {}).get('enabled') is True:
        if not ID_RX.match(str(entry.get('annual') or '')):
            out.append(f'{code}: annual billing is on but prices.{code}.annual is empty')
        if entry.get('annual_cents') != plan.get('annual_cents'):
            out.append(f'{code}: prices.{code}.annual_cents is {entry.get("annual_cents")}, the price book says {plan.get("annual_cents")}')
    return out


def problems(brand, pb):
    """[] when the Paddle checkout may be published; else one line per missing / wrong thing. Paddle off = []."""
    paddle = (brand.get('payments') or {}).get('paddle') or {}
    if paddle.get('enabled') is not True:
        return []
    env, token, prices, legacy = block(paddle)
    sub = (pb.get('rules') or {}).get('subscription') or {}
    out = []
    if env not in TOKEN_PREFIX:
        out.append(f'payments.paddle.env must be "production" or "sandbox" (is {env!r})')
    elif not token.startswith(TOKEN_PREFIX[env]):
        out.append(f'{env}: the client-side token must start with {TOKEN_PREFIX[env]} (Paddle > Developer tools > Authentication)')
    plans = sellable(pb)
    if not plans:
        out.append('the price book has no sellable plan')
    for p in plans:
        out += plan_problems(p, prices.get(p['code']), sub)
    ids = [v for e in prices.values() if isinstance(e, dict) for k, v in e.items() if k in ('trial', 'paid', 'annual') and v]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        out.append('the same Paddle price id is used twice: ' + ', '.join(dup))
    old = sorted(set(ids) & {str(x.get('id')) for x in legacy if isinstance(x, dict)})
    if old:
        out.append('an old price id (legacy_prices) is set as a current price: ' + ', '.join(old))
    return out


def shape_errors(brand):
    """Structural checks for tools/sync_config.py (always on, Paddle on or off): only public values, ids well formed."""
    paddle = (brand.get('payments') or {}).get('paddle')
    if paddle is None:
        return []
    if not isinstance(paddle, dict):
        return ['payments.paddle must be an object']
    errs = []
    if not isinstance(paddle.get('enabled'), bool):
        errs.append('payments.paddle.enabled must be true or false')
    if paddle.get('env') not in TOKEN_PREFIX:
        errs.append('payments.paddle.env must be "production" or "sandbox"')
    blocks = [('payments.paddle', paddle)] + ([('payments.paddle.sandbox', paddle['sandbox'])] if 'sandbox' in paddle else [])
    for name, b in blocks:
        if not isinstance(b, dict):
            errs.append(f'{name} must be an object')
            continue
        tok = b.get('client_token', '')
        if not isinstance(tok, str) or (tok and not re.match(r'^(live|test)_[A-Za-z0-9]{10,60}$', tok)):
            errs.append(f'{name}.client_token must be empty or a client-side token (live_... / test_...), never an API key')
        for code, e in (b.get('prices') or {}).items():
            if not isinstance(e, dict) or set(e) - PRICE_KEYS:
                errs.append(f'{name}.prices.{code}: only {sorted(PRICE_KEYS)}')
                continue
            for k in ('trial', 'paid', 'annual'):
                if e.get(k) and not ID_RX.match(str(e[k])):
                    errs.append(f'{name}.prices.{code}.{k} is not a Paddle price id')
            for k in ('monthly_cents', 'trial_days', 'annual_cents'):
                if k in e and not (isinstance(e[k], int) and not isinstance(e[k], bool) and e[k] >= 0):
                    errs.append(f'{name}.prices.{code}.{k} must be a whole number')
        for x in b.get('legacy_prices') or []:
            if not isinstance(x, dict) or set(x) - LEGACY_KEYS or not ID_RX.match(str(x.get('id', ''))) or x.get('kind') not in ('trial', 'paid', 'annual'):
                errs.append(f'{name}.legacy_prices: each entry needs id (pri_...), plan, kind (trial|paid|annual)')
    extra = sorted(k for k in set(paddle) - {'enabled', 'env', 'client_token', 'prices', 'legacy_prices', 'sandbox'} if not k.startswith('$'))
    if extra:
        errs.append('payments.paddle has unknown keys (secrets never go here): ' + ', '.join(extra))
    return errs


def checklist(brand, pb):
    """The Paddle prices to create for the env in use, one line each."""
    paddle = (brand.get('payments') or {}).get('paddle') or {}
    env, _t, prices, _l = block(paddle)
    sub = (pb.get('rules') or {}).get('subscription') or {}
    where = 'payments.paddle.sandbox.prices' if env == 'sandbox' else 'payments.paddle.prices'
    out = []
    for p in sellable(pb):
        e = prices.get(p['code']) or {}
        usd = f'${p["monthly_cents"] / 100:,.0f}'
        if plan_problems(p, e, {**sub, 'annual': {'enabled': False}}):
            out.append(f'  {p["code"]}: "{p["product"]} {p["name"]}" {usd}/month with a {sub.get("trial_days")}-day trial -> {where}.{p["code"]}.trial')
            out.append(f'  {p["code"]}: "{p["product"]} {p["name"]}" {usd}/month, no trial -> {where}.{p["code"]}.paid')
        if (sub.get('annual') or {}).get('enabled') is True and not ID_RX.match(str(e.get('annual') or '')):
            out.append(f'  {p["code"]}: "{p["product"]} {p["name"]} yearly" ${p["annual_cents"] / 100:,.0f}/year, no trial -> {where}.{p["code"]}.annual')
    return out


def self_test():
    pb = {'rules': {'subscription': {'plan_codes': ['FR_A', 'FR_B'], 'trial_days': 7, 'annual': {'enabled': False}}},
          'plans': [{'code': 'FR_A', 'product': 'FirstRing', 'name': 'A', 'monthly_cents': 4900, 'annual_cents': 49000, 'availability': 'available'},
                    {'code': 'FR_B', 'product': 'FirstRing', 'name': 'B', 'monthly_cents': 9900, 'annual_cents': 99000, 'availability': 'available'}]}
    ok_prices = {'FR_A': {'monthly_cents': 4900, 'trial_days': 7, 'trial': 'pri_aaaaaaaaaaaa1', 'paid': 'pri_aaaaaaaaaaaa2'},
                 'FR_B': {'monthly_cents': 9900, 'trial_days': 7, 'trial': 'pri_bbbbbbbbbbbb1', 'paid': 'pri_bbbbbbbbbbbb2'}}
    brand = {'payments': {'paddle': {'enabled': True, 'env': 'production', 'client_token': 'live_abcdefghijkl', 'prices': ok_prices,
                                     'legacy_prices': [{'id': 'pri_oldoldoldold1', 'plan': 'FR_A', 'kind': 'trial'}]}}}

    def variant(fn):
        b, p = copy.deepcopy(brand), copy.deepcopy(pb)
        fn(b['payments']['paddle'], p)
        return problems(b, p)

    cases = [
        ('all ids set, numbers match', lambda d, p: None, 0),
        ('Paddle off: nothing to check', lambda d, p: d.update(enabled=False, prices={}), 0),
        ('a plan without ids (the shipped state)', lambda d, p: d['prices']['FR_B'].update(trial='', paid=''), 2),
        ('a new plan with no block at all', lambda d, p: d['prices'].pop('FR_B'), 1),
        ('old ids kept after a price change', lambda d, p: p['plans'][0].update(monthly_cents=3900), 1),
        ('trial price made with another trial length', lambda d, p: d['prices']['FR_A'].update(trial_days=14), 1),
        ('the same id twice', lambda d, p: d['prices']['FR_B'].update(paid='pri_aaaaaaaaaaaa2'), 1),
        ('an old id pasted as a new one', lambda d, p: d['prices']['FR_A'].update(trial='pri_oldoldoldold1'), 1),
        ('a coming-soon plan needs no ids', lambda d, p: (p['plans'][1].update(availability='coming_soon'), d['prices'].pop('FR_B')), 0),
        ('a plan not in plan_codes needs no ids', lambda d, p: (p['rules']['subscription']['plan_codes'].remove('FR_B'), d['prices'].pop('FR_B')), 0),
        ('annual on without yearly ids', lambda d, p: p['rules']['subscription']['annual'].update(enabled=True), 4),
        ('sandbox uses its own block', lambda d, p: d.update(env='sandbox', sandbox={'client_token': 'test_abcdefghijkl', 'prices': {}}), 2),
        ('sandbox with a live token', lambda d, p: d.update(env='sandbox', sandbox={'client_token': 'live_abcdefghijkl', 'prices': copy.deepcopy(ok_prices)}), 1),
        ('no client token', lambda d, p: d.update(client_token=''), 1),
    ]
    bad = 0
    for label, fn, want in cases:
        got = variant(fn)
        if len(got) != want:
            bad += 1
            print(f'FAIL  self-test: {label}: expected {want} problem(s), got {len(got)}: {got}')
    real = shape_errors(load('config/brand.json'))
    if real:
        bad += 1
        print('FAIL  config/brand.json payments.paddle shape: ' + '; '.join(real))
    print(f'paddle_gate self-test: {len(cases)} cases, {bad} wrong')
    return 1 if bad else 0


def main(argv):
    if '--self-test' in argv:
        return self_test()
    brand, pb = load('config/brand.json'), load('config/pricebook.json')
    paddle = (brand.get('payments') or {}).get('paddle') or {}
    errs = shape_errors(brand) + problems(brand, pb)
    if not errs:
        print('paddle_gate: ' + ('Paddle is off: nothing to check' if paddle.get('enabled') is not True
                                 else f'ok, every sellable plan has its {paddle.get("env")} Paddle prices'))
        return 0
    head = 'paddle_gate: the Paddle checkout is ON but these plans cannot be sold through Paddle yet'
    print(('NOTE  ' if '--report' in argv else 'FAIL  ') + head + f' ({paddle.get("env")}):')
    for e in errs:
        print('  - ' + e)
    todo = checklist(brand, pb)
    if todo:
        print('Create these prices in Paddle, then paste each id into config/brand.json and run python3 tools/sync_config.py:')
        print('\n'.join(todo))
    if '--report' in argv:
        print('(report only: the site shows "Card sign-up opens very soon" until then; the Pages deploy runs this gate strictly)')
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
