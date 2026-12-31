// E2E: the portal's setup chat (site/start/assets/setup-chat.js) against the REAL setup-agent Edge Function, not the
// hand-written mock (mock/setup-script.js). tools/setup_agent_browser.ts is bundled with `deno bundle` (handler, turn engine,
// in-memory store = the SQL RPCs' mirror, scripted model) and runs inside the page:
//   setup-chat.js -> Backend.setupChat (backend.js's own Supabase adapter, over a stand-in client whose functions.invoke
//   builds a real Request and reads the real Response like supabase-js) -> makeHandler (JWT, strict 4 KB body, contract)
//   -> runTurn. Settings are read from and written to the mock backend's database through update_onboarding_item's mock (the
//   path the forms take, OnboardingConfig.patch = the parity-tested copy of onboarding_patch), so the forms, the tabs, the
//   forwarding test and the automatic go-live all see what the assistant saved. Only the model is scripted.
//   chromium (wire "compact", the default): the home-services journey from the greeting to live on the short setup
//     (2026-12-04): the starter card and its "Change something", hours saved at once from plain words and their "Change", a
//     correction, choices, quick replies, the optional extras before call forwarding (a refused save among them, the on-call
//     number added later), "Edit manually" + forms_saved, Google Calendar OAuth return, the number arriving later (resume), the
//     test call, the line going live (resume), a model failure + "Try again" with the same client_turn_id, reload, HTTP errors
//     as the page sees them (403 / 429 / 400), and the server's kill switch: the plain checklist, identical to the flag off.
//   chromium (playbooks, 2026-11-28): the opening question for a business name that names no kind of business (a salon:
//     its playbook, no model call) and the stop for a dental office (composer off, after a reload too).
//   chromium (combined release 2026-11-28, general account type): a hair salon that signs up as "Other business" (niche
//     general, "What kind of business?" = Hair salon) goes through the chat to the forwarding step ("Use this", then "Change"
//     on the saved starter card for where appointments happen and the urgent words, hours by a quick reply); its final tenant config is
//     then read by the runtime's own validation (runtime/.venv: python -m sim validate) and must be a general account at the
//     business with booking, no urgent words and the present-danger 911 line. An insurance agency (home-services sign-up)
//     gets the insurance call rule before the first question.
//   webkit (wire "json"): the opening question, the starter card, a typed yes, reload.
// Every request is checked against setup_contract.json Request, every answer against Response / Error.
//   node tools/e2e_setup_agent_engine.mjs     (own static server on E2E_PORT; needs deno on PATH or DENO=<path>)
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium, webkit } from 'playwright';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const SITE = path.join(ROOT, 'site');
const PORT = +(process.env.E2E_PORT || 8972);
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.png': 'image/png' };
const BRAND = JSON.parse(fs.readFileSync(path.join(SITE, 'assets/brand.json'), 'utf8'));
const CONTRACT = JSON.parse(fs.readFileSync(path.join(ROOT, 'supabase/functions/_shared/setup_contract.json'), 'utf8'));

// ------------------------------------------------------------------ the server code, bundled for the browser
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'sa-engine-'));
const BUNDLE = path.join(TMP, 'setup_agent.js');
// the Anthropic SDK stays outside the bundle: the model is scripted here, and claude.ts / setup_model.ts import it with a literal
// specifier (the hosted Supabase bundle needs that, live test 2026-11-28), which `deno bundle` would otherwise try to resolve
execFileSync(process.env.DENO || 'deno', ['bundle', '--quiet', '--no-lock', '--platform', 'browser', '--external', 'npm:@anthropic-ai/sdk@*', '-o', BUNDLE,
  path.join(HERE, 'setup_agent_browser.ts')], { cwd: ROOT, stdio: ['ignore', 'ignore', 'inherit'] });

