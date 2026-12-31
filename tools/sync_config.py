"""Copy config/brand.json and config/pricebook.json to every consumer. Stdlib only.

Targets (byte-identical copies; never edit them by hand):
  site/assets/                      static site, questionnaire, quote page (fetch('/assets/pricebook.json'))
  supabase/functions/_shared/       Edge Functions (pricing.ts imports the JSON)
  runtime/app/                      Python runtime (receptionist)
Also writes site/CNAME = brand.json "domain" (GitHub Pages custom domain), then re-stamps the ?v=<content hash> versions
(tools/asset_version.py) so pages never point at an old copy.
Also: supabase/functions/_shared/{pricing,quote_view}.mjs -> site/assets/ (one pricing + public-view module for server, admin, quote mock),
      supabase/functions/_shared/setup_contract.json -> site/assets/setup_contract.json (setup assistant contract, portal + iOS),
      runtime/app/tenant_schema.json -> site/assets/tenant_schema.json (tenant config validation in the portal/admin, B7),
      config/setup_playbooks/*.json -> supabase/functions/_shared/setup_playbooks/ (setup assistant playbooks; setup_playbooks.ts
      imports them statically so the hosted function bundle carries them; a stale extra file there is drift too).
      config/carriers.json -> site/assets/, supabase/functions/_shared/; config/forwarding.json -> those two and runtime/app/ (call forwarding),
      supabase/functions/_shared/forwarding_steps.mjs -> site/assets/forwarding_steps.mjs.

usage:
  python3 tools/sync_config.py           validate, then write copies
  python3 tools/sync_config.py --check   validate, then report drift (missing/different copy) -> exit 1
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from schema_lite import validate  # noqa: E402
import apple_flag  # noqa: E402
import asset_version  # noqa: E402
import paddle_gate  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ['brand.json', 'pricebook.json']
TARGETS = ['site/assets', 'supabase/functions/_shared', 'runtime/app']
# Shared JS modules: source of truth -> byte-identical copies (same drift check). pricing.mjs = one pricing implementation
# for the Edge Functions (Deno) and the admin (browser).
MODULES = [('supabase/functions/_shared/pricing.mjs', ['site/assets/pricing.mjs']),
           # A6: public quote view + accept rules, used by the quote page's mock mode (imports ./pricing.mjs)
           ('supabase/functions/_shared/quote_view.mjs', ['site/assets/quote_view.mjs']),
           # B7: the tenant config JSON schema (generated from the runtime's pydantic model) for the portal + admin editor
           ('runtime/app/tenant_schema.json', ['site/assets/tenant_schema.json']),
           # setup assistant (2026-12-01): the request/response contract of the setup-agent function, for the portal + iOS
           ('supabase/functions/_shared/setup_contract.json', ['site/assets/setup_contract.json']),
           # call forwarding (2026-11-29): the data per phone company, the step's settings, and the one module that turns
           # both into steps for the portal, the setup chat and the e-mails (checked by tools/carriers_test.py)
           ('config/carriers.json', ['site/assets/carriers.json', 'supabase/functions/_shared/carriers.json']),
           ('config/forwarding.json', ['site/assets/forwarding.json', 'supabase/functions/_shared/forwarding.json', 'runtime/app/forwarding.json']),
           ('supabase/functions/_shared/forwarding_steps.mjs', ['site/assets/forwarding_steps.mjs']),
           # receptionist voices (2026-12-31): the voices an owner can choose; the runtime resolves the key to the id
           ('config/voices.json', ['runtime/app/voices.json', 'site/assets/voices.json', 'supabase/functions/_shared/voices.json'])]
# Folders copied file by file (every *.json of the source): source -> target. Same drift check, plus extra files in the target.
DIRS = [('config/setup_playbooks', 'supabase/functions/_shared/setup_playbooks')]
BRAND_REQUIRED = ['name', 'domain', 'site_url', 'support_email', 'senders', 'claude', 'niches', 'disclaimers']


def read(path):
    with open(path, 'rb') as fh:
        return fh.read()


def validate_config():
    errs = []
    cfg = os.path.join(ROOT, 'config')
    try:
        brand = json.loads(read(os.path.join(cfg, 'brand.json')))
        pb = json.loads(read(os.path.join(cfg, 'pricebook.json')))
        schema = json.loads(read(os.path.join(cfg, 'pricebook.schema.json')))
    except (OSError, ValueError) as e:
        return [f'cannot load config: {e}']
    errs += ['pricebook: ' + e for e in validate(pb, schema)]
    errs += [f'brand: missing "{k}"' for k in BRAND_REQUIRED if not brand.get(k)]
    claude = brand.get('claude') or {}
    for key in ('model', 'voice_model', 'quote_model'):
        if not claude.get(key):
            errs.append(f'brand: missing claude.{key}')
    prices = claude.get('price_usd_per_mtok') or {}
    for key in ('model', 'voice_model', 'quote_model', 'setup_model'):   # setup_model is optional (falls back to model)
        if claude.get(key) and len(prices.get(claude[key]) or []) != 4:
            errs.append(f'brand: claude.price_usd_per_mtok needs [in, out, cache_read, cache_write] for claude.{key}')
    errs += ['brand: ' + e for e in paypal_errors(brand)]
    errs += ['brand: ' + e for e in paddle_gate.shape_errors(brand)]   # Paddle: public values only, ids well formed (the publish rule: tools/paddle_gate.py)
    setup = brand.get('setup_agent')   # public flag for the portal's setup chat; a missing section = chat off
    if setup is not None and not (isinstance(setup, dict) and isinstance(setup.get('enabled'), bool)):
        errs.append('brand: setup_agent.enabled must be true or false')
    gb = brand.get('general_business')   # general account type: sign-up choice + whether /business/ is public; missing = page dark
    if gb is not None:
        sg = gb.get('signup') if isinstance(gb, dict) else None
        if not (isinstance(gb, dict) and isinstance(gb.get('page_public'), bool)):
            errs.append('brand: general_business.page_public must be true or false')
        if not (isinstance(sg, dict) and sg.get('key') == 'general' and all(isinstance(sg.get(k), str) and sg.get(k).strip() and len(sg[k]) <= 60
                                                                            for k in ('label', 'trade_question', 'trade_placeholder'))):
            errs.append('brand: general_business.signup needs key "general" and label / trade_question / trade_placeholder (up to 60 characters)')
    errs += ['brand: ' + e for e in apple_flag.errors(brand)]   # the Apple Calendar kill switch: an explicit true / false
    texting = brand.get('texting')   # public flag for the portal's texting step; a missing section = texting off
    if texting is not None and not (isinstance(texting, dict) and isinstance(texting.get('enabled'), bool)):
        errs.append('brand: texting.enabled must be true or false')
    return errs


# same rule as paypalOn() in supabase/functions/_shared/quote_view.mjs
PAYPAL_CLIENT_ID_RX = re.compile(r'^[A-Za-z0-9_-]{16,128}$')


def paypal_errors(brand):
    """payments.paypal (card / PayPal checkout): public values only. A missing section = PayPal off (allowed)."""
    pay = brand.get('payments')
    if pay is None:
        return []
    pp = pay.get('paypal') if isinstance(pay, dict) else None
    if not isinstance(pp, dict):
        return ['payments.paypal must be an object']
    errs = []
    if not isinstance(pp.get('enabled'), bool):
        errs.append('payments.paypal.enabled must be true or false')
    if pp.get('env') not in ('sandbox', 'live'):
        errs.append('payments.paypal.env must be "sandbox" or "live"')
    cid = pp.get('client_id')
    if not isinstance(cid, str) or (cid and not PAYPAL_CLIENT_ID_RX.match(cid)):
        errs.append('payments.paypal.client_id must be empty or a PayPal REST client ID (letters, digits, - and _)')
    if pp.get('enabled') is True and not cid:
        errs.append('payments.paypal.enabled needs payments.paypal.client_id (run tools/us_setup.py --only paypal)')
    extra = sorted(k for k in set(pp) - {'enabled', 'env', 'client_id'} if not k.startswith('$'))
    if extra:
        errs.append('payments.paypal has unknown keys (secrets never go here): ' + ', '.join(extra))
    return errs


# Keys that must not reach the public static site (served as https://<domain>/assets/brand.json). The site renders
# brand.display_address; the full postal address stays server-side (email footers, runtime) only.
SITE_PRIVATE_KEYS = {'brand.json': ('physical_address',)}


def site_pricebook(data):
    """Public price book (owner decision 2026-10-25): while rules.plan_b_enabled is false, Plan B (no setup fee,
    12-month minimum) must not reach the site, so rules.term_plan and every item's plan_b_monthly_cents are dropped.
    Coming-soon items keep code, name, prices and the coming-soon flag, but not their feature lists (no texting
    promise for something that cannot be bought yet)."""
    rules = data.get('rules', {})
    if not rules.get('plan_b_enabled'):
        rules.pop('term_plan', None)
        for it in data.get('items', []):
            it.pop('plan_b_monthly_cents', None)
    for it in data.get('items', []):
        if it.get('availability') == 'coming_soon':
            it['includes'], it['excludes'] = [], []
    return data


def apple_on():
    return apple_flag.enabled(json.loads(read(os.path.join(ROOT, 'config', 'brand.json'))))


def public_copy(name, target, src):
    # Apple Calendar kill switch off (brand.json apple_calendar.enabled false): every published copy of the price book
    # loses its Apple copy and tool (tools/apple_flag.py); config/pricebook.json itself is never changed
    if name == 'pricebook.json' and not apple_on():
        src = apple_flag.off_pricebook_bytes(src)
    if target != 'site/assets' or name not in SITE_PRIVATE_KEYS and name != 'pricebook.json':
        return src
    data = json.loads(src)
    for k in SITE_PRIVATE_KEYS.get(name, ()):
        data.pop(k, None)
    if name == 'pricebook.json':
        data = site_pricebook(data)
    return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode()


def main(argv):
    check = '--check' in argv
    errs = validate_config()
    for e in errs:
        print('INVALID ' + e)
    if errs:
        return 1
    drift = 0
    for name in FILES:
        base_src = read(os.path.join(ROOT, 'config', name))
        for t in TARGETS:
            src = public_copy(name, t, base_src)
            dst = os.path.join(ROOT, t, name)
            same = os.path.exists(dst) and read(dst) == src
            rel = os.path.relpath(dst, ROOT)
            if same:
                print(f'ok      {rel}')
            elif check:
                drift += 1
                print(f'DRIFT   {rel} ({"missing" if not os.path.exists(dst) else "differs from config/" + name})')
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, 'wb') as fh:
                    fh.write(src)
                print(f'wrote   {rel}')
    for src_rel, dsts in MODULES:
        src_path = os.path.join(ROOT, src_rel)
        if not os.path.exists(src_path):
            continue
        src = read(src_path)
        for rel in dsts:
            dst = os.path.join(ROOT, rel)
            if os.path.exists(dst) and read(dst) == src:
                print(f'ok      {rel}')
            elif check:
                drift += 1
                print(f'DRIFT   {rel} ({"missing" if not os.path.exists(dst) else "differs from " + src_rel})')
            else:
                with open(dst, 'wb') as fh:
                    fh.write(src)
                print(f'wrote   {rel}')
    for src_rel, dst_rel in DIRS:
        src_dir, dst_dir = os.path.join(ROOT, src_rel), os.path.join(ROOT, dst_rel)
        names = sorted(n for n in os.listdir(src_dir) if n.endswith('.json'))
        for n in names:
            src, dst = read(os.path.join(src_dir, n)), os.path.join(dst_dir, n)
            rel = os.path.relpath(dst, ROOT)
            if os.path.exists(dst) and read(dst) == src:
                print(f'ok      {rel}')
            elif check:
                drift += 1
                print(f'DRIFT   {rel} ({"missing" if not os.path.exists(dst) else "differs from " + src_rel + "/" + n})')
            else:
                os.makedirs(dst_dir, exist_ok=True)
                with open(dst, 'wb') as fh:
                    fh.write(src)
                print(f'wrote   {rel}')
        extra = sorted(n for n in (os.listdir(dst_dir) if os.path.isdir(dst_dir) else []) if n.endswith('.json') and n not in names)
        for n in extra:
            rel = os.path.relpath(os.path.join(dst_dir, n), ROOT)
            if check:
                drift += 1
                print(f'DRIFT   {rel} (not in {src_rel})')
            else:
                os.remove(os.path.join(dst_dir, n))
                print(f'removed {rel}')
    # GitHub Pages custom domain, derived from brand.json
    cname = (json.loads(read(os.path.join(ROOT, 'config', 'brand.json')))['domain'].strip() + '\n').encode()
    dst = os.path.join(ROOT, 'site', 'CNAME')
    if os.path.exists(dst) and read(dst) == cname:
        print('ok      site/CNAME')
    elif check:
        drift += 1
        print('DRIFT   site/CNAME (missing or not brand.domain)')
    else:
        with open(dst, 'wb') as fh:
            fh.write(cname)
        print('wrote   site/CNAME')
    if check:
        print(f'sync_config --check: {"no drift" if not drift else f"{drift} file(s) drifted; run python3 tools/sync_config.py"}')
        return 1 if drift else 0
    # the copies changed their content hash: re-stamp the ?v= versions in the JS asset maps and every HTML page
    return asset_version.main([])


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
