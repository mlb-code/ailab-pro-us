// E2E for the number guards (20261204100500_us_number_guards.sql, owner decision 2026-12-01) on the MOCK backend:
//   1. the daily limit of automatic number purchases: the next sign-up's number waits; the customer's forwarding step says it is
//      taking longer (truthful, no spinner promising "a moment"); the owner gets one approval e-mail; the admin link
//      #subscriptions/<client> opens that client with "Approve number" focused; approving buys it;
//   2. a failed payment before the number: the number waits the same way, the reason is listed;
//   3. the early release of a never-paid trial number (failed payment, no calls): its own warning e-mail, a day of notice, not
//      shown as "restart your plan" in the portal, labelled in the admin, and a call cancels it.
//   0. the number on demand (20261204100700_us_number_on_demand.sql): nothing claimable at sign-up (a tick buys nothing, the
//      checklist promises nothing), opening call forwarding asks once (reopened, a second tab, two requests at once: one
//      purchase), the admin's "Buy now", the kill switch (off = bought at sign-up again). Sections 1-3 ask for the number right
//      after sign-up (signUp: the owner opens call forwarding), so the guards are tested after the request.
//   node tools/e2e_number_guards.mjs        (own static server on E2E_PORT)
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer';
import { chromePath } from './_chrome.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE = path.resolve(HERE, '../site');
const PORT = +(process.env.E2E_PORT || 8973);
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
let pass = 0, fail = 0;
function ok(cond, name) { if (cond) pass++; else { fail++; console.log('  FAIL ' + name); } }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const errors = [];
// the checklist (not the setup assistant): the shipped brand.json with the assistant off
const BRAND = { ...JSON.parse(fs.readFileSync(path.join(SITE, 'assets/brand.json'), 'utf8')), setup_agent: { enabled: false } };
async function newPage(browser) {
  const page = await browser.newPage();
  await page.setViewport({ width: 390, height: 844 });
  await page.setRequestInterception(true);
  page.on('request', r => /fonts\.(googleapis|gstatic)\.com/.test(r.url()) ? r.respond({ status: 200, contentType: 'text/css', body: '' })
    : r.url().split('?')[0] === BASE + '/assets/brand.json' ? r.respond({ status: 200, contentType: 'application/json', body: JSON.stringify(BRAND) })
    : r.continue());
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', e => errors.push('uncaught: ' + e.message));
  page.on('dialog', d => d.accept());
  return page;
}
const db = page => page.evaluate(() => window.StartMock.admin.db());
const waitFor = (page, fn, arg, timeout = 6000) => page.waitForFunction(fn, { timeout }, arg).then(() => true).catch(() => false);
let nav = 0;
async function portal(page) {
  await page.goto(BASE + '/start/?r=' + (++nav) + '#onboarding', { waitUntil: 'load' });
  await page.waitForSelector('[role=tablist]');
  await page.evaluate(() => { const d = document.querySelector('#ob-forward_calls'); if (d && !d.open) d.open = true; });
  await waitFor(page, () => document.querySelector('#fw') && !/Loading your steps/.test(document.querySelector('#fw').innerText));
}
async function signUp(page, email, company, phone, ask = true) {
  await page.goto(BASE + '/start/?mock=1&r=' + (++nav), { waitUntil: 'load' });
  await page.evaluate(() => (window.Backend || window.AdminBackend).signOut().catch(() => {}));
  await page.goto(BASE + '/start/?mock=1&r=' + (++nav), { waitUntil: 'load' });
  await page.waitForSelector('#email');
  await page.type('#email', email); await page.click('#sendBtn');
  await page.waitForSelector('#mockCode');
  await page.type('#code', await page.$eval('#mockCode', e => e.textContent));
  await page.waitForSelector('#profileForm');
  await page.type('#p_full_name', 'Dana Miller'); await page.type('#p_company', company); await page.type('#p_phone', phone);
  await page.click('#pSave');
  await page.waitForSelector('[role=tablist]');
  const r = await page.evaluate(() => window.Backend.mockCheckout('FR_PRO', 7));
  if (ask) await page.evaluate(() => window.StartMock.admin.requestNumber());   // the owner opens call forwarding (the number on demand)
  return r.client_id;
}
async function adminPage(page, hash) {
  await page.evaluate(() => (window.Backend || window.AdminBackend).signOut().catch(() => {}));
  await page.goto(BASE + '/start/admin/?mock=1&r=' + (++nav), { waitUntil: 'load' });
  await page.waitForSelector('#email');
  await page.type('#email', await page.evaluate(() => window.StartMock.MOCK_ADMIN_EMAIL()));
  await page.click('#sendBtn');
  await page.waitForSelector('#mockCode');
  await page.type('#code', await page.$eval('#mockCode', e => e.textContent));
  await page.click('#verifyBtn');
  await page.waitForSelector('#digest');
  await page.goto(BASE + '/start/admin/?r=' + (++nav) + hash, { waitUntil: 'load' });
  await page.waitForSelector('.subs .sub', { timeout: 6000 });
}
const DELAYED = 'Getting your receptionist’s phone number is taking longer than usual. We’re on it. The number appears here as soon as it’s ready.';