let brandOn = true;
const server = http.createServer((req, rsp) => {
  let p = decodeURIComponent(req.url.split('?')[0].split('#')[0]);
  if (p === '/__engine__/setup_agent.js') { rsp.writeHead(200, { 'Content-Type': 'text/javascript', 'Cache-Control': 'no-store' }); fs.createReadStream(BUNDLE).pipe(rsp); return; }
  if (p.endsWith('/')) p += 'index.html';
  if (p === '/assets/brand.json') {
    rsp.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
    rsp.end(JSON.stringify({ ...BRAND, setup_agent: { enabled: brandOn }, apple_calendar: { enabled: true } })); return;   // off = off, whatever the shipped brand.json says
  }
  const full = path.normalize(path.join(SITE, p));
  if (!full.startsWith(SITE) || !fs.existsSync(full) || fs.statSync(full).isDirectory()) { rsp.writeHead(404); rsp.end('not found'); return; }
  rsp.writeHead(200, { 'Content-Type': TYPES[path.extname(full)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  fs.createReadStream(full).pipe(rsp);
});
await new Promise(r => server.listen(PORT, '127.0.0.1', r));
const BASE = `http://localhost:${PORT}`;
let pass = 0, failN = 0;
const ok = (cond, name) => { if (cond) pass++; else { failN++; console.log('  FAIL ' + name); } };
const sleep = ms => new Promise(r => setTimeout(r, ms));

// ------------------------------------------------------------------ contract (a JSON Schema subset: what setup_contract.json uses)
function validate(v, sc, at, errs) {
  if (sc.$ref) sc = sc.$ref.split('/').slice(1).reduce((o, k) => o[k], CONTRACT);
  const t = Array.isArray(v) ? 'array' : v === null ? 'null' : Number.isInteger(v) ? 'integer' : typeof v;
  const okType = x => x === t || (x === 'number' && t === 'integer');
  if (sc.anyOf) { if (!sc.anyOf.some(s2 => { const e2 = []; validate(v, s2, at, e2); return !e2.length; })) errs.push(at + ': no anyOf branch'); return; }
  if ('const' in sc && v !== sc.const) errs.push(at + ': const');
  if (sc.enum && !sc.enum.includes(v)) errs.push(at + ': enum ' + JSON.stringify(v));
  if (sc.type && !(Array.isArray(sc.type) ? sc.type.some(okType) : okType(sc.type))) { errs.push(at + ': type ' + t); return; }
  if (typeof v === 'string') { if (sc.maxLength != null && v.length > sc.maxLength) errs.push(at + ': maxLength'); if (sc.minLength != null && v.length < sc.minLength) errs.push(at + ': minLength'); if (sc.pattern && !new RegExp(sc.pattern).test(v)) errs.push(at + ': pattern'); }
  if (typeof v === 'number' && sc.minimum != null && v < sc.minimum) errs.push(at + ': minimum');
  if (Array.isArray(v)) { if (sc.maxItems != null && v.length > sc.maxItems) errs.push(at + ': maxItems'); if (sc.items) v.forEach((x, i) => validate(x, sc.items, at + '[' + i + ']', errs)); }
  if (t === 'object') {
    (sc.required || []).forEach(k => { if (!(k in v)) errs.push(at + ': missing ' + k); });
    if (sc.additionalProperties === false) Object.keys(v).forEach(k => { if (!(sc.properties || {})[k]) errs.push(at + ': extra ' + k); });
    Object.keys(sc.properties || {}).forEach(k => { if (k in v) validate(v[k], sc.properties[k], at + '.' + k, errs); });
  }
}
const schemaErrors = (x, def) => { const e = []; validate(x, CONTRACT.$defs[def], def, e); return e; };

// ------------------------------------------------------------------ in the page: the real handler behind Backend.setupChat
const HARNESS = wire => {
  const SAVE = '__sa_engine_v1';
  window.__saSteps = [];   // the scripted model's outputs, in order (pushed by the test)
  window.__saRec = [];     // every request body + HTTP status + response body
  const jwtOf = uid => 'test-jwt-' + uid;
  let H = null;
  async function harness() {
    if (H) return H;
    const E = await import(location.origin + '/__engine__/setup_agent.js');   // absolute: an init script has no base URL in WebKit
    const world = new E.MemoryWorld((k, d, c) => window.OnboardingConfig.patch(k, d, c));
    const store = new E.MemorySetupStore(world);
    let clock = Date.now();
    try {   // the conversation survives reloads (the database would keep it)
      const s = JSON.parse(localStorage.getItem(SAVE) || 'null');
      if (s) { s.convs.forEach(([k, v]) => store.convs.set(k, v)); store.messages.push(...s.messages); s.proposals.forEach(([k, v]) => store.proposals.set(k, v)); Object.assign(store.settings, s.settings); clock = s.clock; }
    } catch (e) { /* a fresh store */ }
    store.clock = () => clock;
    const sync = async () => {   // the mock database -> the world the handler reads (RLS, ownership, credentials)
      const db = window.StartMock.admin.db(), s = await window.Backend.getSession();
      world.users.clear(); world.clients.clear(); world.tenants.clear(); world.items.clear(); world.profiles.clear(); world.credentials.clear();
      if (s && s.user) world.users.set(jwtOf(s.user.id), s.user.id);
      db.clients.forEach(c => world.clients.set(c.id, { id: c.id, user_id: c.user_id, billing_mode: H.forceQuote ? 'quote' : c.billing_mode, status: c.status, business_name: c.business_name || null }));
      db.tenants.forEach(t => world.tenants.set(t.id, { id: t.id, client_id: t.client_id, config: t.config || {}, twilio_number: t.twilio_number || null }));
      db.onboarding_items.forEach(o => world.items.set(o.id, { id: o.id, client_id: o.client_id, key: o.key, title: o.title, sort: o.sort, status: o.status, data: o.data || {} }));
      db.profiles.forEach(p => world.profiles.set(p.id, { full_name: p.full_name || null, company: p.company || null, email: p.email || null, contact_email: p.contact_email || null }));
      db.tenant_credentials.forEach(k => world.credentials.add(k.tenant_id + ':' + k.provider));
      world.numberJobs.clear(); db.provisioning_jobs.filter(j => j.kind === 'number').forEach(j => world.numberJobs.set(j.client_id, j.status));
      return s && s.user ? jwtOf(s.user.id) : '';
    };
    // reads and previews: the in-memory mirror over the synced world; writes: the mock's update_onboarding_item (the forms' path)
    class PageDb extends E.MemoryUserDb {
      async update(itemId, status, data) {
        let it;
        try { it = await window.Backend.updateOnboarding(itemId, status, data); } catch (e) { throw new E.DbError(String(e.code || e.message)); }
        await sync();
        const { client_id: _c, ...row } = it; return row;
      }
      // the number on demand (20261204100700): the mock's request_my_number, as the customer
      async requestNumber() {
        let r;
        try { r = await window.Backend.requestNumber('setup_chat'); } catch (e) { throw new E.DbError(String(e.code || e.message)); }
        await sync();
        return r;
      }
    }
    const model = E.scriptedSetupModel(window.__saSteps, undefined, wire);
    const handler = E.makeHandler({ store: () => store, db: jwt => new PageDb(world, jwt), model: () => H.noModel ? null : model, log: () => {} });
    const save = () => { try { localStorage.setItem(SAVE, JSON.stringify({ convs: [...store.convs], messages: store.messages, proposals: [...store.proposals], settings: store.settings, clock })); } catch (e) { /* full */ } };
    // supabase-js functions.invoke: non-2xx -> FunctionsHttpError with the Response as .context; a throw -> FunctionsFetchError
    const sb = { functions: { async invoke(name, opts) {
      const jwt = await sync();
      if (!H.freezeClock) clock = Math.max(clock + 6000, Date.now());   // a quick typist stays under 12 a minute
      const body = JSON.stringify(opts.body);
      let res;
      try { res = await handler(new Request(location.origin + '/functions/v1/' + name, { method: 'POST', headers: { Authorization: 'Bearer ' + jwt, 'Content-Type': 'application/json' }, body })); }
      catch (e) { return { data: null, error: Object.assign(new Error('Failed to send a request to the Edge Function'), { name: 'FunctionsFetchError', context: e }) }; }
      finally { save(); }
      const rec = { req: JSON.parse(body), status: res.status, res: await res.clone().json().catch(() => null) };
      window.__saRec.push(rec); try { window.__saPush(rec); } catch (e) { /* not recorded */ }
      if (!res.ok) return { data: null, error: Object.assign(new Error('Edge Function returned a non-2xx status code'), { name: 'FunctionsHttpError', context: res }) };
      return { data: await res.json(), error: null };
    } } };
    H = { E, world, store, model, sync, save, adapter: window.Backend.supabaseAdapter(sb), forceQuote: false, noModel: false, freezeClock: false };
    window.__saH = H;
    return H;
  }
  window.__saHarness = harness;
  const t = setInterval(() => {
    const B = window.Backend;
    if (!B || !B.setupChat || B.__eng) return;
    clearInterval(t); B.__eng = 1;
    B.setupChat = async (input, turnId) => (await harness()).adapter.setupChat(input, turnId);
  }, 2);
  // the scripted model's steps (setup_fixtures_test.ts helpers)
  window.__sa = {
    turn: (reply, ops) => ({ reply, ops: ops || [] }),
    propose: (topic, data) => ({ op: 'propose', topic, data }),
    confirmLatest: reply => req => ({ reply: reply || 'Saved.', ops: [{ op: 'confirm', proposal_id: (/latest card: proposal_id ([0-9a-f-]{36})/.exec(String(req.messages[req.messages.length - 1].content)) || [])[1] || 'none' }] }),
    days: spec => Object.fromEntries(['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'].map(d => [d, spec[d] ? { closed: false, open: spec[d][0], close: spec[d][1] } : { closed: true, open: '', close: '' }])),
    push: (...s) => window.__saSteps.push(...s)
  };
};

async function newContext(browserType, wire) {
  const browser = await browserType.launch({ timeout: 60000 });
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, timezoneId: 'America/Chicago' });
  await ctx.route(/fonts\.(googleapis|gstatic)\.com/, r => r.fulfill({ status: 200, contentType: 'text/css', body: '' }));
  await ctx.addInitScript(HARNESS, wire);
  const ALL = [];
  await ctx.exposeBinding('__saPush', (src, rec) => { ALL.push(rec); });
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000); page.setDefaultNavigationTimeout(60000);
  const errs = [];
  page.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  page.on('pageerror', e => { errs.push('uncaught: ' + e.message); if (process.env.SA_DEBUG) console.log('PAGEERROR', e.stack); });
  page.on('dialog', d => d.accept());
  return { browser, ctx, page, errs, ALL };
}
let nav = 0;
async function signUp(page, email, name, company, phone, profile = {}) {
  await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
  await page.evaluate(() => { window.StartMock.admin.reset(); sessionStorage.clear(); localStorage.removeItem('__sa_engine_v1'); });
  await page.goto(BASE + '/start/?mock=1&r=' + (++nav), { waitUntil: 'load' });
  await page.fill('#email', email); await page.click('#sendBtn'); await page.waitForSelector('#mockCode');
  await page.fill('#code', (await page.textContent('#mockCode')).trim());
  await page.waitForSelector('#profileForm');
  await page.evaluate(async ([n, c, ph, extra]) => { await window.Backend.saveProfile({ full_name: n, company: c, phone: ph, niche: 'home_services', ...extra }); }, [name, company, phone, profile]);
  await page.evaluate(() => window.Backend.mockCheckout('FR_PRO', 14));
}
const portal = async (page, tab) => { await page.goto(BASE + '/start/?r=' + (++nav) + (tab ? '#' + tab : ''), { waitUntil: 'load' }); await page.waitForSelector('[role=tablist]'); };
const count = page => page.evaluate(() => (window.__saRec || []).length);
async function idle(page, n0) {
  await page.waitForFunction(n => (window.__saRec || []).length > n && !document.querySelector('#saTyping') && !document.querySelector('#saLog[data-sync]'), n0, { timeout: 15000 });
  await sleep(150);
}
const steps = (page, js, arg) => page.evaluate(js, arg);
async function say(page, text, step) {
  if (step) await steps(page, step);
  const n = await count(page);
  await page.fill('#saText', text); await page.press('#saText', 'Enter');
  await idle(page, n);
}
async function press(page, sel) { const n = await count(page); await page.click(sel); await idle(page, n); }
const lastText = page => page.evaluate(() => { const b = [...document.querySelectorAll('#saLog .sa-m--in .bubble--in')].pop(); return b ? b.textContent : ''; });
const logText = page => page.evaluate(() => (document.querySelector('#saLog') || {}).textContent || '');
const pendingCard = '#saLog section.scard[data-status="pending"]';
const db = page => page.evaluate(() => window.StartMock.admin.db());
const item = async (page, key) => (await db(page)).onboarding_items.find(o => o.key === key);
const tenant = async page => (await db(page)).tenants[0];
const recs = page => page.evaluate(() => window.__saRec.slice());
/** the page's Backend.setupChat (backend.js adapter): the answer, or the error as the page sees it */
const direct = (page, input, id) => page.evaluate(async ([i, t]) => {
  try { return { ok: await window.Backend.setupChat(i, t) }; } catch (e) { return { code: e.code, status: e.status, retry_after_s: e.retry_after_s }; }
}, [input, id || 'direct-' + Math.random().toString(36).slice(2, 12)]);
const norm = h => String(h).replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g, 'UUID').replace(/\?v=[0-9a-f]+/g, '');

