// E2E for FirstRing monthly plans (2026-11-25) on the MOCK backend (same rules as 20261125100000_us_subscriptions.sql):
// sign up -> mock trial (provider-agnostic contract) -> tenant + checklist + number job created automatically -> runtime
// tick (dry-run number) -> checklist saves merge into the live config (prices parsed, cities kept, calendar gate,
// "messages only") -> forwarding test must come through the business line -> automatic go-live (no final payment) ->
// Billing: minutes used / included (trial cap, then plan), days left, upgrade / start now / cancel / restart -> message
// mode banner (minutes used up, cancelled) -> one trial per business phone -> admin "Subscriptions" tab (jobs, retry, money-back).
// Screenshots (1440 + 390) of the usage meter, the admin view and the message-mode state go to SHOTS_DIR.
//   node tools/e2e_subscription.mjs        (own static server on E2E_PORT)
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer';
import { chromePath } from './_chrome.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE = path.resolve(HERE, '../site');
const PORT = +(process.env.E2E_PORT || 8963);
const SHOTS = process.env.SHOTS_DIR || '';
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json' };
let server = null;
function serve() {
  return new Promise(res => {
    server = http.createServer((req, rsp) => {
      let p = decodeURIComponent(req.url.split('?')[0].split('#')[0]);
      if (p.endsWith('/')) p += 'index.html';
      const full = path.normalize(path.join(SITE, p));
      if (!full.startsWith(SITE) || !fs.existsSync(full) || fs.statSync(full).isDirectory()) { rsp.writeHead(404); rsp.end('not found'); return; }
      rsp.writeHead(200, { 'Content-Type': TYPES[path.extname(full)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
      fs.createReadStream(full).pipe(rsp);
    }).listen(PORT, '127.0.0.1', res);
  });
}
const BASE = `http://localhost:${PORT}`;
const pb = JSON.parse(fs.readFileSync(path.join(SITE, 'assets/pricebook.json'), 'utf8'));
const plan = c => (pb.plans || []).find(p => p.code === c);
const SUB = pb.rules.subscription;   // one free trial for every plan (trial_days, trial_minutes)
let pass = 0, fail = 0;
function ok(cond, name) { if (cond) pass++; else { fail++; console.log('  FAIL ' + name); } }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const errors = [];
// brand.json as shipped, or with a patch (texting.enabled on) for the "texting step comes back" check. This suite tests the setup
// CHECKLIST, so the setup assistant switch is served off whatever the shipped brand.json says (the chat: tools/e2e_setup_agent.mjs).
const BRAND = { ...JSON.parse(fs.readFileSync(path.join(SITE, 'assets/brand.json'), 'utf8')), setup_agent: { enabled: false },
  apple_calendar: { enabled: true } };   // (the Apple Calendar kill switch is served on: its off state is tested in e2e_setup_agent.mjs)
let brandPatch = null;
async function newPage(browser) {
  const page = await browser.newPage();
  await page.setViewport({ width: 390, height: 844 });
  await page.emulateTimezone('America/Chicago');
  await page.setRequestInterception(true);
  page.on('request', r => /fonts\.(googleapis|gstatic)\.com/.test(r.url()) ? r.respond({ status: 200, contentType: 'text/css', body: '' })
    : r.url().split('?')[0] === BASE + '/assets/brand.json' ? r.respond({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...BRAND, ...(brandPatch || {}) }) })
    : r.continue());
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', e => errors.push('uncaught: ' + e.message));
  page.on('dialog', d => d.accept());
  return page;
}
const body = page => page.evaluate(() => document.body.innerText);
const waitText = (page, needle, timeout = 5000) => page.waitForFunction(n => document.body.innerText.includes(n), { timeout }, needle).then(() => true).catch(() => false);
const db = page => page.evaluate(() => window.StartMock.admin.db());
async function overflow(page) {
  const bad = [];
  for (const w of [375, 390, 414, 1280]) {
    await page.setViewport({ width: w, height: 844 }); await sleep(60);
    const d = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (d > 0) bad.push(w + ':' + d);
  }
  await page.setViewport({ width: 390, height: 844 });
  return bad;
}
async function shot(page, name, sel) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  for (const w of [1440, 390]) {
    await page.setViewport({ width: w, height: w === 390 ? 844 : 900 }); await sleep(150);
    if (sel) await page.$eval(sel, e => e.scrollIntoView({ block: 'start' })).catch(() => null);
    await page.screenshot({ path: path.join(SHOTS, `${name}-${w}.png`), fullPage: !sel });
  }
  await page.setViewport({ width: 390, height: 844 });
}
async function signIn(page, pathName, email) {
  await page.goto(BASE + pathName + '?mock=1', { waitUntil: 'load' });
  await page.waitForSelector('#email');
  await page.type('#email', email); await page.click('#sendBtn');
  await page.waitForSelector('#mockCode');
  const code = await page.$eval('#mockCode', e => e.textContent);
  await page.type('#code', code);
  if (pathName.indexOf('admin') !== -1) { await page.click('#verifyBtn'); return; }
  await page.waitForFunction(() => !document.querySelector('#codeForm'), { timeout: 5000 });
}
async function profile(page, company, phone) {
  await page.waitForSelector('#profileForm');
  await page.type('#p_full_name', 'Dana Miller'); await page.type('#p_company', company); await page.type('#p_phone', phone);
  await page.click('#pSave');
  await page.waitForSelector('[role=tablist]');
}
let nav = 0;   // a fresh query every time: a goto that only repeats the hash would not reload the page
const portal = async (page, tab) => { await page.goto(BASE + '/start/?r=' + (++nav) + (tab ? '#' + tab : ''), { waitUntil: 'load' }); await page.waitForSelector('[role=tablist]'); await sleep(250); };
async function openStep(page, key) { await page.evaluate(k => { const d = document.querySelector('#ob-' + k); if (d && !d.open) d.open = true; }, key); await sleep(50); }
async function setVal(page, sel, v) { await page.$eval(sel, (e, val) => { e.value = val; e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); }, v); }
async function click(page, sel) { await page.$eval(sel, b => b.click()); await sleep(300); }
const item = async (page, key) => (await db(page)).onboarding_items.find(o => o.key === key);
const tenantOf = async page => (await db(page)).tenants[0];

