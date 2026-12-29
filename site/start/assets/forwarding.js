/* The call-forwarding step ("Forward your missed calls"), shared by the Setup checklist (portal-b.js) and the setup chat
   (setup-chat.js). Design 2026-11-29: the fast path.
     1. who you pay for the line (detected from the number when the server can, one tap to confirm; else a short list)
        and one question: "Only calls I miss" / "Every call";
     2. one button that dials the code with the receptionist's number already inside, with Copy always beside it, and a
        QR code on a computer; phone systems and office lines get their own short steps;
     3. "Check it now": OUR system calls the business number and watches whether the call comes back
        (Backend.forwardingCheck -> Edge Function `forwarding` -> the runtime). No second phone.
   The status shown is the server's truth, never the owner's word (forwarding_steps.mjs statusOf, the same rule as the
   database's private.forwarding_state): Connected only with proof, "Not confirmed yet" when the owner says it is set,
   Not connected otherwise.
   Data: /assets/carriers.json (config/carriers.json) and /assets/forwarding.json, turned into steps by
   /assets/forwarding_steps.mjs: the same module the forwarding e-mails use.
   Customer words: never "conditional forwarding", never "provider". A code that is not certain says "Try this code". */
(function () {
  // content-hash versions, filled in by tools/asset_version.py
  const AV = /*asset-v*/{"/assets/carriers.json":"a03958c570","/assets/forwarding.json":"0d7e9feb57","/assets/forwarding_steps.mjs":"8d23ad2b2b"}/*/asset-v*/;
  const S = window.Start, B = window.Backend;
  const esc = s => S.esc(s);
  const v = u => u + (AV[u] ? '?v=' + AV[u] : '');
  let DATA = null, CFG = null, F = null, loading = null;
  // what the owner is looking at; survives the checklist redrawing itself
  const ui = { panel: '', askOthers: false, askAll: false, picked: '', lookup: null, lookupFor: '', checking: null, note: '', noteText: '',
    dialled: false, sent: '', busy: false, changing: false, hideResult: false };
  let ctx = null, pollTimer = 0, hintTimer = 0, numTimer = 0;

  function load() {
    loading = loading || Promise.all([
      fetch(v('/assets/carriers.json')).then(r => r.json()), fetch(v('/assets/forwarding.json')).then(r => r.json()), import(v('/assets/forwarding_steps.mjs')),
    ]).then(([c, f, m]) => { DATA = c; CFG = f; F = m; });
    return loading;
  }
  const ready = () => !!(DATA && F);
  const platform = () => { const ua = navigator.userAgent || ''; return /iPhone|iPad|iPod/.test(ua) ? 'ios' : /Android/.test(ua) ? 'android' : /Mobi/.test(ua) ? 'phone' : 'desktop'; };
  const onPhone = () => platform() !== 'desktop';
  const bold = s => esc(s).replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  const itemOf = d => (d.ob || []).find(o => o.key === 'forward_calls') || null;
  const numberOf = d => (d.tenant && d.tenant.twilio_number) || '';
  const bizOf = (d, it) => (((d.tenant || {}).config || {}).business || {}).main_phone || ((it || {}).data || {}).business_phone || '';
  const fmt = n => (F ? F.fmtPhone(n) : n);
  const modeOf = data => (data.mode === 'all' ? 'all' : data.mode === 'missed' ? 'missed' : '');
  const isPlan = d => !!(d.client && d.client.billing_mode === 'subscription');
  /** the number job as client_billing shows it: working | done | delayed (held / failed) | deferred (not asked for yet:
   *  20261204100700_us_number_on_demand.sql); {} when unknown */
  const numberJob = d => ((d.billing || {}).setup || []).find(j => j.kind === 'number') || {};
  /** the plan is not running (cancelled, paused, ended): request_my_number keeps a deferred number job deferred, nothing is bought */
  const planStopped = d => { const s = ((d.billing || {}).subscription || {}).status; return !!s && ['trialing', 'active', 'past_due'].indexOf(s) === -1; };
  const NUMBER_PLAN_OFF = 'Your receptionist’s number is set up once your plan is active again.';

  // ------------------------------------------------------------------ status (checklist pill, home line, admin)
  /** connected | unconfirmed | not_connected (never throws; before the module is loaded the same rule is applied here) */
  function statusOf(it) {
    if (F) return F.statusOf(it);
    const d = (it && it.data) || {};
    if (!it || it.status !== 'done' || d.lost_at) return 'not_connected';
    return ['probe', 'forwarded_from', 'own_number'].indexOf(d.verified) !== -1 ? 'connected' : 'unconfirmed';
  }
  const LABEL = { connected: 'Connected', unconfirmed: 'Not confirmed yet', not_connected: 'Not connected' };
  function pillHtml(it) {
    if (it.status === 'need_help') return '<span class="pill pill--need_help">Help requested</span>';
    const st = statusOf(it);
    return '<span class="pill pill--fw-' + st + '" data-fw-state="' + st + '">' + LABEL[st] + '</span>';
  }
  /** A reminder for the top of the Setup tab and the home status: null when forwarding is connected or not relevant yet. */
  function reminder(d) {
    const it = itemOf(d); if (!it || !numberOf(d)) return null;
    const st = statusOf(it), data = it.data || {};
    if (st === 'connected') return null;
    if (st === 'unconfirmed') return { kind: 'warn', text: 'Call forwarding is not confirmed yet. One tap checks it.' };
    if (data.lost_at) return { kind: 'err', text: 'Calls to your business number are not reaching your receptionist right now.' };
    if (data.skipped_at) return { kind: 'err', text: 'You skipped call forwarding, so your calls are not reaching your receptionist yet.' };
    return null;
  }

  // ------------------------------------------------------------------ the step
  /** The step body. The inside of #fw is painted by bind() once the data is loaded. */
  function stepHtml(it, d) {
    // true with and without the automatic check call (FORWARDING_PROBE_LIVE): which check it is shows when it is started
    return '<p>Send your calls to your receptionist. It takes about a minute, and then we help you check it.</p>' +
      '<div class="fw" id="fw" data-item="' + esc(it.id) + '">' + (ready() ? inner(it, d) : '<p class="muted">Loading your steps…</p>') + '</div>' +
      // Service Agreement section 8, "Your own privacy notice" (legal decisions 2026-11-27, item 5): stays in this step, below the action
      '<p class="notice" role="note" id="ob_privnote">Your privacy notice to your customers (for example on your website) needs to say that you use service providers, including AI providers, to answer, transcribe and record calls and messages for your business. You may use this sentence: <i>“We use service providers, including AI assistants, to answer, transcribe and record calls and messages on our behalf.”</i></p>';
  }

  function stateBox(it, d) {
    const st = statusOf(it), kind = st === 'connected' ? 'ok' : st === 'unconfirmed' ? 'warn' : 'err';
    const line = F.statusLine(it, bizOf(d, it));
    return '<div class="fw-state fw-state--' + kind + '" id="fw_state" data-state="' + st + '" role="status"><b>' + LABEL[st] + '.</b> ' + esc(line) + '</div>';
  }
  const btn = (label, attrs, cls) => '<button type="button" class="btn ' + (cls || 'btn--ghost') + ' btn--sm" ' + attrs + '>' + esc(label) + '</button>';
  const link = (label, act) => '<button type="button" class="linkbtn" data-fw="' + act + '">' + esc(label) + '</button>';

  function bizBlock(d, it) {
    const biz = bizOf(d, it);
    return '<details class="fw-biz" id="fw_biz"' + (biz ? '' : ' open') + '><summary>' + (biz ? 'Your business number: <b class="mono">' + esc(fmt(biz)) + '</b> · Change' : 'Add your business number') + '</summary>' +
      '<div class="field"><label for="ob_bizphone">The number your customers call</label>' +
      '<input class="input" id="ob_bizphone" inputmode="tel" autocomplete="tel" value="' + esc(fmt(biz)) + '"></div>' +
      '<div id="msg_bizphone" aria-live="polite"></div><div class="btn-row">' + btn('Save business number', 'id="ob_bizsave"') + '</div></details>';
  }
  function fullSelect(cur) {
    const groups = [['mobile', 'Mobile phones'], ['landline', 'Office lines'], ['system', 'Business phone systems']];
    const opt = c => '<option value="' + esc(c.key) + '"' + (c.key === cur ? ' selected' : '') + '>' + esc(c.label) + '</option>';
    return '<div class="field"><label for="ob_car">Who do you pay for this phone line?</label><select class="select" id="ob_car"><option value="">Choose…</option>' +
      groups.map(g => '<optgroup label="' + g[1] + '">' + DATA.carriers.filter(c => c.group === g[0]).map(opt).join('') + '</optgroup>').join('') +
      opt(F.carrierOf(DATA, 'other')) + '</select></div>';
  }

  // screen 1: who + when
  function whoHtml(it, d) {
    const data = it.data || {}, biz = bizOf(d, it), lk = ui.lookup || {};
    const guess = ui.picked || data.carrier || (ui.askOthers ? '' : lk.carrier) || '';
    const c = guess ? F.carrierOf(DATA, guess) : null;
    let h = '';
    if (c && !ui.askOthers) {
      const kind = c.group === 'mobile' ? ' mobile' : c.group === 'landline' ? ' line' : '';
      h += '<p class="fw-lead" id="fw_guess">' + (ui.picked || data.carrier ? 'Your line: <b>' + esc(c.label) + '</b>.' : 'Looks like <b class="mono">' + esc(fmt(biz)) + '</b> is ' + (/^[AEIOU]/.test(c.label) ? 'an' : 'a') + ' <b>' + esc(c.label) + '</b>' + kind + '.') +
        ' ' + link(c.key === 'other' ? 'Choose again' : 'Not ' + c.label + '?', 'notcar') + '</p>';
      h += '<h3 class="h-sub" id="fw_whenH">When should your receptionist answer?</h3><div class="fw-modes" role="group" aria-labelledby="fw_whenH">' +
        '<button type="button" class="fw-mode" data-fw-mode="missed"><b>Only calls I miss</b>' + (c.group === 'mobile' || c.group === 'other' ? '<span class="fw-tag">Recommended</span>' : '') +
        '<span>Your phone rings first. Calls you don’t answer go to your receptionist.</span></button>' +
        '<button type="button" class="fw-mode" data-fw-mode="all"><b>Every call</b><span>Your phone doesn’t ring. Your receptionist answers every call.</span></button></div>';
    } else {
      const opts = ui.askAll ? [] : (lk.options && lk.options.length ? lk.options : F.shortList(DATA, '', ''));
      h += '<h3 class="h-sub" id="fw_whoH">Who do you pay for this phone line?</h3>' +
        (ui.askAll ? fullSelect('') : '<div class="fw-cars" role="group" aria-labelledby="fw_whoH">' + opts.map(o => btn(o.label, 'data-fw-car="' + esc(o.key) + '"')).join('') + btn('Someone else', 'data-fw="allcars"') + '</div>');
    }
    return h + bizBlock(d, it);
  }

  // An iPhone blocks links that turn on call forwarding (carriers.json iphone.dial_links), and the tester of 2026-12-28 ended up
  // in the phone's Settings switch, which forwards every call. So on an iPhone the way is Copy, then paste in the Phone app,
  // as numbered steps; the dial link stays only as a small "try it anyway".
  const IOS_STEPS = ['Tap **Copy the code**.', 'Open the **Phone** app and tap **Keypad**.', 'Paste the code and tap the green call button.'];
  function codeBlock(code, id) {
    const p = platform(), show = '<p class="fw-code mono" id="' + id + '">' + esc(code.dial) + '</p>';
    if (p === 'ios') {
      return show + '<div class="btn-row">' + btn('Copy the code', 'id="' + id + '_copy" data-fw="copy" data-copy="' + esc(code.dial) + '"', 'btn--primary') + '</div>' +
        '<ol class="how" id="' + id + '_ios">' + IOS_STEPS.map(x => '<li>' + bold(x) + '</li>').join('') + '</ol>' +
        '<p class="small muted">An iPhone may block dialing this code from a web page, so copying it is the sure way. ' +
        '<a class="linkbtn" id="' + id + '_dial" href="' + esc(code.tel) + '" data-fw="dial">Try dialing from here anyway</a></p>';
    }
    const dial = '<a class="btn btn--primary" id="' + id + '_dial" href="' + esc(code.tel) + '" data-fw="dial">Turn it on</a>';
    return show + '<div class="btn-row">' + dial + btn('Copy', 'id="' + id + '_copy" data-fw="copy" data-copy="' + esc(code.dial) + '"') + '</div>';
  }
  /** This company's "Every call" way on an iPhone is the phone's own Call Forwarding switch (read from its steps in carriers.json) */
  const iphoneSwitch = all => platform() === 'ios' && !!all && all.kind === 'steps' && all.steps.some(x => /iPhone/.test(x)) && all.steps.some(x => /\*\*Call Forwarding\*\*/.test(x));
  const SWITCH_WARN = 'Don’t use the Call Forwarding switch in your iPhone’s Settings for this. It sends every call to your receptionist, and your phone stops ringing.';
  /** "The code didn't work?": the other code where there is one, then the ways that always work, with what "every call" means */
  function noWorkHtml(p, all, hasRetryAbove) {
    let h = '<details class="fw-more" id="fw_nowork"><summary>The code didn’t work?</summary>';
    if (p.retry && !hasRetryAbove) h += '<p>Try this other code the same way, then check again.</p>' + codeBlock(p.retry, 'fw_alt');
    else if (!p.retry) h += '<p>Dial the code again, wait for it to finish, then check again.</p>';
    if (p.mode !== 'all' && all && all.kind !== 'none' && !all.needsHelp) {
      h += '<p id="fw_every_note">' + (iphoneSwitch(all) ? 'Your iPhone’s own switch (Settings, Apps, Phone, Call Forwarding) is a different thing: it sends <b>every</b> call to your receptionist, and your phone will not ring while it is on. Choose it only if that is what you want.'
        : 'You can also send <b>every</b> call to your receptionist. Your phone will not ring while that is on.') + '</p>';
    }
    return h + '<div class="btn-row">' + (p.mode !== 'all' && all && all.kind !== 'none' && !all.needsHelp ? btn('Send every call instead', 'data-fw="every"') : '') + btn('Do it with me', 'data-fw="help"') + '</div></details>';
  }
  function qrBlock(code) {
    if (onPhone() || !window.QR) return '';
    const svg = window.QR.svg(code.tel, { scale: 5, label: 'QR code: dials ' + code.dial });
    return svg ? '<div class="fw-qr" id="fw_qr">' + svg + '<p class="small">On a computer? Point your phone’s camera here. If your phone doesn’t offer to call, type the code in its Phone app.</p></div>' : '';
  }
  function checkBlock(d, it, p, again) {
    const biz = fmt(bizOf(d, it));
    const say = p && p.mode === 'all' ? 'We’ll call ' + esc(biz) + '. Your phone shouldn’t ring. It takes a few seconds.'
      : 'We’ll call ' + esc(biz) + ' from our number. <b>Don’t answer. Let it ring.</b>';
    return '<h3 class="h-sub">' + (again ? 'Check it again' : 'Then we check it') + '</h3><p>' + say + '</p><div class="btn-row">' +
      btn(again ? 'Check it again' : 'Check it now', 'id="ob_test"', 'btn--primary') + '</div>';
  }
  const liveVoicemailHtml = () => { const lv = DATA.iphone.live_voicemail;
    return '<div class="fw-lv" id="fw_lv"><h3 class="h-sub">Turn off Live Voicemail</h3><p>' + esc(lv.why) + '</p><ol class="how">' + lv.steps.map(s => '<li>' + bold(s) + '</li>').join('') + '</ol>' +
      '<p class="small muted">' + esc(lv.older) + '</p></div>'; };

  // what the last check found (or the manual test), as one plain box plus the next thing to do
  function resultHtml(d, it, p) {
    const data = it.data || {}, pr = data.probe || {}, biz = fmt(bizOf(d, it)), num = fmt(numberOf(d));
    const out = ui.note || (!ui.hideResult && pr.status === 'done' ? pr.outcome : '');
    const box = (t, k) => S.msgHtml(t, k || 'err');
    if (ui.checking) {
      return '<div class="fw-wait" id="fw_wait" role="status"><span class="fw-spin" aria-hidden="true"></span><div><b>' + (ui.checking.silent ? 'Checking ' + esc(biz) + '…' : 'Calling ' + esc(biz) + ' now…') + '</b><br>' +
        (ui.checking.silent ? 'This takes a few seconds.' : 'It rings from ' + esc(fmt(ui.checking.from)) + '. Don’t answer. Let it ring. This takes 20 to 40 seconds.') + '</div></div>';
    }
    let h = '';
    if (out === 'answered_elsewhere') {
      h += box('Something else answered before the call could reach your receptionist: your voicemail, or a person.');
      h += '<p>If you picked up yourself, check again and let it ring this time.</p>';
      if (p && p.liveVoicemail && platform() !== 'android') h += liveVoicemailHtml();
    } else if (out === 'no_answer') {
      h += box('Your phone rang, but the call didn’t move over to your receptionist.');
      h += p && p.retry ? '<p>Try this other code, then check again.</p>' + codeBlock(p.retry, 'fw_retry') : '<p>Dial the code again, wait for it to finish, then check again.</p>';
    } else if (out === 'busy') h += box('The line was busy, so we couldn’t check. End any call on that phone and check again.');
    else if (out === 'failed') h += box('We couldn’t place the check call. Please try again in a minute.');
    else if (out === 'timeout') h += box('The check is taking longer than usual. Please try again.');
    else if (out === 'limited') h += box('Please wait a few seconds, then check again.', 'info');
    else if (out === 'error') h += box(ui.noteText || 'Something went wrong. Please try again.');
    else if (out === 'manual' || out === 'blocked' || out === 'blocked_number') {
      // no automatic check for this number or at this moment: the owner tests it by hand, we watch for the call
      h += box((out === 'manual' ? '' : 'We can’t call this number automatically. ') + 'Test it yourself: from another phone, call ' + biz + ' and let it ring. We’re watching for the call for the next 30 minutes.', 'info');
      if (data.test_mismatch_from && (!data.test_unverified_at || data.test_mismatch_at >= data.test_unverified_at)) {
        h += box('A call reached your receptionist through ' + fmt(data.test_mismatch_from) + ', not through ' + biz + '. If that is your business line, change your business number below and check again.');
      } else if (data.test_unverified_at && data.test_direct) {
        h += box('That call came straight from your business phone to ' + num + ', so it doesn’t test anything. From another phone, call ' + biz + ' and let it ring.');
      } else if (data.test_unverified_at) {
        h += box('A call reached your receptionist, but your phone company didn’t tell us it came through ' + biz + '. If you called ' + biz + ' and let it ring, it is set up.', 'info') +
          '<div class="btn-row">' + btn('Yes, I called my business number', 'id="ob_fwdconfirm"', 'btn--primary') + '</div>';
      }
      h += '<p class="notice" role="note" id="ob_textback">Heads-up: once business texting is live (after US carrier registration), hanging up without speaking sends the phone you called from our “Sorry we missed your call” text-back message. That’s expected during a test. Until then, nothing is texted.</p>';
      if (B.mode === 'mock') h += '<div class="btn-row">' + btn('Simulate the forwarded call (demo mode)', 'id="ob_testsim"') + '</div>';
    }
    // twice without success: the two ways that always work
    if ((data.check_fails || 0) >= 2 && ['answered_elsewhere', 'no_answer', 'busy'].indexOf(out) !== -1) {
      h += '<div class="fw-stuck" id="fw_stuck"><p><b>Still not working?</b> Two ways to get your calls answered today:</p><div class="btn-row">' +
        (p && p.mode !== 'all' ? btn('Send every call to the receptionist for now', 'data-fw="every"', 'btn--primary') : '') + btn('Do it with me', 'data-fw="help"') + '</div>' +
        (p && p.mode !== 'all' ? '<p class="small" id="fw_stuck_note">Sending every call means your phone will not ring while it is on.</p>' : '') + '</div>';
    }
    return h;
  }

  // screen 2: the code (or the steps) + the check
  function dialHtml(it, d) {
    const data = it.data || {}, num = numberOf(d);
    const p = F.plan(DATA, data.carrier, modeOf(data) || 'missed', num, platform());
    const all = p.mode === 'all' ? null : F.plan(DATA, data.carrier, 'all', num, platform());
    let h = '<p class="fw-lead" id="fw_choice"><b>' + esc(p.carrier.key === 'other' ? 'Your line' : p.carrier.label) + '</b> · ' + esc(F.MODE_LABEL[p.mode]) + ' ' + link('Change', 'change') + '</p>';
    if (p.needsHelp || p.kind === 'none') {
      h += S.msgHtml(p.why || 'This phone system needs a few extra steps on its side.', 'info') + '<div class="btn-row">';
      if (p.mode === 'missed' && all.kind !== 'none' && !p.needsHelp) h += btn('Send every call instead', 'data-fw="every"', 'btn--primary');
      h += btn('Do it with me', 'data-fw="help"', p.needsHelp ? 'btn--primary' : 'btn--ghost') + '</div>';
      return h;
    }
    if (p.kind === 'code') {
      const here = p.carrier.dial_from === 'this_phone';
      h += '<h3 class="h-sub">Turn it on</h3>';
      if (!here) h += '<p>Pick up the office phone your customers call, wait for the dial tone, and dial this code.</p><p class="fw-code mono" id="fw_code">' + esc(p.code.dial) + '</p><div class="btn-row">' + btn('Copy', 'id="fw_code_copy" data-fw="copy" data-copy="' + esc(p.code.dial) + '"') + '</div>';
      else {
        h += '<p>' + (p.certain ? (platform() === 'ios' ? 'Dial this code from this phone. It hangs up by itself.' : onPhone() ? 'Tap the button. Your phone calls a short code and hangs up by itself.' : 'Dial this code on the phone your customers call. It hangs up by itself.')
          : esc(p.silent && p.carrier.key !== 'other' ? p.carrier.label + ' doesn’t publish a code for this. Try this one.' : 'Try this code.') + ' We check right after whether it worked.') + '</p>' + codeBlock(p.code, 'fw_code');
        h += '<p class="small fw-hint" id="fw_hint"' + (ui.dialled ? '' : ' hidden') + '>Nothing happened? Tap Copy, open your Phone app, paste, and call.</p>' + qrBlock(p.code);
      }
      if (p.hears) h += '<p class="small muted" id="fw_hears">' + esc(p.hears) + '</p>';
      if (here && p.mode !== 'all' && iphoneSwitch(all)) h += '<p class="small fw-hint" id="fw_switch_warn">' + esc(SWITCH_WARN) + '</p>';
    } else {
      h += '<h3 class="h-sub">Turn it on</h3>' + (p.mode === 'all' ? '<p id="fw_allnote">With this on, your phone doesn’t ring. Your receptionist answers every call.</p>' : '') +
        '<ol class="how" id="fw_steps">' + p.steps.map(s => '<li>' + bold(s) + '</li>').join('') + '</ol>';
      if (p.portal) h += '<div class="btn-row"><a class="btn btn--ghost btn--sm" id="fw_portal" href="' + esc(p.portal.url) + '" target="_blank" rel="noopener">Open ' + esc(p.portal.label) + '</a></div>' + (p.portal.who ? '<p class="small muted">Who can do this: ' + esc(p.portal.who) + '</p>' : '');
    }
    const res = resultHtml(d, it, p);
    h += '<div id="msg_forward_calls" aria-live="polite">' + res + '</div>';
    if (!ui.checking) h += checkBlock(d, it, p, !!res);
    if (p.kind === 'code' && p.carrier.dial_from === 'this_phone' && !ui.checking) h += noWorkHtml(p, all, /id="fw_retry"/.test(res));
    const off = F.offSentence(p);
    if (off) h += '<p class="small muted" id="fw_off">' + esc(off) + '</p>';
    return h;
  }

  function footerHtml(it, d) {
    const data = it.data || {}, tried = (data.check_attempts || 0) > 0 || !!data.test_started_at;
    let h = '<div class="fw-foot" id="fw_foot">';
    if (ui.panel === 'own') {
      h += '<div class="fw-panel" id="fw_own"><p><b>Use ' + esc(fmt(numberOf(d))) + ' as the number your customers call?</b> Then there is nothing to set up on your phone. Put this number on your Google Business Profile, your website and your ads.</p><div class="btn-row">' +
        btn('Yes, use this number', 'data-fw="own_yes"', 'btn--primary') + btn('Back', 'data-fw="panel_close"') + '</div></div>';
    } else if (ui.panel === 'owner') {
      h += '<div class="fw-panel" id="fw_owner"><div class="field"><label for="fw_owner_email">Their email address</label><span class="hint">We send the same steps, with your receptionist’s number already inside.</span>' +
        '<input class="input" id="fw_owner_email" type="email" autocomplete="off" inputmode="email"></div><div id="fw_owner_msg" aria-live="polite"></div><div class="btn-row">' +
        btn('Send the steps', 'data-fw="owner_send"', 'btn--primary') + btn('Back', 'data-fw="panel_close"') + '</div></div>';
    }
    if (ui.sent) h += S.msgHtml(ui.sent, 'ok');
    h += '<ul class="fw-links">' +
      '<li>' + link('My new number is my business number', 'own') + '</li>' +
      (data.carrier ? '<li>' + link('Email me these steps', 'email') + '</li><li>' + link('Send these steps to the account owner', 'owner') + '</li>' : '') +
      '<li>' + link('Do it with me', 'help') + '</li>' +
      (tried && statusOf(it) === 'not_connected' && !data.lost_at ? '<li>' + link('I’ve set it up, check later', 'markset') + '</li>' : '') +
      (data.skipped_at || statusOf(it) !== 'not_connected' ? '' : '<li>' + link('Skip for now', 'skip') + '</li>') + '</ul>';
    if (data.skipped_at && statusOf(it) === 'not_connected') h += '<p class="small fw-skipped" id="fw_skipped">Skipped for now. Your calls are not reaching your receptionist until this step is done.</p>';
    return h + '</div>';
  }

  // No receptionist number yet. Plan clients: the number is bought when the owner reaches this step (askNumber, the moment the
  // step is on screen; the database kicks the runtime, the cron tick is the fallback), a few seconds, so the step says it is on
  // its way and fills itself in (waitForNumber). A held / failed number job says it is taking longer. Quote clients: we assign
  // the number by hand, as before.
  function noNumberHtml(d) {
    if (!isPlan(d)) return S.msgHtml('Your receptionist’s number appears here when your receptionist is ready. We’ll email you. You can do the other steps first.', 'info');
    const js = numberJob(d).status;
    // asked, and still deferred (askNumber marks it 'inactive'), or a deferred job on a plan that is not running: nothing is on its way
    if (js === 'inactive' || (js === 'deferred' && planStopped(d))) return '<div id="fw_numwait" data-wait="inactive">' + S.msgHtml(NUMBER_PLAN_OFF, 'info') + '</div>';
    if (js === 'delayed') {
      return '<div id="fw_numwait" data-wait="delayed">' + S.msgHtml('Getting your receptionist’s phone number is taking longer than usual. We’re on it. The number appears here as soon as it’s ready.', 'info') + '</div>';
    }
    return '<div class="fw-wait" id="fw_numwait" data-wait="working" role="status"><span class="fw-spin" aria-hidden="true"></span><div>' +
      'Your receptionist’s number is on its way and appears here by itself in a moment.</div></div>';
  }
  function stopNumberWait() { clearInterval(numTimer); numTimer = 0; }
  /** the step is on screen: the setup chat's card, or the checklist's step opened */
  function shown() {
    const root = document.getElementById('fw'); if (!root) return false;
    const det = root.closest('details'); return !det || det.open;
  }
  /** The number on demand: ask for it once per page and account when the step is on screen (Backend.requestNumber =
   *  request_my_number: idempotent, the database buys it once however many tabs ask). Then wait for it as before. */
  let asked = '';
  const keyOf = d => (d.client && d.client.id) || 'me';
  async function askNumber() {
    if (!ctx || numberOf(ctx.d) || !isPlan(ctx.d) || !B.requestNumber || !shown()) return;
    const d = ctx.d, key = keyOf(d);
    if (asked === key) return;
    asked = key;
    let r = null;
    try { r = await B.requestNumber('portal'); } catch (e) { asked = ''; return; }   // tried again the next time the step opens
    const job = numberJob(d);
    // still deferred after asking = the plan is not running (cancelled / paused): said so (NUMBER_PLAN_OFF), never a spinner
    if (job.kind && r && r.status && r.status !== 'none') job.status = r.status === 'deferred' ? 'inactive' : r.status;
    if (!ctx || ctx.d !== d) return;
    repaint();
    const gl = document.getElementById('autoGoLive');
    if (gl && window.PortalB && window.PortalB.autoGoLiveHtml) gl.outerHTML = window.PortalB.autoGoLiveHtml(d);
  }
  /** While the step waits for the number: read the tenant every few seconds; when the number is there, fill the step in
   *  place (never a full redraw: the owner may be typing in another step) and update the go-live line above the steps. */
  function waitForNumber() {
    if (numTimer || !ctx || numberOf(ctx.d) || !B.getTenant) return;
    if (numberJob(ctx.d).status === 'deferred' && asked !== keyOf(ctx.d)) return;   // not asked for yet (a closed step): nothing is on its way
    const until = Date.now() + 30 * 60000;
    let n = 0;
    numTimer = setInterval(async () => {
      if (!ctx || !document.getElementById('fw_numwait') || Date.now() > until) { stopNumberWait(); return; }
      n++;
      try {
        const t = await B.getTenant();
        if (!ctx || !document.getElementById('fw_numwait')) { stopNumberWait(); return; }
        const d = ctx.d;
        if (t && t.twilio_number) {
          stopNumberWait();
          d.tenant = Object.assign({}, d.tenant || {}, t);
          const job = numberJob(d); if (job.kind) job.status = 'done';
          repaint();
          const gl = document.getElementById('autoGoLive');
          if (gl && window.PortalB && window.PortalB.autoGoLiveHtml) gl.outerHTML = window.PortalB.autoGoLiveHtml(d);
          const it = itemOf(d); if (it) lookup(it, d);
          return;
        }
        if (n % 10 === 0 && B.getBilling) {   // now and then: has the job been held or failed (or picked up again)?
          const was = numberJob(d).status, b = await B.getBilling().catch(() => null);
          if (b && ctx && ctx.d === d) { d.billing = b; if (numberJob(d).status !== was) repaint(); }
        }
      } catch (e) { /* keep waiting */ }
    }, B.mode === 'mock' ? 300 : 3000);
  }

  function inner(it, d) {
    const data = it.data || {}, num = numberOf(d), st = statusOf(it);
    if (!num) return noNumberHtml(d);
    let h = stateBox(it, d) + '<p>Your receptionist’s number: <b class="mono bignum" id="ob_fwdnum">' + esc(fmt(num)) + '</b></p>';
    if (data.mode === 'own_number' && st === 'connected') {
      return h + '<p>Put this number on your Google Business Profile, your website and your ads. Call it yourself to hear your receptionist.</p><ul class="fw-links"><li>' + link('I want to keep my old number instead', 'reset') + '</li></ul>';
    }
    if (st === 'connected' && !ui.changing) {
      const p = data.carrier ? F.plan(DATA, data.carrier, modeOf(data) || 'missed', num, platform()) : null;
      const res = resultHtml(d, it, p);
      h += '<div id="msg_forward_calls" aria-live="polite">' + res + '</div>';
      if (!ui.checking) h += '<div class="btn-row">' + btn('Check it again', 'id="ob_test"') + '</div>';
      if (p && p.more.length) {
        h += '<details class="fw-more" id="fw_more"><summary>Catch more calls (optional)</summary><p class="small">Dial these too, one at a time, so calls also reach your receptionist in these cases:</p><ul class="fw-morelist">' +
          p.more.map((m, i) => '<li><span>' + esc(m.label) + '</span> <b class="mono">' + esc(m.dial) + '</b> ' + btn('Copy', 'data-fw="copy" data-copy="' + esc(m.dial) + '" id="fw_more_copy' + i + '"') + '</li>').join('') + '</ul></details>';
      }
      const off = F.offSentence(p);
      return h + (off ? '<p class="small muted" id="fw_off">' + esc(off) + '</p>' : '') + '<ul class="fw-links"><li>' + link('Change how calls reach your receptionist', 'reset') + '</li></ul>';
    }
    const needWho = !data.carrier || !modeOf(data) || ui.changing;
    if (st === 'not_connected' && !data.lost_at) h += '<p class="small muted" id="fw_tryit">Want to hear it first? Call this number yourself and talk to your receptionist like a customer would.</p>';
    // marked as set up before this screen existed, with no line chosen: the check comes first
    if (st === 'unconfirmed' && needWho && !ui.changing) h += '<div id="msg_forward_calls" aria-live="polite">' + resultHtml(d, it, null) + '</div>' + (ui.checking ? '' : '<div class="btn-row">' + btn('Check it now', 'id="ob_test"', 'btn--primary') + '</div>');
    h += needWho ? whoHtml(it, d) : dialHtml(it, d);
    return h + footerHtml(it, d);
  }

  // ------------------------------------------------------------------ actions
  const ERR = {
    check_too_soon: 'Please wait a few seconds, then check again.', check_limit: 'That’s the most checks we can make in a day. Please try again tomorrow, or tap “Do it with me”.',
    own_number: 'Your receptionist’s number is your business number, so there is nothing to check.', no_business_number: 'Add your business number first.',
    no_forwarding_number: 'Your receptionist’s number isn’t ready yet. It appears here as soon as it is.', check_first: 'Tap “Check it now” first.',
    email_limit: 'We already sent these steps several times today. Please check your inbox.', bad_email: 'That doesn’t look like an email address.',
    forwarding_not_verified: 'Tap “Check it now” so we can confirm it.', no_test_call: 'We haven’t seen a call yet. From another phone, call your business number and let it ring.',
    called_directly: 'That call came straight from your business phone, so it doesn’t test anything. Call your business number from another phone.',
  };
  const errText = e => { const m = String((e && (e.code || e.message)) || e || ''); const k = Object.keys(ERR).find(x => m.indexOf(x) !== -1); return k ? ERR[k] : S.errText(e); };
  function repaint() {
    const root = document.getElementById('fw'); if (!root || !ctx || !ready()) return;
    const it = itemOf(ctx.d); if (!it) return;
    root.innerHTML = inner(it, ctx.d);
    if (document.getElementById('fw_numwait')) { waitForNumber(); askNumber(); } else stopNumberWait();
  }
  async function refresh(focus) {
    if (!ctx) return;
    if (ctx.onChange) return ctx.onChange(focus);
    if (ctx.api) return ctx.api.refresh('onboarding', focus ? [focus] : ['#ob-forward_calls > summary'], true);
  }
  const save = (it, patch) => B.updateOnboarding(it.id, null, patch);
  function stopPoll() { clearInterval(pollTimer); pollTimer = 0; }
  function poll(it, until, manual) {
    stopPoll();
    pollTimer = setInterval(async () => {
      if (!document.getElementById('fw')) { stopPoll(); return; }
      if (Date.now() > until) { stopPoll(); if (ui.checking) { ui.checking = null; ui.note = 'timeout'; repaint(); } return; }
      try {
        const ob = await B.listOnboarding(), cur = (ob || []).find(o => o.id === it.id); if (!cur) return;
        const pr = (cur.data || {}).probe || {};
        if (!manual && pr.status === 'done') {
          stopPoll(); ui.checking = null; ui.note = '';
          if (pr.outcome === 'forwarded') { ui.changing = false; S.toast('Connected'); }
          await refresh('#ob_test');
        } else if (manual) {
          const seen = [cur.status, (cur.data || {}).test_unverified_at || '', (cur.data || {}).test_mismatch_at || ''].join('|');
          if (seen !== manual) { if (cur.status === 'done') { stopPoll(); ui.note = ''; S.toast('Connected'); } else manual = seen; await refresh('#ob_test'); }
        }
      } catch (e) { /* keep polling */ }
    }, B.mode === 'mock' ? 300 : 2500);
  }
  async function check(it) {
    ui.note = ''; ui.noteText = ''; ui.busy = true; ui.hideResult = false;
    let r;
    try { r = await B.forwardingCheck(it.id); } catch (e) { ui.busy = false; ui.note = /check_too_soon/.test(String(e && (e.code || e.message))) ? 'limited' : 'error'; ui.noteText = errText(e); repaint(); return; }
    ui.busy = false;
    if (r && r.mode === 'auto') {
      ui.checking = { from: r.from, silent: !!r.silent_ring };
      repaint(); poll(it, Date.now() + ((r.ring_seconds || 40) + 35) * 1000, '');
    } else {
      ui.note = r && ['manual', 'blocked', 'limited', 'failed'].indexOf(r.mode) !== -1 ? r.mode : 'manual';
      repaint();
      if (ui.note === 'manual' || ui.note === 'blocked') poll(it, Date.now() + 30 * 60000, [it.status, '', ''].join('|'));
    }
  }
  function openHelp(it, d) {
    const det = document.querySelector('#ob-forward_calls .help__d') || document.querySelector('.help__d'), ta = document.getElementById('help_forward_calls');
    if (det) det.open = true;
    if (ta) {
      const c = (it.data || {}).carrier ? F.carrierOf(DATA, it.data.carrier).label : '';
      if (!ta.value.trim()) ta.value = 'Please help me set up call forwarding.' + (c && c !== 'Someone else / not sure' ? ' My line is with ' + c + '.' : '') + ' Here is where I got stuck: ';
      ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
      if (ta.scrollIntoView) ta.scrollIntoView({ block: 'center' });
    }
  }

  async function onClick(e) {
    const t = e.target.closest('[data-fw],[data-fw-car],[data-fw-mode],#ob_test,#ob_bizsave,#ob_fwdconfirm,#ob_testsim'); if (!t || !ctx) return;
    const d = ctx.d, it = itemOf(d); if (!it) return;
    const act = t.dataset.fw || '';
    try {
      if (t.dataset.fwCar) { ui.picked = t.dataset.fwCar; ui.askOthers = false; ui.askAll = false; repaint(); const b = document.querySelector('#fw [data-fw-mode]'); if (b) b.focus(); return; }
      if (t.dataset.fwMode) {
        const car = ui.picked || (it.data || {}).carrier || (ui.lookup || {}).carrier || 'other';
        t.disabled = true; ui.changing = false; ui.note = ''; ui.dialled = false; ui.hideResult = true;
        await save(it, { carrier: car, mode: t.dataset.fwMode, skipped_at: null });
        ui.picked = ''; await refresh('#fw_code_dial'); return;
      }
      if (t.id === 'ob_test') { t.disabled = true; await check(it); return; }
      if (t.id === 'ob_testsim') { window.StartMock.admin.simulateCall(d.tenant.id); return; }
      if (t.id === 'ob_fwdconfirm') { t.disabled = true; await B.confirmForwardingTest(it.id); ui.note = ''; stopPoll(); S.toast('Saved'); await refresh(); return; }
      if (t.id === 'ob_bizsave') {
        const n = window.PortalB.toE164(S.$('#ob_bizphone').value), box = S.$('#msg_bizphone');
        if (!n || /^invalid:/.test(n) || !/^\+1[2-9]\d{9}$/.test(n)) { box.innerHTML = S.msgHtml('Your business number should be a US phone number, like (713) 555-0100.'); return; }
        t.disabled = true; await save(it, { business_phone: n, lookup: null }); ui.lookup = null; ui.lookupFor = ''; S.toast('Saved'); await refresh('#ob_bizphone'); return;
      }
      if (act === 'dial') { clearTimeout(hintTimer); hintTimer = setTimeout(() => { ui.dialled = true; const h = document.getElementById('fw_hint'); if (h) { h.hidden = false; h.textContent = 'Nothing happened? Tap Copy, open your Phone app, paste, and call.'; } }, 5000); return; }
      if (act === 'copy') {
        const text = t.dataset.copy || '';
        try { await navigator.clipboard.writeText(text); } catch (er) { const ta = document.createElement('textarea'); ta.value = text; ta.setAttribute('readonly', ''); ta.className = 'sr-only'; document.body.appendChild(ta); ta.select(); try { document.execCommand('copy'); } catch (e2) { /* shown as text anyway */ } ta.remove(); }
        const was = t.dataset.label || t.textContent; t.dataset.label = was;
        t.textContent = 'Copied'; S.toast('Copied. Open your Phone app, paste, and call.'); setTimeout(() => { if (t.isConnected) t.textContent = was; }, 2500); return;
      }
      if (act === 'notcar') { ui.askOthers = true; ui.askAll = false; ui.picked = ''; ui.changing = true; repaint(); return; }
      if (act === 'allcars') { ui.askAll = true; repaint(); const s = S.$('#ob_car'); if (s) s.focus(); return; }
      if (act === 'change') { ui.changing = true; ui.askOthers = false; ui.askAll = false; ui.note = ''; repaint(); return; }
      if (act === 'every') { t.disabled = true; ui.note = ''; ui.dialled = false; ui.hideResult = true; await save(it, { mode: 'all' }); await refresh('#fw_code_dial'); return; }
      if (act === 'own') { ui.panel = 'own'; repaint(); return; }
      if (act === 'owner') { ui.panel = 'owner'; ui.sent = ''; repaint(); const i = S.$('#fw_owner_email'); if (i) i.focus(); return; }
      if (act === 'panel_close') { ui.panel = ''; repaint(); return; }
      if (act === 'own_yes') { t.disabled = true; await B.forwardingUseOwnNumber(it.id); ui.panel = ''; ui.changing = false; S.toast('Connected'); await refresh(); return; }
      if (act === 'reset') { t.disabled = true; await B.forwardingReset(it.id); ui.changing = false; ui.note = ''; await refresh(); return; }
      if (act === 'email') { t.disabled = true; const r = await B.forwardingSendSteps(it.id, null); ui.sent = r && r.queued === false ? 'We sent these steps a moment ago. Please check your inbox.' : 'Sent. Check your inbox in a minute.'; repaint(); return; }
      if (act === 'owner_send') {
        const em = (S.$('#fw_owner_email').value || '').trim();
        if (!/^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/.test(em)) { S.$('#fw_owner_msg').innerHTML = S.msgHtml(ERR.bad_email); return; }
        t.disabled = true; await B.forwardingSendSteps(it.id, em); ui.panel = ''; ui.sent = 'Sent to ' + em + '. When they’re done, come back and tap “Check it now”.'; repaint(); return;
      }
      if (act === 'help') { openHelp(it, d); return; }
      if (act === 'markset') { t.disabled = true; await B.forwardingMarkSet(it.id); ui.note = ''; stopPoll(); await refresh(); return; }
      if (act === 'skip') { t.disabled = true; await save(it, { skipped_at: new Date().toISOString() }); ui.note = ''; await refresh(); return; }
    } catch (er) {
      t.disabled = false; ui.note = 'error'; ui.noteText = errText(er);
      const box = document.getElementById('msg_forward_calls') || document.getElementById('fw_state');
      if (box) box.insertAdjacentHTML('afterend', S.msgHtml(ui.noteText)); else S.toast(ui.noteText);
    }
  }
  async function onChange(e) {
    if (e.target.id !== 'ob_car' || !ctx) return;
    ui.picked = e.target.value || ''; ui.askAll = false; ui.askOthers = !ui.picked; repaint();
  }
  /** Ask the server once per business number which company the line is with (cached there too). Never blocks the step. */
  async function lookup(it, d) {
    const biz = bizOf(d, it), data = it.data || {};
    if (!biz || data.carrier || ui.lookupFor === biz || !B.forwardingLookup) return;
    ui.lookupFor = biz;
    try { ui.lookup = await B.forwardingLookup(it.id); } catch (e) { ui.lookup = null; }
    if (ctx && itemOf(ctx.d) && !(itemOf(ctx.d).data || {}).carrier && !ui.picked) repaint();
  }

  /** Wire the step that stepHtml drew. `ctx`: {d, api} for the checklist, or {d, onChange} for the setup chat. */
  async function bind(d, api, onChangeFn) {
    const root = document.getElementById('fw'); if (!root) return;
    ctx = { d, api, onChange: onChangeFn || null };
    if (!root.dataset.bound) { root.dataset.bound = '1'; root.addEventListener('click', onClick); root.addEventListener('change', onChange); }
    // the checklist's step opened (by the owner, a link, or the reminder's "Open the step"): ask for the number then
    const det = root.closest('details');
    if (det && !det.dataset.fwAsk) { det.dataset.fwAsk = '1'; det.addEventListener('toggle', () => { if (det.open) askNumber(); }); }
    try { await load(); } catch (e) { root.innerHTML = S.msgHtml('These steps didn’t load. Check your connection and reload the page.'); return; }
    const it = itemOf(d); if (!it) return;
    // a check that was running when the owner left the tab: its result if it is in, else keep watching for a minute
    if (ui.checking && !pollTimer) { if (((it.data || {}).probe || {}).status === 'done') ui.checking = null; else poll(it, Date.now() + 60000, ''); }
    repaint();
    lookup(it, d);
  }
  const label = key => (ready() && key ? (F.carrierOf(DATA, key) || {}).label || '' : '');
  /** tests and the mock backend: the same mapping the Edge Function does */
  async function lookupAnswer(lineType, name) { await load(); const key = F.carrierFromLookup(DATA, name, lineType); return { found: !!key, carrier: key || null, label: key ? F.carrierOf(DATA, key).label : null, line_type: lineType, options: F.shortList(DATA, key, lineType) }; }
  window.Forwarding = { load, stepHtml, bind, statusOf, pillHtml, reminder, label, lookupAnswer, LABEL, planStopped, NUMBER_PLAN_OFF, get settings() { return CFG; }, _ui: ui };
})();
