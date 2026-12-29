// E2E for the call-forwarding step (design 2026-11-29, the fast path) on the MOCK backend: who you pay for the line (short
// list / detected + one-tap confirm), "Only calls I miss" / "Every call", the dial button with Copy beside it and a QR code
// on a computer, the automatic check call and each of its results (connected, answered elsewhere + Live Voicemail help on an
// iPhone, rang out + the other code, the manual test while no check number exists), the truthful status (Connected only with
// proof; "Not confirmed yet" when the owner says so; Not connected), own number, the steps by e-mail, "Do it with me", "Skip
// for now" + its reminder, go-live, and that customer copy never says "conditional" or "provider".
//   node tools/e2e_forwarding.mjs        (own static server on E2E_PORT)      SHOTS_DIR=<dir> saves fw-* screenshots
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer';
import { chromePath } from './_chrome.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE = path.resolve(HERE, '../site');
const PORT = +(process.env.E2E_PORT || 8971);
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
let pass = 0, fail = 0;
function ok(cond, name) { if (cond) pass++; else { fail++; console.log('  FAIL ' + name); } }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const errors = [];
// this suite tests the checklist step: the setup assistant is served off whatever the shipped brand.json says
const BRAND = { ...JSON.parse(fs.readFileSync(path.join(SITE, 'assets/brand.json'), 'utf8')), setup_agent: { enabled: false } };
const UA = { ios: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1',
  android: 'Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36',
  desktop: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' };
async function newPage(browser, ua) {
  const page = await browser.newPage();
  await page.setUserAgent(UA[ua || 'desktop']);
  await page.setViewport({ width: 390, height: 844 });
  await page.emulateTimezone('America/Chicago');
  await page.setRequestInterception(true);
  page.on('request', r => /fonts\.(googleapis|gstatic)\.com/.test(r.url()) ? r.respond({ status: 200, contentType: 'text/css', body: '' })
    : r.url().split('?')[0] === BASE + '/assets/brand.json' ? r.respond({ status: 200, contentType: 'application/json', body: JSON.stringify(BRAND) })
    : r.continue());
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', e => errors.push('uncaught: ' + e.message));
  return page;
}
const db = page => page.evaluate(() => window.StartMock.admin.db());
const item = async page => (await db(page)).onboarding_items.find(o => o.key === 'forward_calls');
const fwText = page => page.$eval('#ob-forward_calls', e => e.innerText);
const has = (page, sel) => page.$(sel).then(x => x !== null);
const waitFor = (page, fn, arg, timeout = 6000) => page.waitForFunction(fn, { timeout }, arg).then(() => true).catch(() => false);
const waitState = (page, st) => waitFor(page, s => { const b = document.querySelector('#fw_state'); return b && b.dataset.state === s && !document.querySelector('#fw_wait'); }, st);
let nav = 0;
async function portal(page, query) {
  await page.goto(BASE + '/start/?r=' + (++nav) + (query || '') + '#onboarding', { waitUntil: 'load' });
  await page.waitForSelector('[role=tablist]');
  await page.evaluate(() => { const d = document.querySelector('#ob-forward_calls'); if (d && !d.open) d.open = true; });
  await waitFor(page, () => document.querySelector('#fw') && !/Loading your steps/.test(document.querySelector('#fw').innerText));
}
async function click(page, sel) { await page.waitForSelector(sel, { timeout: 4000 }); await page.$eval(sel, b => b.click()); await sleep(220); }
async function signUp(page, email, company, phone) {
  await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
  await page.waitForSelector('#email');
  await page.type('#email', email); await page.click('#sendBtn');
  await page.waitForSelector('#mockCode');
  await page.type('#code', await page.$eval('#mockCode', e => e.textContent));
  await page.waitForSelector('#profileForm');
  await page.type('#p_full_name', 'Dana Miller'); await page.type('#p_company', company); await page.type('#p_phone', phone);
  await page.click('#pSave');
  await page.waitForSelector('[role=tablist]');
  await page.evaluate(() => window.Backend.mockCheckout('FR_PRO', 14));
}
// the mock keeps the server's cap of checks per hour: a long test clears the log between scenes
const clearLog = page => page.evaluate(() => { const k = 'aplp_mock_db_v1', d = JSON.parse(localStorage.getItem(k)); d.onboarding_items.forEach(o => { if (o.key === 'forward_calls' && o.data) delete o.data.probe_log; }); localStorage.setItem(k, JSON.stringify(d)); });
const probe = (page, outcome, ms) => page.evaluate((o, m) => window.StartMock.admin.probe(o, m, 0), outcome, ms == null ? 350 : ms);
const BANNED = /\bconditional\b|\bproviders?\b|unconditional/i;
const seenCopy = [];
async function copyCheck(page, where) { const t = await page.$eval('#fw', e => e.innerText) + ' ' + await page.$eval('#autoGoLive', e => e.innerText).catch(() => ''); seenCopy.push(t); ok(!BANNED.test(t), `${where}: no "conditional" / "provider" in customer copy (${(t.match(BANNED) || [])[0] || ''})`); }
async function overflow(page, where) {
  const bad = [];
  for (const w of [320, 375, 390, 1280]) {
    await page.setViewport({ width: w, height: 844 }); await sleep(50);
    const d = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (d > 0) bad.push(w + ':' + d);
  }
  await page.setViewport({ width: 390, height: 844 });
  ok(bad.length === 0, `${where}: no horizontal overflow (${bad.join(' ')})`);
}
async function shot(page, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  for (const w of [1280, 390]) {
    await page.setViewport({ width: w, height: 900 }); await sleep(120);
    await page.$eval('#ob-forward_calls', e => e.scrollIntoView({ block: 'start' }));
    await page.screenshot({ path: path.join(SHOTS, `fw-${name}-${w}.png`) });
  }
  await page.setViewport({ width: 390, height: 844 });
}

async function main() {
  await serve();
  const browser = await puppeteer.launch({ executablePath: chromePath(), headless: true, args: ['--no-first-run'] });
  try {
    // ================================================================ A. computer: short list -> mode -> code + Copy + QR -> check
    console.log('fast path (computer)');
    let page = await newPage(browser, 'desktop');
    await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await page.evaluate(() => window.StartMock.admin.reset());
    await signUp(page, 'dana@coolbreeze.test', 'Cool Breeze HVAC', '(713) 555-0100');
    await portal(page);
    // before the number exists (2026-12-01: the first customer tapped this step for three minutes): a live waiting state,
    // nothing to dial, and the step fills itself in when the number arrives, without a reload
    const WAIT = 'Your receptionist’s number is on its way and appears here by itself in a moment.';
    ok((await page.$eval('#fw_numwait', e => e.dataset.wait + '|' + e.getAttribute('role') + '|' + e.innerText.trim()).catch(() => '')) === 'working|status|' + WAIT && await has(page, '#fw_numwait .fw-spin'),
      'before the number exists: "on its way" with a spinner, as a status');
    ok(!(await has(page, '#fw [data-fw-car]')) && !(await has(page, '#ob_test')) && !(await has(page, '#fw_code')), 'nothing to tap or dial while the number is on its way');
    // the number on demand (20261204100700): opening this step asked for the number; closing and opening it again, or a second
    // tab, asks nothing new (one request, one purchase)
    await page.evaluate(() => { const d = document.querySelector('#ob-forward_calls'); d.open = false; });
    await sleep(100);
    await page.evaluate(() => { const d = document.querySelector('#ob-forward_calls'); d.open = true; });
    await sleep(200);
    const tab2 = await newPage(browser, 'desktop');
    await tab2.goto(BASE + '/start/?mock=1&step=forward_calls#onboarding', { waitUntil: 'load' }); await tab2.waitForSelector('#fw_numwait'); await sleep(300);
    await tab2.close();
    let dq = await db(page);
    ok(dq.provisioning_jobs.filter(j => j.kind === 'number').map(j => j.status).join() === 'pending' && dq.events.filter(e => e.type === 'number_requested').length === 1,
      'opening call forwarding asked for the number once (reopened, a second tab: no second request)');
    ok((await page.$eval('#ob-forward_calls summary .pill', e => e.textContent)) === 'Not connected', 'checklist pill: Not connected');
    // the owner types in another step meanwhile: the number arriving must not wipe it
    await page.evaluate(() => { const d = document.querySelector('#ob-hours'); if (d) d.open = true; });
    const typed = await page.evaluate(() => { const i = document.querySelector('#help_hours'); if (!i) return ''; i.value = 'typed while waiting'; i.dataset.e2eTyped = '1'; return i.id; });
    await page.evaluate(() => window.StartMock.admin.runtimeTick());   // the number job runs (the kick); the page is not reloaded
    ok(await waitFor(page, () => !!document.querySelector('#ob_fwdnum') && !document.querySelector('#fw_numwait')), 'the number arrives: the step fills itself in (no reload)');
    ok(await has(page, '#fw [data-fw-car]'), 'and asks who the line is with');
    ok(/Go-live is automatic/.test(await page.$eval('#autoGoLive', e => e.innerText)) && !/getting your receptionist/i.test(await page.$eval('#autoGoLive', e => e.innerText)), 'the go-live line follows (number ready)');
    ok(typed === 'help_hours' && (await page.evaluate(() => { const i = document.querySelector('[data-e2e-typed]'); return i ? i.value : ''; })) === 'typed while waiting', 'text typed in another step is kept (' + typed + ')');
    await portal(page);
    const num = (await db(page)).tenants[0].twilio_number, n10 = num.slice(2);
    const fmtNum = `(${n10.slice(0, 3)}) ${n10.slice(3, 6)}-${n10.slice(6)}`;
    ok((await page.$eval('#fw_state', e => e.dataset.state)) === 'not_connected' && (await page.$eval('#ob_fwdnum', e => e.textContent)) === fmtNum, 'state Not connected; the receptionist number shown');
    ok(await has(page, '#ob_privnote'), 'the privacy notice sentence is still in the step');
    let cars = await page.$$eval('#fw [data-fw-car]', b => b.map(x => x.textContent));
    ok(cars.join() === 'Verizon,AT&T,T-Mobile,Xfinity Mobile,Spectrum Mobile' && await has(page, '#fw [data-fw="allcars"]'), 'no detection: a short list of five and "Someone else" (' + cars.join() + ')');
    ok(/Who do you pay for this phone line\?/.test(await fwText(page)), 'the question in plain words');
    await copyCheck(page, 'who');
    await overflow(page, 'who');
    await shot(page, '1-who');
    await click(page, '#fw [data-fw-car="verizon"]');
    ok(/When should your receptionist answer\?/.test(await fwText(page)) && (await page.$$eval('#fw [data-fw-mode]', b => b.map(x => x.querySelector('b').textContent))).join() === 'Only calls I miss,Every call', 'one question: Only calls I miss / Every call');
    ok(await page.$eval('#fw [data-fw-mode="missed"]', b => /Recommended/.test(b.textContent)) && !(await page.$eval('#fw [data-fw-mode="all"]', b => /Recommended/.test(b.textContent))), 'a mobile line: missed calls is the recommended one');
    await shot(page, '2-when');
    await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    let it = await item(page);
    ok(it.data.carrier === 'verizon' && it.data.mode === 'missed' && it.status === 'todo', 'two taps saved the line and the choice');
    ok((await page.$eval('#fw_code', e => e.textContent)) === '*71' + n10, 'the code holds the receptionist number: *71' + n10);
    ok((await page.$eval('#fw_code_dial', e => e.getAttribute('href'))) === 'tel:*71' + n10 && (await page.$eval('#fw_code_dial', e => e.textContent)) === 'Turn it on', 'a dial button built from the code');
    ok((await page.$eval('#fw_code_copy', e => e.dataset.copy)) === '*71' + n10, 'Copy is beside it, always');
    ok(await has(page, '#fw_qr svg') && /Point your phone’s camera here/.test(await fwText(page)), 'on a computer: a QR code of the code');
    ok(/You’ll hear a few beeps/.test(await fwText(page)) && /To turn it off later, dial \*73\./.test(await fwText(page)), 'what you will hear, and how to turn it off');
    ok(/Don’t answer\. Let it ring\./.test(await fwText(page)) && (await page.$eval('#ob_test', e => e.textContent)) === 'Check it now', 'the check is announced: we call, do not answer');
    ok(!/another phone/.test(await fwText(page)), 'no "call from another phone" on the fast path');
    await copyCheck(page, 'dial'); await overflow(page, 'dial'); await shot(page, '3-dial');
    await page.evaluate(() => { navigator.clipboard.writeText = t => { window.__copied = t; return Promise.resolve(); }; });
    await click(page, '#fw_code_copy');
    ok((await page.evaluate(() => window.__copied)) === '*71' + n10 && (await page.$eval('#fw_code_copy', e => e.textContent)) === 'Copied', 'Copy puts the exact code on the clipboard');

    // the check call: ringing, then connected
    await probe(page, 'forwarded', 900);
    await click(page, '#ob_test');
    ok(await waitFor(page, () => !!document.querySelector('#fw_wait')) && /Calling \(713\) 555-0100 now/.test(await fwText(page)) && /It rings from \(202\) 555-0143\. Don’t answer\. Let it ring\./.test(await fwText(page)),
      'checking: we are calling the business number, from which number, do not answer');
    await shot(page, '4-checking');
    ok(await waitState(page, 'connected'), 'the call came back: Connected');
    it = await item(page);
    ok(it.status === 'done' && it.data.verified === 'probe' && it.data.probe.outcome === 'forwarded', 'proof stored: verified by the check call');
    ok((await page.$eval('#ob-forward_calls summary .pill', e => e.textContent)) === 'Connected' && /We called \(713\) 555-0100 and the call reached your receptionist\./.test(await fwText(page)), 'pill and sentence say what was proven');
    ok(await has(page, '#ob_test') && /Change how calls reach your receptionist/.test(await fwText(page)), 'connected: check again / change');
    await copyCheck(page, 'connected'); await overflow(page, 'connected'); await shot(page, '5-connected');
    // a later check that does not come back: no longer shown as working
    await probe(page, 'no_answer');
    await click(page, '#ob_test');
    ok(await waitState(page, 'not_connected'), 'a later check that fails turns the status red');
    it = await item(page);
    ok(it.status === 'todo' && !!it.data.lost_at && /are not reaching your receptionist right now/.test(await fwText(page)), 'a failed check puts the step back to "to do", shown as lost (owner decision 2026-11-30)');
    ok(await has(page, '#fwdReminder'), 'a reminder at the top of the Setup tab');
    await probe(page, 'forwarded');
    await click(page, '#ob_test');
    ok(await waitState(page, 'connected') && !(await item(page)).data.lost_at, 'and a check that comes back turns it green again');

    // ================================================================ B. results that are not a success
    console.log('results');
    await click(page, '#fw [data-fw="reset"]'); await sleep(250);
    ok((await item(page)).status === 'todo' && (await page.$eval('#fw_state', e => e.dataset.state)) === 'not_connected', '"Change how calls reach your receptionist" starts over');
    ok(/Your line: Verizon\./.test(await fwText(page)), 'the line is remembered');
    await click(page, '#fw [data-fw="notcar"]');
    await click(page, '#fw [data-fw-car="tmobile"]');
    await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    ok((await page.$eval('#fw_code', e => e.textContent)) === '**61*1' + n10 + '#' && (await page.$eval('#fw_code_dial', e => e.getAttribute('href'))) === 'tel:**61*1' + n10 + '%23', 'T-Mobile: its code, # encoded in the link');
    // copy review 2026-12-01: T-Mobile's code was seen only in a search snippet of its page: "try this", and T-Mobile does publish one
    ok(/Try this code\. We check right after whether it worked\./.test(await fwText(page)) && !/T-Mobile doesn’t publish/.test(await fwText(page)), 'T-Mobile: "Try this code", no "doesn’t publish"');
    await probe(page, 'no_answer');
    await click(page, '#ob_test');
    ok(await waitFor(page, () => /didn’t move over to your receptionist/.test(document.querySelector('#fw').innerText)), 'rang out: said plainly');
    ok((await page.$eval('#fw_retry', e => e.textContent)) === '**61*1' + n10 + '**15#' && (await page.$eval('#ob_test', e => e.textContent)) === 'Check it again', 'the other code is offered, then check again');
    ok(!(await has(page, '#fw_stuck')), 'one failure: no "still not working" yet');
    await copyCheck(page, 'rang out');
    await probe(page, 'answered_elsewhere');
    await click(page, '#ob_test');
    ok(await waitFor(page, () => /Something else answered before the call could reach your receptionist/.test(document.querySelector('#fw').innerText)), 'answered elsewhere: said plainly');
    ok(/If you picked up yourself, check again and let it ring this time\./.test(await fwText(page)), 'the owner who picked up is told to let it ring');
    ok(await has(page, '#fw_lv') && /Tap Apps, then Phone\./.test(await fwText(page)), 'Live Voicemail help (not an Android phone)');
    ok(await has(page, '#fw_stuck') && (await item(page)).data.check_fails === 2, 'twice without success: the two ways that always work');
    await copyCheck(page, 'answered elsewhere'); await overflow(page, 'answered elsewhere'); await shot(page, '6-voicemail');
    await click(page, '#fw [data-fw="every"]'); await sleep(300);
    it = await item(page);
    ok(it.data.mode === 'all' && (await page.$eval('#fw_code', e => e.textContent)) === '**21*1' + n10 + '#', '"Send every call to the receptionist for now": the every-call code');
    ok(/Your phone shouldn’t ring\. It takes a few seconds\./.test(await fwText(page)), 'every call: the check is quick and quiet');
    await clearLog(page);
    await probe(page, 'busy'); await click(page, '#ob_test');
    ok(await waitFor(page, () => /The line was busy/.test(document.querySelector('#fw').innerText)), 'busy: said plainly');
    await probe(page, 'failed'); await click(page, '#ob_test');
    ok(await waitFor(page, () => /We couldn’t place the check call/.test(document.querySelector('#fw').innerText)), 'could not be placed: said plainly');
    await probe(page, 'limited'); await click(page, '#ob_test');
    ok(await waitFor(page, () => /Please wait a few seconds, then check again\./.test(document.querySelector('#fw').innerText)), 'rate limit: a calm sentence');

    // ================================================================ C. no check number yet (dry mode): the manual test, never a false green
    console.log('manual test');
    await probe(page, 'manual');
    await click(page, '#ob_test');
    ok(await waitFor(page, () => /Test it yourself: from another phone, call \(713\) 555-0100 and let it ring\./.test(document.querySelector('#fw').innerText)), 'no automatic check: the manual test is explained');
    const tid = (await db(page)).tenants[0].id;
    await page.evaluate(id => window.StartMock.admin.simulateCall(id, { forwardedFrom: null, from: '+12815550177' }), tid);
    ok(await waitFor(page, () => !!document.querySelector('#ob_fwdconfirm')), 'a call without carrier data: the owner may say they called their business number');
    await click(page, '#ob_fwdconfirm'); await sleep(350);
    it = await item(page);
    ok(it.status === 'done' && it.data.verified === 'self_confirmed' && it.data.unverified === true, 'saved as done, unverified');
    ok((await page.$eval('#fw_state', e => e.dataset.state)) === 'unconfirmed' && (await page.$eval('#ob-forward_calls summary .pill', e => e.textContent)) === 'Not confirmed yet', 'the owner sees "Not confirmed yet", not a green tick');
    ok(!/works/i.test(await page.$eval('#fw_state', e => e.textContent)) && /We haven’t seen a call come through yet\./.test(await fwText(page)), 'never "works" without proof');
    ok(await has(page, '#ob_test') && await has(page, '#fwdReminder'), '"Check it now" stays, and the reminder says it is not confirmed');
    ok((await db(page)).outbox.filter(m => m.template === 'admin_provisioning_alert' && (m.payload || {}).step === 'forwarding_self_confirmed').length === 1, 'the admin is told once');
    await copyCheck(page, 'not confirmed'); await shot(page, '7-not-confirmed');
    // a real forwarded call later is proof
    await page.evaluate(id => window.StartMock.admin.simulateCall(id), tid);
    await portal(page);
    ok((await page.$eval('#fw_state', e => e.dataset.state)) === 'connected' && (await item(page)).data.verified === 'forwarded_from', 'a real call through the business line turns it green');

    // ================================================================ D. iPhone: Copy first, the block warning, AT&T "try this"
    console.log('iPhone / Android');
    await page.close();
    page = await newPage(browser, 'ios');
    await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await page.evaluate(() => { window.StartMock.admin.reset(); window.StartMock.admin.lookup({ line_type: 'mobile', carrier_name: 'New Cingular Wireless PCS, LLC' }); });
    await signUp(page, 'sam@attshop.test', 'Sam’s Garage Doors', '(404) 555-0100');
    await page.evaluate(() => window.StartMock.admin.requestNumber());   // the owner opened call forwarding: the number is asked for
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    await portal(page);
    ok(await waitFor(page, () => !!document.querySelector('#fw_guess')) && /Looks like \(404\) 555-0100 is an AT&T mobile\./.test(await fwText(page)), 'detected: "Looks like (404) 555-0100 is an AT&T mobile."');
    ok(await has(page, '#fw [data-fw-mode="missed"]') && (await page.$eval('#fw [data-fw="notcar"]', e => e.textContent)) === 'Not AT&T?', 'one tap confirms and answers the question; "Not AT&T?" beside it');
    await shot(page, '8-detected');
    const n2 = (await db(page)).tenants[0].twilio_number.slice(2);
    await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    ok(/AT&T doesn’t publish a code for this\. Try this one\. We check right after whether it worked\./.test(await fwText(page)) && (await page.$eval('#fw_code', e => e.textContent)) === '**61*' + n2 + '#', 'AT&T on an iPhone: an unpublished code is "try this", then the check');
    ok(!/Tap the button\. Your phone calls a short code/.test(await fwText(page)), 'never worded as certain');
    ok((await page.$$eval('#fw .btn-row', r => r[0].firstElementChild.id))  === 'fw_code_copy' && await page.$eval('#fw_code_copy', e => e.classList.contains('btn--primary')), 'iPhone: Copy comes first');
    ok((await page.$eval('#fw_code_copy', e => e.textContent)) === 'Copy the code' && (await page.$$eval('#fw_code_ios li', l => l.map(x => x.textContent).join(' | '))) === 'Tap Copy the code. | Open the Phone app and tap Keypad. | Paste the code and tap the green call button.',
      'iPhone: the way is Copy, then paste in the Phone app, as three numbered steps');
    ok(/An iPhone may block dialing this code from a web page, so copying it is the sure way\./.test(await fwText(page)) && (await page.$eval('#fw_code_dial', e => e.textContent)) === 'Try dialing from here anyway' &&
      !(await page.$eval('#fw_code_dial', e => e.classList.contains('btn'))) && !/Turn it on\s*$/m.test(await page.$eval('#fw .btn-row', e => e.innerText)), 'iPhone: the dial link is a small "try anyway", not a button that is expected to work');
    ok((await page.$eval('#fw_switch_warn', e => e.textContent)) === 'Don’t use the Call Forwarding switch in your iPhone’s Settings for this. It sends every call to your receptionist, and your phone stops ringing.',
      'AT&T iPhone: the Settings switch is named as the thing that forwards every call');
    ok((await page.$eval('#fw_nowork summary', e => e.textContent)) === 'The code didn’t work?' && (await page.$eval('#fw_alt', e => e.textContent)) === '**004*' + n2 + '#' &&
      /it sends every call to your receptionist, and your phone will not ring while it is on\. Choose it only if that is what you want\./.test(await page.$eval('#fw_every_note', e => e.textContent)) &&
      await has(page, '#fw_nowork [data-fw="every"]') && await has(page, '#fw_nowork [data-fw="help"]'), '"The code didn’t work?": the other code, then every call as a choice made knowingly, and help');
    await page.$eval('#fw_nowork', e => { e.open = true; }); await overflow(page, 'AT&T iPhone, the code didn’t work'); await shot(page, '8b-iphone-dial');
    await page.evaluate(() => { navigator.clipboard.writeText = t => { window.__copied = t; return Promise.resolve(); }; });
    await click(page, '#fw_code_copy');
    ok((await page.evaluate(() => window.__copied)) === '**61*' + n2 + '#' && (await page.$eval('#fw_code_copy', e => e.textContent)) === 'Copied', 'iPhone: Copy puts the exact code on the clipboard');
    ok(!(await has(page, '#fw_qr')), 'on a phone: no QR code');
    await copyCheck(page, 'AT&T iPhone'); await overflow(page, 'AT&T iPhone');
    await probe(page, 'answered_elsewhere'); await click(page, '#ob_test');
    ok(await waitFor(page, () => !!document.querySelector('#fw_lv')) && /Tap Live Voicemail and turn it off\./.test(await fwText(page)), 'iPhone + answered elsewhere: the Live Voicemail screen');
    await shot(page, '9-live-voicemail');
    // "Not AT&T?" -> the same network's short list -> someone else -> the full list
    await click(page, '#fw [data-fw="change"]'); await click(page, '#fw [data-fw="notcar"]');
    cars = await page.$$eval('#fw [data-fw-car]', b => b.map(x => x.textContent));
    ok(cars.join() === 'AT&T,Cricket Wireless,US Mobile', 'the short list of the same network (' + cars.join() + ')');
    await click(page, '#fw [data-fw="allcars"]');
    const groups = await page.$$eval('#ob_car optgroup', g => g.map(x => x.label));
    ok(groups.join() === 'Mobile phones,Office lines,Business phone systems' && (await page.$$eval('#ob_car option', o => o.length)) >= 26, 'someone else: every company, grouped');
    await page.select('#ob_car', 'google_fi'); await sleep(200);
    await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    ok(/Google Fi can’t send only the calls you miss\./.test(await fwText(page)) && await has(page, '#fw [data-fw="every"]'), 'a company without missed-calls forwarding says so and offers every call');
    await click(page, '#fw [data-fw="every"]'); await sleep(300);
    ok(/Always forward/.test(await page.$eval('#fw_steps', e => e.innerText)) && (await page.$eval('#fw_portal', e => e.getAttribute('href'))) === 'https://fi.google.com/' && !(await has(page, '#fw_code_dial')), 'Google Fi: steps and a link to its own site, no dial code');
    ok((await page.$eval('#fw_allnote', e => e.textContent)) === 'With this on, your phone doesn’t ring. Your receptionist answers every call.', 'every call: the steps say the phone will not ring');
    await click(page, '#fw [data-fw="change"]'); await click(page, '#fw [data-fw="notcar"]'); await click(page, '#fw [data-fw="allcars"]');
    await page.select('#ob_car', 'ringcentral'); await sleep(200);
    await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    ok((await page.$$eval('#fw_steps li', l => l.length)) === 3 && /Incoming call rules/.test(await fwText(page)) && new RegExp('\\(' + n2.slice(0, 3) + '\\) ' + n2.slice(3, 6)).test(await page.$eval('#fw_steps', e => e.innerText)), 'a phone system: three steps with the number inside');
    await copyCheck(page, 'phone system'); await overflow(page, 'phone system');
    await click(page, '#fw [data-fw="change"]'); await click(page, '#fw [data-fw="notcar"]'); await click(page, '#fw [data-fw="allcars"]');
    await page.select('#ob_car', 'dialpad'); await sleep(200);
    await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    ok(/Dialpad support has to switch on/.test(await fwText(page)) && await has(page, '#fw [data-fw="help"]') && !(await has(page, '#ob_test')), 'a system that needs a person: "Do it with me", no check button');
    await click(page, '#fw [data-fw="help"]');
    ok(await page.$eval('#ob-forward_calls .help__d', d => d.open) && /Please help me set up call forwarding\. My line is with Dialpad\./.test(await page.$eval('#help_forward_calls', t => t.value)), '"Do it with me" opens the help request with the line already named');
    await click(page, '#ob-forward_calls [data-help]'); await sleep(300);
    it = await item(page);
    ok(it.status === 'need_help' && (await db(page)).outbox.some(m => m.template === 'need_help') && (await page.$eval('#ob-forward_calls summary .pill', e => e.textContent)) === 'Help requested', 'the help request reaches our team');
    await page.close();

    page = await newPage(browser, 'android');
    await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await portal(page);
    await click(page, '#fw [data-fw="change"]'); await click(page, '#fw [data-fw="notcar"]'); await click(page, '#fw [data-fw-car="att"]');
    await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    ok(/When unanswered/.test(await page.$eval('#fw_steps', e => e.innerText)) && !(await has(page, '#fw_code_dial')), 'AT&T on Android: the phone’s own menu (what AT&T documents), not the code');
    await copyCheck(page, 'AT&T Android');
    await page.close();

    // ================================================================ E. own number, e-mails, skip, the server-owned proof
    console.log('own number / e-mail / skip');
    page = await newPage(browser, 'desktop');
    await page.goto(BASE + '/start/?mock=1', { waitUntil: 'load' });
    await page.evaluate(() => { window.StartMock.admin.reset(); window.StartMock.admin.lookup(null); });
    await signUp(page, 'lee@newshop.test', 'New Shop Salon', '(512) 555-0100');
    await page.evaluate(() => window.StartMock.admin.requestNumber());   // the owner opened call forwarding: the number is asked for
    await page.evaluate(() => window.StartMock.admin.runtimeTick());
    await portal(page);
    const id = (await item(page)).id;
    ok((await page.evaluate(i => window.Backend.updateOnboarding(i, 'done', { verified: 'probe' }).then(() => 'ok', e => e.message), id)) === 'forwarding_not_verified', 'a hand-made "done" is refused');
    await page.evaluate(i => window.Backend.updateOnboarding(i, null, { verified: 'probe', connected_at: '2026-01-01', mode: 'own_number' }).then(() => 'ok', e => e.message), id);
    it = await item(page);
    ok(!it.data.verified && !it.data.connected_at && !it.data.mode, 'a hand-made proof is dropped');
    ok((await page.evaluate(i => window.Backend.forwardingMarkSet(i).then(() => 'ok', e => e.message), id)) === 'check_first', '"I’ve set it up" needs one tried check first');
    ok(!/I’ve set it up, check later/.test(await fwText(page)), 'and is not offered before one');
    // skip
    await click(page, '#fw [data-fw="skip"]'); await sleep(300);
    it = await item(page);
    ok(it.status === 'todo' && !!it.data.skipped_at && await has(page, '#fw_skipped') && await has(page, '#fwdReminder'), '"Skip for now": the step stays open, a visible reminder stays');
    ok(/You skipped call forwarding, so your calls are not reaching your receptionist yet\./.test(await page.$eval('#fwdReminder', e => e.innerText)), 'the reminder says it plainly');
    ok((await db(page)).clients[0].status !== 'live' && (await db(page)).clients[0].status !== 'testing', 'a skipped step does not start go-live');
    await copyCheck(page, 'skipped');
    // e-mail the steps (the line must be chosen first)
    ok(!/Email me these steps/.test(await fwText(page)), 'the steps e-mail is offered once the line is known');
    await click(page, '#fw [data-fw-car="spectrum_mobile"]'); await click(page, '#fw [data-fw-mode="missed"]'); await sleep(300);
    ok(!(await item(page)).data.skipped_at === true || (await item(page)).data.skipped_at === null, 'choosing the line clears the skip');
    ok((await page.$eval('#fw_code', e => e.textContent)).startsWith('*71'), 'Spectrum Mobile: *71');
    await click(page, '#fw [data-fw="email"]'); await sleep(300);
    let out = (await db(page)).outbox.filter(m => m.template === 'forwarding_steps');
    ok(out.length === 1 && out[0].to === 'lee@newshop.test' && out[0].payload.carrier === 'spectrum_mobile' && out[0].payload.mode === 'missed' && /Sent\. Check your inbox/.test(await fwText(page)), '"Email me these steps": queued to the owner, for their line and choice');
    await click(page, '#fw [data-fw="owner"]');
    await page.type('#fw_owner_email', 'not-an-email'); await click(page, '#fw [data-fw="owner_send"]');
    ok(/doesn’t look like an email address/.test(await fwText(page)), 'a bad address is caught');
    await page.$eval('#fw_owner_email', e => { e.value = ''; }); await page.type('#fw_owner_email', 'boss@newshop.test'); await click(page, '#fw [data-fw="owner_send"]'); await sleep(300);
    out = (await db(page)).outbox.filter(m => m.template === 'forwarding_steps');
    ok(out.length === 2 && out[1].to === 'boss@newshop.test' && /Sent to boss@newshop\.test\./.test(await fwText(page)), '"Send these steps to the account owner": queued to that address');
    await shot(page, '10-footer');
    // after a tried check the owner may say it is set
    await probe(page, 'no_answer'); await click(page, '#ob_test');
    await waitFor(page, () => /didn’t move over/.test(document.querySelector('#fw').innerText));
    await click(page, '#fw [data-fw="markset"]'); await sleep(300);
    ok((await item(page)).data.verified === 'owner_said' && (await page.$eval('#fw_state', e => e.dataset.state)) === 'unconfirmed', '"I’ve set it up, check later": not confirmed yet');
    // own number
    await page.evaluate(i => window.Backend.forwardingReset(i), id); await portal(page);
    await click(page, '#fw [data-fw="own"]');
    ok(/Use \(512\) 555-01\d\d as the number your customers call\?/.test(await fwText(page)) && /Google Business Profile/.test(await fwText(page)), 'own number: asked once, with what to update');
    await click(page, '#fw [data-fw="own_yes"]'); await sleep(350);
    it = await item(page);
    ok(it.status === 'done' && it.data.mode === 'own_number' && it.data.verified === 'own_number' && (await page.$eval('#fw_state', e => e.dataset.state)) === 'connected', 'own number: connected at once');
    ok(/Your receptionist’s number is your business number\. Every call to it is answered\./.test(await fwText(page)) && !(await has(page, '#ob_test')), 'said as it is; nothing to check');
    ok((await page.evaluate(i => window.Backend.forwardingCheck(i).then(() => 'ok', e => e.message), id)) === 'own_number', 'no check call for an own-number account');
    await copyCheck(page, 'own number'); await overflow(page, 'own number'); await shot(page, '11-own-number');

    // ================================================================ F. go-live: proof completes the checklist
    console.log('go-live');
    await page.evaluate(async () => {
      const ob = await window.Backend.listOnboarding(); const by = k => ob.find(o => o.key === k);
      await window.Backend.updateOnboarding(by('hours').id, 'done', { timezone: 'America/Chicago', hours: { mon: ['08:00', '17:00'] }, after_hours: { mode: 'message_only' } });
      await window.Backend.updateOnboarding(by('faq').id, 'done', { services: ['Haircut'] });
      await window.Backend.updateOnboarding(by('alerts').id, 'done', {});
      await window.Backend.updateOnboarding(by('calendar').id, 'done', { booking_mode: 'messages_only', provider: null });
    });
    let d = await db(page);
    ok(d.clients[0].status === 'testing' && d.provisioning_jobs.some(j => j.kind === 'golive_sim'), 'own number + the other steps: testing and the go-live check queued');
    await page.evaluate(i => window.Backend.forwardingReset(i), id);
    // "I've set it up" (Not confirmed yet, unchanged): done, so the go-live check runs; then a check says Not connected
    await portal(page);
    await click(page, '#fw [data-fw="markset"]'); await sleep(300);
    ok((await item(page)).status === 'done' && (await db(page)).clients[0].status === 'testing', '"I’ve set it up": done, not confirmed yet, the go-live check runs');
    await probe(page, 'busy'); await click(page, '#ob_test');
    ok(await waitState(page, 'not_connected') && (await item(page)).status === 'todo', 'a check that says Not connected: the step is "to do" again');
    await page.evaluate(() => window.StartMock.admin.runtimeTick()); await sleep(200);
    ok((await db(page)).clients[0].status !== 'live', 'the go-live check runs, but a failed forwarding check never goes live');
    await page.evaluate(i => window.Backend.updateOnboarding(i, null, { mode: 'missed' }), id);   // the owner picks "Only calls I miss" again
    await portal(page);
    await probe(page, 'forwarded'); await click(page, '#ob_test');
    ok(await waitState(page, 'connected'), 'a check that comes back: Connected');
    await page.evaluate(() => window.StartMock.admin.runtimeTick()); await sleep(200);
    ok((await db(page)).clients[0].status === 'live', 'and go-live follows on its own');
    await page.goto(BASE + '/start/?step=forward_calls&r=' + (++nav) + '#onboarding', { waitUntil: 'load' }); await page.waitForSelector('[role=tablist]');
    ok(await page.$eval('#ob-forward_calls', e => e.open), 'the link from the e-mail opens the step (?step=forward_calls)');
    ok(!errors.length, 'no console errors (' + errors.slice(0, 3).join(' | ') + ')');
    const all = seenCopy.join('\n');
    ok(!/Forwarding works/.test(all), 'the old "Forwarding works" sentence is gone');
  } finally {
    await browser.close(); server.close();
  }
  console.log(`\ne2e_forwarding: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
}
main().catch(e => { console.error(e); process.exit(1); });
