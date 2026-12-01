// E2E for the portal "Results" tab (appointment manager, 2026-10-23) against the MOCK backend: tab only for receptionist
// clients with a tenant, month numbers + "vs. last month", estimated value after entering the average job value
// (range checked), "Worth calling back" (message + job type, no booking since; one per number; the last 30 days, so on the
// 1st of a month yesterday's caller is still listed and a 31-day-old one is not), booking statuses
// (Booked / Moved / Confirmed by customer), No-show only for started visits + undo, other tenants refused, no texting
// claims in the panel, keyboard reachable controls, overflow 375/390/414/1280, no console errors.
//   node tools/e2e_appointments.mjs        (own static server on E2E_PORT, default 8962)
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer';
import { chromePath } from './_chrome.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE = path.resolve(HERE, '../site');
const PORT = +(process.env.E2E_PORT || 8962);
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
// The Results panel counts the tenant's LOCAL MONTH (America/Chicago), and the demo seeds go back up to 30 hours
// (seedTenant: a call 26 h ago; seedResults: bookings made 20 h / 30 h ago). Run on the real clock in the first ~30 hours
// of a Chicago month, those rows fall in the previous month and the month numbers / call-back list are legitimately
// different. So the page clock is pinned (it keeps ticking) to noon of the 15th of the current Chicago month.
// E2E_NOW=<ISO instant> pins it elsewhere, e.g. E2E_NOW=2026-12-01T10:00:00Z (04:00 Chicago on the 1st).
function pinnedNow() {
  if (process.env.E2E_NOW) { const t = Date.parse(process.env.E2E_NOW); if (!Number.isFinite(t)) throw new Error('bad E2E_NOW'); return t; }
  const p = {}; new Intl.DateTimeFormat('en-US', { timeZone: 'America/Chicago', year: 'numeric', month: '2-digit' }).formatToParts(new Date()).forEach(x => { p[x.type] = x.value; });
  return Date.parse(`${p.year}-${p.month}-15T18:00:00Z`);   // 12:00 CST / 13:00 CDT
}
// installed before any page script: new Date() / Date.now() return the pinned instant + real elapsed time
async function pinClock(page, offsetMs) {
  await page.evaluateOnNewDocument(off => {
    const RealDate = Date;
    class PinnedDate extends RealDate {
      constructor(...a) { if (a.length) super(...a); else super(RealDate.now() + off); }
      static now() { return RealDate.now() + off; }
    }
    globalThis.Date = PinnedDate;
  }, offsetMs);
}
let pass = 0, fail = 0;
function ok(cond, name) { if (cond) pass++; else { fail++; console.log('  FAIL ' + name); } }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const errors = [];
const body = page => page.evaluate(() => document.querySelector('#panel').innerText);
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
async function signIn(page, email, company) {
  await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
  await page.waitForSelector('#email');
  await page.type('#email', email); await page.click('#sendBtn');
  await page.waitForSelector('#mockCode');
  const code = await page.$eval('#mockCode', e => e.textContent);
  await page.type('#code', code);
  await page.waitForFunction(() => !document.querySelector('#codeForm'), { timeout: 5000 });
  await page.waitForSelector('#profileForm');
  await page.type('#p_full_name', 'Dani Levi'); await page.type('#p_company', company); await page.type('#p_phone', '(713) 555-0100');
  await page.click('#pSave');
  await page.waitForSelector('[role=tablist]');
}
async function openResults(page, r) {
  await page.goto(BASE + '/start/?r=' + r + '#results', { waitUntil: 'load' });
  await page.waitForSelector('#rsCalls', { timeout: 8000 });
}

