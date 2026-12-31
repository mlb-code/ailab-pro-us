// E2E for the setup assistant (2026-11-27, docs/setup-agent-design-2026-11-27.md) on the MOCK backend: brand.json is served
// with setup_agent.enabled = true (shipped: off), the conversation is answered by site/start/assets/mock/setup-script.js.
//   chromium: the whole home-services journey at 390 px, the short setup (2026-12-04): greeting that says it is an AI and names
//     "about 3 minutes" -> the starter card saved with one tap ("Use this") -> hours typed plainly are saved at once (a saved
//     card with "Change") -> "Change" + a correction that replaces a card -> "Edit manually" shows the chat's answers in the
//     forms, a form save is noticed by the chat -> the calendar -> the one closing message with the optional extras (area,
//     prices, FAQ, on-call number: cards confirmed by button or a typed "yes") -> Google Calendar OAuth return lands back in the chat ->
//     forwarding: no number yet, then the number arrives (resume) -> carrier instructions with the dial code -> test call ->
//     unverified -> self-confirm -> "testing" -> live (automatic) -> reload resumes the same thread -> after go-live a change
//     by chat; a refused save (failed card + notice + open_form); every failure (assistant_unavailable with retry, two in a
//     row -> form, budget, limit, 429, disabled, server down at first open, offline); keyboard-only; the on-screen keyboard
//     (visualViewport) keeps the composer and the newest message visible; flag off and quote clients keep the checklist;
//     every response is checked against contract v1. Real estate: the pre-filled services card.
//   webkit + firefox: a short journey (card, typed yes, correction, reload) and overflow.
//   overflow: 320/375/390/414/768/1280 in all three engines, no console errors.
// SHOTS_DIR=<dir> saves screenshots of the main states at 390 and 1280 (sa-*.png).
//   node tools/e2e_setup_agent.mjs        (own static server on E2E_PORT)
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, webkit, firefox } from 'playwright';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE = path.resolve(HERE, '../site');
const PORT = +(process.env.E2E_PORT || 8971);
const SHOTS = process.env.SHOTS_DIR || '';
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.png': 'image/png' };
const BRAND = JSON.parse(fs.readFileSync(path.join(SITE, 'assets/brand.json'), 'utf8'));
let brandOn = true;
let appleOn = true;   // brand.json apple_calendar.enabled as served (the Apple Calendar kill switch)
const server = http.createServer((req, rsp) => {
  let p = decodeURIComponent(req.url.split('?')[0].split('#')[0]);
  if (p.endsWith('/')) p += 'index.html';
  if (p === '/assets/brand.json') {
    rsp.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
    // on = the chat; off = the switch off, whatever the shipped brand.json says (it may be switched on)
    rsp.end(JSON.stringify({ ...BRAND, setup_agent: { enabled: brandOn }, apple_calendar: { enabled: appleOn } })); return;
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

// ------------------------------------------------------------------ contract v1 (design section 2.3), checked on every response
const BLOCKS = {
  summary_card: b => typeof b.proposal_id === 'string' && typeof b.topic === 'string' && typeof b.item_key === 'string' && typeof b.title === 'string' &&
    ['pending', 'confirmed', 'superseded', 'failed'].includes(b.status) && Array.isArray(b.fields) && b.fields.every(f => typeof f.key === 'string' && typeof f.label === 'string' && 'value' in f && typeof f.text === 'string') &&
    Array.isArray(b.actions) && b.actions.every(a => ['confirm', 'change'].includes(a.id) && typeof a.label === 'string'),
  choices: b => typeof b.id === 'string' && Array.isArray(b.options) && b.options.length > 0 && b.options.every(o => typeof o.id === 'string' && typeof o.label === 'string'),
  action: b => (b.action === 'connect_calendar' && ['google', 'apple'].includes(b.provider)) ||
    (b.action === 'forwarding_instructions' && typeof b.carrier === 'string' && /^\+1\d{10}$/.test(b.forward_to || '')) ||
    (b.action === 'test_call' && ['ready', 'waiting', 'unverified', 'direct', 'mismatch', 'passed', 'no_number'].includes(b.state)),
  open_form: b => typeof b.item_key === 'string' && typeof b.label === 'string',
  notice: b => ['info', 'ok', 'err'].includes(b.kind) && typeof b.text === 'string',
};
const SCHEMA_FILE = [process.env.SETUP_CONTRACT, path.join(SITE, 'assets/setup_contract.json')].find(f => f && fs.existsSync(f));
const SCHEMA = SCHEMA_FILE ? JSON.parse(fs.readFileSync(SCHEMA_FILE, 'utf8')) : null;
// a small JSON Schema subset (the keywords setup_contract.json uses)
function validate(v, sc, at, errs) {
  if (sc.$ref) sc = sc.$ref.split('/').slice(1).reduce((o, k) => o[k], SCHEMA);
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
function schemaErrors(x, def) { if (!SCHEMA) return []; const e = []; validate(x, SCHEMA.$defs[def], def, e); return e; }
function contractErrors(res) {
  if (SCHEMA) return schemaErrors(res, 'Response');
  const e = [];
  if (!res || res.v !== 1) e.push('v');
  if (typeof res.conversation_id !== 'string') e.push('conversation_id');
  if (!['active', 'complete', 'unavailable'].includes(res.status)) e.push('status');
  if (!Array.isArray(res.messages)) e.push('messages');
  (res.messages || []).forEach((m, i) => {
    if (typeof m.id !== 'string' || typeof m.seq !== 'number' || !['assistant', 'user', 'note'].includes(m.role) || typeof m.text !== 'string' || typeof m.created_at !== 'string' || !Array.isArray(m.blocks)) e.push('message ' + i);
    if (/<[a-z]/i.test(m.text)) e.push('markup in text ' + i);
    (m.blocks || []).forEach((b, j) => { if (!BLOCKS[b.type] || !BLOCKS[b.type](b)) e.push('block ' + i + '.' + j + ' ' + b.type); });
  });
  const p = res.progress;
  if (!p || !Array.isArray(p.steps) || typeof p.done !== 'number' || typeof p.total !== 'number' || !['waiting_number', 'steps_left', 'testing', 'delayed', 'live'].includes(p.go_live)) e.push('progress');
  else if (!p.steps.every(s => typeof s.key === 'string' && typeof s.title === 'string' && typeof s.status === 'string' && typeof s.required === 'boolean')) e.push('progress.steps');
  if (!res.composer || typeof res.composer.enabled !== 'boolean' || !Array.isArray(res.composer.quick_replies)) e.push('composer');
  if (res.fallback !== null && !(res.fallback && ['assistant_unavailable', 'budget', 'limit', 'disabled'].includes(res.fallback.reason))) e.push('fallback');
  if (!res.limits || typeof res.limits.messages_left_today !== 'number') e.push('limits');
  return e;
}

// ------------------------------------------------------------------ page helpers
const RECORD = () => {   // every Backend.setupChat request + response, for the contract check
  const t = setInterval(() => {
    const B = window.Backend;
    if (!B || !B.setupChat || B.__rec) return;
    const f = B.setupChat; B.__rec = 1; clearInterval(t);
    B.setupChat = async (...a) => {
      const rec = { input: a[0], turn: a[1] }; (window.__sa = window.__sa || []).push(rec);
      const keep = () => { try { if (window.__saPush) window.__saPush(JSON.parse(JSON.stringify(rec))); } catch (e) { /* not recorded */ } };
      try { const r = await f(...a); rec.res = r; keep(); return r; } catch (e) { rec.err = e.code || e.message; keep(); throw e; }
    };
  }, 2);
};
async function newContext(browserType, width) {
  const browser = await browserType.launch({ timeout: 60000 });
  const ctx = await browser.newContext({ viewport: { width: width || 390, height: 844 }, timezoneId: 'America/Chicago' });
  await ctx.route(/fonts\.(googleapis|gstatic)\.com/, r => r.fulfill({ status: 200, contentType: 'text/css', body: '' }));
  await ctx.addInitScript(RECORD);
  const ALL = [];   // every setupChat call of this context, across page loads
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
async function signUp(page, email, name, company, phone, niche) {
  await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
  await page.evaluate(() => { window.StartMock.admin.reset(); sessionStorage.clear(); });
  await page.goto(BASE + '/start/?mock=1&r=' + (++nav), { waitUntil: 'load' });
  await page.fill('#email', email); await page.click('#sendBtn'); await page.waitForSelector('#mockCode');
  await page.fill('#code', (await page.textContent('#mockCode')).trim());
  await page.waitForSelector('#profileForm');
  await page.evaluate(async ([n, c, ph, ni]) => { await window.Backend.saveProfile({ full_name: n, company: c, phone: ph, niche: ni || 'home_services' }); }, [name, company, phone, niche]);
  await page.evaluate(() => window.Backend.mockCheckout('FR_PRO', 14));
}
const portal = async (page, tab, q) => { await page.goto(BASE + '/start/?r=' + (++nav) + (q || '') + (tab ? '#' + tab : ''), { waitUntil: 'load' }); await page.waitForSelector('[role=tablist]'); };
const calls = page => page.evaluate(() => (window.__sa || []).map(x => ({ input: x.input, err: x.err || null, res: x.res || null })));
async function idle(page, n0) {   // the turn started after n0 recorded calls has answered and the page is drawn
  await page.waitForFunction(n => (window.__sa || []).length > n && (window.__sa || []).every(x => x.res || x.err) && !document.querySelector('#saTyping') && !document.querySelector('#saLog[data-sync]'), n0, { timeout: 15000 });
  await sleep(120);
}
const count = page => page.evaluate(() => (window.__sa || []).length);
async function say(page, text) {
  const n = await count(page);
  await page.fill('#saText', text); await page.press('#saText', 'Enter');
  await idle(page, n);
}
// after a typed answer next to a waiting card the page reads the cards' live statuses once more (a silent resume); a button
// pressed while that request is in flight is ignored, so wait until no request is running and none was just started
async function quiet(page) {
  for (let i = 0, last = -1; i < 40; i++) {
    const [n, busy] = await page.evaluate(() => [(window.__sa || []).length, (window.__sa || []).some(x => !x.res && !x.err)]);
    if (!busy && n === last) return;
    last = busy ? -1 : n; await sleep(120);
  }
}
async function press(page, sel) {
  await quiet(page);
  const n = await count(page);
  await page.click(sel);
  await idle(page, n);
}
const lastText = page => page.evaluate(() => { const b = [...document.querySelectorAll('#saLog .sa-m--in .bubble--in')].pop(); return b ? b.textContent : ''; });
const pendingCard = '#saLog section.scard[data-status="pending"]';
const db = page => page.evaluate(() => window.StartMock.admin.db());
const item = async (page, key) => (await db(page)).onboarding_items.find(o => o.key === key);
const tenant = async page => (await db(page)).tenants[0];
async function overflowAt(page, widths) {
  const bad = [];
  for (const w of widths) {
    await page.setViewportSize({ width: w, height: w >= 1024 ? 800 : 700 }); await sleep(60);
    const d = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (d > 0) bad.push(w + ':' + d);
  }
  await page.setViewportSize({ width: 390, height: 844 });
  return bad;
}
async function shot(page, name, sel) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  for (const w of [390, 1280]) {
    await page.setViewportSize({ width: w, height: w === 390 ? 844 : 900 }); await sleep(150);
    await page.evaluate(s => {
      document.documentElement.style.scrollBehavior = 'auto';
      const e = s && document.querySelector(s);
      if (e) e.scrollIntoView({ block: 'end' }); else window.scrollTo(0, document.documentElement.scrollHeight);
    }, sel || null);
    await sleep(200);
    await page.screenshot({ path: path.join(SHOTS, `sa-${name}-${w}.png`) });
  }
  await page.setViewportSize({ width: 390, height: 844 });
}

// ------------------------------------------------------------------ chromium: the whole journey
async function journey() {
  const { browser, ctx, page, errs, ALL } = await newContext(chromium, 390);
  try {
    console.log('chromium: home services journey');
    await signUp(page, 'maria@lopezplumbing.test', 'Maria Lopez', 'Lopez Plumbing', '(713) 555-0100');
    await portal(page);
    ok((await page.$$eval('[role=tab]', t => t.map(x => x.textContent))).join() === 'Home,Setup,Requests,Quotes,Billing', 'plan client with the flag on: the tab is "Setup"');
    const home = await page.textContent('#panel');
    ok(/Setup: 0 of 5 steps done/.test(home) && (await page.textContent('#goOnboarding')) === 'Continue setup with the assistant', 'home: "Setup: 0 of 5" and "Continue setup with the assistant"');
    ok((await page.$$eval('.stepper li', l => l.map(x => x.textContent))).slice(1).join() === 'Setup,Final checks,Live', 'home stepper: Setup → Final checks → Live');
    await page.evaluate(() => { window.__sa = []; });
    await page.click('#goOnboarding');
    await page.waitForSelector('#saLog'); await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    await sleep(150);
    ok(await page.$eval('[data-saview="chat"]', b => b.getAttribute('aria-pressed')) === 'true', 'chat is the default view of Setup');
    const greet = await page.$$eval('#saLog .bubble--in', b => b.map(x => x.textContent));
    ok(/Hi Maria/.test(greet[0]) && /setup assistant, an AI/.test(greet[0]) && /Lopez Plumbing at \(713\) 555-0100/.test(greet[0]), 'greeting: first name, says it is an AI, uses what sign-up collected');
    ok(/Anthropic/.test(await page.textContent('#saDisc')) && await page.$('#saDisc a[href="/legal/privacy/"]') !== null, 'disclosure line with the Privacy Policy link');
    ok(await page.$('#saLog .sa-note') !== null, 'the privacy note from the server is shown as a note');
    ok(/About 3 minutes, then call forwarding\./.test(greet[0]) && !/10 minutes/.test(greet.join(' ')), 'greeting: the honest time, call forwarding named apart');
    ok(/Here’s a starter setup with the usual choices\. Use it as it is, or change something\./.test(greet[greet.length - 1]), 'first: the starter card');
    ok(await page.$eval('#saLog', l => l.getAttribute('role') === 'log' && l.getAttribute('aria-live') === 'polite' && l.getAttribute('aria-relevant') === 'additions'), 'log region: role=log, aria-live polite, additions');
    ok(await page.$eval('#saText', t => t.getAttribute('maxlength') === '1000' && t.getAttribute('enterkeyhint') === 'send' && parseFloat(getComputedStyle(t).fontSize) >= 16), 'composer: 1000 chars, enterkeyhint send, 16 px (no iOS zoom)');
    ok(await page.$eval('#saSend', b => b.getBoundingClientRect().width >= 44 && b.getBoundingClientRect().height >= 44), 'send button at least 44×44');
    await shot(page, 'first-open');

    // the starter card: one tap saves the services, after hours, alerts and emergency words
    const signupServices = (await tenant(page)).config.booking.job_types.join();
    ok((await page.$$eval(pendingCard + ' .scard__f dt', l => l.map(x => x.textContent).join('|'))) === 'Services|After hours|Lead alerts by email|Daily summary|Emergency words', 'starter card: the five items [' + await page.$$eval(pendingCard + ' .scard__f dt', l => l.map(x => x.textContent).join('|')) + ']');
    ok((await page.$$eval(pendingCard + ' [data-card]', b => b.map(x => x.textContent).join('|'))) === 'Use this|Change something', 'starter card: "Use this" and "Change something"');
    await shot(page, 'card-pending', pendingCard);
    await press(page, pendingCard + ' [data-card=confirm]');
    let it = await item(page, 'faq'), t = await tenant(page);
    ok(it.data.services.join() === signupServices && it.data.via === 'setup_assistant' && it.status === 'done', 'services saved into the checklist item; the step is done without the optional extras');
    ok(t.config.booking.job_types.join() === signupServices && t.config.after_hours.mode === 'message_only' && t.config.emergency.keywords.length === 4 && t.config.notify.email.join() === 'maria@lopezplumbing.test', 'the starter choices are in the live config (same rules as the form)');
    ok((await item(page, 'alerts')).status === 'done' && (await item(page, 'hours')).status === 'todo', 'alerts done; the hours step waits for the hours');
    ok(await page.$eval('#saLog section.scard', s => s.dataset.status === 'confirmed' && /Saved/.test(s.textContent) && [...s.querySelectorAll('[data-card]')].map(b => b.textContent).join() === 'Change'), 'saved card: "Saved", one quiet "Change"');
    ok(/You: Use this|Use this/.test(await page.$$eval('#saLog .bubble--out', b => b.map(x => x.textContent).join('|'))), 'the owner’s bubble shows the button’s own words');
    ok(await page.evaluate(() => document.activeElement && document.activeElement.id === 'saText'), 'focus returns to the composer after the reply');
    ok(/When is someone usually there to answer/.test(await lastText(page)), 'next: hours');
    ok((await page.$$eval('#saQuick .chip', c => c.map(x => x.textContent.trim()).join('|'))) === 'Mon–Fri 9 to 5|Mon–Fri 8 to 5|Mon–Sat 9 to 6', 'hours quick replies');
    ok(/2 of 5 steps done/.test(await page.textContent('#obCount')), 'header progress: 2 of 5 [' + await page.textContent('#obCount') + ']');

    // hours written plainly: saved at once, no second tap; then "Change" and a correction that replaces a card
    await say(page, 'mon-fri 7 to 6, saturday 8-12');
    ok(await page.$(pendingCard) === null, 'plain hours: nothing to confirm');
    const hoursCard = '#saLog section.scard[data-status="confirmed"]:has(.scard__t:text-matches("Business hours"))';
    ok(/Mon–Fri 7:00 AM–6:00 PM/.test(await page.textContent(hoursCard)) && /Central time/.test(await page.textContent(hoursCard)), 'hours card: read as 7 AM–6 PM, Central time, already saved');
    it = await item(page, 'hours'); t = await tenant(page);
    ok(it.status === 'done' && t.config.hours.fri.join() === '07:00,18:00' && t.config.hours.sat.join() === '08:00,12:00' && t.config.hours.sun === null, 'hours saved at once; the hours step is done');
    ok(/calendar/i.test(await lastText(page)), 'next: calendar');
    await press(page, hoursCard + ' [data-card=change]');
    ok(/Sure\. When is someone usually there to answer/.test(await lastText(page)), '"Change" on the saved card opens the hours again');
    await say(page, 'friday we close at 5');
    ok(/Fri 7:00 AM–5:00 PM/.test(await page.textContent(pendingCard)), 'a correction in words is a card to check');
    ok(await page.evaluate(() => document.activeElement && document.activeElement.dataset.card === 'confirm'), 'focus goes to the card’s first button when a card arrives');
    await say(page, 'yes but friday we close at 4');
    const cardsNow = await page.$$eval('#saLog section.scard', s => s.map(x => x.dataset.status));
    ok(cardsNow.slice(-2).join() === 'superseded,pending', '"yes but …" is a correction: the old card is replaced, a new one is pending (' + cardsNow.join() + ')');
    ok(/Fri 7:00 AM–4:00 PM/.test(await page.textContent(pendingCard)) && /Replaced/.test(await page.$$eval('#saLog section.scard', s => s[s.length - 2].textContent)), 'corrected card shows Friday until 4; the old one says Replaced');
    await shot(page, 'correction', pendingCard);
    await press(page, pendingCard + ' [data-card=confirm]');
    t = await tenant(page);
    ok(t.config.hours.fri.join() === '07:00,16:00' && t.config.hours.sat.join() === '08:00,12:00' && t.config.hours.sun === null, 'corrected hours saved');
    ok(/3 of 5 steps done/.test(await page.textContent('#obCount')), 'header progress: 3 of 5 [' + await page.textContent('#obCount') + ']');
    ok(/calendar/i.test(await lastText(page)), 'next: calendar');

    // "Edit manually": the forms show the chat's answers; a form save is noticed by the chat
    await page.click('#saManual');
    await page.waitForSelector('.obsteps');
    ok(await page.$eval('[data-saview="manual"]', b => b.getAttribute('aria-pressed')) === 'true', '"Edit manually" opens the checklist');
    ok(await page.$('.vslot') === null, 'no video slots in the manual view');
    ok(/Prefer to chat\?/.test(await page.textContent('#obCount')), 'help line: "Prefer to chat? Switch to the setup assistant."');
    ok(await page.$eval('#ob-calendar', d => d.open), 'the form opens at the current step (calendar)');
    await page.evaluate(() => { document.querySelector('#ob-hours').open = true; document.querySelector('#ob-faq').open = true; });
    const shown = [await page.$eval('#obh_fri_c', i => i.value), await page.$eval('#ob_services', i => i.value), await page.$eval('#ob_kw', i => i.value)];
    ok(shown[0] === '16:00' && shown[1].split(/,\s*|\n/).join() === signupServices && /flooding/.test(shown[2]) && /burst pipe/.test(shown[2]), 'the forms show what the chat saved (hours, services, emergency words) ' + JSON.stringify(shown));
    await shot(page, 'manual-view', '#ob-hours');
    await page.fill('#obh_sat_c', '13:00');
    await page.click('[data-save="hours"]'); await page.waitForTimeout(400);
    t = await tenant(page);
    ok(t.config.hours.sat.join() === '08:00,13:00', 'a manual save goes into the config');
    const n1 = await count(page);
    await page.click('[data-saview="chat"]');
    await idle(page, n1);
    const ev = (await calls(page)).slice(n1);
    ok(ev.some(c => c.input.type === 'event' && c.input.event === 'forms_saved'), 'back to chat sends event forms_saved');
    ok(/I see you updated your business hours in the form/.test(await page.$$eval('#saLog .bubble--in', b => b.map(x => x.textContent).join(' | '))), 'the chat says it saw the manual change');

    // calendar: Apple Calendar (iCloud) is a form inside the card, never a chat answer
    ok((await page.$$eval('#saLog .sa-chips.sa-live .chip', c => c.map(x => x.textContent.trim()))).join('|') === 'Google Calendar|Apple Calendar (iCloud)|No calendar: take messages only', 'calendar choices: Google, Apple, messages only (no Calendly)');
    // a pasted app-specific password never leaves the browser: not sent, not shown, not stored
    const PASTED = 'wxyz-abcd-efgh-ijkl', nPw = await count(page);
    await page.fill('#saText', 'my apple password is ' + PASTED); await page.press('#saText', 'Enter'); await page.waitForTimeout(300);
    ok(await count(page) === nPw, 'a message shaped like an app-specific password is not sent to the server');
    ok(/That looked like an app-specific password, so your message was not sent and nothing was saved/.test(await page.$$eval('#saLog .sa-note', n => n.map(x => x.textContent).join('|'))), 'the chat says why, and points to the form');
    const afterPaste = await page.evaluate(() => document.documentElement.outerHTML + JSON.stringify(Object.assign({}, sessionStorage)) + JSON.stringify(Object.assign({}, localStorage)) + JSON.stringify(window.__sa || []));
    ok(!afterPaste.includes(PASTED) && await page.$eval('#saText', t => t.value === ''), 'the pasted password is nowhere: page, storage, requests');
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(2)');   // Apple Calendar (iCloud)
    ok(/connects with a short form, not in this chat/.test(await lastText(page)) && /don’t type that password here/.test(await lastText(page)), 'Apple: the assistant points to the form and asks not to type the password');
    ok(await page.$('#saLog [data-appleform]') !== null && await page.$('#saLog [data-calconnect]') === null, 'Apple: an "Open the Apple Calendar form" card');
    await shot(page, 'apple-card', '#saLog .acard--connect_calendar');
    await page.click('#saLog .sa-live [data-appleform]');
    await page.waitForSelector('#saLog .sa-applecal [data-applecal="pw"]');
    ok(await page.$eval('#saLog [data-appleform]', b => b.getAttribute('aria-expanded')) === 'true' && /app-specific password/.test(await page.textContent('#saLog .sa-applecal')) && /We use it only for your calendar/.test(await page.textContent('#saLog .sa-applecal')), 'Apple: the form opens inside the card with the how-to and the honest note');
    const nA = await count(page);
    await page.fill('#saLog .sa-applecal [data-applecal="id"]', 'owner@icloud.com');
    await page.fill('#saLog .sa-applecal [data-applecal="pw"]', 'NotAnAppPassword1');
    await page.click('#saLog .sa-applecal [data-applecal="connect"]'); await page.waitForTimeout(200);
    ok(/That isn’t an app-specific password/.test(await page.textContent('#saLog .sa-applecal')) && await count(page) === nA, 'Apple: a wrong-shaped password is refused in the form; the chat is not involved');
    await shot(page, 'apple-form', '#saLog .acard--connect_calendar');
    await page.fill('#saLog .sa-applecal [data-applecal="pw"]', 'qwer-tyui-opas-dfgh');
    await page.click('#saLog .sa-applecal [data-applecal="connect"]');
    await page.waitForFunction(() => { const l = document.querySelector('#saLog'); return !!l && /Apple Calendar connected\./.test(l.textContent) && !document.querySelector('#saTyping') && !l.dataset.sync; });
    it = await item(page, 'calendar'); t = await tenant(page);
    ok(it.status === 'done' && it.data.provider === 'apple' && it.data.apple_account === 'o…@icloud.com' && t.config.booking.provider === 'apple' && t.config.booking.enabled === true, 'Apple: step done, the config books into Apple Calendar');
    const sentA = (await calls(page)).slice(nA);
    ok(sentA.length === 1 && sentA[0].input.type === 'event' && sentA[0].input.event === 'calendar_returned', 'Apple: the chat only heard "the calendar step changed"');
    const allA = await page.evaluate(() => JSON.stringify(window.__sa || []) + document.querySelector('#saLog').outerHTML + JSON.stringify(Object.assign({}, sessionStorage)) + JSON.stringify(window.StartMock.admin.db()));
    ok(!allA.includes('qwer-tyui') && !allA.includes('qwertyuiopasdfgh') && !allA.includes('owner@icloud.com'), 'Apple: the sign-in is in no chat request, no chat bubble, no storage');
    // the one closing message: everything needed is done; the optional extras, then call forwarding
    ok(/Apple Calendar connected\. Your receptionist has the basics\. It has no prepared answers yet, so when a caller asks a question it takes a message\. Add questions & answers below/.test(await lastText(page)) && /Is that the number your customers call/.test(await lastText(page)), 'after the calendar: the closing message, then call forwarding [' + await lastText(page) + ']');
    const extras = () => page.$$eval('#saLog .sa-chips.sa-live .chip', c => c.map(x => x.textContent.trim()).join('|'));
    ok(await extras() === 'Add your service area|Add prices|Add questions & answers|Add an on-call number|Connect other tools', 'the optional extras [' + await extras() + ']');
    ok(/4 of 5 steps done/.test(await page.textContent('#obCount')), 'every required step but call forwarding is done: 4 of 5 [' + await page.textContent('#obCount') + ']');
    await shot(page, 'extras', '#saLog .sa-chips.sa-live');
    ok(/^Add your service area so the receptionist knows where you work\. Until then it takes calls from anywhere\. This never holds up going live\./.test(await page.textContent('#saHead #areaReminder')),
      'no service area yet: the reminder above the chat (an optional extra, never a step)');
    await page.click('#areaReminderGo');
    ok(await page.waitForFunction(() => { const f = document.querySelector('#ob-faq'); return f && f.open && document.activeElement && document.activeElement.id === 'ob_area'; }, null, { timeout: 5000 }).then(() => true, () => false),
      '"Add it now" in the chat view: the form with the area field, focused');
    await page.click('#saHead [data-saview="chat"]');
    await page.waitForFunction(() => document.querySelector('#saLog .sa-chips.sa-live'), null, { timeout: 5000 });
    ok(await extras() === 'Add your service area|Add prices|Add questions & answers|Add an on-call number|Connect other tools', 'back to the chat: the extras are still there');
    // area: typed "yes" confirms the card just shown
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(1)');
    ok(/Where do you work/.test(await lastText(page)), 'extra: area');
    await say(page, 'Houston, Bellaire, 77005, 77401');
    ok(/77005/.test(await page.textContent(pendingCard)) && /Bellaire/.test(await page.textContent(pendingCard)), 'area card: places and ZIPs');
    await say(page, 'yes');
    t = await tenant(page);
    ok(t.config.business.service_area_zips.join() === '77005,77401' && t.config.business.service_area_places.join() === 'Houston,Bellaire', 'typed "yes" right after the card saves it');
    ok(await page.waitForFunction(() => !document.querySelector('#areaReminder'), null, { timeout: 5000 }).then(() => true, () => false), 'service area saved: the reminder is gone');
    ok(/Saved\. Want to add anything else\?/.test(await lastText(page)) && await extras() === 'Add prices|Add questions & answers|Add an on-call number|Connect other tools', 'the remaining extras are offered again [' + await extras() + ']');
    // prices, FAQ
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(1)');
    await say(page, 'service call is 89, drain cleaning 150. nothing else');
    ok(/Service call: \$89/.test(await page.textContent(pendingCard)) && /Drain cleaning: \$150/.test(await page.textContent(pendingCard)), 'prices card');
    await say(page, 'yes');
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(1)');
    await say(page, 'Do you work weekends? Yes, Saturday mornings. Are you licensed? Yes, Texas license M-12345.');
    ok((await page.$$eval(pendingCard + ' .sa-faq li', l => l.length)) === 2, 'FAQ card: 2 pairs');
    await say(page, 'ok');
    it = await item(page, 'faq'); t = await tenant(page);
    ok(it.status === 'done' && t.config.pricing.mode === 'listed' && t.config.pricing.items.length === 2 && t.config.faq.length === 2, 'prices and FAQ in the live config');
    // the on-call number: saved at once
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(1)');
    ok(/phone number we should ring/.test(await lastText(page)), 'extra: the on-call number');
    await say(page, '713 555 0177');
    t = await tenant(page);
    ok(t.config.handoff.number === '+17135550177' && await page.$(pendingCard) === null && await extras() === 'Connect other tools', 'on-call number saved at once; one extra left [' + await extras() + ']');
    await say(page, 'I want to change my calendar');
    ok(/Which do you use\?/.test(await lastText(page)), 'the calendar question again');

    // calendar: Google OAuth round trip lands back in the chat
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(1)');   // Google Calendar
    ok(await page.$('#saLog [data-calconnect="google"]') !== null, 'connect Google Calendar action card');
    await shot(page, 'calendar-action', '#saLog .acard--connect_calendar');
    await Promise.all([page.waitForURL(/#onboarding/), page.click('#saLog [data-calconnect="google"]')]);
    await page.waitForSelector('#saLog');
    await page.waitForFunction(() => { const l = document.querySelector('#saLog'); return !!l && /Google Calendar connected\./.test(l.textContent) && !document.querySelector('#saTyping') && !l.dataset.sync; });
    await sleep(200);
    it = await item(page, 'calendar');
    ok(it.status === 'done' && it.data.provider === 'google', 'calendar step done after the OAuth return');
    ok(/Back from the calendar sign-in\./.test(await page.$$eval('#saLog .sa-note', n => n.map(x => x.textContent).join('|'))), 'the event shows as a note in the chat');
    ok((await calls(page)).some(c => c.input.type === 'event' && c.input.event === 'calendar_returned'), 'event calendar_returned sent');
    it = await item(page, 'tools');
    ok(it.status !== 'done' && !/other tools/i.test(await lastText(page)), 'other tools: optional, never asked, the step stays open in the checklist');
    ok(await page.$('#saLog .sa-chips.sa-live') === null, 'the extras were offered; they are not offered again');

    // call forwarding: ONE card = the checklist's forwarding step (forwarding.js), and no question about the phone company in
    // the chat. The number isn't ready yet -> said plainly; it arrives -> resume shows the card
    ok(/Is that the number your customers call/.test(await lastText(page)), 'business number confirmation question');
    await press(page, '#saQuick .chip:nth-child(1)');   // Yes (a quick reply)
    ok(await page.$('#saLog .acard--test_call') !== null && /being set up/.test(await page.textContent('#saLog .acard--test_call')), 'no number yet: the card says the number is coming');
    ok((await page.evaluate(() => window.StartMock.admin.db().provisioning_jobs.find(j => j.kind === 'number').status)) === 'pending',
      'the number on demand: reaching call forwarding asked for it, so "being set up" is true');
    ok(await page.$('#saLog .sa-chips.sa-live') === null && !/provider/i.test(await lastText(page)), 'no phone-company question in the chat');
    await page.evaluate(() => window.StartMock.admin.runtimeTick());   // the number job runs (the kick); the page is NOT reloaded
    t = await tenant(page);
    const self = await page.waitForFunction(() => document.querySelector('#saLog #fw [data-fw-car]'), { timeout: 8000 }).then(() => true).catch(() => false);
    ok(self, 'the number arrives while the chat is open: the forwarding card opens by itself (no reload)');
    ok(/your receptionist[’']s number is ready/i.test(await page.textContent('#saLog')), 'and the assistant says so');
    await sleep(200);
    const digits = t.twilio_number.slice(2);
    ok(/Who do you pay for this phone line\?/.test(await page.textContent('#saLog #fw')), 'the card asks who the line is with, in plain words');
    await page.click('#saLog #fw [data-fw-car="verizon"]'); await sleep(150);
    await press(page, '#saLog #fw [data-fw-mode="missed"]');
    await page.waitForSelector('#saLog #fw_code');
    ok((await page.textContent('#saLog #fw_code')) === '*71' + digits, 'Verizon code with the receptionist number inside (config/carriers.json)');
    ok(await page.$('#saLog #fw_code_copy') !== null && await page.$('#saLog .acard [data-help]') !== null, 'Copy beside the dial button, and "Need help with this step?" in the card');
    ok((await page.$$('#saLog #fw')).length === 1, 'one forwarding card on screen');
    await shot(page, 'forwarding', '#saLog .acard--test_call');
    // "Check it now" with no check number yet (dry mode) -> the manual test -> a call without carrier data -> the owner's word
    await page.evaluate(() => window.StartMock.admin.probe('manual'));
    await page.click('#saLog #ob_test');
    await page.waitForFunction(() => /Test it yourself: from another phone/.test(document.querySelector('#saLog #fw').textContent));
    it = await item(page, 'forward_calls');
    ok(!!it.data.test_started_at && it.data.check_attempts === 1, '"Check it now" goes through the server (the check call, or the manual test window)');
    const n2 = await count(page);
    await page.evaluate(tid => window.StartMock.admin.simulateCall(tid, { forwardedFrom: null }), t.id);
    await page.waitForSelector('#saLog #ob_fwdconfirm', { timeout: 8000 });
    ok((await calls(page)).slice(n2).some(c => c.input.type === 'event' && c.input.event === 'test_changed'), 'the card reports test_changed');
    await shot(page, 'test-unverified', '#saLog #ob_fwdconfirm');
    await press(page, '#saLog #ob_fwdconfirm');
    it = await item(page, 'forward_calls');
    ok(it.status === 'done' && it.data.verified === 'self_confirmed', 'the owner’s word uses confirm_forwarding_test');
    await page.waitForFunction(() => /All required steps are done/.test(document.querySelector('#saLog') ? document.querySelector('#saLog').textContent : ''));
    await sleep(300);
    ok(/It isn’t confirmed yet/.test(await page.textContent('#saLog')) && !/Forwarding works/.test(await page.textContent('#saLog')), 'the chat says it is not confirmed yet, never "works"');
    const cl = (await db(page)).clients[0];
    ok(cl.status === 'testing', 'client in testing (automatic go-live checks)');
    ok(await page.$('#saDone') !== null && /You’re all set/.test(await page.textContent('#saDone')), '"You’re all set" with every step');
    ok((await page.$$eval('[role=tab]', t2 => t2.map(x => x.textContent))).includes('My receptionist'), 'tabs updated (My receptionist) without a reload');
    await shot(page, 'complete', '#saDone');
    // automatic go-live -> the chat notices
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    await page.waitForFunction(() => /You’re live\. Calls forwarded/.test(document.querySelector('#saLog') ? document.querySelector('#saLog').textContent : ''), null, { timeout: 15000 });
    ok((await db(page)).clients[0].status === 'live', 'live');
    await sleep(300);
    ok(/You’re live/.test(await page.textContent('#saDone')), 'finished card: You’re live');
    await shot(page, 'live', '#saLog > li:last-child');

    // reload resumes the same thread
    const before = await page.$$eval('#saLog > li[data-key]', l => l.length);
    await portal(page, 'onboarding');
    await page.waitForFunction(n => document.querySelectorAll('#saLog > li[data-key]').length >= n, before);
    ok((await page.$$eval('#saLog > li[data-key]', l => l.length)) === before, 'reload: the same thread (' + before + ' messages)');
    // another "device": a new browser context with the same mock db
    const dbNow = await db(page), ss2 = await page.evaluate(() => localStorage.getItem('aplp_mock_session_v1'));
    const ctx2 = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    await ctx2.route(/fonts\.(googleapis|gstatic)\.com/, r => r.fulfill({ status: 200, contentType: 'text/css', body: '' }));
    await ctx2.addInitScript(([d, s]) => { if (!sessionStorage.getItem('x')) { localStorage.setItem('aplp_mock_db_v1', JSON.stringify(d)); localStorage.setItem('aplp_mock_session_v1', s); sessionStorage.setItem('x', '1'); } }, [dbNow, ss2]);
    const p2 = await ctx2.newPage();
    await p2.goto(BASE + '/start/?mock=1#onboarding', { waitUntil: 'load' });
    await p2.waitForFunction(n => document.querySelectorAll('#saLog > li[data-key]').length >= n, before);
    ok((await p2.$$eval('#saLog > li[data-key]', l => l.length)) === before, 'another device resumes the same conversation');
    await ctx2.close();

    // after go-live: a change by chat
    await say(page, 'change my hours');
    ok(/let’s update that/.test(await lastText(page)), 'after go-live the chat takes changes');
    await say(page, 'mon-fri 8-5');
    // a change to saved hours is a card to check (only a first answer is saved at once: "saturday 8 to noon" may be a change)
    ok(/Mon–Fri 8:00 AM–5:00 PM/.test(await page.textContent(pendingCard)), 'a change to saved hours: a card to check');
    await press(page, pendingCard + ' [data-card=confirm]');
    t = await tenant(page);
    ok(t.config.hours.mon.join() === '08:00,17:00' && t.config.hours.sat === null, 'hours changed by chat after go-live');
    // alerts changed by chat: the three questions again, one card
    await say(page, 'change my alerts');
    ok(/maria@lopezplumbing\.test/.test(await lastText(page)), 'alerts question shows the sign-up email');
    await page.click('#saQuick .chip');   // "Just email"
    await page.waitForFunction(() => /phone number we should ring/.test([...document.querySelectorAll('#saLog .bubble--in')].pop().textContent));
    await say(page, '713 555 0188');
    await say(page, 'use those plus no hot water');
    const al = await page.textContent(pendingCard);
    ok(/\(713\) 555-0188/.test(al) && /no hot water/.test(al) && /7:00 PM/.test(al), 'alerts card: on-call, words (suggestion + own), daily summary 7 PM');
    await press(page, pendingCard + ' [data-card=confirm]');
    it = await item(page, 'alerts'); t = await tenant(page);
    ok(it.status === 'done' && t.config.handoff.number === '+17135550188' && t.config.emergency.keywords.includes('no hot water'), 'alerts changed: on-call + emergency words in the config');

    // a save the server refuses: failed card + the forms' wording + open_form
    await say(page, 'change my services');
    await say(page, 'Drain cleaning, Leak repair');
    // the stored proposal no longer passes the database rules (as if a rule changed between the card and the confirm)
    await page.evaluate(() => { const x = window.StartMock.admin.db(); const p = x.setup_proposals.filter(o => o.status === 'pending').pop(); p.data.faq = [{ q: '', a: 'no question' }]; localStorage.setItem('aplp_mock_db_v1', JSON.stringify(x)); });
    await press(page, pendingCard + ' [data-card=confirm]');
    ok(await page.$('#saLog section.scard[data-status="failed"]') !== null && /Not saved/.test(await page.textContent('#saLog section.scard[data-status="failed"]')), 'refused save: the card says Not saved');
    ok(/FAQ #1 question \(max 300 characters\) wasn’t accepted/.test(await page.textContent('#saLog')) && await page.$('#saLog .sa-openform[data-openform="faq"]') !== null, 'the error in plain words + a button to the form');
    await shot(page, 'failed-save', '#saLog .sa-openform');
    await page.click('#saLog .sa-openform[data-openform="faq"]');
    await page.waitForSelector('#ob-faq[open]');
    ok(true, 'open_form opens the FAQ step');
    await page.click('[data-saview="chat"]'); await page.waitForSelector('#saLog');

    // keyboard only: tab to a card button and confirm with Enter
    await page.focus('#saText'); await page.keyboard.type('change my services'); let n3 = await count(page); await page.keyboard.press('Enter'); await idle(page, n3);
    await page.keyboard.type('Drain cleaning, Leak repair, Toilet repair'); n3 = await count(page); await page.keyboard.press('Enter'); await idle(page, n3);
    ok(await page.evaluate(() => document.activeElement && document.activeElement.dataset.card === 'confirm'), 'keyboard: focus lands on "Looks right"');
    ok(await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle !== 'none'), 'visible focus ring on the card button');
    n3 = await count(page); await page.keyboard.press('Enter'); await idle(page, n3);
    ok((await tenant(page)).config.booking.job_types.join() === 'Drain cleaning,Leak repair,Toilet repair', 'keyboard-only confirm saved');

    // the 1,000-character limit with a counter near it
    await page.fill('#saText', 'x'.repeat(950));
    ok(/50 characters left/.test(await page.textContent('#saHint')) && await page.$eval('#saText', t => t.maxLength === 1000), '1,000-character limit with a counter near it');
    await page.fill('#saText', '');
    // the on-screen keyboard: a fake visualViewport 300 px shorter keeps the composer and the newest message visible
    await page.setViewportSize({ width: 375, height: 700 });
    await page.evaluate(() => {
      const vv = window.visualViewport, H = window.innerHeight - 300;
      Object.defineProperty(vv, 'height', { configurable: true, get: () => H });
      vv.dispatchEvent(new Event('resize'));
      document.querySelector('#saText').focus();
    });
    await sleep(500);
    const kb = await page.evaluate(() => {
      const c = document.querySelector('#saComposer').getBoundingClientRect(), H = window.visualViewport.height;
      const last = [...document.querySelectorAll('#saLog > li')].pop().getBoundingClientRect();
      return { cb: c.bottom, ct: c.top, H, lb: last.bottom, lt: last.top, kb: getComputedStyle(document.documentElement).getPropertyValue('--sa-kb'), y: scrollY, sh: document.documentElement.scrollHeight, ih: innerHeight, pad: document.querySelector('.sa-kbpad').offsetHeight, act: document.activeElement.id, dis: document.querySelector('#saText').disabled };
    });
    ok(kb.cb <= kb.H + 2 && kb.ct > 0, 'keyboard open: the composer sits above the keyboard (' + JSON.stringify(kb) + ')');
    ok(kb.lb <= kb.ct + 4 && kb.lb > 0, 'keyboard open: the newest message stays in view above the composer (' + JSON.stringify(kb) + ')');
    await page.evaluate(() => { delete window.visualViewport.height; window.visualViewport.dispatchEvent(new Event('resize')); });
    await page.setViewportSize({ width: 390, height: 844 });

    // contract: every response so far
    const all = ALL.map(c => ({ input: c.input, turn: c.turn, res: c.res || null, err: c.err || null }));
    const bad = all.filter(c => c.res).map(c => contractErrors(c.res)).filter(e => e.length);
    ok(all.filter(c => c.res).length > 25 && !bad.length, 'every response matches contract v1 (' + all.filter(c => c.res).length + ' responses; ' + JSON.stringify(bad.slice(0, 2)) + ')');
    const breq = all.map(c => schemaErrors({ v: 1, client_turn_id: c.turn, input: c.input }, 'Request')).filter(e => e.length);
    ok(!breq.length, 'every request matches the contract (' + JSON.stringify(breq.slice(0, 2)) + ')');
    const types = new Set(); all.forEach(c => ((c.res || {}).messages || []).forEach(m => (m.blocks || []).forEach(b => types.add(b.type + (b.action ? ':' + b.action : '')))));
    ok(['summary_card', 'choices', 'action:connect_calendar', 'action:test_call', 'notice', 'open_form'].every(x => types.has(x)), 'every block type was rendered (' + [...types].join(', ') + ')');
    const ids = all.filter(c => c.input.type !== 'resume').map(c => c.turn);
    ok(ids.every(x => typeof x === 'string' && x.length >= 16) && new Set(ids).size === ids.length, 'each turn has its own client_turn_id');

    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, 'no horizontal scroll on the finished chat');
    errs.forEach(e => ok(false, 'console: ' + e));
  } finally { await browser.close(); }
}

// ------------------------------------------------------------------ chromium: failures, offline, flag off, quote clients, real estate
async function failures() {
  const { browser, page, ctx, errs } = await newContext(chromium, 390);
  try {
    console.log('chromium: failures');
    await signUp(page, 'sam@fail.test', 'Sam Reed', 'Reed Electric', '(512) 555-0100');
    // the server is down at the first open: the forms, with a way back
    await portal(page, 'onboarding', '&mock_setup_fail=server_error');
    await page.waitForSelector('.obsteps');
    ok(/isn’t available right now/.test(await page.textContent('#saHead')) && await page.$('#saRetryChat') !== null, 'first open fails: the checklist opens with a notice and "Try the chat again"');
    await shot(page, 'unreachable', '#saHead');
    await page.evaluate(() => window.StartMock.admin.setupFail(''));
    await page.click('#saRetryChat');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    ok(true, '"Try the chat again" opens the chat');
    // assistant_unavailable once: "Try again" resends the same client_turn_id
    await page.evaluate(() => window.StartMock.admin.setupFail('assistant_unavailable', 1));
    await say(page, 'Panel upgrades, EV chargers');
    ok(await page.$('#saBanner .sa-banner') !== null && /didn’t get that through/.test(await page.textContent('#saBanner')), 'model failure: "Sorry, I didn’t get that through" banner');
    ok(/Not sent/.test(await page.textContent('#saLog .sa-fail')) && await page.$('#saBanner [data-saretry]') !== null && await page.$('#saBanner [data-openform]') !== null, 'the message is marked Not sent; the banner has Try again and the form');
    await shot(page, 'unavailable', '#saComposer');
    const failedTurn = (await calls(page)).pop().turn;
    await press(page, '#saBanner [data-saretry]');
    const retried = (await calls(page)).pop();
    ok(retried.turn === failedTurn && retried.res && retried.res.status === 'active', 'retry resends the same client_turn_id and gets the answer');
    ok(await page.$(pendingCard) !== null && await page.$('#saLog .sa-fail') === null, 'after the retry: the card, no failure marks');
    ok((await db(page)).setup_messages.filter(m => m.role === 'user').length === 1, 'no duplicate user message on the server');
    // a failed message survives a reload: the server marks it unanswered, "Try again" resends the same client_turn_id
    await page.evaluate(() => window.StartMock.admin.setupFail('assistant_unavailable', 1));
    await say(page, 'Austin, Round Rock');
    const lost = (await calls(page)).pop().turn;
    await portal(page, 'onboarding');
    await page.waitForSelector('#saLog .sa-fail [data-saretry]');
    ok(true, 'after a reload the unanswered message shows "Try again"');
    await press(page, '#saLog .sa-fail [data-saretry]');
    const again = (await calls(page)).pop();
    ok(again.turn === lost && again.res && again.res.status === 'active' && await page.$('#saLog .sa-fail') === null, 'the retry after the reload uses the same client_turn_id');
    await say(page, 'Panel upgrades, EV chargers');
    // two failures in a row -> the form for this step
    await page.evaluate(() => window.StartMock.admin.setupFail('assistant_unavailable', 2));
    await say(page, 'yes');
    await press(page, '#saBanner [data-saretry]');
    await page.waitForSelector('.obsteps');
    ok(/can’t answer right now/.test(await page.textContent('#saHead')) && await page.$eval('#ob-faq', d => d.open), 'two failures in a row: the form opens at the current step');
    await page.evaluate(() => window.StartMock.admin.setupFail(''));
    await page.click('#saRetryChat'); await page.waitForSelector('#saLog'); await sleep(400);
    // budget: typing off with the forms offered; the card buttons keep working (they never call the model)
    await page.evaluate(() => window.StartMock.admin.setupFail('budget'));
    let n = await count(page); await page.fill('#saText', 'yes'); await page.press('#saText', 'Enter'); await idle(page, n);
    ok(/taking a break\. Your answers are saved; finish in the form\./.test(await page.textContent('#saBanner')) && await page.$eval('#saSend', b => b.disabled) && await page.$eval('#saText', t => t.disabled), 'budget: "taking a break", typing off');
    ok(await page.$('#saBanner [data-openform]') !== null && await page.$(pendingCard + ' [data-card=confirm]') !== null && !(await page.$eval(pendingCard + ' [data-card=confirm]', b => b.disabled)), 'budget: the form offered, the card buttons still enabled');
    await shot(page, 'budget', '#saComposer');
    await press(page, pendingCard + ' [data-card=confirm]');
    ok((await item(page, 'faq')).data.services.join() === 'Panel upgrades,EV chargers', 'budget: "Looks right" still saves');
    // limit (fallback) and 429
    await page.evaluate(() => window.StartMock.admin.setupFail('limit'));
    n = await count(page); await page.fill('#saText', 'Austin'); await page.press('#saText', 'Enter'); await idle(page, n);
    ok(/You’ve sent a lot of messages; the form is right here/.test(await page.textContent('#saBanner')) && await page.$eval('#saSend', b => b.disabled) && await page.$('#saBanner [data-openform]') !== null, 'limit: typing off, the form is right here');
    await page.evaluate(() => window.StartMock.admin.setupFail('rate_limited'));
    await portal(page, 'onboarding'); await page.waitForSelector('#saLog'); await sleep(300);
    n = await count(page); await page.fill('#saText', 'yes'); await page.press('#saText', 'Enter'); await idle(page, n);
    ok(/You’ve sent a lot of messages/.test(await page.textContent('#saBanner')) && await page.$eval('#saSend', b => b.disabled), '429: the message, the form button, sending paused');
    await page.evaluate(() => window.StartMock.admin.setupFail(''));
    // offline
    await portal(page, 'onboarding'); await page.waitForSelector('#saLog'); await sleep(300);
    await ctx.setOffline(true);
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));
    await sleep(200);
    ok(/You’re offline\. Your answers are saved\./.test(await page.textContent('#saComposer')) && await page.$eval('#saSend', b => b.disabled), 'offline: composer disabled with "Your answers are saved"');
    await shot(page, 'offline', '#saComposer');
    n = await count(page);
    await ctx.setOffline(false);
    await sleep(100);
    if (await count(page) === n) await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await idle(page, n);
    ok((await calls(page)).pop().input.event === 'back_online' && !(await page.$eval('#saSend', b => b.disabled)), 'back online: event back_online, composer enabled');
    // the typing indicator
    await page.evaluate(() => sessionStorage.setItem('start_mock_setup_delay', '2500'));
    await page.fill('#saText', 'yes'); await page.press('#saText', 'Enter');
    await page.waitForSelector('#saTyping');
    ok(/Setup assistant is thinking…/.test(await page.textContent('#saTyping')) && await page.$eval('#saText', t => t.readOnly) && await page.$eval('#saSend', b => b.disabled), 'waiting: typing bubble, composer locked (never a frozen screen)');
    await shot(page, 'typing', '#saTyping');
    await page.waitForFunction(() => !document.querySelector('#saTyping'), null, { timeout: 10000 });
    await page.evaluate(() => sessionStorage.removeItem('start_mock_setup_delay'));
    // disabled (server kill switch): today's checklist
    await page.evaluate(() => window.StartMock.admin.setupFail('disabled'));
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelector('.obsteps') && document.querySelector('#tab-onboarding').textContent === 'Setup checklist');
    ok(await page.$('#saLog') === null && /Your setup checklist/.test(await page.textContent('#panel')), 'server switch off: exactly today’s checklist');
    await page.evaluate(() => window.StartMock.admin.setupFail(''));
    errs.filter(e => !/Failed to load resource/.test(e)).forEach(e => ok(false, 'console: ' + e));

    // flag off: no chat, no network call
    console.log('chromium: flag off, quote client, real estate');
    brandOn = false;
    await page.evaluate(() => { window.__sa = []; });
    await portal(page, 'onboarding');
    await page.waitForSelector('.obsteps');
    ok(await page.$('#saLog') === null && (await page.textContent('#tab-onboarding')) === 'Setup checklist' && (await calls(page)).length === 0, 'flag off: the checklist as before, no setup-agent call');
    ok(await page.$('.vslot[data-video="onb-welcome"]') !== null, 'flag off: unchanged markup (video slots stay)');
    await portal(page);
    ok(/Setup checklist: \d of 5 steps done/.test(await page.textContent('#panel')), 'flag off: home copy unchanged');
    // Apple Calendar kill switch (brand.json apple_calendar.enabled): on = Google, Apple, messages only; off = no Apple anywhere in the step
    const calStep = async () => { await portal(page, 'onboarding'); await page.waitForSelector('.obsteps');
      await page.evaluate(() => { const d = document.querySelector('#ob-calendar'); if (d && !d.open) d.querySelector('summary').click(); });
      await page.waitForSelector('input[name=ob_prov]');
      return { provs: await page.$$eval('input[name=ob_prov]', i => i.map(x => x.value).join()), text: await page.$eval('#ob-calendar', e => e.innerText), form: await page.$('#ob_cal_apple') !== null }; };
    let cs = await calStep();
    ok(cs.provs === 'google,apple,none' && /Google Calendar or Apple Calendar \(iCloud\)/.test(cs.text) && cs.form, 'apple switch on: the calendar step offers Google Calendar and Apple Calendar [' + cs.provs + ']');
    appleOn = false;
    cs = await calStep();
    ok(cs.provs === 'google,none' && !/Apple|iCloud/.test(cs.text) && !cs.form && /books into your calendar: Google Calendar\./.test(cs.text),
      'apple switch off: Google Calendar or messages only, no Apple wording, no Apple form [' + cs.provs + ']');
    appleOn = true;
    brandOn = true;
    // quote client (deposit paid): the checklist even with the flag on
    await signUp(page, 'q@quote.test', 'Quinn Q', 'Quote Co', '(713) 555-0111');
    await page.evaluate(() => { const x = window.StartMock.admin.db(); x.clients.forEach(c => { c.billing_mode = 'quote'; }); localStorage.setItem('aplp_mock_db_v1', JSON.stringify(x)); });
    await portal(page, 'onboarding');
    await page.waitForSelector('.obsteps');
    ok(await page.$('#saLog') === null && /Your setup checklist/.test(await page.textContent('#panel')), 'quote client: the checklist with the flag on');
    // real estate: the services card is pre-filled from the product defaults
    await signUp(page, 'jenna@realty.test', 'Jenna Harper', 'Harper Realty', '(713) 555-0122', 'real_estate');
    await page.evaluate(() => { const x = window.StartMock.admin.db(); const q = x.tenants[0]; q.config.business.niche = 'real_estate'; q.config.booking.job_types = ['Buyer consultation', 'Listing consultation', 'Home showing']; localStorage.setItem('aplp_mock_db_v1', JSON.stringify(x)); });
    await portal(page, 'onboarding');
    await page.waitForSelector(pendingCard);
    ok(/Buyer consultation/.test(await page.textContent(pendingCard)) && /starter setup/.test(await lastText(page)), 'real estate: the starter card carries the product’s meeting types');
    ok((await page.$$eval(pendingCard + ' .scard__f dt', l => l.map(x => x.textContent).join('|'))) === 'Services|Leads|Every caller is asked|After hours|Lead alerts by email|Daily summary|Emergency words', 'real estate: lead types and the caller questions are on the card');
    await shot(page, 'real-estate', pendingCard);
    // "Change something": the named item is asked on its own, the others are saved
    await press(page, pendingCard + ' [data-card=change]');
    ok(/Which one should I change\? I’ll save the others as shown\./.test(await lastText(page)), 'real estate: which item to change');
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(2)');   // Leads that call you
    ok(/Saved the others\. Which leads should it take/.test(await lastText(page)), 'real estate: lead types asked on their own [' + await lastText(page) + ']');
    const reNow = (await db(page)).tenants[0].config;
    ok(reNow.after_hours.mode === 'book_next_day' && reNow.real_estate && Array.isArray(reNow.real_estate.screening), 'real estate: the other items are saved');
  } finally { await browser.close(); }
}

// ------------------------------------------------------------------ webkit + firefox: short journey + overflow everywhere
async function shortJourney(name, type) {
  const { browser, page, errs } = await newContext(type, 375);
  try {
    console.log(name + ': short journey + overflow');
    await signUp(page, name + '@engines.test', 'Avery Longfamilyname-Hyphenated', 'A Very Long Business Name Heating Cooling & Plumbing LLC', '(713) 555-0100');
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': first open, no horizontal scroll');
    await say(page, 'Supercalifragilisticexpialidocious emergency furnace repair and replacement, Duct cleaning, Thermostat installation and smart-home integration');
    ok(await page.$(pendingCard) !== null, name + ': card');
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': long card, no horizontal scroll');
    await say(page, 'yes');
    ok(/Here’s the rest of the starter setup/.test(await lastText(page)) && await page.$(pendingCard) !== null, name + ': the rest of the starter card');
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': starter card, no horizontal scroll');
    await press(page, pendingCard + ' [data-card=confirm]');
    await say(page, 'mon-fri 7 to 6, saturday 8-12');
    ok(await page.$(pendingCard) === null && (await tenant(page)).config.hours.fri.join() === '07:00,18:00', name + ': plain hours saved at once');
    await press(page, '#saLog section.scard[data-status="confirmed"]:has(.scard__t:text-matches("Business hours")) [data-card=change]');
    await say(page, 'friday we close at 5');
    await say(page, 'actually friday we close at 4');
    ok((await page.$$eval('#saLog section.scard', s => s.map(x => x.dataset.status))).slice(-2).join() === 'superseded,pending', name + ': correction replaces the card');
    await press(page, pendingCard + ' [data-card=confirm]');
    ok((await tenant(page)).config.hours.fri.join() === '07:00,16:00', name + ': corrected hours saved');
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': choices, no horizontal scroll');
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(3)');   // messages only
    ok((await page.$$eval('#saLog .sa-chips.sa-live .chip', c => c.length)) === 5, name + ': the optional extras');
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': the closing message, no horizontal scroll');
    await press(page, '#saLog .sa-chips.sa-live .chip:nth-child(3)');   // Add questions & answers
    await say(page, 'Do you work weekends? Yes, Saturday mornings.');
    await say(page, 'yes');
    await press(page, '#saQuick .chip:nth-child(1)');                    // the business number: yes
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    await portal(page, 'onboarding');
    await page.waitForFunction(() => document.querySelector('#saLog #fw [data-fw-car]'));
    await page.click('#saLog #fw [data-fw-car="att"]'); await sleep(150);
    await press(page, '#saLog #fw [data-fw-mode="missed"]');
    await page.waitForSelector('#saLog #fw_choice');
    ok(/AT&T/.test(await page.textContent('#saLog #fw_choice')), name + ': the forwarding card for AT&T');
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': the forwarding card, no horizontal scroll');
    await page.click('#saLog #fw [data-fw="change"]'); await page.click('#saLog #fw [data-fw="notcar"]'); await page.click('#saLog #fw [data-fw="allcars"]');
    await page.selectOption('#saLog #ob_car', 'zoom'); await sleep(150);
    await press(page, '#saLog #fw [data-fw-mode="missed"]');
    await page.waitForSelector('#saLog #fw_steps');
    ok(/Zoom Phone/.test(await page.textContent('#saLog #fw_choice')) && /Call Handling/.test(await page.textContent('#saLog #fw_steps')), name + ': another phone system redraws the steps');
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': longest phone-system steps, no horizontal scroll');
    const before = await page.$$eval('#saLog > li[data-key]', l => l.length);
    await portal(page, 'onboarding');
    await page.waitForFunction(n => document.querySelectorAll('#saLog > li[data-key]').length >= n, before);
    ok((await page.$$eval('#saLog > li[data-key]', l => l.length)) === before, name + ': reload resumes');
    await page.click('#saManual'); await page.waitForSelector('.obsteps');
    ok((await overflowAt(page, [320, 375, 390, 414, 768, 1280])).length === 0, name + ': manual view, no horizontal scroll');
    errs.forEach(e => ok(false, name + ' console: ' + e));
  } finally { await browser.close(); }
}