async function main() {
  await serve();
  const browser = await puppeteer.launch({ executablePath: chromePath(), headless: true, args: ['--no-first-run'] });
  try {
    const page = await newPage(browser);
    ok(['FR_STARTER', 'FR_PLUS', 'FR_PRO', 'FR_BUSINESS'].every(plan), 'price book has the four FirstRing plans');
    await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await page.evaluate(() => window.StartMock.admin.reset());
    await signIn(page, '/start/', 'dana@coolbreeze.test');
    await profile(page, 'Cool Breeze HVAC', '(713) 555-0100');

    // ---------------------------------------------------------------- sign-up: mock trial, everything created automatically
    console.log('signup');
    const r = await page.evaluate(() => window.Backend.mockCheckout('FR_PRO'));   // no days: the price book's trial
    ok(r.status === 'trialing' && r.tenant_id, 'mock checkout: trialing subscription + tenant');
    await portal(page);
    ok((await page.$$eval('[role=tab]', t => t.map(x => x.textContent))).join() === 'Home,Setup checklist,Requests,Quotes,Billing', 'plan client tabs');
    ok(/Pro is set up\. Free trial until/.test(await body(page)), 'home: plan + trial, no quote/deposit steps');
    ok(BRAND.texting && BRAND.texting.enabled === false, 'brand.json ships with texting off (launch)');
    ok(/Setup checklist: 0 of 5 steps done/.test(await body(page)), 'home: 0 of 5 required steps (texting step not counted)');
    let d = await db(page), t = d.tenants[0];
    ok(t.slug === 'cool-breeze-hvac' && t.status === 'sandbox' && !t.twilio_number && t.config.business.name === 'Cool Breeze HVAC' &&
       t.config.business.main_phone === '+17135550100' && t.config.notify.email[0] === 'dana@coolbreeze.test' && t.config.plan.code === 'FR_PRO' &&
       t.config.plan.status === 'trialing' && t.config.plan.service === 'full', 'tenant created from the sign-up profile with the plan block');
    ok(d.onboarding_items.sort((a, b) => a.sort - b.sort).map(o => o.key).join() === 'hours,faq,alerts,calendar,tools,forward_calls,sms', 'subscription checklist order (forward calls last)');
    // the number on demand (20261204100700): nothing is bought at sign-up; opening call forwarding asks for it (below)
    ok(d.provisioning_jobs.length === 1 && d.provisioning_jobs[0].kind === 'number' && d.provisioning_jobs[0].status === 'deferred', 'number job waits for call forwarding');
    const welcome = d.outbox.filter(m => ['trial_welcome', 'plan_welcome', 'admin_new_subscription'].includes(m.template)).map(m => m.template).sort().join();
    ok(welcome === 'admin_new_subscription,trial_welcome' && d.outbox.find(m => m.template === 'trial_welcome').to === 'dana@coolbreeze.test',
      'sign-up: trial_welcome to the customer + admin_new_subscription to Meir, once each');
    await page.click('#tab-onboarding'); await sleep(200);
    ok(!/getting your receptionist’s phone number/.test(await body(page)) && /Go-live is automatic: finish the 5 steps left/.test(await body(page)),
      'checklist before call forwarding: what is left, no number "on its way" (none is being bought)');
    ok((await db(page)).provisioning_jobs[0].status === 'deferred', 'the checklist alone asks for nothing (call forwarding closed)');
    await page.click('#ob-forward_calls > summary'); await sleep(400);   // the owner opens call forwarding: the request
    d = await db(page);
    ok(d.provisioning_jobs.length === 1 && d.provisioning_jobs[0].kind === 'number' && d.provisioning_jobs[0].status === 'pending', 'number job queued');
    ok(/getting your receptionist’s phone number/.test(await body(page)), 'checklist: number on its way');
    ok(!/Request go-live/.test(await body(page)) && !/final payment/i.test(await body(page)), 'no Request go-live / final payment for plan clients');

    // ---------------------------------------------------------------- the runtime tick (dry run: fictional 555-01xx number)
    ok((await page.evaluate(() => window.StartMock.admin.runtimeTick())).done === 1, 'tick: number job done');
    t = await tenantOf(page);
    ok(/^\+171355501\d\d$/.test(t.twilio_number) && t.twilio_number !== t.config.business.main_phone, 'dry-run number near the area code (fictional 555-01xx), never the business line');
    await portal(page, 'onboarding');
    ok(/Go-live is automatic: finish the 5 steps left/.test(await body(page)), 'automatic go-live panel');
    ok(await page.$('#panel #setVoice #rxVoiceSave') !== null && /Receptionist voice \(optional\)/.test(await body(page)) && /Go-live is automatic: finish the 5 steps left/.test(await body(page)),
      'setup: the voice choice is offered under the steps, optional, and is not one of the steps');
    ok((await page.$$eval('#panel #setVoice [data-vsample]', b => b.map(x => x.dataset.vsample).join())) === 'jessica,sarah,eric,chris', 'setup: a play button for each voice there too');
    ok(await page.$('#ob-sms') === null && (await page.$$('.obstep')).length === 6, 'texting off: no texting registration step (6 steps shown)');
    ok(/^0 of 5 steps done\. Optional: “Connect other tools”\./.test(await page.$eval('#obCount', e => e.innerText)), 'checklist count = the home count (required steps), optional step named');
    // a home-service trade with no service area yet (an optional extra since the short setup): one quiet reminder, never a step
    const AREA_REMINDER = 'Add your service area so the receptionist knows where you work. Until then it takes calls from anywhere. This never holds up going live.';
    ok((await page.$eval('#autoGoLive #areaReminder', e => e.firstChild.textContent.trim())) === AREA_REMINDER && /Go-live is automatic: finish the 5 steps left/.test(await body(page)),
      'service area empty: the reminder, and go-live still counts 5 steps (the area is not one of them)');
    await page.$eval('#areaReminderGo', b => b.click()); await sleep(150);
    ok((await page.$eval('#ob-faq', e => e.open)) && (await page.evaluate(() => document.activeElement && document.activeElement.id)) === 'ob_area', '"Add it now" opens the step with the area field, focused');

    // ---------------------------------------------------------------- checklist saves -> live config
    console.log('checklist');
    await openStep(page, 'hours');
    await page.select('#ob_tz', 'America/Chicago');
    await click(page, '[data-save="hours"]');
    await openStep(page, 'faq');
    await setVal(page, '#ob_services', 'AC repair, Furnace repair');
    await setVal(page, '#ob_area', '77005, 77006, Bellaire, Harris County');
    await page.$eval('input[name=ob_price][value=fixed]', x => x.click()); await sleep(50);
    await setVal(page, '#ob_prices', 'Service call: $89\nask us');
    await setVal(page, '#obf_q0', 'Do you service Trane units?'); await setVal(page, '#obf_a0', 'Yes, all major brands.');
    await click(page, '[data-save="faq"]');
    ok(/“ask us” needs a name and a price/.test(await page.$eval('#msg_faq', e => e.innerText)), 'unreadable price line: clear field error');
    await setVal(page, '#ob_prices', 'Service call: $89\nAC tune-up $79.99 (per unit)');
    await click(page, '[data-save="faq"]');
    t = await tenantOf(page);
    ok(t.config.pricing.mode === 'listed' && t.config.pricing.items.length === 2 && t.config.pricing.items[1].price_usd === 79.99 && t.config.pricing.items[1].note === 'per unit',
       'fixed prices parsed into pricing.items, straight into the live config');
    ok(t.config.business.service_area_zips.join() === '77005,77006' && t.config.business.service_area_places.join() === 'Bellaire,Harris County', 'ZIPs + cities/counties kept');
    ok(await page.$('#areaReminder') === null, 'service area saved: the reminder is gone');
    ok(t.config.booking.job_types.join() === 'AC repair,Furnace repair' && t.config.faq[0].a === 'Yes, all major brands.', 'services + FAQ merged (no owner merge click)');
    await openStep(page, 'alerts');
    await setVal(page, '#ob_kw', 'gas smell, flooding');
    await click(page, '[data-save="alerts"]');
    ok((await item(page, 'alerts')).status === 'done' && (await tenantOf(page)).config.emergency.keywords.join() === 'gas smell,flooding', 'alerts merged');
    // invalid input: field error, nothing broken
    ok(await page.evaluate(() => window.Backend.listOnboarding().then(ob => window.Backend.updateOnboarding(ob.find(o => o.key === 'faq').id, 'done', { faq: [{ q: 'Q', a: 'y'.repeat(601) }] })).then(() => 'ok', e => e.message)) === 'invalid_setting:faq[0].a',
       'invalid FAQ answer refused with the field path');
    ok((await tenantOf(page)).config.faq[0].a === 'Yes, all major brands.', 'config unchanged after a refused save');

    // calendar: choosing a calendar is not "connected"; explicit messages-only choice
    console.log('calendar');
    await openStep(page, 'calendar');
    await page.$eval('input[name=ob_prov][value=apple]', x => x.click()); await sleep(50);
    ok((await item(page, 'calendar')).status === 'todo' && /Test and connect/.test(await page.$eval('#ob_cal_apple', e => e.innerText)), 'Apple Calendar chosen: the form shows, the step stays open until it connects');
    ok(await page.evaluate(() => window.Backend.listOnboarding().then(ob => window.Backend.updateOnboarding(ob.find(o => o.key === 'calendar').id, 'done', { provider: 'apple' })).then(() => 'ok', e => e.message)) === 'calendar_not_connected',
       'calendar gate: Apple done refused without a stored sign-in');
    ok(await page.evaluate(() => window.Backend.listOnboarding().then(ob => window.Backend.updateOnboarding(ob.find(o => o.key === 'calendar').id, 'done', { provider: 'google' })).then(() => 'ok', e => e.message)) === 'calendar_not_connected',
       'calendar gate: done refused without a connected calendar');
    await openStep(page, 'calendar');
    await page.$eval('input[name=ob_prov][value=none]', x => x.click()); await sleep(50);
    await click(page, '#ob_calnone');
    ok((await item(page, 'calendar')).status === 'done' && (await tenantOf(page)).config.booking.enabled === false, '"take messages only": step done, booking off');
    await openStep(page, 'tools'); await click(page, '#ob_skip');

    // call forwarding (2026-11-29, the fast path; every screen: tools/e2e_forwarding.mjs). Here its place in the plan journey: the
    // manual test that stays while no check number exists must come through the business line, and the owner's word alone is
    // "Not confirmed yet" (the step is done for go-live, the admin is told)
    console.log('forwarding');
    await openStep(page, 'forward_calls');
    await page.waitForSelector('#fw [data-fw-car="verizon"]');
    await click(page, '#fw [data-fw-car="verizon"]'); await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    const fwTxt = () => page.$eval('#ob-forward_calls', e => e.innerText);
    ok(/Want to hear it first\? Call this number yourself/.test(await fwTxt()) && /We’ll call \(713\) 555-0100 from our number/.test(await fwTxt()), 'forward step: try it first, then our check call to the business number');
    await page.evaluate(() => window.StartMock.admin.probe('manual'));   // no check number yet: the manual test
    await click(page, '#ob_test'); await sleep(200);
    const tid = (await tenantOf(page)).id;
    await page.evaluate(id => window.StartMock.admin.simulateCall(id, { forwardedFrom: '+18325550000' }), tid); await sleep(900);
    ok((await item(page, 'forward_calls')).status !== 'done' && /through \(832\) 555-0000, not through \(713\) 555-0100/.test(await body(page)), 'call from another line: not accepted, explained');
    await page.evaluate(id => window.StartMock.admin.simulateCall(id, { forwardedFrom: null, from: '+17135550100' }), tid); await sleep(900);
    if (!/came straight from your business phone/.test(await body(page))) console.log('    debug', JSON.stringify((await item(page, 'forward_calls')).data), (await fwTxt()).slice(-400));
    ok(/came straight from your business phone/.test(await body(page)) && await page.$('#ob_fwdconfirm') === null, 'direct call from the business phone: explained, no confirm button');
    await page.evaluate(id => window.StartMock.admin.simulateCall(id, { forwardedFrom: null, from: '+12815550177' }), tid); await sleep(900);
    ok(await page.$('#ob_fwdconfirm') !== null, 'no carrier data: the client can say the call came through the business number');
    await click(page, '#ob_fwdconfirm'); await sleep(300);
    d = await db(page);
    ok(d.onboarding_items.find(o => o.key === 'forward_calls').data.verified === 'self_confirmed', 'forwarding confirmed (self_confirmed)');
    ok((await page.$eval('#ob-forward_calls summary .pill', e => e.textContent)) === 'Not confirmed yet' && !/Forwarding works/.test(await body(page)), 'the owner sees "Not confirmed yet", never "works"');
    ok(d.clients[0].status === 'testing' && d.provisioning_jobs.some(j => j.kind === 'golive_sim' && j.status === 'pending'), 'checklist done (texting optional): testing + go-live check queued');
    await portal(page, 'onboarding');
    ok(/running automatic test calls/.test(await body(page)), 'portal: final checks running');
    ok(/^5 of 5 steps done\./.test(await page.$eval('#obCount', e => e.innerText)), 'all steps done: 5 of 5 next to "All steps done" (no 6 of 7)');
    brandPatch = { texting: { enabled: true } };   // texting switched on: the step comes back by itself, still optional
    await portal(page, 'onboarding');
    ok(await page.$('#ob-sms') !== null && /^5 of 5 steps done\. Optional: “Connect other tools”, “Texting registration/.test(await page.$eval('#obCount', e => e.innerText)),
      'texting on: texting registration step shown again, listed as optional, count unchanged');
    ok(/running automatic test calls/.test(await body(page)), 'texting on: go-live still does not wait for the texting step');
    brandPatch = null;

    // ---------------------------------------------------------------- automatic go-live
    console.log('go-live');
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    d = await db(page);
    ok(d.clients[0].status === 'live' && d.tenants[0].status === 'live', 'go-live check passed + trialing: client and tenant live, no owner step');
    const tpl = d.outbox.map(m => m.template);
    ok(tpl.includes('ready_to_test') && tpl.includes('went_live') && !tpl.includes('final_payment_due'), 'ready_to_test + went_live e-mails, no final payment');
    await portal(page);
    ok(/You’re live on Pro/.test(await body(page)), 'home: live on the plan');
    // questions & answers empty: one plain reminder on Home and on My receptionist; its button opens the editor (never a go-live gate)
    const FAQ_REMINDER = 'Your receptionist has no prepared answers yet. When a caller asks a question, it takes a message for you.';
    ok(await page.$('#faqReminder') === null, 'questions & answers saved: no reminder on Home');
    await page.evaluate(() => window.Backend.getTenant().then(t => window.Backend.updateTenantSettings(t.id, { faq: [] })));
    await portal(page);
    ok((await tenantOf(page)).config.faq.length === 0 && (await page.$eval('#faqReminder', e => e.firstChild.textContent.trim())) === FAQ_REMINDER, 'questions & answers empty: the reminder on Home');
    await click(page, '#faqReminderGo');
    ok((await page.$eval('#tab-receptionist', e => e.getAttribute('aria-selected'))) === 'true' && (await page.$eval('#setFaq', e => e.open)) &&
      (await page.evaluate(() => document.activeElement && document.activeElement.id)) === 'rxf_q0' && await page.$('#panel #faqReminder') !== null,
      '"Add questions & answers" opens My receptionist with the editor open and focused; the reminder is there too');
    await setVal(page, '#rxf_q0', 'Do you service Trane units?'); await setVal(page, '#rxf_a0', 'Yes, all major brands.');
    await click(page, '[data-rxsave="faq"]'); await sleep(300);
    ok((await tenantOf(page)).config.faq.length === 1 && await page.$('#faqReminder') === null, 'an answer saved: the reminder is gone');
    // the receptionist's voice: optional, Jessica unless the owner picks another; only the key is stored, never a voice id
    ok((await page.$eval('#setVoice #rxVoice', e => e.value)) === 'jessica' && (await tenantOf(page)).config.voice.voice_key === undefined &&
      (await page.$$eval('#rxVoice option', o => o.map(x => x.textContent).join('|'))) === 'Jessica: woman, warm and bright|Sarah: woman, mature and reassuring|Eric: man, smooth and trustworthy|Chris: man, natural and down-to-earth',
      'voice setting: four voices, Jessica shown while nothing is chosen');
    // a recording of each voice: one play button per voice, nothing loaded before a press, one at a time, never a selection or a save
    const VKEYS = ['jessica', 'sarah', 'eric', 'chris'];
    const vb = () => page.$$eval('#setVoice [data-vsample]', b => b.map(x => [x.dataset.vsample, x.dataset.vsampleSrc.split('?')[0], /\?v=[0-9a-f]{10}$/.test(x.dataset.vsampleSrc), x.tagName, x.textContent, x.getAttribute('aria-label'), x.getAttribute('aria-pressed')]));
    ok(JSON.stringify(await vb()) === JSON.stringify(VKEYS.map(k => [k, '/assets/voices/' + k + '.mp3', true, 'BUTTON', 'Play sample', 'Play a sample of ' + k[0].toUpperCase() + k.slice(1), 'false'])),
      'voice samples: a real button per voice, pointing at its own file [' + JSON.stringify(await vb()) + ']');
    ok(VKEYS.every(k => fs.statSync(path.join(SITE, 'assets/voices', k + '.mp3')).size > 20000) &&
      (await page.evaluate(ks => Promise.all(ks.map(k => fetch('/assets/voices/' + k + '.mp3').then(r => r.ok && r.arrayBuffer()).then(b => !!b && b.byteLength > 20000))), VKEYS)).every(Boolean),
      'voice samples: the four files exist, are not empty and are served');
    ok(/Press play to hear each voice\. This is how your receptionist sounds on calls\./.test(await body(page)) && await page.$('#setVoice audio') === null &&
      !(await page.evaluate(() => performance.getEntriesByType('resource').some(r => /\/assets\/voices\/.*\.mp3/.test(r.name) && r.initiatorType !== 'fetch'))),
      'voice samples: the helper line, and no recording is loaded before a press');
    // a stand-in for the browser's player (no sound in a headless run): what was asked to play, pause, and one that refuses
    await page.evaluate(() => { window.__au = []; window.Audio = function (src) { const a = { src, paused: true, l: {}, addEventListener(t, f) { a.l[t] = f; },
      play() { a.paused = false; return window.__auReject ? Promise.reject(new Error('NotAllowedError')) : Promise.resolve(); }, pause() { a.paused = true; } }; window.__au.push(a); return a; }; });
    const pressed = () => page.$$eval('#setVoice [data-vsample]', b => b.map(x => x.getAttribute('aria-pressed') + ':' + x.textContent + ':' + x.getAttribute('aria-label')).join('|'));
    const idle = VKEYS.map(k => 'false:Play sample:Play a sample of ' + k[0].toUpperCase() + k.slice(1));
    const playing = i => idle.map((x, j) => j === i ? 'true:Stop:Stop the sample of ' + VKEYS[i][0].toUpperCase() + VKEYS[i].slice(1) : x).join('|');
    await click(page, '[data-vsample="sarah"]');
    ok(await pressed() === playing(1) && (await page.evaluate(() => window.__au.map(a => a.src.split('?')[0] + ':' + a.paused).join())) === '/assets/voices/sarah.mp3:false', 'voice samples: play starts that voice [' + await pressed() + ']');
    await click(page, '[data-vsample="jessica"]');
    ok(await pressed() === playing(0) && (await page.evaluate(() => window.__au.map(a => a.paused).join())) === 'true,false', 'voice samples: starting another stops the first');
    await click(page, '[data-vsample="jessica"]');
    ok(await pressed() === idle.join('|') && (await page.evaluate(() => window.__au.map(a => a.paused).join())) === 'true,true', 'voice samples: pressing again stops it');
    await click(page, '[data-vsample="eric"]'); await page.evaluate(() => window.__au[window.__au.length - 1].l.ended());
    ok(await pressed() === idle.join('|'), 'voice samples: the button goes back when the recording ends');
    await page.evaluate(() => { window.__auReject = true; }); await click(page, '[data-vsample="chris"]');
    ok(await pressed() === idle.join('|') && (await page.$eval('#rxMsg_voice', e => e.textContent)) === '', 'voice samples: a refused play is quiet');
    await page.focus('[data-vsample="sarah"]'); await page.evaluate(() => { window.__auReject = false; }); await page.keyboard.press('Enter'); await sleep(100);
    ok(await pressed() === playing(1), 'voice samples: the keyboard works'); await page.keyboard.press('Enter'); await sleep(100);
    ok((await page.$eval('#rxVoice', e => e.value)) === 'jessica' && (await tenantOf(page)).config.voice.voice_key === undefined, 'voice samples: playing neither selects nor saves a voice');
    await page.select('#rxVoice', 'eric'); await click(page, '#rxVoiceSave');
    ok((await tenantOf(page)).config.voice.voice_key === 'eric' && (await tenantOf(page)).config.voice.tts_voice === undefined, 'voice saved as its key');
    ok(await page.evaluate(() => window.Backend.getTenant().then(t => window.Backend.setReceptionistVoice(t.id, 'cjVigY5qzO86Huf0OWal')).then(() => false, e => /invalid_setting:voice/.test(e.message || e.code || ''))),
      'a voice id is refused');
    await portal(page, 'receptionist');
    ok((await page.$eval('#rxVoice', e => e.value)) === 'eric' && (await tenantOf(page)).config.voice.voice_key === 'eric', 'the chosen voice is shown after a reload');
    await portal(page);

    // ---------------------------------------------------------------- Billing: minutes per plan, trial cap, upgrade
    console.log('billing');
    const pro = plan('FR_PRO'), biz = plan('FR_BUSINESS');
    await portal(page, 'billing');
    ok(new RegExp('0 of ' + SUB.trial_minutes + ' min').test(await page.$eval('#planMinutes', e => e.innerText)), 'trial: minutes of the trial cap (price book)');
    ok(new RegExp('(' + (SUB.trial_days - 1) + '|' + SUB.trial_days + ') days left in this trial').test(await page.$eval('#planDays', e => e.innerText)), 'days left in the trial (' + SUB.trial_days + ' days)');
    const high = Math.ceil(SUB.trial_minutes * 0.85);
    await page.evaluate((id, n) => window.StartMock.admin.setUsage(id, n), tid, high); await portal(page, 'billing');
    ok((await page.$eval('#planMinutes', e => e.innerText)).startsWith(high + ' of') && await page.$('.plan .bar i.is-high') !== null, '85% of the trial: high bar');
    ok(await page.$('[data-plan-act="upgrade"][data-plan="FR_BUSINESS"]') !== null, 'upgrade button to the next plan');
    await shot(page, 'portal-usage-meter', '#planH');
    await click(page, '[data-plan-act="upgrade"]'); await sleep(300);
    ok((await db(page)).subscriptions[0].plan_code === 'FR_BUSINESS' && (await tenantOf(page)).config.plan.code === 'FR_BUSINESS', 'mock upgrade applied immediately');
    // trial minutes used up -> message mode until the plan starts
    await page.evaluate((id, n) => window.StartMock.admin.setUsage(id, n), tid, SUB.trial_minutes); await portal(page, 'billing');
    ok(/in message mode/.test(await body(page)) && /until your trial ends or you start your paid plan/.test(await body(page)), 'trial cap reached: message-mode banner (runtime rule)');
    await click(page, '#panel [data-plan-act="start"]'); await sleep(300);
    d = await db(page);
    ok(d.subscriptions[0].status === 'active' && d.tenants[0].config.plan.status === 'active', 'start my paid plan now');
    await portal(page, 'billing');
    ok(new RegExp('0 of ' + Number(biz.included_usage.voice_minutes).toLocaleString('en-US') + ' min').test(await page.$eval('#planMinutes', e => e.innerText)) &&
       !/in message mode/.test(await body(page)), 'paid period: new counter with the plan minutes, full answering');
    ok((await overflow(page)).length === 0, 'billing: no overflow');
    // downgrade from the next period
    ok((await page.evaluate(() => window.Backend.changePlan('FR_STARTER'))).scheduled === true && (await db(page)).subscriptions[0].scheduled_plan_code === 'FR_STARTER', 'downgrade scheduled for the next period');
    // cancel at period end -> message mode after it
    await portal(page, 'billing');
    await click(page, '[data-plan-act="cancel"]'); await sleep(300);
    ok(/Cancelled: works until/.test(await body(page)), 'cancel: works until the end of the paid period');
    d = await db(page);
    ok(d.outbox.filter(m => m.template === 'admin_subscription_canceled' && m.kind === 'scheduled').length === 1 &&
       !d.outbox.some(m => m.template === 'plan_welcome'), 'cancel: one Hebrew alert to Meir; "start paid plan now" was not a new sign-up mail');
    await page.evaluate(() => window.StartMock.admin.billing({ current_period_end: new Date(Date.now() - 60000).toISOString(), scheduled_plan_code: null }));
    await portal(page, 'billing');
    d = await db(page);
    ok(d.tenants[0].config.plan.service === 'message_only' && d.tenants[0].config.plan.service_reason === 'canceled' && d.clients[0].status === 'paused', 'period over: message mode, client paused');
    ok(/Your receptionist is in message mode/.test(await body(page)) && /Turn off call forwarding/i.test(await body(page)), 'message-mode banner with how to turn forwarding off');
    ok(d.outbox.some(m => m.template === 'subscription_message_mode'), 'message-mode e-mail queued');
    await shot(page, 'portal-message-mode', '#mmH');
    await click(page, '#panel [data-plan-act="resume"]'); await sleep(300);
    d = await db(page);
    ok(d.tenants[0].config.plan.service === 'full' && d.clients[0].status === 'live' && d.outbox.some(m => m.template === 'subscription_restored'), 'restart: full answering, live, restored e-mail');

    // ---------------------------------------------------------------- one trial per business phone
    console.log('one trial');
    await page.evaluate(() => window.Backend.signOut());
    await signIn(page, '/start/', 'copy@cat.test');
    await profile(page, 'Copycat HVAC', '713-555-0100');
    ok(await page.evaluate(() => window.Backend.mockCheckout('FR_STARTER', 14).then(() => 'ok', e => e.message)) === 'trial_already_used', 'second trial for the same business phone refused');

    // ---------------------------------------------------------------- a general account (business.niche general, 2026-11-28)
    // The same checklist with neutral words (no technician, on-call, emergency words, service call or visits); the area field
    // only where the receptionist asks for an address (booking.location_mode); "no urgent words" accepted; Requests and Billing.
    console.log('general account');
    await page.evaluate(() => window.Backend.signOut());
    await signIn(page, '/start/', 'lena@studionine.test');
    await profile(page, 'Studio Nine', '(415) 555-0133');
    await page.evaluate(() => window.Backend.saveProfile({ niche: 'general', trade: 'Hair salon' }));
    const gr = await page.evaluate(() => window.Backend.mockCheckout('FR_PRO', 14));
    const gTenant = async () => (await db(page)).tenants.find(x => x.id === gr.tenant_id);
    const gItem = async k => { const dd = await db(page), c = dd.clients.find(x => x.id === dd.tenants.find(t => t.id === gr.tenant_id).client_id); return dd.onboarding_items.find(o => o.client_id === c.id && o.key === k); };
    const setCfg = async patch => { await page.evaluate((id, p) => { const k = 'aplp_mock_db_v1', dd = JSON.parse(localStorage.getItem(k)), t = dd.tenants.find(x => x.id === id);
      Object.keys(p).forEach(s => { t.config[s] = Object.assign({}, t.config[s] || {}, p[s]); }); localStorage.setItem(k, JSON.stringify(dd)); }, gr.tenant_id, patch); };
    let gt = await gTenant();
    ok(gt.config.business.niche === 'general' && gt.config.business.trade === 'Hair salon' && gt.config.booking.job_types.join() === 'Appointment', 'general tenant: niche, trade, the neutral default service');
    const TRADE_WORDS = /technician|service call|on-call|emergenc|visits?\b|urgent jobs|Furnace|AC repair|filter sizes/i;
    await portal(page, 'onboarding');
    let ptxt = await page.$eval('#panel', e => e.innerText);
    ok(ptxt.includes('Alerts & urgent calls') && !ptxt.includes('Emergencies & alerts'), 'checklist: the alerts step has a neutral title');
    ptxt = await page.$eval('#panel', e => e.textContent);   // every step, hidden parts too (calendar choices, closed steps)
    ok(!TRADE_WORDS.test(ptxt), 'checklist (all text, hidden parts too): no trade wording [' + ((ptxt.match(TRADE_WORDS) || [])[0] || '') + ']');
    ok(await page.$eval('#ob_areaBox', e => e.hidden), 'no service area configured (auto): no area field');
    ok((await page.$eval('label[for=oboc]', e => e.textContent)) === 'Number to ring (optional)' && (await page.$eval('label[for=ob_kw]', e => e.textContent)) === 'Urgent words (optional)', 'alerts: neutral labels');
    ok((await page.$$eval('input[name=obah]', i => i.map(x => x.closest('label').textContent))).includes('Take a message, and call my number for urgent calls'), 'after hours: neutral wording');
    ok(/won’t offer times or book appointments/.test(ptxt) && !/calendly/i.test(ptxt), 'calendar: appointments, not visits; no Calendly');
    await openStep(page, 'faq');
    await setVal(page, '#ob_services', 'Haircut, Color');
    await setVal(page, '#obf_q0', 'Do you take walk-ins?'); await setVal(page, '#obf_a0', 'Yes, when a chair is free.');
    await click(page, '[data-save="faq"]');
    gt = await gTenant();
    ok(gt.config.booking.job_types.join() === 'Haircut,Color' && (gt.config.business.service_area_zips || []).length === 0 && gt.config.business.niche === 'general', 'services saved; no area written; still a general account');
    await openStep(page, 'alerts');
    await setVal(page, '#ob_kw', '');
    await click(page, '[data-save="alerts"]');
    gt = await gTenant();
    ok((await gItem('alerts')).status === 'done' && Array.isArray(gt.config.emergency.keywords) && gt.config.emergency.keywords.length === 0, 'alerts: no urgent words is a valid answer for a general account');
    await shot(page, 'portal-general-checklist', '#ob-alerts');
    // where the area field appears: at the customer's place, or "auto" once an area is set; never at the business or remote
    for (const [mode, zips, shown] of [['customer_site', [], true], ['business_site', ['94110'], false], ['remote', [], false], ['auto', ['94110'], true]]) {
      await setCfg({ booking: { location_mode: mode }, business: { service_area_zips: zips } });
      await portal(page, 'onboarding'); await openStep(page, 'faq');
      ok((await page.$eval('#ob_areaBox', e => !e.hidden)) === shown, `location_mode ${mode}${zips.length ? ' with an area' : ''}: area field ${shown ? 'shown' : 'hidden'}`);
      if (shown) ok((await page.$eval('label[for=ob_area]', e => e.innerText)) === 'Where you go to customers', 'area label for a general account');
    }
    // the owner chooses the meeting type (2026-11-29): four plain choices; the older "remote" is shown only while it is set
    const meetLabels = () => page.$$eval('input[name=ob_meet]', i => i.map(x => x.value + '=' + x.closest('label').textContent + (x.checked ? '*' : '')));
    await setCfg({ booking: { location_mode: 'remote' }, business: { service_area_zips: [] } });
    await portal(page, 'onboarding'); await openStep(page, 'faq');
    ok((await meetLabels()).join('|') === 'customer_site=At the customer’s address|business_site=At my business|phone=By phone: I call the customer|video=By video call: I send the link|remote=By phone or video call*',
      'meeting type: the four choices, and the older "phone or video" while it is set [' + (await meetLabels()).join('|') + ']');
    await setCfg({ booking: { location_mode: 'business_site' } });
    await portal(page, 'onboarding'); await openStep(page, 'faq');
    ok((await meetLabels()).length === 4 && (await meetLabels())[1].endsWith('*'), 'meeting type: the saved choice is checked, no older option');
    ok(/Where do your appointments happen\?/.test(await page.$eval('#ob_meetBox', e => e.innerText)), 'meeting type: the question');
    await click(page, 'input[name=ob_meet][value=customer_site]');
    ok(!(await page.$eval('#ob_areaBox', e => e.hidden)), 'meeting type: at the customer’s address shows the area field at once');
    await click(page, 'input[name=ob_meet][value=phone]');
    ok(await page.$eval('#ob_areaBox', e => e.hidden), 'meeting type: by phone hides the area field');
    await click(page, '[data-save="faq"]');
    gt = await gTenant();
    ok(gt.config.booking.location_mode === 'phone' && (await gItem('faq')).data.location_mode === 'phone', 'meeting type: by phone saved into the live config');
    ok(gt.config.booking.slot_minutes === undefined && gt.config.booking.max_parallel === undefined, 'appointment length / at the same time: untouched fields are not sent');
    // appointment length and parallel appointments (2026-11-29): shown only where exact times are offered, saved when changed
    await portal(page, 'onboarding'); await openStep(page, 'faq');
    ok(!(await page.$eval('#ob_apptBox', e => e.hidden)) && (await page.$eval('#ob_slot', e => e.value)) === '30' && (await page.$eval('#ob_par', e => e.value)) === '1',
      'appointment fields: shown for a phone appointment, 30 minutes and 1 at a time by default');
    ok((await page.$$eval('#ob_slot option', o => o.map(x => x.textContent).join('|'))) === '15 minutes|30 minutes|45 minutes|1 hour|1 hour 30 minutes|2 hours', 'appointment length: the six choices');
    ok(/How long is one appointment\?/.test(await page.$eval('#ob_apptBox', e => e.innerText)) && /How many appointments can you take at the same time\?/.test(await page.$eval('#ob_apptBox', e => e.innerText))
      && /An event already on your own calendar always blocks that time/.test(await page.$eval('#ob_parH', e => e.innerText)), 'appointment fields: the two questions and the calendar hint');
    await click(page, 'input[name=ob_meet][value=customer_site]');
    ok(await page.$eval('#ob_apptBox', e => e.hidden), 'appointment fields: hidden at the customer’s address (arrival windows)');
    await click(page, 'input[name=ob_meet][value=business_site]');
    ok(!(await page.$eval('#ob_apptBox', e => e.hidden)), 'appointment fields: back for appointments at the business');
    await page.select('#ob_slot', '60'); await page.select('#ob_par', '2');
    await click(page, '[data-save="faq"]');
    gt = await gTenant();
    ok(gt.config.booking.slot_minutes === 60 && gt.config.booking.max_parallel === 2 && gt.config.booking.location_mode === 'business_site',
      'appointment length 1 hour and 2 at the same time saved into the live config [' + [gt.config.booking.slot_minutes, gt.config.booking.max_parallel].join() + ']');
    await portal(page, 'onboarding'); await openStep(page, 'faq');
    ok((await page.$eval('#ob_slot', e => e.value)) === '60' && (await page.$eval('#ob_par', e => e.value)) === '2', 'appointment fields: the saved values are shown');
    await click(page, 'input[name=ob_meet][value=phone]'); await click(page, '[data-save="faq"]');
    // the revert (fixed 2026-11-29): an admin's edit of the meeting type, the kind of business and the 911 mode, made while the
    // owner's form is open, survives the owner's next saves of the two steps (the form sends neither its old meeting type nor
    // those keys, and the step copies follow the admin's config)
    await page.evaluate(async id => { const dd = JSON.parse(localStorage.getItem('aplp_mock_db_v1')), c = dd.tenants.find(x => x.id === id).client_id;
      const items = dd.onboarding_items.filter(o => o.client_id === c);
      await window.Backend.updateOnboarding(items.find(o => o.key === 'faq').id, null, { trade: 'hair and beauty', niche: 'general' });
      await window.Backend.updateOnboarding(items.find(o => o.key === 'alerts').id, null, { life_safety: 'present_danger' }); }, gr.tenant_id);
    await portal(page, 'onboarding'); await openStep(page, 'faq');
    await page.evaluate(id => window.StartMock.admin.adminEditTenant(id, { booking: { location_mode: 'video' }, business: { trade: 'barbershop' }, emergency: { life_safety: 'words' } }), gr.tenant_id);
    await setVal(page, '#ob_services', 'Haircut, Color, Blowout');
    await click(page, '[data-save="faq"]');
    await openStep(page, 'alerts');
    await setVal(page, '#ob_kw', 'running late');
    await click(page, '[data-save="alerts"]');
    gt = await gTenant();
    ok(gt.config.booking.location_mode === 'video' && gt.config.booking.job_types.length === 3 && gt.config.business.trade === 'barbershop' &&
       gt.config.emergency.life_safety === 'words' && gt.config.emergency.keywords.join() === 'running late',
      'the admin’s meeting type, kind of business and 911 mode survive the owner’s saves [' + [gt.config.booking.location_mode, gt.config.business.trade, gt.config.emergency.life_safety].join() + ']');
    await portal(page, 'onboarding'); await openStep(page, 'faq');
    ok((await meetLabels())[3] === 'video=By video call: I send the link*', 'meeting type: the newer value is what the form shows');
    if (SHOTS) for (const w of [1440, 390]) {   // the control itself (an element shot: the step re-renders after a resize)
      await page.setViewport({ width: w, height: 900 }); await sleep(150);
      const el = await page.$('#ob-faq'); if (el) await el.screenshot({ path: path.join(SHOTS, `portal-general-meeting-type-${w}.png`) });
    }
    await page.setViewport({ width: 390, height: 844 });
    ok((await overflow(page)).length === 0, 'general checklist: no overflow');
    await portal(page, 'requests');
    ptxt = await page.$eval('#panel', e => e.innerText);
    ok((await page.$eval('#reqTitle', e => e.placeholder)) === 'Add a question about parking' && !TRADE_WORDS.test(ptxt), 'requests: neutral example, no trade wording');
    await page.evaluate(id => window.StartMock.admin.setUsage(id, 100), gr.tenant_id); await portal(page, 'billing');
    ptxt = await page.$eval('#panel', e => e.innerText);
    ok(/in message mode/.test(ptxt) && /It doesn’t book appointments or answer other questions\./.test(ptxt) && !TRADE_WORDS.test(ptxt), 'billing: message mode says appointments, no trade wording');
    ok((await overflow(page)).length === 0, 'general billing: no overflow');
    await shot(page, 'portal-general-billing', '#mmH');
    // the trades keep their words: the home-services client above still reads "Emergencies & alerts" and the on-call wording
    await page.evaluate(() => window.Backend.signOut());
    await signIn(page, '/start/', 'dana@coolbreeze.test');
    await portal(page, 'onboarding');
    await page.evaluate(() => document.querySelectorAll('.obstep').forEach(x => { x.open = true; })); await sleep(80);
    ptxt = await page.$eval('#panel', e => e.innerText);
    ok(ptxt.includes('Emergencies & alerts') && (await page.$eval('label[for=ob_kw]', e => e.innerText)) === 'Emergency words' && (await page.$eval('label[for=oboc]', e => e.innerText)) === 'On-call number (optional)' &&
       !(await page.$eval('#ob_areaBox', e => e.hidden)), 'home services unchanged: emergency words, on-call number, the area field');
    await setVal(page, '#ob_kw', '');
    await click(page, '[data-save="alerts"]');
    ok(/Add at least one emergency word\./.test(await page.$eval('#msg_alerts', e => e.innerText)), 'home services still needs at least one emergency word');

    // ---------------------------------------------------------------- admin "Subscriptions"
    console.log('admin');
    await page.evaluate(() => window.Backend.signOut());
    await signIn(page, '/start/admin/', await page.evaluate(() => window.StartMock.MOCK_ADMIN_EMAIL()));
    await page.waitForSelector('#digest');
    await page.goto(BASE + '/start/admin/#subscriptions', { waitUntil: 'load' });
    await page.waitForSelector('.subs .sub', { timeout: 5000 });
    let txt = await page.$eval('#subsBody', e => e.innerText);
    ok(txt.includes('Cool Breeze HVAC') && txt.includes(biz.name) && txt.includes('Phone number') && txt.includes('Go-live check') && txt.includes('Done'), 'admin: subscription, plan, jobs');
    ok(txt.includes('Dry run') && txt.includes('Not used'), 'admin: dry-run flag + money-back not used');
    ok(txt.includes('Forwarding unverified (self-confirmed)') && (await page.$$('[data-fwd-unverified]')).length === 1, 'admin: self-confirmed forwarding shows the unverified badge');
    ok((await db(page)).outbox.filter(m => m.template === 'admin_provisioning_alert' && (m.payload || {}).step === 'forwarding_self_confirmed').length === 1,
       'admin: one forwarding_self_confirmed alert to Meir');
    await click(page, '[data-moneyback]'); await sleep(300);
    txt = await page.$eval('#subsBody', e => e.innerText);
    ok(/Used on /.test(txt), 'admin: money-back recorded');
    await click(page, '[data-retry="golive_sim"]'); await sleep(300);
    ok((await db(page)).provisioning_jobs.find(j => j.kind === 'golive_sim').status === 'pending', 'admin: retry queues the job again');
    await page.evaluate(() => { const k = 'aplp_mock_db_v1', d = JSON.parse(localStorage.getItem(k)); const it = d.onboarding_items.find(o => o.key === 'forward_calls');
      it.data = Object.assign({}, it.data, { verified: 'forwarded_from', unverified: false }); localStorage.setItem(k, JSON.stringify(d)); });
    await page.reload({ waitUntil: 'load' }); await page.waitForSelector('.subs .sub', { timeout: 5000 });
    ok(!(await page.$eval('#subsBody', e => e.innerText)).includes('Forwarding unverified') && (await page.$$('[data-fwd-unverified]')).length === 0,
       'admin: a verified forward shows no badge');
    // the same three states the owner sees (2026-11-29): connected with what proved it, then lost after a failed re-check
    ok((await page.$$('[data-fwd-state="connected"]')).length === 1 && /Call forwarding\s+Connected: a real call came through the business line · only missed calls · line: verizon/.test(await page.$eval('#subsBody', e => e.innerText)),
       'admin: forwarding connected, with the proof, the choice and the line');
    await page.evaluate(() => { const k = 'aplp_mock_db_v1', d = JSON.parse(localStorage.getItem(k)); const it = d.onboarding_items.find(o => o.key === 'forward_calls');
      it.data = Object.assign({}, it.data, { lost_at: new Date().toISOString(), probe: { id: 'p', status: 'done', outcome: 'no_answer', finished_at: new Date().toISOString() } }); localStorage.setItem(k, JSON.stringify(d)); });
    await page.reload({ waitUntil: 'load' }); await page.waitForSelector('.subs .sub', { timeout: 5000 });
    ok((await page.$$('[data-fwd-state="not_connected"]')).length >= 1 && /Forwarding not connected \(lost\)/.test(await page.$eval('#subsBody', e => e.innerText)) && /last check: rang out, not forwarded/.test(await page.$eval('#subsBody', e => e.innerText)),
       'admin: a lost connection is red, with the last check');
    ok((await overflow(page)).length === 0, 'admin subscriptions: no overflow');
    await sleep(3500);   // let the toast go before the screenshot
    await shot(page, 'admin-subscriptions');
    ok(errors.length === 0, 'no console errors' + (errors.length ? ': ' + errors.slice(0, 3).join(' | ') : ''));
  } finally {
    await browser.close();
    server.close();
  }
  console.log(`${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
}
main().catch(e => { console.error(e); process.exit(1); });