async function main() {
  await serve();
  const browser = await puppeteer.launch({ executablePath: chromePath(), headless: true, args: ['--no-first-run'] });
  try {
    const page = await newPage(browser);
    await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await page.evaluate(() => window.StartMock.admin.reset());
    ok(JSON.stringify(await page.evaluate(() => window.StartMock.admin.numberGuards({}))) ===
       JSON.stringify({ number_auto_daily_cap: 3, number_hold_on_payment_failure: true, early_release_enabled: true, early_release_days: 3, number_on_demand: true }),
       'the shipped settings: 3 numbers a day, hold on a failed payment, early release after 3 days, the number on demand');

    // ================================================================ 0. the number on demand
    console.log('number on demand');
    const c0 = await signUp(page, 'zed@zero.test', 'Zero Air', '(713) 555-0109', false);
    let j0 = (await db(page)).provisioning_jobs.find(j => j.client_id === c0 && j.kind === 'number');
    ok(j0.status === 'deferred' && (await page.evaluate(() => window.StartMock.admin.runtimeTick())).done === 0 && !(await db(page)).tenants.find(t => t.client_id === c0).twilio_number,
      'sign-up: the number job waits (deferred), a tick buys nothing');
    await page.goto(BASE + '/start/?r=' + (++nav) + '#onboarding', { waitUntil: 'load' }); await page.waitForSelector('#ob-forward_calls'); await sleep(300);
    ok(!/getting your receptionist’s phone number/.test(await page.$eval('#autoGoLive', e => e.innerText)) && /Go-live is automatic: finish the 5 steps left/.test(await page.$eval('#autoGoLive', e => e.innerText)) &&
       (await db(page)).provisioning_jobs.find(j => j.client_id === c0 && j.kind === 'number').status === 'deferred',
      'the checklist with call forwarding closed: no "getting your number" line, nothing asked for');
    await page.evaluate(() => { document.querySelector('#ob-forward_calls').open = true; }); await sleep(400);
    ok((await page.$eval('#fw_numwait', e => e.dataset.wait + '|' + e.innerText.trim()).catch(() => '')) === 'working|Your receptionist’s number is on its way and appears here by itself in a moment.' &&
       /getting your receptionist’s phone number/.test(await page.$eval('#autoGoLive', e => e.innerText)), 'call forwarding opened: the number is on its way, with the spinner');
    // the same moment in a second tab, and two requests at once: still one request
    const r2 = await page.evaluate(() => Promise.all([window.Backend.requestNumber('portal'), window.Backend.requestNumber('setup_chat')]));
    let d0 = await db(page);
    ok(d0.provisioning_jobs.find(j => j.client_id === c0 && j.kind === 'number').status === 'pending' && r2.every(x => x.status === 'working' && !x.requested) &&
       d0.events.filter(e => e.type === 'number_requested' && e.entity_id === d0.tenants.find(t => t.client_id === c0).id).length === 1, 'asked once: queued (pending), later asks change nothing');
    ok((await page.evaluate(() => window.StartMock.admin.runtimeTick())).done === 1 && (await page.evaluate(() => window.StartMock.admin.runtimeTick())).done === 0, 'bought once');
    ok(await waitFor(page, () => !!document.querySelector('#ob_fwdnum')), 'the step fills itself in');
    // the admin: a deferred number is labelled, and "Buy now" queues it
    const c0b = await signUp(page, 'yan@zero.test', 'Zero Two Air', '(713) 555-0108', false);
    await adminPage(page, '#subscriptions/' + c0b);
    const card0 = await page.$eval('.sub--sel', e => e.innerText);
    ok(/Bought when the client reaches call forwarding/.test(card0) && /Buy now/.test(card0), 'admin: the deferred number and "Buy now"');
    await page.$eval('.sub--sel [data-retry="number"]', b => b.click()); await sleep(400);
    ok((await db(page)).provisioning_jobs.find(j => j.client_id === c0b && j.kind === 'number').status === 'pending', 'admin "Buy now": queued');
    // a plan that is not running (paused here) before any number was bought: opening call forwarding asks, nothing is bought,
    // and the step says so truthfully (not "taking longer than usual", no spinner); the go-live line says the same
    const c0p = await signUp(page, 'pia@zero.test', 'Zero Paused Air', '(713) 555-0106', false);
    await page.evaluate(() => window.StartMock.admin.billing({ status: 'paused' }));
    await portal(page); await sleep(400);
    const OFF = 'Your receptionist’s number is set up once your plan is active again.';
    ok((await page.$eval('#fw_numwait', e => e.dataset.wait + '|' + e.innerText.trim()).catch(() => '')) === 'inactive|' + OFF && !(await page.$('#fw_numwait .fw-spin')) &&
       !/taking longer than usual/.test(await page.$eval('#fw', e => e.innerText)), 'paused plan: the forwarding step says the number comes once the plan is active again');
    ok(!/getting your receptionist’s phone number|taking longer/i.test(await page.$eval('#autoGoLive', e => e.innerText)), 'paused plan: the go-live line promises no number');
    await page.evaluate(() => window.StartMock.admin.runtimeTick());   // (buys the "Buy now" one above, never this one)
    const dp = await db(page);
    ok(dp.provisioning_jobs.find(j => j.client_id === c0p && j.kind === 'number').status === 'deferred' && !dp.tenants.find(t => t.client_id === c0p).twilio_number,
       'paused plan: still deferred, nothing bought');
    // the kill switch: off = the number is queued at sign-up again (bought by the next tick / kick)
    await page.evaluate(() => window.StartMock.admin.numberGuards({ number_on_demand: false }));
    const c0c = await signUp(page, 'xia@zero.test', 'Zero Three Air', '(713) 555-0107', false);
    ok((await db(page)).provisioning_jobs.find(j => j.client_id === c0c && j.kind === 'number').status === 'pending', 'switch off: queued at sign-up, as before');
    await page.evaluate(() => window.StartMock.admin.numberGuards({ number_on_demand: true }));
    await page.evaluate(() => window.StartMock.admin.runtimeTick());   // (the ones queued above: today's count is 3 now)
    ok(errors.length === 0, 'no console errors (number on demand)' + (errors.length ? ': ' + errors.slice(0, 3).join(' | ') : ''));
    await page.evaluate(() => window.StartMock.admin.reset());

    // ================================================================ 1. the daily limit (1 here)
    console.log('daily limit');
    await page.evaluate(() => window.StartMock.admin.numberGuards({ number_auto_daily_cap: 1 }));
    await signUp(page, 'ann@one.test', 'One Air', '(713) 555-0101');
    ok((await page.evaluate(() => window.StartMock.admin.runtimeTick())).done === 1, 'the first number of the day is bought');
    const cid = await signUp(page, 'ben@two.test', 'Two Air', '(713) 555-0102');
    const t1 = await page.evaluate(() => window.StartMock.admin.runtimeTick());
    let d = await db(page), job = d.provisioning_jobs.find(j => j.client_id === cid && j.kind === 'number');
    ok(t1.held === 1 && job.status === 'held' && job.last_error === 'needs_approval: daily_cap' && !d.tenants.find(t => t.client_id === cid).twilio_number,
       'the second one waits (needs_approval: daily_cap), no number');
    const mails = d.outbox.filter(m => m.template === 'admin_provisioning_alert' && (m.payload || {}).step === 'number_approval');
    ok(mails.length === 1 && JSON.stringify(mails[0].payload.reasons) === '["daily_cap"]' && mails[0].payload.client_id === cid, 'one approval e-mail to the owner, with the reason');
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    ok((await db(page)).provisioning_jobs.find(j => j.client_id === cid && j.kind === 'number').status === 'held', 'another tick buys nothing');
    // the customer: a truthful waiting state, no spinner promising "a moment"
    await portal(page);
    ok((await page.$eval('#fw_numwait', e => e.dataset.wait + '|' + e.innerText.trim()).catch(() => '')) === 'delayed|' + DELAYED && !(await page.$('#fw_numwait .fw-spin')),
       'forwarding step: "taking longer than usual", no spinner');
    ok((await page.$eval('#autoGoLive', e => e.innerText)).includes(DELAYED), 'the go-live line says the same');
    // the owner: the e-mail's link opens that client, "Approve number" focused; "Retry" is not offered for it
    await adminPage(page, '#subscriptions/' + cid);
    const card = await page.$eval('.sub--sel', e => ({ id: e.dataset.sub, text: e.innerText, focused: document.activeElement && document.activeElement.dataset.approve }));
    ok(card.id === cid && card.focused === cid, 'admin: the linked client is selected and "Approve number" has the focus');
    ok(/Waiting for your approval/.test(card.text) && /Not bought because the daily limit of automatic number purchases was reached\./.test(card.text), 'admin: why it waits');
    ok(!(await page.$('.sub--sel [data-retry="number"]')), 'admin: no "Retry" for a number that waits for approval');
    // "Retry: setup" does not buy it either
    await page.$eval('.sub--sel [data-retry="setup"]', b => b.click()); await sleep(400);
    ok((await db(page)).provisioning_jobs.find(j => j.client_id === cid && j.kind === 'number').status === 'held', '"Retry: setup" keeps it waiting');
    await page.waitForSelector('.sub--sel [data-approve], [data-sub="' + cid + '"] [data-approve]');
    await page.$eval('[data-sub="' + cid + '"] [data-approve]', b => b.click()); await sleep(500);
    job = (await db(page)).provisioning_jobs.find(j => j.client_id === cid && j.kind === 'number');
    ok(job.status === 'pending' && !!job.approved_at, 'approved: queued again');
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    ok(!!(await db(page)).tenants.find(t => t.client_id === cid).twilio_number, 'and bought although the limit is reached');
    ok(errors.length === 0, 'no console errors so far' + (errors.length ? ': ' + errors.slice(0, 3).join(' | ') : ''));

    // ================================================================ 2. a failed payment before the number
    console.log('failed payment');
    await page.evaluate(() => window.StartMock.admin.numberGuards({ number_auto_daily_cap: 50 }));
    const cid3 = await signUp(page, 'cy@three.test', 'Three Air', '(713) 555-0103');
    await page.evaluate(() => window.StartMock.admin.paddlePaymentFailed(0));
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    d = await db(page); job = d.provisioning_jobs.find(j => j.client_id === cid3 && j.kind === 'number');
    ok(job.status === 'held' && job.last_error === 'needs_approval: payment_failed' &&
       d.outbox.some(m => (m.payload || {}).step === 'number_approval' && m.payload.client_id === cid3 && JSON.stringify(m.payload.reasons) === '["payment_failed"]'),
       'a failed payment: the number waits, the e-mail says why');
    await adminPage(page, '#subscriptions/' + cid3);
    ok(/Not bought because a payment failed before the number was bought\./.test(await page.$eval('.sub--sel', e => e.innerText)), 'admin: the payment reason');

    // ================================================================ 3. early release of a never-paid trial number
    console.log('early release');
    await page.$eval('[data-sub="' + cid3 + '"] [data-approve]', b => b.click()); await sleep(500);
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    await page.evaluate(() => (window.Backend || window.AdminBackend).signOut().catch(() => {}));
    await page.goto(BASE + '/start/?mock=1&r=' + (++nav), { waitUntil: 'load' });
    await page.waitForSelector('#email');
    await page.type('#email', 'cy@three.test'); await page.click('#sendBtn');
    await page.waitForSelector('#mockCode');
    await page.type('#code', await page.$eval('#mockCode', e => e.textContent));
    await page.waitForSelector('[role=tablist]');
    await page.evaluate(() => window.StartMock.admin.paddlePaymentFailed(4));
    await page.evaluate(() => window.StartMock.admin.billing({ status: 'past_due' }));
    const before = Date.now();
    ok((await page.evaluate(() => window.StartMock.admin.p2Tick())).warned === 1, 'a never-paid trial, payment failed 4 days ago, no calls: warned now');
    d = await db(page);
    const t3 = d.tenants.find(t => t.client_id === cid3), rel = d.number_releases.find(r => r.tenant_id === t3.id);
    ok(rel.reason === 'payment_failed' && rel.status === 'scheduled' && Math.abs(Date.parse(rel.release_at) - (before + 86400000)) < 120000, 'released a day after the warning (not 7 days)');
    ok(d.outbox.some(m => m.template === 'number_release_warning_payment'), 'its own warning e-mail');
    ok((await page.evaluate(() => window.Backend.getBilling())).number_release === null, 'the portal does not say "restart your plan" for it');
    await adminPage(page, '#subscriptions/' + cid3);
    ok(/Early release: trial payment failed, no calls/.test(await page.$eval('.sub--sel', e => e.innerText)), 'admin: labelled as an early release');
    await page.evaluate(id => window.StartMock.admin.simulateCall(id), t3.id);
    await page.evaluate(() => window.StartMock.admin.p2Tick());
    const rel2 = (await db(page)).number_releases.find(r => r.tenant_id === t3.id);
    ok(rel2.status === 'canceled' && rel2.cancel_reason === 'had_calls', 'a call cancels it');
    ok(errors.length === 0, 'no console errors' + (errors.length ? ': ' + errors.slice(0, 3).join(' | ') : ''));
  } finally {
    await browser.close(); server.close();
  }
  console.log(`\ne2e_number_guards: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
}
main().catch(e => { console.error(e); process.exit(1); });