// ------------------------------------------------------------------ chromium: the number arrives between the page load and the chat
// (live test 2026-11-28: "We're getting your receptionist's phone number" stayed up for the whole first visit)
async function numberBeforeChat() {
  const { browser, page, errs } = await newContext(chromium, 390);
  try {
    console.log('chromium: the number arrives before the chat opens');
    await signUp(page, 'ned@number.test', 'Ned Park', 'Park Heating', '(312) 555-0100');
    await portal(page);
    ok(!(await tenant(page)).twilio_number, 'no receptionist number when the page loads');
    // the number on demand (20261204100700): asked for elsewhere meanwhile (call forwarding opened in another tab)
    await page.evaluate(() => window.StartMock.admin.requestNumber());
    await page.evaluate(() => window.StartMock.admin.runtimeTick());   // the number job runs; the page is not reloaded
    ok(!!(await tenant(page)).twilio_number, 'the number is assigned');
    await page.click('#goOnboarding');
    await page.waitForSelector('#saLog'); await page.waitForFunction(() => document.querySelectorAll('#saLog .bubble--in').length >= 2);
    const fresh = await page.waitForFunction(() => { const g = document.querySelector('#autoGoLive'); return g && !/getting your receptionist/i.test(g.textContent) && /Go-live is automatic/.test(g.textContent); },
      { timeout: 6000 }).then(() => true).catch(() => false);
    ok(fresh, 'the go-live line follows the server (number ready) without a reload: ' + (await page.textContent('#autoGoLive').catch(() => '')));
    errs.forEach(e => ok(false, 'number before chat console: ' + e));
  } finally { await browser.close(); }
}

try {
  await journey();
  await failures();
  await numberBeforeChat();
  for (const [n, t] of [['webkit', webkit], ['firefox', firefox]]) await shortJourney(n, t);
} catch (e) { console.log('  ERROR ' + (e && e.stack || e)); failN++; }
finally { server.close(); }
console.log(`setup assistant e2e: ${pass} passed, ${failN} failed`);
process.exit(failN ? 1 : 0);
