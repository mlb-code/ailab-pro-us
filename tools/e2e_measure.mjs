// Measurement E2E (2026-10-25): GA4 (+ optional Meta Pixel, 2026-10-29) via /assets/measure.js, on the
// MOCK backend. Microsoft Clarity was removed from the site (legal decisions 2026-11-27): no session replay anywhere. Puppeteer + local Chrome. Nothing reaches Google, Microsoft or Meta: googletagmanager.com / clarity.ms /
// connect.facebook.net are answered locally with an empty script, every gtag() call is recorded through a dataLayer spy
// installed before any page script, and fbq() calls stay in the stub's queue (window.fbq.queue) because the real script never runs.
//   0. Shipped config (2026-11-25): brand.json carries the real IDs (well-formed), every generated landing page's
//      data-measure equals brand.json analytics (no clarity_id), and served UNCHANGED the landing page loads GA4 (+ Meta when
//      an ID is shipped) with the shipped IDs and no session-replay tag, while the quote page loads GA4 only. (Before 2026-11-25 this file assumed the shipped IDs were empty.)
//   1. IDs empty (served as a patched brand.json / landing data-measure with the three IDs blanked, whatever is shipped):
//      no tag request, no gtag/clarity/fbq, nothing pushed (not even after a CTA click) on landing, portal and quote pages.
//   2. IDs set (served as a patched brand.json / landing data-measure with TEST IDs): both tags load with the right IDs, GA config has
//      Google signals off, the demo-line tel: click and CTA clicks fire events, the quote page gets GA only with a
//      token-free page_location and fires quote_open + pay_click.
//   2a. No session replay (legal decisions 2026-11-27, Privacy Policy §3.3): the patched config also carries a clarity_id,
//      and still no clarity.ms request and no window.clarity on any landing page, the portal / sign-in under /start, the
//      quote page or the admin; measure.js has no Clarity loader at all.
//   2b. Meta Pixel: fbevents.js requested, queue = set autoConfig false -> init (no advanced matching) -> PageView; track()
//      maps quote_submit -> Lead and pay_click -> InitiateCheckout, everything else trackCustom. The pixel loads on the public landing pages
//      only: never on the portal / sign-in under /start, the quote page, the legal pages or the admin (2026-12-31), and what
//      a landing page sends is PageView plus the CTA click names with {page: <path>}, nothing else.
//   3. Global Privacy Control or Do Not Track on: nothing loads even with IDs set, on every landing page, the portal,
//      the quote page and the Privacy Policy page; a CTA click sends nothing either.
//   3a. The visitor's own switch (Privacy Policy, #your-privacy-choices; localStorage aplp_measure_off): the same as GPC on
//      every page; the button sets / clears the flag, says the state in words, and takes effect at once on a page that is
//      already open; with the flag cleared everything loads as before.
//   3b. Referrer (2026-12-31): the portal and legal pages carry <meta name="referrer" content="strict-origin">, so a landing
//      page (where the pixel runs) never gets a portal path or query as document.referrer.
//   3c. Completed sign-up (2027-01-01): the plan sign-up on the mock backend fires GA "sign_up" exactly once, only after the
//      card step succeeded, with {method, plan} and nothing personal; never to the Meta Pixel; not again after a reload; and
//      nothing at all with Global Privacy Control on.
//   4. First-touch UTM: kept from the first utm_* URL, not overwritten, stored on the questionnaire when it is created.
//   node tools/e2e_measure.mjs            (own static server on E2E_PORT, default: a free port)
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer';
import { chromePath } from './_chrome.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE = path.resolve(HERE, '../site');
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css',
  '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png', '.xml': 'application/xml', '.txt': 'text/plain' };
const GA = 'G-TEST12345', CL = 'tst0clar1ty', PX = '100200300400500';
const brandRaw = fs.readFileSync(path.join(SITE, 'assets/brand.json'), 'utf8');
const brand = JSON.parse(brandRaw);
const EV = brand.analytics.events;   // funnel event names live only in brand.json
const evName = (...p) => { const n = p.join('_'); if (!EV.includes(n)) throw new Error('event not in brand.json: ' + n); return n; };