async function main() {
  await serve();
  const browser = await puppeteer.launch({ executablePath: chromePath(), headless: true, args: ['--no-first-run'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 390, height: 844 });
    await page.emulateTimezone('America/Chicago');
    const pinned = pinnedNow();
    await pinClock(page, pinned - Date.now());
    console.log('page clock pinned to ' + new Date(pinned).toISOString());
    await page.setRequestInterception(true);
    page.on('request', r => /fonts\.(googleapis|gstatic)\.com/.test(r.url()) ? r.respond({ status: 200, contentType: 'text/css', body: '' }) : r.continue());
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('pageerror', e => errors.push('uncaught: ' + e.message));
    page.on('dialog', d => d.accept());

    await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await page.evaluate(() => window.StartMock.admin.reset());
    await signIn(page, 'dani@appt.test', 'Cool Breeze HVAC');
    // deposit paid, no tenant yet: no Results tab
    await page.goto(BASE + '/start/?mock_seed=deposit_paid', { waitUntil: 'load' }); await page.waitForSelector('[role=tablist]');
    ok(!(await page.$$eval('[role=tab]', t => t.map(x => x.textContent))).includes('Results'), 'no tenant: no Results tab');
    // testing + tenant + demo data
    await page.goto(BASE + '/start/?mock_seed=testing', { waitUntil: 'load' }); await page.waitForSelector('[role=tablist]');
    const tenant = await page.evaluate(() => window.StartMock.admin.seedTenant());
    await page.evaluate(() => window.StartMock.admin.seedResults());
    await openResults(page, 1);
    const tabs = await page.$$eval('[role=tab]', t => t.map(x => x.textContent));
    ok(tabs.join() === 'Home,Setup checklist,My receptionist,Results,Requests,Quotes,Billing', 'Results tab after My receptionist (' + tabs.join() + ')');
    ok(await page.$eval('#tab-results', t => t.getAttribute('aria-selected')) === 'true', 'deep link #results opens the tab');
    // numbers (seedTenant: 1 booked call + 1 message; seedResults: 2 messages with job types, 1 moved booking, 1 past visit)
    const txt = await body(page);
    const num = id => page.$eval('#' + id + ' .rs__v', e => e.textContent);
    ok(await num('rsCalls') === '4', 'calls answered = 4 (' + await num('rsCalls') + ')');
    // bookings made this month: Maria (seedTenant) + Tess (original, moved: counted once) + Sam = 3
    ok(await num('rsBooked') === '3', 'booked = 3, a moved visit counted once (' + await num('rsBooked') + ')');
    ok(/vs\. last month/.test(txt), 'month-over-month shown');
    ok(/Confirmed by customer/.test(txt) && /Moved \/ cancelled/.test(txt) && /No-shows/.test(txt), 'appointment numbers shown');
    ok(/Enter your average job value/.test(txt), 'no average job value yet: hint, no dollar value');
    ok(!/\btext(s|ing)?\b|\bSMS\b/i.test(txt), 'no texting claims in the Results panel');
    // worth calling back: the two message calls with a job type; the seedTenant message call has no job type
    const back = await page.$$eval('#rsBack li', ls => ls.map(l => l.innerText));
    ok(back.length === 2 && /AC repair/.test(back[0]) && /Maintenance/.test(back[1]), 'worth calling back: 2 calls, newest first (' + back.length + ')');
    ok(await page.$$eval('#rsBack a[href^="tel:+1"]', a => a.length) === 2, 'call-back numbers are tap-to-call links');
    // booking statuses
    ok(/Moved/.test(txt) && /Confirmed by customer/.test(await page.$eval('#rsBookings', e => e.innerText)), 'booking statuses: Moved + Confirmed by customer');
    const noShowBtns = await page.$$('[data-noshow]');
    ok(noShowBtns.length === 1, 'No-show button only for the started visit (' + noShowBtns.length + ')');
    ok((await overflow(page)).length === 0, 'Results: no overflow 375/390/414/1280');

    // average job value: range check, then the estimated value
    await page.$eval('#rsAvg', e => { e.value = '0'; }); await page.click('#rsAvgForm button[type=submit]'); await sleep(150);
    ok(/between 1 and 100,000/.test(await page.$eval('#rsAvgMsg', e => e.innerText)), 'average job value: 0 refused');
    await page.$eval('#rsAvg', e => { e.value = '350'; }); await page.click('#rsAvgForm button[type=submit]');
    await page.waitForFunction(() => /\$1,050/.test(document.querySelector('#rsValue').innerText), { timeout: 5000 }).catch(() => null);
    ok(/\$1,050 estimated value/.test(await page.$eval('#rsValue', e => e.innerText)), 'estimated value = 3 x $350');
    ok((await db(page)).runtime_state.some(r => r.key === 'roi:' + tenant.id + ':avg_job_value_usd' && r.value === 350), 'stored under the runtime key roi:<tenant>:avg_job_value_usd');

    // no-show + undo (keyboard)
    await page.focus('[data-noshow]'); await page.keyboard.press('Enter');
    await page.waitForSelector('[data-undo-noshow]', { timeout: 5000 }).catch(() => null);
    let d1 = await db(page);
    ok(d1.bookings.some(b => b.customer_name === 'Sam Lee' && b.status === 'no_show'), 'No-show saved (keyboard)');
    ok(await page.$eval('#rsBookings', e => /No-show/.test(e.innerText)), 'No-show pill shown');
    await page.click('[data-undo-noshow]'); await page.waitForSelector('[data-noshow]', { timeout: 5000 }).catch(() => null);
    d1 = await db(page);
    ok(d1.bookings.some(b => b.customer_name === 'Sam Lee' && b.status === 'confirmed'), 'No-show undone');
    ok(d1.events.filter(e => /^booking_no_show/.test(e.type) && e.client_visible).length === 2, 'no-show changes logged (client visible)');
    // backend guards (same codes as the SQL)
    const future = d1.bookings.find(b => b.customer_name === 'Tess Brown' && b.status === 'confirmed');
    ok(await page.evaluate(id => window.Backend.markNoShow(id, true).then(() => 'ok', e => e.message), future.id) === 'visit_not_started', 'future visit: no-show refused');
    const moved = d1.bookings.find(b => b.status === 'rescheduled');
    ok(await page.evaluate(id => window.Backend.markNoShow(id, true).then(() => 'ok', e => e.message), moved.id) === 'bad_status', 'moved visit: no-show refused');
    const other = await page.evaluate(() => { const x = window.StartMock.admin.db(); const t = { id: crypto.randomUUID(), client_id: crypto.randomUUID(), slug: 'other-co', status: 'live', config: { business: { timezone: 'America/Chicago' } } }; x.tenants.push(t); x.bookings.push({ id: crypto.randomUUID(), tenant_id: t.id, status: 'confirmed', start_at: new Date(Date.now() - 3600000).toISOString(), created_at: new Date().toISOString() }); localStorage.setItem('aplp_mock_db_v1', JSON.stringify(x)); return { t: t.id, b: x.bookings[x.bookings.length - 1].id }; });
    ok(await page.evaluate(id => window.Backend.getResults(id).then(() => 'ok', e => e.message), other.t) === 'not_your_tenant', 'other tenant: results refused');
    ok(await page.evaluate(id => window.Backend.markNoShow(id, true).then(() => 'ok', e => e.message), other.b) === 'not_your_tenant', 'other tenant: no-show refused');
    ok(await page.evaluate(id => window.Backend.setAvgJobValue(id, 100).then(() => 'ok', e => e.message), other.t) === 'not_your_tenant', 'other tenant: job value refused');

    // a later booking from a call-back number removes it from the list
    await page.evaluate(() => { const x = window.StartMock.admin.db(); const c = x.calls.find(k => k.call_sid === 'CA-results-1'); x.bookings.push({ id: crypto.randomUUID(), tenant_id: c.tenant_id, contact_e164: c.from_e164, customer_name: 'Came back', job_type: 'AC repair', status: 'confirmed', start_at: new Date(Date.now() + 86400000).toISOString(), created_at: new Date().toISOString() }); localStorage.setItem('aplp_mock_db_v1', JSON.stringify(x)); });
    await openResults(page, 2);
    ok((await page.$$eval('#rsBack li', ls => ls.length)) === 1, 'caller who booked later is no longer worth calling back');
    // My receptionist: human status labels, unchanged layout
    await page.click('#tab-receptionist'); await sleep(200);
    ok(/Moved/.test(await body(page)), 'My receptionist: booking status shown as "Moved"');
    await page.close();

    // "Worth calling back" covers the last 30 days, not the calendar month (20261204100600_us_callback_rolling_window.sql).
    // Same data, read on the 1st of the NEXT Chicago month (10:00 UTC = 04:00 CST / 05:00 CDT): a message left on the last
    // day of the pinned month (04:00 UTC on the 1st = 22:00 / 23:00 the evening before) is still listed, one 31 days old is not;
    // the month numbers start again from zero.
    const pp = {}; new Intl.DateTimeFormat('en-US', { timeZone: 'America/Chicago', year: 'numeric', month: 'numeric' }).formatToParts(new Date(pinned)).forEach(x => { pp[x.type] = x.value; });
    const ny = +pp.month === 12 ? +pp.year + 1 : +pp.year, nm = +pp.month === 12 ? 1 : +pp.month + 1, first = `${ny}-${String(nm).padStart(2, '0')}-01`;
    const onFirst = Date.parse(first + 'T10:00:00Z'), lastDay = new Date(Date.parse(first + 'T04:00:00Z')).toISOString(), old = new Date(onFirst - 31 * 86400000).toISOString();
    const p2 = await browser.newPage();
    await p2.setViewport({ width: 390, height: 844 });
    await p2.emulateTimezone('America/Chicago');
    await pinClock(p2, onFirst - Date.now());
    await p2.setRequestInterception(true);
    p2.on('request', r => /fonts\.(googleapis|gstatic)\.com/.test(r.url()) ? r.respond({ status: 200, contentType: 'text/css', body: '' }) : r.continue());
    p2.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    p2.on('pageerror', e => errors.push('uncaught: ' + e.message));
    p2.on('dialog', d => d.accept());
    await p2.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await p2.evaluate((tid, lastDay, old) => {
      const x = window.StartMock.admin.db();
      const call = (sid, phone, at, summary) => ({ id: crypto.randomUUID(), tenant_id: tid, call_sid: sid, from_e164: phone, started_at: at, duration_s: 60, outcome: 'message',
        job_type: 'AC repair', summary, transcript: [], created_at: at });
      x.calls.push(call('CA-results-last-day', '+18325550194', lastDay, 'Left a message on the last day of the month.'),
        call('CA-results-old', '+18325550195', old, 'Left a message 31 days ago.'));
      localStorage.setItem('aplp_mock_db_v1', JSON.stringify(x));
    }, tenant.id, lastDay, old);
    await openResults(p2, 3);
    const back2 = await p2.$$eval('#rsBack a[href^="tel:"]', a => a.map(e => e.getAttribute('href')));
    ok(back2[0] === 'tel:+18325550194', 'on the 1st: a message from the last day of the previous month is still worth calling back (' + back2.join() + ')');
    ok(!back2.includes('tel:+18325550195'), 'on the 1st: a message older than 30 days is not listed');
    ok(!back2.includes('tel:+18325550190'), 'on the 1st: the caller who booked later stays off the list');
    ok(await p2.$eval('#rsCalls .rs__v', e => e.textContent) === '0', 'on the 1st: the month numbers stay calendar-month (calls answered = 0)');
    ok(/last 30 days/.test(await p2.$eval('#panel', e => e.innerText)), 'the list says "last 30 days"');
    await p2.close();
  } finally {
    await browser.close();
    if (server) server.close();
  }
  ok(errors.length === 0, 'no console errors (' + errors.slice(0, 3).join(' | ') + ')');
  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
}
main().catch(e => { console.error(e); if (server) server.close(); process.exit(1); });