function contractCheck(ALL, label) {
  const bad = [];
  ALL.forEach((r, i) => {
    if (!/^bad-/.test(r.req.client_turn_id)) schemaErrors(r.req, 'Request').forEach(e => bad.push(i + ' request ' + e));   // bad-*: sent invalid on purpose
    (r.status === 200 ? schemaErrors(r.res, 'Response') : schemaErrors(r.res, 'Error')).forEach(e => bad.push(i + ' ' + (r.req.input || {}).type + ' ' + e));
  });
  ok(ALL.length > 0 && !bad.length, label + ': ' + ALL.length + ' requests and answers match setup_contract.json' + (bad.length ? ' [' + bad.slice(0, 6).join(' | ') + ']' : ''));
}

// ------------------------------------------------------------------ chromium: the whole journey on the real engine
const chipSel = '#saLog .sa-chips.sa-live .chip';
/** a server-issued choice by its own words (two sets can be open at once: the optional extras and the next question's) */
async function choose(page, label) { const n = await count(page); await page.locator(chipSel, { hasText: label }).first().click(); await idle(page, n); }
async function quick(page, label) { const n = await count(page); await page.locator('#saQuick .chip', { hasText: label }).first().click(); await idle(page, n); }
const starterCard = '#saLog section.scard[data-status="confirmed"]:has(h4:text-is("Starter setup"))';
const modelCalls = page => page.evaluate(() => window.__saH.model.requests.length);
async function journey() {
  const { browser, page, errs, ALL } = await newContext(chromium, 'compact');
  try {
    console.log('chromium (wire compact): home services journey on the real setup-agent handler');
    await signUp(page, 'maria@lopezplumbing.test', 'Maria Lopez', 'Lopez Plumbing', '(713) 555-0100');
    await portal(page, 'onboarding');
    await page.waitForSelector('#saLog'); await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    await sleep(200);
    const greet = await page.$$eval('#saLog .bubble--in', b => b.map(x => x.textContent));
    ok(/Hi Maria, I'm the FirstRing setup assistant, an AI\./.test(greet[0]) && /About 3 minutes, then call forwarding\./.test(greet[0]), 'greeting from the server: first name, an AI, the honest time [' + greet[0] + ']');
    ok(/processed by our AI provider \(Anthropic\)/.test(await page.$$eval('#saLog .sa-note', n => n.map(x => x.textContent).join('|'))), 'the server\'s AI disclosure shows as a note');
    // 2026-12-04 short setup: "Lopez Plumbing" runs the plumbing playbook, said once; its usual choices come as ONE starter card
    ok(/From your business name I'm guessing plumbing\./.test(greet[greet.length - 1]) && /Here's a starter setup with the usual choices for plumbing\./.test(greet[greet.length - 1]),
      'the playbook guessed from the business name, then the starter card [' + greet[greet.length - 1].slice(0, 120) + ']');
    ok((await page.$$eval(pendingCard + ' .scard__f dt', l => l.map(x => x.textContent).join('|'))) === 'Services|After hours|Lead alerts by email|Daily summary|Emergency words',
      'starter card: services, after hours, alerts, emergency words [' + await page.$$eval(pendingCard + ' .scard__f dt', l => l.map(x => x.textContent).join('|')) + ']');
    ok(/Drain cleaning/.test(await page.textContent(pendingCard)) && /Add an on-call number later/.test(await page.textContent(pendingCard)), 'the playbook\'s services; no on-call number yet, so after hours takes a message and the card says why');
    ok((await page.$$eval(pendingCard + ' [data-card]', b => b.map(x => x.textContent).join('|'))) === 'Use this|Change something', 'starter card: "Use this" and "Change something"');
    ok((await modelCalls(page)) === 0, 'the greeting and the starter card cost no model call');

    // "Change something": the items as choices; the named one is asked on its own, the others are saved as shown
    await press(page, pendingCard + ' [data-card=change]');
    ok((await page.$$eval(chipSel, c => c.map(x => x.textContent))).join('|') === 'Services you book|After hours|Lead alerts|Emergency words' && /I'll save the others as shown\./.test(await lastText(page)),
      'Change something: the starter\'s items as choices');
    ok(await page.evaluate(() => /^starter:/.test((document.activeElement || {}).dataset.choice || '')), 'focus on the first of them');
    await choose(page, 'Emergency words');
    let it = await item(page, 'faq'), t = await tenant(page);
    ok(/Drain cleaning/.test(it.data.services.join()) && it.data.via === 'setup_assistant' && it.status === 'done', 'the others saved: the FULL faq item through update_onboarding_item, done without the optional extras');
    ok(/Drain cleaning/.test(t.config.booking.job_types.join()) && t.config.after_hours.mode === 'message_only' && t.config.notify.email.join() === 'maria@lopezplumbing.test', 'the live config follows (onboarding_apply rules)');
    ok(await page.$eval(starterCard, s => s.dataset.status === 'confirmed' && !/Emergency words/.test(s.textContent) && [...s.querySelectorAll('[data-card]')].map(b => b.textContent).join() === 'Change'),
      'a saved starter card without the item being changed, one quiet "Change"');
    ok(/Saved the others\. Which words should count as an emergency\?/.test(await lastText(page)) && (await modelCalls(page)) === 0, 'next: the emergency words on their own, still no model call');
    // what the model reads is still shown as a card to confirm
    await say(page, 'flooding, burst pipe', () => __sa.push(__sa.turn('Emergency words.', [__sa.propose('emergency', { keywords: ['flooding', 'burst pipe'] })])));
    ok(await page.$$eval(pendingCard + ' .scard__f li', l => l.map(x => x.textContent).join('|')) === 'flooding|burst pipe', 'the model\'s reading: a card with "Looks right"');
    await press(page, pendingCard + ' [data-card=confirm]');
    ok((await item(page, 'alerts')).status === 'done' && (await tenant(page)).config.emergency.keywords.join() === 'flooding,burst pipe', 'alerts step done (the on-call number is optional)');
    ok(/Saved\. When is someone usually there to answer\?/.test(await lastText(page)) && (await page.$$eval('#saQuick .chip', c => c.map(x => x.textContent))).join('|') === 'Mon–Fri 9 to 5|Mon–Fri 8 to 5|Mon–Sat 9 to 6',
      'next: the hours, with three quick replies');

    // hours written plainly: the server reads them, saves at once and shows a saved card (no model call, no second tap)
    let calls = await modelCalls(page);
    await say(page, 'mon-fri 7 to 6, sat 8-12');
    t = await tenant(page);
    ok(t.config.hours.mon.join() === '07:00,18:00' && t.config.hours.sat.join() === '08:00,12:00' && t.config.hours.sun === null && (await modelCalls(page)) === calls, 'hours saved at once by the server, no model call');
    const hoursCard = '#saLog section.scard:has(h4:text-matches("Business hours"))';
    ok(await page.$eval(hoursCard, s => s.dataset.status === 'confirmed' && /Mon–Fri 7:00 AM–6:00 PM/.test(s.textContent) && /Central time/.test(s.textContent) && !!s.querySelector('[data-card=change]')), 'a saved hours card (Central time) with "Change"');
    ok((await item(page, 'hours')).status === 'done' && /3 of 5 steps done/.test(await page.textContent('#obCount')), 'hours step done; header progress from the server: 3 of 5');
    ok((await page.$$eval(chipSel, c => c.map(x => x.textContent))).join('|').includes('Google Calendar'), 'next: the calendar');
    ok(await page.evaluate(() => /^calendar:/.test((document.activeElement || {}).dataset.choice || '')), 'focus on the next question\'s choice, not on the saved card\'s "Change"');
    // "Change" on the saved card: asked again; a change to saved hours is read by the model and confirmed (not certain)
    await press(page, hoursCard + ' [data-card=change]');
    ok(/Sure\. When is someone usually there to answer\?/.test(await lastText(page)), '"Change" on a saved card asks again');
    await say(page, 'weekdays 7 to 6 but fridays we close at 4', () => __sa.push(__sa.turn('Your hours.', [__sa.propose('hours', { days: __sa.days({ mon: ['07:00', '18:00'], tue: ['07:00', '18:00'], wed: ['07:00', '18:00'], thu: ['07:00', '18:00'], fri: ['07:00', '16:00'] }) })])));
    await say(page, 'and saturday 8 to noon', () => __sa.push(__sa.turn('Updated.', [__sa.propose('hours', { days: __sa.days({ mon: ['07:00', '18:00'], tue: ['07:00', '18:00'], wed: ['07:00', '18:00'], thu: ['07:00', '18:00'], fri: ['07:00', '16:00'], sat: ['08:00', '12:00'] }) })])));
    const st1 = await page.$$eval('#saLog section.scard', s => s.map(x => x.dataset.status));
    ok(st1.slice(-2).join() === 'superseded,pending', 'a correction replaces the card (' + st1.join() + ')');
    await press(page, pendingCard + ' [data-card=confirm]');
    t = await tenant(page);
    ok(t.config.hours.fri.join() === '07:00,16:00' && t.config.hours.sat.join() === '08:00,12:00' && t.config.hours.sun === null, 'corrected hours saved');

    // "Edit manually": the forms show the assistant's answers; a form save is noticed
    await page.click('#saManual'); await page.waitForSelector('.obsteps');
    await page.evaluate(() => { document.querySelector('#ob-hours').open = true; document.querySelector('#ob-faq').open = true; });
    ok(await page.$eval('#obh_fri_c', i => i.value) === '16:00' && /^Drain cleaning, /.test(await page.$eval('#ob_services', i => i.value)), 'the forms show what the assistant saved');
    await page.fill('#obh_sat_c', '13:00'); await page.click('[data-save="hours"]'); await page.waitForTimeout(400);
    let n = await count(page);
    await page.click('[data-saview="chat"]'); await idle(page, n);
    ok(ALL.slice(n).some(r => r.req.input.type === 'event' && r.req.input.event === 'forms_saved'), 'back to chat sends forms_saved');
    ok(/I see you updated business hours in the form\./.test(await logText(page)), 'the engine saw the form change [' + (await lastText(page)) + ']');
    // the number on demand (20261204100700): nothing bought at sign-up, and neither the chat nor the forms (call forwarding closed) ask yet
    ok((await db(page)).provisioning_jobs.find(j => j.kind === 'number').status === 'deferred', 'no number asked for before call forwarding');

    // calendar: Google OAuth round trip
    await choose(page, 'Google Calendar');
    ok(await page.$('#saLog [data-calconnect="google"]') !== null, 'connect_calendar action (google)');
    await Promise.all([page.waitForURL(/#onboarding/), page.click('#saLog [data-calconnect="google"]')]);
    await page.waitForFunction(() => { const l = document.querySelector('#saLog'); return !!l && /Google Calendar connected\./.test(l.textContent) && !document.querySelector('#saTyping') && !l.dataset.sync; });
    await sleep(200);
    ok((await item(page, 'calendar')).status === 'done', 'calendar done after the OAuth return (event calendar_returned)');
    // the optional extras: offered once, in one message, before call forwarding; nothing waits for them
    ok(/Your receptionist has the basics\. It has no prepared answers yet, so when a caller asks a question it takes a message\./.test(await lastText(page)) && /Is that the number your customers call\?/.test(await lastText(page)), 'the closing message with the optional extras, then call forwarding');
    ok((await db(page)).provisioning_jobs.find(j => j.kind === 'number').status === 'pending', 'call forwarding reached: the engine asked for the number (request_my_number), once');
    ok((await page.$$eval(chipSel, c => c.map(x => x.textContent))).join('|') === 'Add your service area|Add prices|Add questions & answers|Add an on-call number|Connect other tools', 'the optional extras as choices');
    ok((await item(page, 'tools')).status === 'todo' && /4 of 5 steps done/.test(await page.textContent('#obCount')), 'other tools: still open in the checklist, never asked; 4 of 5');

    // an extra with a quick reply: saved at once
    calls = await modelCalls(page);
    await choose(page, 'Add prices');
    ok(/Should the receptionist say any prices\?/.test(await lastText(page)), 'Add prices: the prices question');
    await quick(page, 'No prices on the phone');
    ok((await tenant(page)).config.pricing.mode !== 'listed' && (await modelCalls(page)) === calls && /OK, no prices on the phone\. Want to add anything else\?/.test(await lastText(page)),
      'the quick reply is saved at once (no model call); the remaining extras offered again');
    ok((await page.$$eval(chipSel, c => c.map(x => x.textContent))).join('|') === 'Add your service area|Add questions & answers|Add an on-call number|Connect other tools', 'the extras left');
    // an extra the model reads; a save the database refuses (as if a rule changed between the card and the confirm)
    await choose(page, 'Add questions & answers');
    await say(page, 'do you work weekends? yes, saturday mornings', () => __sa.push(__sa.turn('Your questions.', [__sa.propose('faq', { items: [{ q: 'Do you work weekends?', a: 'Yes, Saturday mornings.' }] })])));
    ok((await page.$$eval(pendingCard + ' .sa-faq li', l => l.length)) === 1, 'FAQ card (kind faq)');
    await page.evaluate(() => { const p = [...window.__saH.store.proposals.values()].filter(x => x.status === 'pending').pop(); p.data.faq = [{ q: '', a: 'no question' }]; window.__saH.save(); });
    await press(page, pendingCard + ' [data-card=confirm]');
    ok(await page.$('#saLog section.scard[data-status="failed"]') !== null && /Not saved/.test(await page.textContent('#saLog section.scard[data-status="failed"]')), 'refused save: the card says Not saved');
    const formsWords = await page.evaluate(() => window.PortalB.settingsErr(Object.assign(new Error('invalid_setting:faq[0].q'), { code: 'invalid_setting:faq[0].q' })));
    ok((await page.$$eval('#saLog .sa-notice', n => n.map(x => x.textContent))).includes(formsWords), 'the engine\'s error text = the forms\' wording (' + formsWords + ')');
    ok(await page.$('#saLog .sa-openform[data-openform="faq"]') !== null && /What should I change\?/.test(await lastText(page)), 'open_form to the FAQ step, and a question');
    await say(page, 'weekends: saturday mornings', () => __sa.push(__sa.turn('Your questions.', [__sa.propose('faq', { items: [{ q: 'Do you work weekends?', a: 'Yes, Saturday mornings.' }] })])));
    await press(page, pendingCard + ' [data-card=confirm]');
    ok((await tenant(page)).config.faq.length === 1, 'the FAQ saved on the second card');
    // the on-call number: the starter took messages after hours only because there was none; now the owner is asked (a card)
    await choose(page, 'Add an on-call number');
    await say(page, '713 555 0188', () => __sa.push(__sa.turn('Your on-call number.', [__sa.propose('on_call', { number: '+17135550188' })])));
    await press(page, pendingCard + ' [data-card=confirm]');
    ok(/Now that there's an on-call number, the receptionist can also call it after hours for emergencies\. Want that\?/.test(await lastText(page)) && (await tenant(page)).config.after_hours.mode === 'message_only',
      'a number added later: "call it after hours" offered as a card, nothing switched on silently');
    await press(page, pendingCard + ' [data-card=confirm]');
    t = await tenant(page);
    ok(t.config.after_hours.mode === 'emergency_dial' && t.config.handoff.number === '+17135550188' && /Want to add anything else\?/.test(await lastText(page)), 'confirmed: after hours calls the on-call number');

    // call forwarding: "yes" (no model), then ONE card (the checklist's forwarding step) and no phone-company question; no number yet
    ok(/Is that the number your customers call\?/.test(await lastText(page)), 'business number question');
    const calls0 = await modelCalls(page);
    await quick(page, 'Yes');
    ok((await modelCalls(page)) === calls0, '"yes" to the business number needs no model call');
    ok(await page.$('#saLog .sa-chips.sa-live') === null && !/provider/i.test(await lastText(page)), 'no phone-company question in the chat, and the extras are not offered again');
    ok(await page.$('#saLog .acard--test_call') !== null && /being set up/.test(await page.textContent('#saLog .acard--test_call')), 'no number yet: test card state no_number');
    ok((await recs(page)).slice(-1)[0].res.progress.go_live === 'waiting_number', 'go_live waiting_number');
    // the number arrives; the customer comes back (the e-mail): resume tells them and shows the card
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    t = await tenant(page);
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelector('#saLog #fw [data-fw-car]'), null, { timeout: 8000 }).catch(() => {});
    await sleep(200);
    ok(/your receptionist's number is ready/i.test(await logText(page)), 'resume after the number arrived: the assistant says so');
    await page.click('#saLog #fw [data-fw-car="verizon"]'); await sleep(150);
    n = await count(page); await page.click('#saLog #fw [data-fw-mode="missed"]'); await idle(page, n);
    await page.waitForSelector('#saLog #fw_code', { timeout: 8000 });
    ok((await item(page, 'forward_calls')).data.carrier === 'verizon' && (await page.textContent('#saLog #fw_code')) === '*71' + t.twilio_number.slice(2), 'the forwarding card: line saved, the Verizon code with the number inside');
    ok(await page.$('#saLog #ob_test') !== null, 'the card has "Check it now"');

    // the check call comes back (the mock's check) -> connected -> testing -> live
    await page.evaluate(() => window.StartMock.admin.probe('forwarded', 400, 0));
    n = await count(page);
    await page.click('#saLog #ob_test');
    await page.waitForFunction(() => /All required steps are done/.test(document.querySelector('#saLog') ? document.querySelector('#saLog').textContent : ''), null, { timeout: 12000 }).catch(() => {});
    await page.waitForSelector('#saDone', { timeout: 8000 }).catch(() => {});
    const fwd = await item(page, 'forward_calls');
    ok(fwd.status === 'done' && fwd.data.verified === 'probe', 'the check call proved it (verified: probe)');
    ok(/Connected\. A call to your business number reached your receptionist\./.test(await logText(page)) && !/Forwarding works/.test(await logText(page)), 'test_changed -> said as it was proven');
    ok((await db(page)).clients[0].status === 'testing' && (await recs(page)).slice(-1)[0].res.progress.go_live === 'testing', 'client testing; go_live testing');
    ok(await page.$('#saDone') !== null && /You’re all set/.test(await page.textContent('#saDone')), 'status complete: the finished card');
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    await page.waitForFunction(() => /You're live\./.test(document.querySelector('#saLog') ? document.querySelector('#saLog').textContent : ''), null, { timeout: 20000 }).catch(() => {});
    ok((await db(page)).clients[0].status === 'live' && /You're live\./.test(await logText(page)), 'went live: the assistant says so on the next resume');
    await page.waitForFunction(() => !window.PortalSetupChat._state().applying && !document.querySelector('#saLog[data-sync]'), null, { timeout: 10000 });
    await sleep(300);
    ok(/You’re live/.test(await page.textContent('#saDone')), 'finished card: You’re live');

    // a model failure: "Try again" resends the same client_turn_id and gets the stored text answered
    await say(page, 'change my hours', () => __sa.push({ throws: 'unavailable' }));
    ok(/didn’t get that through/.test(await page.textContent('#saBanner')) && await page.$('#saBanner [data-saretry]') !== null, 'model down: "Sorry, I didn’t get that through" with Try again');
    const failed = ALL[ALL.length - 1];
    ok(failed.res.status === 'unavailable' && failed.res.fallback.reason === 'assistant_unavailable' && failed.res.messages[0].unanswered === true, 'server: unavailable, the message kept unanswered');
    await steps(page, () => __sa.push(__sa.turn('Sure.', [{ op: 'switch_topic', topic: 'hours' }])));
    await press(page, '#saBanner [data-saretry]');
    const retry = ALL[ALL.length - 1];
    ok(retry.req.client_turn_id === failed.req.client_turn_id && retry.status === 200 && retry.res.status !== 'unavailable', 'Try again: the same client_turn_id, answered');
    ok(/Here's what's saved now/.test(await page.textContent(pendingCard)), 'switch_topic: the saved hours as a card');
    await press(page, pendingCard + ' [data-card=change]');
    ok(/What should I change\?/.test(await lastText(page)), '"Change something" asks what to change');

    // reload resumes the same thread
    const before = await page.$$eval('#saLog > li[data-key]', l => l.length);
    await portal(page, 'onboarding');
    await page.waitForFunction(k => document.querySelectorAll('#saLog > li[data-key]').length >= k, before);
    ok((await page.$$eval('#saLog > li[data-key]', l => l.length)) === before, 'reload: the same thread (' + before + ' messages)');

    // HTTP errors as the page sees them (backend.js adapter: code, status, retry_after_s)
    let r = await direct(page, { type: 'message', text: 'x'.repeat(1001) }, 'bad-toolong01');
    ok(r.code === 'bad_input' && r.status === 400, 'over 1,000 characters: 400 bad_input [' + JSON.stringify(r) + ']');
    r = await direct(page, { type: 'nope' }, 'bad-nope0001');
    ok(r.code === 'bad_input' && r.status === 400, 'unknown input type: 400 bad_input');
    await page.evaluate(() => { window.__saH.forceQuote = true; });
    r = await direct(page, { type: 'resume' });
    ok(r.code === 'not_a_plan_client' && r.status === 403, 'not a plan client: 403 not_a_plan_client');
    await page.evaluate(() => { window.__saH.forceQuote = false; window.__saH.freezeClock = true; });
    let limited = null;
    for (let i = 0; i < 14 && !limited; i++) { const x = await direct(page, { type: 'event', event: 'back_online' }); if (x.code) limited = x; }
    ok(limited && limited.code === 'rate_limited' && limited.status === 429 && limited.retry_after_s > 0, '12 a minute: 429 rate_limited with retry_after_s [' + JSON.stringify(limited) + ']');
    await page.evaluate(() => { window.__saH.freezeClock = false; });

    // the server's kill switch (private.settings.setup_agent_enabled = false): a calm answer, the plain checklist
    await page.evaluate(() => { window.__saH.store.settings.enabled = false; window.__saH.save(); });
    r = await direct(page, { type: 'message', text: 'hello' });
    ok(r.ok && r.ok.status === 'unavailable' && r.ok.fallback.reason === 'disabled' && r.ok.composer.enabled === false && r.ok.messages.length === 0, 'switch off: HTTP 200, status unavailable, fallback disabled, nothing stored');
    await portal(page, 'onboarding');
    await page.waitForSelector('.obsteps'); await sleep(300);
    const offChat = norm(await page.innerHTML('#panel'));
    ok(await page.$('#saLog') === null && await page.$('[data-saview]') === null, 'switch off: no chat, no Chat/Edit manually switch');
    brandOn = false;
    await portal(page, 'onboarding');
    await page.waitForSelector('.obsteps'); await sleep(300);
    const flagOff = norm(await page.innerHTML('#panel'));
    // the only difference allowed: the step the conversation was on is opened (fallback.item_key), as for any fallback
    ok(/<details class="obstep" id="ob-hours" data-key="hours" open="">/.test(offChat), 'switch off: the checklist opens at the conversation\'s step (hours)');
    const closed = h => h.replace(/(<details class="obstep"[^>]*?) open=""/g, '$1');
    ok(closed(offChat) === closed(flagOff), 'switch off on the server = exactly the checklist the portal shows with brand.json setup_agent off');
    if (process.env.SA_DEBUG && closed(offChat) !== closed(flagOff)) { let i = 0; while (offChat[i] === flagOff[i]) i++; console.log('DIFF@' + i, '\n  server-off: ' + offChat.slice(i - 200, i + 300), '\n  flag-off:   ' + flagOff.slice(i - 200, i + 300)); }
    brandOn = true;

    contractCheck(ALL, 'chromium');
    ok(errs.length === 0, 'no console errors' + (errs.length ? ' [' + errs.slice(0, 3).join(' | ') + ']' : ''));
  } finally { await browser.close(); }
}

// ------------------------------------------------------------------ chromium: the opening question and the stop for an audience we don't serve
async function playbooks() {
  const { browser, page, errs, ALL } = await newContext(chromium, 'compact');
  try {
    console.log('chromium (wire compact): playbooks: the opening question, the exclusion stop');
    await signUp(page, 'nina@studionine.test', 'Nina Ray', 'Studio Nine', '(713) 555-0104');
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    await sleep(200);
    ok(/Before we start: what kind of work do you do\?/.test(await lastText(page)), 'a name with no kind of business: the opening question [' + (await lastText(page)).slice(0, 80) + ']');
    ok(/For example: roofing, dog grooming, insurance agency/.test(await page.textContent('#saHint')), 'its hint under the composer');
    await say(page, 'hair salon');
    const said = await lastText(page);
    ok(/the way hair and beauty businesses usually need/.test(said) && /Here's a starter setup with the usual choices for hair and beauty\./.test(said),
      'the salon playbook, then its starter card [' + said.slice(0, 160) + ']');
    const card = await page.textContent(pendingCard);
    ok(/Haircut/.test(card) && /At my business/.test(card) && /30 minutes/.test(card) && /Book the next open slot/.test(card) && /Urgent words/.test(card) && !/Emergency/.test(card),
      'the salon\'s starter: services, at the business, 30-minute appointments, booking after hours, a general account\'s words [' + card.replace(/\s+/g, ' ').slice(0, 200) + ']');
    const tc = (await tenant(page)).config;
    ok(tc.business.niche === 'general' && tc.business.trade === 'hair and beauty' && tc.booking.location_mode === 'business_site' && tc.emergency.life_safety === 'present_danger',
      'the profession is written at once: a general account at the business [' + JSON.stringify([tc.business.niche, tc.business.trade, tc.booking.location_mode]) + ']');
    ok((await modelCalls(page)) === 0, 'no model call for the opening answer and the starter card');
    contractCheck(ALL, 'playbooks (salon)');

    await signUp(page, 'desk@smilebright.test', 'Ana Cruz', 'Smile Bright Dental', '(713) 555-0105');
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    await sleep(200);
    const stop = await lastText(page);
    ok(/We don't set up the receptionist for medical, therapy, veterinary, legal or debt collection offices yet/.test(stop) && !/receptionist book|starter setup/.test(stop) && await page.$(pendingCard) === null,
      'a dental office: the assistant stops politely, no setup question, no starter card');
    ok(/Sent to our team/.test(await logText(page)), 'a person is asked (notice)');
    ok(await page.$eval('#saText', t => t.disabled) && await page.$eval('#saSend', b => b.disabled), 'nothing else is offered: the composer is off');
    ok((await db(page)).onboarding_items.some(o => o.status === 'need_help'), 'the admin sees a step that needs help');
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    await sleep(200);
    ok(await page.$eval('#saText', t => t.disabled), 'still stopped after a reload');
    contractCheck(ALL, 'playbooks');
    ok(errs.length === 0, 'playbooks: no console errors' + (errs.length ? ' [' + errs.slice(0, 3).join(' | ') + ']' : ''));
  } finally { await browser.close(); }
}

// ------------------------------------------------------------------ chromium: a salon signs up as "Other business"; the runtime reads what the chat wrote
const PY = path.join(ROOT, 'runtime', '.venv', 'bin', 'python');
/** The runtime's own tenant validation (python -m sim validate: load_file -> validate_config), on the final config. */
function runtimeValidates(cfg, slug) {
  const f = path.join(TMP, slug + '.json');
  fs.writeFileSync(f, JSON.stringify({ id: '00000000-0000-4000-8000-000000000911', slug, status: 'sandbox', twilio_number: '+13125550911', client_id: null, config: cfg }));
  try { return { ok: true, out: execFileSync(PY, ['-m', 'sim', 'validate', f], { cwd: path.join(ROOT, 'runtime'), encoding: 'utf8' }) }; }
  catch (e) { return { ok: false, out: String(e.stdout || e.message) }; }
}
async function generalSignup() {
  const { browser, page, errs, ALL } = await newContext(chromium, 'compact');
  try {
    console.log('chromium (wire compact): general account: a salon signs up as Other business, the runtime reads the final config');
    await signUp(page, 'luna@lunahair.test', 'Luna Park', 'Luna Hair Studio', '(312) 555-0100', { niche: 'general', trade: 'Hair salon' });
    let tc = (await tenant(page)).config;
    ok(tc.business.niche === 'general' && tc.business.trade === 'Hair salon' && tc.booking.job_types.join() === 'Appointment', 'sign-up made a general tenant with the owner\'s words');
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    await sleep(200);
    ok(/From what you told us at sign-up, I'll set this up for hair and beauty/.test(await lastText(page)) && !/what kind of work do you do/i.test(await lastText(page)) && await page.$(pendingCard) !== null,
      'the sign-up answer picks the salon playbook: no opening question, the starter card [' + (await lastText(page)).slice(0, 90) + ']');
    tc = (await tenant(page)).config;
    ok(tc.business.trade === 'Hair salon' && tc.booking.location_mode === 'business_site' && tc.emergency.life_safety === 'present_danger', 'the owner\'s words kept; where and the 911 mode written');
    // "Use this": one tap, no model call
    await press(page, pendingCard + ' [data-card=confirm]');
    tc = (await tenant(page)).config;
    ok(tc.booking.job_types.includes('Haircut') && tc.booking.slot_minutes === 30 && tc.after_hours.mode === 'book_next_day' && tc.emergency.keywords.length > 0 && (await modelCalls(page)) === 0,
      'Use this: services, 30-minute appointments, booking after hours and urgent words saved in one tap, no model call');
    ok(/Saved\. When are you open\?/.test(await lastText(page)), 'next: the hours');
    // "Change" on the saved starter card: where appointments happen, the owner's choice by a click (no model call)
    await press(page, starterCard + ' [data-card=change]');
    const items = await page.$$eval(chipSel, c => c.map(x => x.textContent));
    ok(items.join('|') === 'Services you book|Where appointments happen|After hours|Lead alerts|Urgent words', 'the saved starter\'s items as choices, a general account\'s words [' + items.join(' | ') + ']');
    await choose(page, 'Where appointments happen');
    const meet = await page.$$eval(chipSel, c => c.map(x => x.textContent));
    ok(/Where do your appointments happen\?/.test(await lastText(page)) && meet.join('|') === 'At my business (most common)|At the customer’s address|By phone: I call the customer|By video call: I send the link',
      'the meeting type question with its four choices [' + meet.join(' | ') + ']');
    await choose(page, 'By phone');
    ok((await tenant(page)).config.booking.location_mode === 'phone' && (await modelCalls(page)) === 0, 'by phone saved from a click, no model call');
    ok(/Saved: by phone\. When are you open\?/.test(await lastText(page)), 'back to the hours [' + (await lastText(page)).slice(0, 80) + ']');
    // urgent words are optional on a general account: the quick reply saves "none" at once
    await press(page, starterCard + ' [data-card=change]');
    await choose(page, 'Urgent words');
    ok(!/emergenc|on-call|technician/i.test(await lastText(page)) && (await page.$$eval('#saQuick .chip', c => c.map(x => x.textContent))).includes('No urgent words'), 'the urgent-words question in a general account\'s words, "No urgent words" offered');
    await quick(page, 'No urgent words');
    const uw = await page.textContent('#saLog section.scard:last-of-type');
    ok((await tenant(page)).config.emergency.keywords.length === 0 && /OK, no urgent words\./.test(await lastText(page)) && /Urgent words/.test(uw) && !/Emergency/.test(uw),
      'saved at once: no urgent words, a general account\'s title [' + uw.replace(/\s+/g, ' ').slice(0, 120) + ']');
    // the hours by a quick reply: saved at once
    await quick(page, 'Mon–Sat 9 to 6');
    tc = (await tenant(page)).config;
    ok(tc.hours.sat.join() === '09:00,18:00' && tc.hours.sun === null && (await modelCalls(page)) === 0, 'the hours quick reply is saved at once, no model call');
    ok((await page.$$eval(chipSel, c => c.map(x => x.textContent))).join('|').includes('Google Calendar'), 'the calendar choices (booking returns)');
    await choose(page, 'No calendar');   // the OAuth return is covered by the home-services journey
    ok((await page.$$eval(chipSel, c => c.map(x => x.textContent))).join('|') === 'Add prices|Add questions & answers|Add a number to ring|Connect other tools', 'the optional extras in a general account\'s words (no service area by phone)');
    await choose(page, 'Add a number to ring');
    ok(!/on-call|emergenc|technician/i.test(await lastText(page)), 'the number-to-ring question has no trade words [' + (await lastText(page)).slice(0, 90) + ']');
    await quick(page, 'No, just take messages');
    ok(/OK, no number to ring\./.test(await lastText(page)) && (await modelCalls(page)) === 0, 'no number to ring: saved at once, a general account\'s words');
    tc = (await tenant(page)).config;
    ok(Array.isArray(tc.emergency.keywords) && tc.emergency.keywords.length === 0 && tc.after_hours.mode === 'book_next_day', 'saved: no urgent words, book after hours');
    const v = runtimeValidates(tc, 'setup-salon-browser');
    ok(v.ok && /^OK /m.test(v.out), 'the runtime accepts the config the chat wrote (python -m sim validate) [' + v.out.trim().slice(0, 160) + ']');
    ok(tc.business.niche === 'general' && tc.booking.location_mode === 'phone' && !(tc.business.service_area_zips || []).length && tc.emergency.life_safety === 'present_danger' && !tc.guard,
      'general, by phone (the owner\'s choice), no ZIP list, present danger, no call rules');
    const steps2 = (await recs(page)).filter(r => r.status === 200).pop().res.progress.steps.map(x => x.title).join('|');
    ok(!/Emergencies/.test(steps2) && /Alerts & urgent calls/.test(steps2), 'the step titles the server sends a general account [' + steps2 + ']');
    contractCheck(ALL, 'general salon');

    // an insurance agency that signed up as home services: the rule before the first question
    await signUp(page, 'dana@shieldins.test', 'Dana Shield', 'Shield Insurance Group', '(312) 555-0102');
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    await sleep(200);
    tc = (await tenant(page)).config;
    ok(tc.business.niche === 'general' && (tc.guard || {}).rules && tc.guard.rules.join() === 'insurance' && tc.booking.location_mode === 'phone',
      'insurance: moved to general, the insurance rule and "by phone" (the suggestion the owner confirms later) written before the first question');
    ok(/By phone: I call the customer/.test(await page.textContent(pendingCard)), 'the insurance starter card: appointments by phone');
    const vi = runtimeValidates(tc, 'setup-insurance-browser');
    ok(vi.ok, 'the runtime accepts it [' + vi.out.trim().slice(0, 120) + ']');
    contractCheck(ALL, 'general insurance');
    ok(errs.length === 0, 'general: no console errors' + (errs.length ? ' [' + errs.slice(0, 3).join(' | ') + ']' : ''));
  } finally { await browser.close(); }
}

// ------------------------------------------------------------------ webkit (wire json): the starter card, typed yes, reload
async function shortRun() {
  const { browser, page, errs, ALL } = await newContext(webkit, 'json');
  try {
    console.log('webkit (wire json): starter card, typed yes, reload');
    await signUp(page, 'ray@brightair.test', 'Ray Diaz', 'Bright Air', '(602) 555-0100');
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    // 2026-11-28 playbooks: "Bright Air" names no kind of business, so the server asks once (no model call)
    ok(/what kind of work do you do\?/i.test(await lastText(page)), 'webkit: the opening question');
    await say(page, 'heating and air conditioning');
    ok(/the way heating and air conditioning businesses usually need/.test(await lastText(page)) && await page.$(pendingCard) !== null && (await modelCalls(page)) === 0,
      'webkit: the answer picks the playbook and shows its starter card, without the model');
    // a short typed "yes" to the starter card is its "Use this" (no model call)
    await say(page, 'yes');
    await page.waitForFunction(() => !document.querySelector('#saLog section.scard[data-status="pending"]'));
    ok((await tenant(page)).config.booking.job_types.length > 1 && (await item(page, 'faq')).status === 'done' && (await modelCalls(page)) === 0, 'webkit: typed yes saved the starter, no model call');
    const before = await page.$$eval('#saLog > li[data-key]', l => l.length);
    await portal(page, 'onboarding');
    await page.waitForFunction(k => document.querySelectorAll('#saLog > li[data-key]').length >= k, before);
    ok((await page.$$eval('#saLog > li[data-key]', l => l.length)) === before && /When is someone usually there to answer\?/.test(await lastText(page)), 'webkit: reload resumes');
    contractCheck(ALL, 'webkit');
    ok(errs.length === 0, 'webkit: no console errors' + (errs.length ? ' [' + errs.slice(0, 3).join(' | ') + ']' : ''));
  } finally { await browser.close(); }
}

try {
  if (!process.env.SA_ONLY_WK) { await journey(); await playbooks(); await generalSignup(); }
  await shortRun();
} catch (e) { failN++; console.log('  FAIL (exception) ' + (e && e.stack || e)); }
server.close();
fs.rmSync(TMP, { recursive: true, force: true });
console.log(`e2e_setup_agent_engine: ${pass} passed, ${failN} failed`);
process.exit(failN ? 1 : 0);