// What the server hands out as the analytics IDs: 'shipped' = files as they are, 'empty' = the three IDs blanked,
// 'test' = the TEST IDs above. Patches go to /assets/brand.json (portal, quote page) and to the data-measure attribute of
// generated landing pages (parsed and re-encoded, so the patch works whatever IDs are shipped). Every patch is counted:
// a phase asserts its patch really reached the page, so a test can never silently run on the shipped IDs again.
let idMode = 'shipped';
let paddleOff = false;   // 3c: serve brand.json with Paddle off, so the sign-up shows the demo card box (mock backend; nothing reaches paddle.com)
const patched = { brand: 0, html: 0 };
const IDS = { empty: { ga4_id: '', clarity_id: '', meta_pixel_id: '' }, test: { ga4_id: GA, clarity_id: CL, meta_pixel_id: PX } };
const unesc = s => s.replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
const escAttr = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#x27;');
const MEASURE_ATTR = /data-measure="([^"]*)"/;
const server = http.createServer((req, rsp) => {
  let p = decodeURIComponent(req.url.split('?')[0].split('#')[0]);
  if (p.endsWith('/')) p += 'index.html';
  const full = path.normalize(path.join(SITE, p));
  if (!full.startsWith(SITE) || !fs.existsSync(full) || fs.statSync(full).isDirectory()) { rsp.writeHead(404); rsp.end('not found'); return; }
  let body = fs.readFileSync(full);
  if (idMode !== 'shipped' && p === '/assets/brand.json') {
    const b = JSON.parse(brandRaw); Object.assign(b.analytics, IDS[idMode]); if (paddleOff) b.payments.paddle.enabled = false; body = JSON.stringify(b); patched.brand++;
  } else if (idMode !== 'shipped' && p.endsWith('.html') && MEASURE_ATTR.test(String(body))) {
    body = String(body).replace(MEASURE_ATTR, (_, enc) => {
      const cfg = JSON.parse(unesc(enc)); Object.assign(cfg, IDS[idMode]); patched.html++;
      return 'data-measure="' + escAttr(JSON.stringify(cfg)) + '"';
    });
  }
  rsp.writeHead(200, { 'Content-Type': TYPES[path.extname(full)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  rsp.end(body);
});
await new Promise(r => server.listen(+(process.env.E2E_PORT || 0), '127.0.0.1', r));
const BASE = `http://localhost:${server.address().port}`;

let pass = 0, fail = 0, CASE = '';
function ok(cond, name) { if (cond) pass++; else { fail++; console.log('  FAIL [' + CASE + '] ' + name); } }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const problems = [];

async function newPage(browser, { privacy } = {}) {
  const ctx = await browser.createBrowserContext();   // fresh storage per page: no session / UTM leaks between cases
  const page = await ctx.newPage();
  const rec = { tags: [], calls: [] };
  await page.exposeFunction('__measureRec', s => rec.calls.push(JSON.parse(s)));
  await page.evaluateOnNewDocument(privacy => {
    try { localStorage.setItem('aplp_measure_local', '1'); sessionStorage.setItem('start_force_mock', '1'); } catch (e) { /* blocked */ }
    if (privacy === 'gpc') Object.defineProperty(Navigator.prototype, 'globalPrivacyControl', { get: () => true });
    if (privacy === 'dnt') Object.defineProperty(Navigator.prototype, 'doNotTrack', { get: () => '1' });
    if (privacy === 'off') { try { localStorage.setItem('aplp_measure_off', '1'); } catch (e) { /* blocked */ } }
    const dl = []; const push = dl.push.bind(dl);
    dl.push = function () { for (const a of arguments) { try { window.__measureRec(JSON.stringify(Array.from(a))); } catch (e) { /* not ready */ } } return push.apply(null, arguments); };
    window.dataLayer = dl;
  }, privacy || '');
  await page.setViewport({ width: 390, height: 844, deviceScaleFactor: 1 });
  await page.setRequestInterception(true);
  page.on('request', r => {
    const u = r.url();
    if (/supabase\.co|anthropic\.com|resend\.com|paypal\.com|paddle\.com/.test(u)) { problems.push('live call attempted: ' + u); return r.abort(); }
    if (/googletagmanager\.com|clarity\.ms|connect\.facebook\.net/.test(u)) { rec.tags.push(u); return r.respond({ status: 200, contentType: 'text/javascript', body: '' }); }
    if (/fonts\.(googleapis|gstatic)\.com|cdnjs\.cloudflare\.com/.test(u)) return r.respond({ status: 200, contentType: 'text/css', body: '' });
    r.continue();
  });
  page.on('pageerror', e => problems.push('uncaught ' + page.url().replace(BASE, '') + ' :: ' + e.message));
  page.on('console', m => { if (m.type() === 'error' && !/favicon/.test(m.text())) problems.push('console ' + page.url().replace(BASE, '') + ' :: ' + m.text()); });
  page.on('dialog', d => d.accept());
  return { page, rec };
}
const events = rec => rec.calls.filter(c => c[0] === 'event').map(c => c[1]);
const configs = rec => rec.calls.filter(c => c[0] === 'config');
// fbq() calls: the stub queue (fbevents.js is answered with an empty script, so nothing ever drains it)
const fbqCalls = page => page.evaluate(() => (window.fbq && window.fbq.queue ? window.fbq.queue : []).map(a => Array.from(a)));
const settle = () => sleep(400);
// click without following the link (tel:, external)
const clickNoNav = (page, sel) => page.$eval(sel, el => {
  el.addEventListener('click', e => e.preventDefault(), { once: true });
  el.click();
});

const browser = await puppeteer.launch({ executablePath: chromePath(), headless: true, args: ['--no-sandbox'] });
try {
  // ------------------------------------------------------------------ 0. shipped config (real IDs, served unchanged)
  CASE = 'shipped';
  const A = brand.analytics;
  const idOk = s => typeof s === 'string' && /^[A-Za-z0-9-]{4,40}$/.test(s);   // same rule as measure.js
  ok('ga4_id' in A && 'meta_pixel_id' in A, 'brand.json analytics declares ga4_id, meta_pixel_id');
  ok(!('clarity_id' in A), 'brand.json analytics has no clarity_id (Clarity removed)');
  ok(!/clarity/i.test(fs.readFileSync(path.join(SITE, 'assets/measure.js'), 'utf8').replace(/Microsoft Clarity was removed[^\n]*/, '')),
    'measure.js has no Clarity loader');
  ok(!A.ga4_id || (idOk(A.ga4_id) && /^G-/.test(A.ga4_id)), 'shipped GA4 ID is empty or a well-formed G- measurement ID');
  ok(!A.meta_pixel_id || /^[0-9]{6,20}$/.test(A.meta_pixel_id), 'shipped Meta Pixel ID is empty or numeric');
  ok(![A.ga4_id, A.meta_pixel_id].some(v => [GA, CL, PX].includes(v)), 'shipped IDs are not the test IDs');
  const LANDING = ['/', '/firstring/', '/home-services/', '/real-estate/', '/business/', '/website/', '/demo/', '/pricing/', '/facts/', '/about/'];
  // published articles (none until the first one is approved): the list and every /articles/<slug>/
  const ART = path.join(SITE, 'articles');
  if (fs.existsSync(path.join(ART, 'index.html'))) {
    LANDING.push('/articles/');
    for (const d of fs.readdirSync(ART).sort()) if (fs.existsSync(path.join(ART, d, 'index.html'))) LANDING.push('/articles/' + d + '/');
  }
  const want = JSON.stringify({ ga4_id: A.ga4_id || '', meta_pixel_id: A.meta_pixel_id || '', events: A.events || [] });
  for (const u of LANDING) {
    const html = fs.readFileSync(path.join(SITE, u, 'index.html'), 'utf8');
    const m = html.match(MEASURE_ATTR);
    ok(m && JSON.stringify(JSON.parse(unesc(m[1]))) === want, u + ': generated data-measure equals brand.json analytics (rebuild if not)');
    ok(!/clarity/i.test(html), u + ': no Clarity anywhere in the generated page');
  }
  // measure.js is included only by the landing pages, the portal and the quote page: nowhere else can a tag load
  {
    const withMeasure = [];
    const walk = d => { for (const e of fs.readdirSync(d, { withFileTypes: true })) {
      const f = path.join(d, e.name);
      if (e.isDirectory()) walk(f);
      else if (e.name.endsWith('.html') && /measure\.js/.test(fs.readFileSync(f, 'utf8'))) withMeasure.push('/' + path.relative(SITE, f).replace(/index\.html$/, ''));
    } };
    walk(SITE);
    const wantPages = [...LANDING, '/start/', '/start/q/', '/quote/'].sort();
    ok(JSON.stringify(withMeasure.sort()) === JSON.stringify(wantPages), 'measure.js is included exactly by the landing pages, /start/, /start/q/ and /quote/ (' + withMeasure.join(' ') + ')');
    for (const f of ['start/assets/common.js', 'quote/assets/quote.js']) {
      const src = fs.readFileSync(path.join(SITE, f), 'utf8');
      const inits = src.match(/Measure\.init\([^;]*;/g) || [];
      ok(inits.length === 1 && /meta:\s*false/.test(inits[0]), f + ': its one Measure.init call passes meta: false');
    }
  }
  idMode = 'shipped';
  if (A.ga4_id) {
    {
      const { page, rec } = await newPage(browser);
      await page.goto(BASE + '/', { waitUntil: 'load' }); await settle();
      ok(rec.tags.some(u => u.includes('googletagmanager.com/gtag/js?id=' + A.ga4_id)), '/: GA4 tag requested with the shipped ID');
      ok(!rec.tags.some(u => /clarity\.ms/.test(u)) && await page.evaluate(() => typeof window.clarity === 'undefined'), '/: no session-replay tag');
      ok(!!A.meta_pixel_id === rec.tags.some(u => u.includes('connect.facebook.net/en_US/fbevents.js')), '/: Meta Pixel script requested exactly when an ID is shipped');
      const cf = configs(rec)[0];
      ok(cf && cf[1] === A.ga4_id && cf[2].allow_google_signals === false && cf[2].allow_ad_personalization_signals === false, '/: gtag config = shipped ID, signals off');
      if (A.meta_pixel_id) ok((await fbqCalls(page)).some(c => c[0] === 'init' && c[1] === A.meta_pixel_id && c.length === 2), '/: fbq init with the shipped ID, no advanced matching');
      await page.browserContext().close();
    }
    {
      const { page, rec } = await newPage(browser);
      await page.goto(BASE + '/quote/#t=fixture', { waitUntil: 'load' }); await settle();
      ok(rec.tags.length === 1 && rec.tags[0].includes('googletagmanager.com/gtag/js?id=' + A.ga4_id), '/quote/: GA4 only, with the shipped ID (' + rec.tags.join(', ') + ')');
      await page.browserContext().close();
    }
    {
      const { page, rec } = await newPage(browser);
      await page.goto(BASE + '/start/', { waitUntil: 'load' }); await settle();
      ok(rec.tags.length === 1 && rec.tags[0].includes('googletagmanager.com/gtag/js?id=' + A.ga4_id), '/start/: GA4 only, with the shipped ID (' + rec.tags.join(', ') + ')');
      ok(await page.evaluate(() => typeof window.fbq === 'undefined'), '/start/: no fbq with the shipped config');
      await page.browserContext().close();
    }
  } else {
    console.log('  note: shipped brand.json has an empty ID; the shipped-config load check is skipped (phase 1 covers empty IDs)');
  }

  // ------------------------------------------------------------------ 1. IDs empty (patched, whatever is shipped)
  CASE = 'ids empty';
  idMode = 'empty'; patched.brand = 0; patched.html = 0;
  for (const u of [...LANDING, '/start/', '/quote/#t=fixture']) {
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + u, { waitUntil: 'load' }); await settle();
    if (u === '/') { const cta = await page.$('[data-ev]'); if (cta) { await clickNoNav(page, '[data-ev]'); await sleep(100); } }
    const g = await page.evaluate(() => ({ gtag: typeof window.gtag, clarity: typeof window.clarity, fbq: typeof window.fbq, m: !!window.Measure }));
    ok(g.m, u + ': measure.js loaded');
    ok(rec.tags.length === 0, u + ': no tag request (' + rec.tags.join(', ') + ')');
    ok(g.gtag === 'undefined' && g.clarity === 'undefined' && g.fbq === 'undefined', u + ': no gtag / clarity / fbq function');
    ok(rec.calls.length === 0, u + ': nothing pushed to dataLayer' + (u === '/' ? ' (also after a CTA click)' : ''));
    await page.browserContext().close();
  }
  ok(patched.html === LANDING.length, 'empty IDs reached every landing page (' + patched.html + '/' + LANDING.length + ')');
  ok(patched.brand >= 2, 'empty IDs reached brand.json for portal + quote (' + patched.brand + ')');

  // ------------------------------------------------------------------ 2. IDs set: landing
  idMode = 'test'; patched.brand = 0; patched.html = 0;
  CASE = 'landing ids set';
  {
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + '/?utm_source=facebook&utm_medium=paid&utm_campaign=launch_oct', { waitUntil: 'load' }); await settle();
    ok(rec.tags.some(u => u.includes('googletagmanager.com/gtag/js?id=' + GA)), 'GA4 tag requested with the configured ID');
    ok(!rec.tags.some(u => /clarity\.ms/.test(u)) && await page.evaluate(() => typeof window.clarity === 'undefined'),
      'no session-replay tag, even with a clarity_id in the served config');
    ok(patched.html >= 1 && !rec.tags.some(u => [A.ga4_id].filter(Boolean).some(id => u.includes(id))), 'test IDs reached the page; no shipped ID used');
    const cf = configs(rec)[0];
    ok(cf && cf[1] === GA, 'gtag config uses the configured ID');
    ok(cf && cf[2] && cf[2].allow_google_signals === false && cf[2].allow_ad_personalization_signals === false, 'Google signals + ad personalisation off');
    // Meta Pixel: script requested, stub queue in the documented order, no advanced matching, autoConfig off
    ok(rec.tags.some(u => u.includes('connect.facebook.net/en_US/fbevents.js')), 'Meta Pixel script requested');
    const fq = await fbqCalls(page);
    const fqs = fq.map(c => c.slice(0, 2).join(' '));
    ok(fqs[0] === 'set autoConfig' && fq[0][2] === false && fq[0][3] === PX, 'fbq set autoConfig false (before init)');
    ok(fqs[1] === 'init ' + PX && fq[1].length === 2, 'fbq init with the configured ID and no advanced-matching object');
    ok(fqs[2] === 'track PageView', 'fbq track PageView');
    ok(await page.evaluate(() => JSON.stringify(window.Measure.loaded) === '{"ga":true,"meta":true}'), 'Measure.loaded reports ga + meta only');
    ok(await page.$('a[href^="tel:"][data-ev]') !== null, 'demo line tel: link carries data-ev');
    await clickNoNav(page, 'a[href^="tel:"][data-ev]'); await sleep(100);
    const telEv = await page.$eval('a[href^="tel:"][data-ev]', a => a.getAttribute('data-ev'));
    ok(events(rec).includes(telEv), 'demo line click -> event "' + telEv + '"');
    {
      const tc = (await fbqCalls(page)).find(c => c[0] === 'trackCustom' && c[1] === telEv);
      ok(tc && tc.length === 3 && JSON.stringify(tc[2]) === JSON.stringify({ page: '/' }), 'demo line click -> the pixel gets the event name and {page} only');
    }
    // 2026-11-25: the landing CTAs are "Start free trial" (FirstRing monthly plans) -> trial_start, pointing to /start/?plan=FR_*
    ok(await page.$$eval('[data-ev="' + evName('trial', 'start') + '"]', as => as.length > 0 && as.every(a => /^\/start\/\?plan=FR_[A-Z]+/.test(a.getAttribute('href') || ''))),
       'trial CTAs carry data-ev trial_start and point to /start/?plan=FR_*');
    await clickNoNav(page, '[data-ev="' + evName('trial', 'start') + '"]'); await sleep(100);
    ok(events(rec).includes(evName('trial', 'start')), 'CTA click -> trial_start');
    {
      const q = await fbqCalls(page);
      ok(q.some(c => c[0] === 'trackCustom' && c[1] === evName('trial', 'start')), 'trial_start -> fbq trackCustom trial_start (unmapped event)');
      ok(q.some(c => c[0] === 'trackCustom' && c[1] === telEv), 'demo line click -> fbq trackCustom ' + telEv);
      // everything a landing page sends by itself: set autoConfig, init, one PageView (no params), CTA names with {page}
      const pv = q.filter(c => c[0] === 'track');
      ok(pv.length === 1 && pv[0][1] === 'PageView' && pv[0].length === 2, 'landing: the only standard event is one PageView, without params');
      ok(q.every(c => ['set', 'init', 'track', 'trackCustom'].includes(c[0])), 'landing: no other fbq call type');
      ok(q.filter(c => c[0] === 'trackCustom').every(c => c.length === 3 && JSON.stringify(Object.keys(c[2])) === '["page"]' && c[2].page === '/'),
        'landing: every custom event carries {page: <path>} and nothing else');
      // mapped funnel events -> standard Meta events (fired through the public API: the submit / pay steps live on other pages)
      await page.evaluate((a, b) => { window.Measure.track(a, { page: '/x' }); window.Measure.track(b, { method: 'upwork' }); }, evName('quote', 'submit'), evName('pay', 'click'));
      const q2 = await fbqCalls(page);
      ok(q2.some(c => c[0] === 'track' && c[1] === 'Lead'), 'quote_submit -> fbq track Lead');
      ok(q2.some(c => c[0] === 'track' && c[1] === 'InitiateCheckout' && c[2] && c[2].method === 'upwork'), 'pay_click -> fbq track InitiateCheckout {method}');
      ok(!q2.some(c => c[0] === 'trackCustom' && (c[1] === evName('quote', 'submit') || c[1] === evName('pay', 'click'))), 'mapped events are not also sent as custom events');
      ok(!JSON.stringify(q2).includes('"em"'), 'no advanced matching fields in any fbq call');
    }
    const ft = await page.evaluate(() => JSON.parse(localStorage.getItem('aplp_ft_utm') || 'null'));
    ok(ft && ft.utm_source === 'facebook' && ft.utm_medium === 'paid' && ft.utm_campaign === 'launch_oct' && ft.landing_path === '/' && ft.first_seen, 'first-touch UTM stored');
    await page.goto(BASE + '/real-estate/?utm_source=google&utm_medium=cpc', { waitUntil: 'load' }); await settle();
    const ft2 = await page.evaluate(() => JSON.parse(localStorage.getItem('aplp_ft_utm') || 'null'));
    ok(ft2 && ft2.utm_source === 'facebook', 'a later utm_* visit does not overwrite the first touch');

    // ---------------------------------------------------------------- portal: sign in (mock), questionnaire start
    CASE = 'portal ids set';
    rec.tags.length = 0; rec.calls.length = 0;
    await page.goto(BASE + '/start/?offer=WEB', { waitUntil: 'load' });   // the questionnaire is the website one since 2026-11-25
    await page.waitForSelector('#email');
    await page.type('#email', 'measure-e2e@example.com'); await page.click('#sendBtn'); await page.waitForSelector('#mockCode');
    const code = (await page.$eval('#mockCode', e => e.textContent)).trim();
    await page.type('#code', code);
    await page.waitForSelector('#profileForm', { timeout: 10000 });
    ok(rec.tags.some(u => u.includes(GA)), 'portal loads GA4');
    ok(!rec.tags.some(u => /clarity\.ms/.test(u)) && await page.evaluate(() => typeof window.clarity === 'undefined'),
      'sign-in / portal: no session-replay tag');
    ok(!rec.tags.some(u => /facebook\.net/.test(u)), 'portal / sign-in never loads the Meta Pixel');
    ok(await page.evaluate(() => typeof window.fbq === 'undefined' && window.Measure.loaded.meta === false), 'portal: no fbq, loaded.meta false');
    await page.type('#p_full_name', 'Dana Measure'); await page.type('#p_company', 'Measure HVAC'); await page.type('#p_phone', '7135550199');
    await page.click('#pSave');
    await page.waitForFunction(() => location.pathname.startsWith('/start/q/'), { timeout: 10000 }); await settle();
    ok(events(rec).includes(evName('quote', 'start')), 'questionnaire created -> quote_start');
    ok(!rec.tags.some(u => /facebook\.net/.test(u)) && await page.evaluate(() => typeof window.fbq === 'undefined'),
      'questionnaire (/start/q/) never loads the Meta Pixel');
    const qn = await page.evaluate(() => { const d = JSON.parse(localStorage.getItem('aplp_mock_db_v1') || '{}'); return (d.questionnaires || []).slice(-1)[0]; });
    ok(qn && qn.utm && qn.utm.utm_source === 'facebook' && qn.utm.utm_campaign === 'launch_oct' && qn.utm.landing_path === '/', 'first-touch UTM stored on the questionnaire');
    // referrer: from the questionnaire (its URL carries the questionnaire id) to the home page by the logo
    CASE = 'referrer';
    ok(/\/start\/q\/\?.*id=/.test(page.url()), 'questionnaire URL carries an id (' + page.url().replace(BASE, '') + ')');
    // GA never gets the questionnaire id: page_location is the path only on every portal page (2026-12-31)
    {
      const qid = new URL(page.url()).searchParams.get('id');
      const locs = configs(rec).map(c => c[2] && c[2].page_location);
      ok(qid && qid.length > 5 && locs.length >= 2 && locs[locs.length - 1] === BASE + '/start/q/', 'GA page_location on /start/q/ is the path only (' + locs.join(' ') + ')');
      ok(locs.every(u => typeof u === 'string' && !/[?&](id|offer|plan|code|token)=|#/.test(u)), 'no portal page passes a query id, offer or token to GA as page_location');
      ok(!JSON.stringify(rec.calls).includes(qid), 'the questionnaire id never reaches GA (' + rec.calls.length + ' calls)');
      const p2 = await newPage(browser);
      await p2.page.goto(BASE + '/start/?plan=FR_STARTER&utm_source=newsletter&id=should-not-leave&utm_campaign=jan#billing', { waitUntil: 'load' }); await settle();
      const c2 = configs(p2.rec)[0];
      ok(c2 && c2[2].page_location === BASE + '/start/?utm_source=newsletter&utm_campaign=jan', 'only the campaign parameters stay in page_location (' + (c2 && c2[2].page_location) + ')');
      await p2.page.browserContext().close();
    }
    await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), page.click('a.brandmark')]); await settle();
    const ref = await page.evaluate(() => document.referrer);
    ok(new URL(page.url()).pathname === '/' && ref === BASE + '/', 'logo click from /start/q/?id=… -> home page referrer is the origin only (' + ref + ')');
    ok(!/id=|start/.test(ref), 'home page referrer has no "id=" and no path');
    ok((await fbqCalls(page)).some(c => c[0] === 'track' && c[1] === 'PageView'), 'the pixel does run on that home page (the referrer matters)');
    await page.browserContext().close();
  }
  CASE = 'no session replay';
  for (const u of LANDING) {
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + u, { waitUntil: 'load' }); await settle();
    ok(rec.tags.some(t => t.includes(GA)), u + ': GA4 loads');
    ok(rec.tags.filter(t => t.includes('connect.facebook.net/en_US/fbevents.js')).length === 1, u + ': Meta Pixel loads (public marketing page)');
    ok(!rec.tags.some(t => /clarity\.ms/.test(t)) && await page.evaluate(() => typeof window.clarity === 'undefined'),
      u + ': no session-replay tag (clarity_id in the served config is ignored)');
    await page.browserContext().close();
  }
  CASE = 'pixel-free pages';
  for (const u of ['/start/', '/start/?offer=WEB', '/start/admin/', '/quote/#t=fixture', '/quote/?t=fixture-upworklink']) {
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + u, { waitUntil: 'load' }); await settle();
    ok(!rec.tags.some(t => /facebook\.net/.test(t)) && await page.evaluate(() => typeof window.fbq === 'undefined'), u + ': no Meta Pixel');
    await page.browserContext().close();
  }
  for (const u of ['/legal/privacy/', '/legal/terms/', '/legal/service-agreement/', '/legal/refund/']) {
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + u, { waitUntil: 'load' }); await settle();
    ok(rec.tags.length === 0 && rec.calls.length === 0, u + ': legal page loads no measurement tag (' + rec.tags.join(', ') + ')');
    ok(await page.evaluate(() => typeof window.fbq === 'undefined' && typeof window.gtag === 'undefined'), u + ': no fbq / gtag');
    await page.browserContext().close();
  }
  CASE = 'referrer';
  for (const [u, sel] of [['/start/?plan=FR_STARTER&niche=general', 'a.brandmark'], ['/start/?calendar=google&result=connected', '#navlinks a[href="/"]']]) {
    const { page } = await newPage(browser);
    await page.goto(BASE + u, { waitUntil: 'load' }); await page.waitForSelector(sel); await settle();
    await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), page.click(sel)]);
    const ref = await page.evaluate(() => document.referrer);
    ok(new URL(page.url()).pathname === '/' && ref === BASE + '/', u + ' -> / by ' + sel + ': referrer is the origin only (' + ref + ')');
    await page.browserContext().close();
  }
  for (const f of ['start/index.html', 'start/q/index.html', 'start/admin/index.html', 'legal/privacy/index.html', 'legal/terms/index.html',
    'legal/service-agreement/index.html', 'legal/refund/index.html', '_styleguide/index.html', 'demo-site/home-services/index.html',
    'demo-site/home-services/services/index.html', 'demo-site/home-services/about/index.html',
    'demo-site/home-services/reviews/index.html', 'demo-site/home-services/contact/index.html']) {
    ok(/<meta name="referrer" content="strict-origin">/.test(fs.readFileSync(path.join(SITE, f), 'utf8')), f + ': referrer policy strict-origin');
  }
  ok(/<meta name="referrer" content="no-referrer">/.test(fs.readFileSync(path.join(SITE, 'quote/index.html'), 'utf8')), 'quote page: referrer policy no-referrer');
  {
    CASE = 'admin ids set';
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + '/start/admin/', { waitUntil: 'load' }); await settle();
    ok(page.url().includes('/start/admin/'), 'admin page stays on /start/admin/');
    ok(rec.tags.length === 0, 'admin screens load no tags (' + rec.tags.join(', ') + ')');
    await page.browserContext().close();
  }

  // ------------------------------------------------------------------ quote page: GA only, token-free, quote_open + pay_click
  CASE = 'quote ids set';
  {
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + '/quote/?t=fixture-upworklink', { waitUntil: 'load' });
    await page.waitForSelector('[data-pay]', { timeout: 10000 }); await settle();
    ok(rec.tags.some(u => u.includes(GA)), 'quote page loads GA4');
    ok(!rec.tags.some(u => /clarity\.ms/.test(u)), 'quote page: no session-replay tag');
    ok(!rec.tags.some(u => /facebook\.net/.test(u)), 'quote page never loads the Meta Pixel');
    ok(await page.evaluate(() => typeof window.fbq === 'undefined' && window.Measure.loaded.meta === false), 'quote page: no fbq, loaded.meta false');
    const cf = configs(rec)[0];
    ok(cf && cf[2] && cf[2].page_location === BASE + '/quote/' && cf[2].page_referrer === '', 'GA page_location has no token');
    ok(!JSON.stringify(rec.calls).includes('fixture-upworklink'), 'token never reaches GA');
    ok(events(rec).includes(evName('quote', 'open')), 'quote_open fired');
    await clickNoNav(page, '[data-pay]'); await sleep(100);
    const pc = rec.calls.find(c => c[0] === 'event' && c[1] === evName('pay', 'click'));
    ok(pc && pc[2] && pc[2].method === 'upwork', 'Upwork contract click -> pay_click {method: upwork}');
    await page.browserContext().close();
  }
  {
    const { page, rec } = await newPage(browser);
    await page.goto(BASE + '/quote/#t=fixture', { waitUntil: 'load' });
    await page.waitForSelector('#acceptForm', { timeout: 10000 });
    await page.type('#accName', 'Dana Measure'); await page.click('#accAgree'); await page.click('#accBtn'); await settle();
    ok(events(rec).includes(evName('quote', 'accept')), 'accept -> quote_accept');
    await page.browserContext().close();
  }

  // ------------------------------------------------------------------ 3. GPC / DNT: nothing even with IDs
  for (const priv of ['gpc', 'dnt', 'off']) {   // 'off' = the visitor's own switch (localStorage aplp_measure_off)
    CASE = priv;
    for (const u of [...LANDING, '/start/', '/quote/#t=fixture', '/legal/privacy/']) {
      const { page, rec } = await newPage(browser, { privacy: priv });
      await page.goto(BASE + u, { waitUntil: 'load' }); await settle();
      if (LANDING.includes(u) && await page.$('[data-ev]')) { await clickNoNav(page, '[data-ev]'); await sleep(100); }
      ok(rec.tags.length === 0 && rec.calls.length === 0, u + ': no tag, no dataLayer call');
      ok(await page.evaluate(() => typeof window.fbq === 'undefined' && typeof window.gtag === 'undefined'), u + ': no fbq, no gtag');
      await page.browserContext().close();
    }
  }
  // quote page with a pay button + the visitor's switch: nothing either, also after the pay click
  {
    CASE = 'off';
    const { page, rec } = await newPage(browser, { privacy: 'off' });
    await page.goto(BASE + '/quote/?t=fixture-upworklink', { waitUntil: 'load' });
    await page.waitForSelector('[data-pay]', { timeout: 10000 }); await settle();
    await clickNoNav(page, '[data-pay]'); await sleep(100);
    ok(rec.tags.length === 0 && rec.calls.length === 0, 'quote page + pay click: no tag, no dataLayer call');
    await page.browserContext().close();
  }

  // ------------------------------------------------------------------ 3a. the switch on the Privacy Policy page
  CASE = 'switch';
  {
    const { page, rec } = await newPage(browser);
    const OFF = 'Turn off ad and analytics measurement in this browser', ON = 'Turn measurement back on';
    const ui = () => page.evaluate(() => { const b = document.querySelector('#measure-choice button');
      return { hidden: document.getElementById('measure-choice').hidden, label: b.textContent, tag: b.tagName, type: b.type,
        state: document.getElementById('measure-state').textContent, role: document.getElementById('measure-state').getAttribute('role'),
        described: b.getAttribute('aria-describedby'), flag: localStorage.getItem('aplp_measure_off') }; });
    await page.goto(BASE + '/legal/privacy/#your-privacy-choices', { waitUntil: 'load' }); await settle();
    let v = await ui();
    ok(!v.hidden && v.tag === 'BUTTON' && v.type === 'button' && v.label === OFF && v.flag === null, 'switch shown as a button, measurement on by default');
    ok(v.state === 'Measurement is on in this browser.' && v.role === 'status' && v.described === 'measure-state', 'state said in words, in a status region the button points to');
    await page.focus('#measure-choice button'); await page.keyboard.press('Enter');   // keyboard
    v = await ui();
    ok(v.flag === '1' && v.label === ON && v.state === 'Measurement is off in this browser. We will not load the Meta Pixel or Google Analytics here.', 'Enter on the button: flag set, label + state changed, no reload');
    ok(rec.tags.length === 0 && rec.calls.length === 0, 'the Privacy Policy page itself loads nothing, before or after the click');
    ok(await page.evaluate(() => document.cookie === ''), 'no cookie set by the switch');
    for (const u of [...LANDING, '/start/']) {
      await page.goto(BASE + u, { waitUntil: 'load' }); await settle();
      if (LANDING.includes(u) && await page.$('[data-ev]')) { await clickNoNav(page, '[data-ev]'); await sleep(100); }
      ok(rec.tags.length === 0 && rec.calls.length === 0 && await page.evaluate(() => typeof window.fbq === 'undefined' && typeof window.gtag === 'undefined'),
        'after the switch: ' + u + ' loads nothing (' + rec.tags.join(', ') + ')');
    }
    await page.goto(BASE + '/legal/privacy/', { waitUntil: 'load' }); await settle();
    v = await ui();
    ok(v.label === ON && v.flag === '1', 'the choice is still shown on a later visit');
    await page.click('#measure-choice button');
    v = await ui();
    ok(v.flag === null && v.label === OFF && v.state === 'Measurement is on in this browser.', 'second click: flag removed, back on');
    await page.goto(BASE + '/', { waitUntil: 'load' }); await settle();
    ok(rec.tags.some(t => t.includes(GA)) && rec.tags.some(t => t.includes('connect.facebook.net')), 'switch back on: GA4 + Meta Pixel load again');
    // a page that is already open: the flag stops further events at once
    const before = { ga: rec.calls.length, fb: (await fbqCalls(page)).length };
    await page.evaluate(() => localStorage.setItem('aplp_measure_off', '1'));
    await clickNoNav(page, '[data-ev]'); await sleep(100);
    await page.evaluate(() => window.Measure.track('demo_start', { page: '/' }));
    ok(rec.calls.length === before.ga && (await fbqCalls(page)).length === before.fb, 'flag set while a page is open: no further gtag / fbq call from it');
    await page.browserContext().close();
  }
  {
    const { page } = await newPage(browser, { privacy: 'gpc' });
    await page.goto(BASE + '/legal/privacy/', { waitUntil: 'load' }); await settle();
    ok(await page.$eval('#measure-state', e => e.textContent) === 'Your browser sends a privacy signal, so measurement is already off here.', 'with GPC the state line says measurement is already off');
    await page.browserContext().close();
  }
  // ------------------------------------------------------------------ 3c. completed sign-up -> GA sign_up, once
  paddleOff = true;
  for (const priv of ['', 'gpc']) {
    CASE = 'sign_up' + (priv ? ' ' + priv : '');
    const { page, rec } = await newPage(browser, { privacy: priv });
    const mail = 'measure-signup' + (priv ? '-' + priv : '') + '@example.com', phone = priv ? '(713) 555-0143' : '(713) 555-0142';
    const setVal = (sel, v) => page.$eval(sel, (e, val) => { e.value = val; e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); }, v);
    const signUps = () => rec.calls.filter(c => c[0] === 'event' && c[1] === 'sign_up');
    await page.emulateTimezone('America/Chicago');   // a US time zone: the sign-up form then asks for no extra field
    await page.goto(BASE + '/start/?plan=FR_STARTER&niche=home_services&utm_source=newsletter', { waitUntil: 'load' });
    await page.waitForSelector('#email');
    await page.type('#email', mail); await page.click('#sendBtn'); await page.waitForSelector('#mockCode');
    await page.type('#code', (await page.$eval('#mockCode', e => e.textContent)).trim());
    await page.waitForSelector('#suForm', { timeout: 10000 });
    await setVal('#su_name', 'Dana Measure'); await setVal('#su_company', 'Measure Plumbing'); await setVal('#su_phone', phone);
    const planCode = await page.$eval('input[name=su_plan]:checked', e => e.value);
    await page.$eval('#suConsent', b => b.click()); await sleep(200);
    await page.$eval('#suGo', b => b.click());
    await page.waitForSelector('#demoPay', { timeout: 10000 }); await settle();
    ok(signUps().length === 0, 'no sign_up while the card step is still open');
    await page.$eval('#demoPay', b => b.click());
    await page.waitForSelector('[role=tablist]', { timeout: 10000 }); await settle();
    const subs = await page.evaluate(() => (JSON.parse(localStorage.getItem('aplp_mock_db_v1') || '{}').subscriptions || []).length);
    ok(subs === 1, 'the plan really started (one subscription in the mock database)');
    if (priv) {
      ok(rec.tags.length === 0 && rec.calls.length === 0, 'Global Privacy Control: the sign-up sends nothing');
    } else {
      const su = signUps();
      ok(su.length === 1, 'completed sign-up -> exactly one sign_up (' + su.length + ')');
      ok(su[0] && JSON.stringify(su[0][2]) === JSON.stringify({ method: 'trial', plan: planCode }) && /^FR_[A-Z]+$/.test(planCode),
        'sign_up carries {method, plan} only (' + JSON.stringify(su[0] && su[0][2]) + ')');
      const sent = JSON.stringify(rec.calls);
      ok(!/measure-signup|example\.com|555-?0142|7135550142|Dana|Measure Plumbing/.test(sent), 'no e-mail, phone, name or business name in anything sent to GA');
      const ref = await page.evaluate(() => sessionStorage.getItem('su_tracked_ref'));
      ok(ref && ref.length > 3 && !sent.includes(ref), 'the checkout ref stays in the tab (never sent)');
      ok(configs(rec).every(c => typeof c[2].page_location === 'string' && !/[?&](plan|niche|id)=/.test(c[2].page_location)), 'GA page_location keeps only the campaign parameters');
      ok(!rec.tags.some(u => /facebook\.net/.test(u)) && await page.evaluate(() => typeof window.fbq === 'undefined'), 'the sign-up never reaches the Meta Pixel (portal: meta off)');
      await page.reload({ waitUntil: 'load' }); await page.waitForSelector('[role=tablist]', { timeout: 10000 }); await settle();
      ok(signUps().length === 1, 'a reload of the portal does not count the sign-up again');
    }
    await page.browserContext().close();
  }
} finally {
  await browser.close();
  server.close();
}
problems.forEach(p => { fail++; console.log('  FAIL ' + p); });
console.log((fail ? '❌' : '✅') + ' e2e_measure: ' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);
