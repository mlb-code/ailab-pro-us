/* Admin "Tenants" tab (task B7; English, LTR). Rendered by admin.js -> tTenants() -> AdminTenants.render(panel, ctx).
   - Usage + cost per tenant this month: AB.adminTenantUsage(month) = RPC admin_tenant_usage (security definer, is_admin();
     reads only usage:/spend:/cost:twilio: keys of runtime_state, which stays service-role-only).
   - Tenant config editor: JSON validated in the browser against /assets/tenant_schema.json (TenantSchema = generic validator;
     the schema is a byte copy of runtime/app/tenant_schema.json, generated from the runtime's pydantic model). Save is
     blocked while invalid and goes through AB.adminSaveTenant = RPC admin_save_tenant (admin only, logged in events).
   - "Merge onboarding data": copies what the client entered in the setup checklist (time zone, emergency, calendar link, ...)
     into the editor, for review before saving. Nothing is saved without the button.
   - Simulator run: needs a runtime endpoint (/admin/sim-run) that does not exist yet -> button disabled with a note.
   - Call rules (2026-11-28, general account type): the tenant's profession rules (config guard.rules: fair housing, lending,
     insurance, tax and financial), enforced on every call. The owner's checklist and the setup assistant can only ADD a rule;
     "Set call rules" is the one way to take one off: AB.adminSetCallRules = RPC admin_set_call_rules (admin only, sets the
     list exactly, logged as call_rules_set_by_admin), after a confirm. */
(function () {
  const TS = window.TenantSchema;
  let C = null;           // ctx from admin.js
  let month = new Date().toISOString().slice(0, 7);
  let usage = [], usageErr = null;
  const draft = {};       // unsaved editor text per tenant/client key

  const E = {
    not_admin: 'You do not have admin access.', config_must_be_object: 'The config must be a JSON object.', bad_month: 'Invalid month.',
    tenants_slug_key: 'That slug is taken. Pick another slug.', tenants_twilio_number_key: 'That number is already assigned to another tenant.',
    tenants_slug_check: 'slug: lowercase letters, digits and hyphens, 3–60 characters.', tenants_twilio_number_check: 'The Twilio number must be in E.164 format, for example +17135550100.'
  };
  const err = e => { const m = (e && [e.code, e.message].filter(Boolean).join(' ')) || ''; for (const k in E) if (m.indexOf(k) !== -1) return E[k]; return C.errText(e); };
  const toE164 = s => { const dg = String(s || '').replace(/\D/g, ''); return /^\+/.test(String(s || '').trim()) ? '+' + dg : dg.length === 10 ? '+1' + dg : dg.length === 11 && dg[0] === '1' ? '+' + dg : null; };
  const money = usd => C.money(Math.round((usd || 0) * 100));
  /** What a tenant's usage is measured against, the way the runtime does it (runtime/app/usage.py UsageMeter.limit +
   *  plans.terms; the monthly report and the daily admin digest use the same): a FirstRing plan client = the plan's minutes
   *  (while trialing: the trial minutes) and no SMS allowance; a quote client, or a plan the price book does not know or that
   *  has no minutes = rules.included_usage. {voice, sms}: a number, or null = no allowance to show. */
  function allowanceOf(cfg, pb) {
    const inc = ((pb && pb.rules) || {}).included_usage || {}, base = { voice: inc.voice_minutes || null, sms: inc.sms_segments || null };
    const p = cfg && cfg.plan;
    if (!p || typeof p !== 'object') return base;
    const row = ((pb && pb.plans) || []).find(x => x.code === p.code);
    if (!row) return base;
    const sub = ((pb.rules || {}).subscription) || {};
    const v = p.status === 'trialing' ? +(row.trial_minutes || sub.trial_minutes || 0) : +((row.included_usage || {}).voice_minutes || 0);
    return v ? { voice: v, sms: null } : base;
  }
  const keyOf = (t, cid) => t ? t.id : 'new-' + cid;
  // guard.rules values (runtime/app/tenant_schema.json Guard.rules), in the runtime's order
  const CALL_RULES = [['fair_housing', 'Fair housing', 'rentals, property management'], ['lending', 'Lending', 'no rates, APR or approvals'],
    ['insurance', 'Insurance', 'no coverage, binding or claim outcomes'], ['tax_financial', 'Tax and financial', 'no tax or financial advice'],
    // admin only: the owner's checklist and the setup assistant can never add this one (20261230100000_us_legal_call_rule.sql)
    ['legal', 'Legal intake', 'law firms only: turns on questions about injuries and treatment, which are kept for the firm, and the "not a lawyer" notice']];
  const rulesOf = t => ((t && t.config && t.config.guard && Array.isArray(t.config.guard.rules)) ? t.config.guard.rules : []);
  const ruleName = r => (CALL_RULES.find(x => x[0] === r) || [r, r])[1];
  function callRulesHtml(t) {
    const esc = C.esc, cur = rulesOf(t);
    return '<section class="trules" aria-labelledby="tRulesH"><h3 id="tRulesH">Call rules</h3>' +
      '<p class="small" id="tRulesNow">Now: <b>' + esc(cur.length ? cur.map(ruleName).join(', ') : 'none (the general rules only)') + '</b></p>' +
      '<p class="muted small">Profession rules the receptionist enforces on every call. The owner (checklist, setup assistant) can only add a rule; taking one off is done here.</p>' +
      '<fieldset class="field"><legend class="sr-only">Call rules for this tenant</legend><div class="choices choices--compact">' +
      CALL_RULES.map(([v, l, h]) => '<label class="check"><input type="checkbox" name="tRule" value="' + esc(v) + '"' + (cur.indexOf(v) !== -1 ? ' checked' : '') + '> <span>' + esc(l) + ' <span class="muted small">(' + esc(h) + ')</span></span></label>').join('') +
      '</div></fieldset><div id="tRulesMsg" aria-live="polite"></div>' +
      '<div class="btnrow"><button type="button" class="btn btn--ghost btn--sm" id="tRulesSave">Set call rules</button></div></section>';
  }
  async function saveCallRules(t, k, b) {
    const esc = C.esc, box = C.$('#tRulesMsg'), cur = rulesOf(t);
    const picked = C.$$('input[name=tRule]').filter(x => x.checked).map(x => x.value);
    // the rules already set keep their order, new ones are appended (the order the owner's add-only path gives)
    const next = cur.filter(r => picked.indexOf(r) !== -1).concat(picked.filter(r => cur.indexOf(r) === -1));
    const dropped = cur.filter(r => next.indexOf(r) === -1);
    if (next.length === cur.length && !dropped.length) { box.innerHTML = '<div class="notice notice--info" role="status"><div>No change.</div></div>'; return; }
    const q = 'Set the call rules of ' + t.slug + ' to: ' + (next.length ? next.map(ruleName).join(', ') : 'none') + '?' +
      (dropped.length ? '\n\nThis takes off ' + dropped.map(ruleName).join(', ') + ': the receptionist stops enforcing it on calls.' : '');
    if (!confirm(q)) return;
    b.disabled = true;
    try {
      await C.AB.adminSetCallRules(t.id, next);
      // an unsaved JSON draft must not bring the old list back on its next Save
      if (draft[k] != null) {
        try { const v = JSON.parse(draft[k]); if (v && typeof v === 'object' && !Array.isArray(v)) { v.guard = Object.assign({}, v.guard || {}, { rules: next }); draft[k] = JSON.stringify(v, null, 2); } }
        catch (e) { /* not JSON: left as typed */ }
      }
      await C.refresh(); C.go('tenants', t.id); C.toast('Call rules saved.');
    } catch (er) {
      b.disabled = false;
      const m = (er && [er.code, er.message].filter(Boolean).join(' ')) || '';
      box.innerHTML = '<div class="notice notice--err" role="alert"><div>' + esc(/invalid_setting:guard\.rules/.test(m) ? 'Those call rules were not accepted.' : err(er)) + '</div></div>';
    }
  }

  function messageText(e) {
    const p = e.params || {};
    const m = {
      type: 'Wrong type (needs ' + p.expected + ')', enum: 'Value not allowed. Allowed: ' + (p.allowed || []).join(', '), const: 'Must be ' + JSON.stringify(p.value),
      minLength: 'Empty or too short', maxLength: 'Too long (up to ' + p.n + ' characters)', pattern: 'Wrong format' + (p.hint ? ' (' + p.hint + ')' : ''),
      minimum: 'Below the minimum ' + p.n, maximum: 'Above the maximum ' + p.n, exclusiveMinimum: 'Must be greater than ' + p.n, exclusiveMaximum: 'Must be less than ' + p.n,
      minItems: 'Needs at least ' + p.n + ' items', maxItems: 'Up to ' + p.n + ' items allowed', required: 'Required field missing', additional: 'Field not in the schema',
      extra_item: 'Too many items', unknown_field: 'Field not in the schema'
    }[e.code] || 'Invalid';
    return { path: e.path || '(config)', text: m };
  }
  async function loadUsage() {
    try { usage = await C.AB.adminTenantUsage(month); usageErr = null; } catch (e) { usage = []; usageErr = err(e); }
  }

  function render(p, ctx) {
    C = ctx;
    const esc = C.esc;
    p.innerHTML = '<section class="card tusage" aria-labelledby="tuH"><div class="row tusage__h"><h2 id="tuH">Usage and cost this month</h2>' +
      '<label class="sr-only" for="tuMonth">Month</label><input class="input ltr" type="month" id="tuMonth" dir="ltr" value="' + esc(month) + '"></div>' +
      '<div id="tuBody"><p class="muted">Loading…</p></div></section>' +
      '<div class="split"><div><ul class="alist" id="alist"></ul></div><section class="detail card" id="detail" tabindex="-1" aria-live="polite"></section></div>';
    C.$('#tuMonth').addEventListener('change', async e => { if (/^\d{4}-\d{2}$/.test(e.target.value)) { month = e.target.value; await loadUsage(); drawUsage(); } });
    TS.load().catch(() => null).then(() => { drawList(); drawDetail(); });
    loadUsage().then(drawUsage);
  }

  function drawUsage() {
    const esc = C.esc, box = C.$('#tuBody'); if (!box) return;
    if (usageErr) { box.innerHTML = '<div class="notice notice--err" role="alert"><div>' + esc(usageErr) + '</div></div>'; return; }
    if (!usage.length) { box.innerHTML = '<p class="empty">No tenants yet.</p>'; return; }
    const pct = (v, m) => m ? Math.round(v / m * 100) + '%' : '';
    box.innerHTML = '<div class="table-wrap"><table class="table tu"><caption class="sr-only">Usage and cost per tenant</caption><thead><tr><th scope="col">Tenant</th><th scope="col">Client</th><th scope="col">Voice minutes</th><th scope="col">SMS segments</th>' +
      '<th scope="col">Claude</th><th scope="col">Twilio</th><th scope="col">Cost vs. monthly fee</th></tr></thead><tbody>' + usage.map(u => {
        const t = C.D.tenants.find(x => x.id === u.tenant_id) || {}, c = C.D.clients.find(x => x.id === t.client_id);
        const inc = allowanceOf(t.config, C.PB);   // the plan's minutes for plan clients, not the quote clients' allowance
        const cost = (+u.claude_usd || 0) + (+u.twilio_usd || 0), fee = c && c.monthly_cents ? c.monthly_cents / 100 : 0;
        return '<tr><td><bdi dir="ltr">' + esc(u.slug) + '</bdi></td><td>' + esc(C.clientName(c) || '—') + '</td>' +
          '<td><span dir="ltr" class="num">' + esc(Math.round(u.voice_minutes || 0)) + ' / ' + esc(inc.voice || '—') + '</span> ' + esc(pct(u.voice_minutes || 0, inc.voice)) + '</td>' +
          '<td><span dir="ltr" class="num">' + esc(Math.round(u.sms_segments || 0)) + ' / ' + esc(inc.sms || '—') + '</span> ' + esc(pct(u.sms_segments || 0, inc.sms)) + '</td>' +
          '<td>' + money(u.claude_usd) + '</td><td>' + money(u.twilio_usd) + '</td>' +
          '<td>' + money(cost) + (fee ? ' <span class="muted small">(' + esc(Math.round(cost / fee * 100)) + '% of <span dir="ltr">' + esc(C.moneyText ? C.moneyText(c.monthly_cents) : '') + '</span>)</span>' : '') +
          (u.needs_addon_approval ? ' <span class="pill pill--need_help">Over 100% — approve a pack with the client</span>' : '') + '</td></tr>';
      }).join('') + '</tbody></table></div>' +
      '<p class="muted small">Source: runtime_state through the admin_tenant_usage function (usage/spend/cost keys only). No automatic billing for overage.</p>';
  }

  function validity(t) {
    if (!TS.schema) return '';
    const n = TS.validate(t.config || {}).length;
    return n ? '<span class="pill pill--need_help">' + n + ' errors</span>' : '<span class="pill pill--live">Valid</span>';
  }
  function drawList() {
    const esc = C.esc, ul = C.$('#alist'); if (!ul) return;
    const noTenant = C.D.clients.filter(c => c.status !== 'cancelled' && !C.D.tenants.some(t => t.client_id === c.id) && (c.products || []).some(x => x === 'RCP' || x === 'BNDL'));
    const rows = C.D.tenants.map(t => '<li><button type="button" data-k="' + esc(t.id) + '" aria-current="' + (C.sel === t.id) + '"><span class="l1"><b dir="ltr">' + esc(t.slug) + '</b>' + C.pill('tenant', t.status) + '</span>' +
      '<span class="l2">' + esc(C.clientName(C.D.clients.find(c => c.id === t.client_id))) + ' · ' + validity(t) + '</span></button></li>').join('') +
      noTenant.map(c => '<li><button type="button" data-k="new-' + esc(c.id) + '" aria-current="' + (C.sel === 'new-' + c.id) + '"><span class="l1"><b>' + esc(C.clientName(c)) + '</b><span class="pill pill--todo">No tenant</span></span>' +
        '<span class="l2">Create a new tenant for this client</span></button></li>').join('');
    ul.innerHTML = rows || '<li class="empty">No clients with a receptionist product yet.</li>';
    C.$$('[data-k]', ul).forEach(b => b.addEventListener('click', () => C.go('tenants', b.dataset.k)));
  }

  function onboardingOf(clientId) { return C.D.onboarding.filter(o => o.client_id === clientId).sort((a, b) => a.sort - b.sort); }
  function drawDetail() {
    const esc = C.esc, box = C.$('#detail'); if (!box) return;
    const sel = C.sel || '';
    const t = C.D.tenants.find(x => x.id === sel) || null;
    const cid = t ? t.client_id : (/^new-/.test(sel) ? sel.slice(4) : null);
    const c = cid && C.D.clients.find(x => x.id === cid);
    if (!c) { box.innerHTML = '<p class="muted">Pick a tenant from the list (or a client with no tenant to create one).</p>'; return; }
    const k = keyOf(t, c.id);
    const text = draft[k] != null ? draft[k] : JSON.stringify(t ? t.config : {}, null, 2);
    const ob = onboardingOf(c.id);
    const statuses = ['sandbox', 'live', 'paused'];
    box.innerHTML = '<h2>' + (t ? 'Tenant <bdi dir="ltr">' + esc(t.slug) + '</bdi>' : 'New tenant') + '</h2><p class="muted small">' + esc(C.clientName(c)) + ' · ' + C.pill('client', c.status) + '</p>' +
      '<div class="row2"><div class="field"><label for="tSlug">slug</label><input class="input ltr" dir="ltr" id="tSlug" maxlength="60" value="' + esc(t ? t.slug : suggestSlug(c)) + '"></div>' +
      '<div class="field"><label for="tStatus">Status</label><select class="select" id="tStatus">' + statuses.map(s => C.opt(s, (C.ST.tenant || {})[s] || s, t ? t.status : 'sandbox')).join('') + '</select></div>' +
      '<div class="field"><label for="tNum">Twilio number</label><input class="input ltr" dir="ltr" id="tNum" inputmode="tel" placeholder="+17135550100" value="' + esc(t && t.twilio_number || '') + '"></div></div>' +
      '<div class="field"><label for="tJson">Config (JSON, checked against tenant_schema.json)</label><textarea class="textarea ltr mono tjson" dir="ltr" lang="en" id="tJson" spellcheck="false" rows="22">' + esc(text) + '</textarea></div>' +
      '<div id="tMsg" aria-live="polite"></div>' +
      '<div class="btnrow"><button type="button" class="btn btn--ghost btn--sm" id="tCheck">Check against schema</button>' +
      '<button type="button" class="btn btn--ghost btn--sm" id="tMerge"' + (ob.length ? '' : ' disabled') + '>Merge onboarding data</button>' +
      '<button type="button" class="btn btn--ghost btn--sm" id="tFmt">Format JSON</button>' +
      '<button type="button" class="btn btn--primary btn--sm" id="tSave">' + (t ? 'Save' : 'Create tenant') + '</button></div>' +
      '<p class="muted small">Checks that exist only in the runtime model (open before close, "listed" needs items, dial needs a number, at least one alert contact) run when the runtime loads the tenant.</p>' +
      '<div class="btnrow"><button type="button" class="btn btn--ghost btn--sm" id="tSim" disabled aria-describedby="tSimNote">Run 20 simulator scenarios</button></div>' +
      '<p class="muted small" id="tSimNote">The check runs in the runtime (<bdi dir="ltr">POST /admin/sim-run/&lt;slug&gt;</bdi>, needs an admin token). For plan clients: "Subscriptions" tab → "Run the check again".</p>' +
      (t ? callRulesHtml(t) : '') +
      '<h3>Onboarding data from the client</h3>' + (ob.length ? '<ul class="plist obdata">' + ob.map(o => '<li><span class="grow"><b dir="ltr" lang="en">' + esc(o.title) + '</b> ' + C.pill('ob', o.status) +
        (o.data && o.data.help_message ? '<br><span class="small">Help request: <bdi dir="auto">' + esc(o.data.help_message) + '</bdi></span>' : '') +
        (o.data && Object.keys(o.data).length ? '<details><summary class="small">Data</summary><pre dir="ltr" class="mono small">' + esc(JSON.stringify(o.data, null, 2)) + '</pre></details>' : '') + '</span></li>').join('') + '</ul>'
        : '<p class="muted">The checklist is not open yet (it opens when the deposit is marked paid).</p>');
    C.focusDetail();
    const ta = C.$('#tJson');
    ta.addEventListener('input', () => { draft[k] = ta.value; });
    C.$('#tCheck').addEventListener('click', () => check(true));
    if (t) C.$('#tRulesSave').addEventListener('click', e => saveCallRules(t, k, e.currentTarget));
    C.$('#tFmt').addEventListener('click', () => { const v = parse(); if (v.ok) { ta.value = JSON.stringify(v.value, null, 2); draft[k] = ta.value; } });
    C.$('#tMerge').addEventListener('click', () => {
      const v = parse(); if (!v.ok) return;
      ta.value = JSON.stringify(fromOnboarding(c, ob, v.value), null, 2); draft[k] = ta.value;
      check(false); C.toast('Onboarding data merged into the editor. Not saved yet.');
    });
    C.$('#tSave').addEventListener('click', async e => {
      const b = e.currentTarget;
      const v = check(false); if (!v) return;
      const slug = C.$('#tSlug').value.trim(), num = C.$('#tNum').value.trim();
      if (!/^[a-z0-9][a-z0-9-]{2,59}$/.test(slug)) { msg([E.tenants_slug_check]); return; }
      if (num && !/^\+[1-9][0-9]{6,14}$/.test(num)) { msg([E.tenants_twilio_number_check]); return; }
      b.disabled = true;
      try {
        const saved = await C.AB.adminSaveTenant({ id: t ? t.id : null, client_id: c.id, slug, status: C.$('#tStatus').value, twilio_number: num || null, config: v });
        delete draft[k];
        await C.refresh(); C.go('tenants', saved.id); C.toast(t ? 'Tenant saved.' : 'Tenant created.');
      } catch (er) { b.disabled = false; msg([err(er)]); }
    });
    if (draft[k] != null || t) check(false, true);
  }
  function suggestSlug(c) {
    return (C.clientName(c) || 'tenant').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40).padEnd(3, '0') || 'tenant';
  }
  function parse() {
    try { const v = JSON.parse(C.$('#tJson').value); if (!v || typeof v !== 'object' || Array.isArray(v)) { msg([E.config_must_be_object]); return { ok: false }; } return { ok: true, value: v }; }
    catch (e) { msg(['Invalid JSON: ' + e.message]); return { ok: false }; }
  }
  // lines are plain text (escaped here); html=true only for lines this file built from escaped parts
  function msg(lines, ok, html) {
    const esc = C.esc;
    C.$('#tMsg').innerHTML = ok ? '<div class="notice notice--ok" role="status"><div>' + esc(lines[0]) + '</div></div>'
      : '<div class="notice notice--err" role="alert"><ul class="errs">' + lines.map(l => '<li>' + (html ? l : esc(l)) + '</li>').join('') + '</ul></div>';
  }
  // returns the parsed config when valid, else null (and shows the errors)
  function check(announce, quiet) {
    const v = parse(); if (!v.ok) return null;
    if (!TS.schema) { msg(['The schema (tenant_schema.json) did not load. Refresh the page.']); return null; }
    const errs = TS.validate(v.value).map(messageText);
    if (errs.length) {
      msg(errs.slice(0, 40).map(e => '<bdi dir="ltr" class="mono">' + C.esc(e.path) + '</bdi>: ' + C.esc(e.text)).concat(errs.length > 40 ? ['and ' + (errs.length - 40) + ' more…'] : []), false, true);
      return null;
    }
    if (announce || !quiet) msg(['The config is valid against tenant_schema.json.'], true);
    return v.value;
  }

  // client checklist data -> tenant config (review in the editor, then save). Quote clients only: FirstRing plan clients'
  // saves are merged by the database at once (private.onboarding_apply). The step rules are OnboardingConfig.patch
  // (onboarding-config.js = the SQL rules): free-text prices -> pricing.items (or the safe "none"), cities/counties kept in
  // business.service_area_places next to the ZIPs, business phone, calendar "messages only"; trade + greeting carried.
  function fromOnboarding(c, items, base) {
    const cfg0 = JSON.parse(JSON.stringify(base || {}));
    const get = key => (items.find(i => i.key === key) || {}).data || {};
    const p = C.prof(c.user_id) || {};
    const q = C.D.qs.filter(x => x.user_id === c.user_id).sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || ''))[0] || {};
    const ans = q.answers || {};
    cfg0.business = Object.assign({}, { name: c.business_name || p.company || '', niche: p.niche || q.niche || 'home_services', timezone: p.timezone || '' },
      toE164(p.phone) ? { main_phone: toE164(p.phone) } : {}, ans.trade ? { trade: String(ans.trade).slice(0, 60) } : {}, cfg0.business || {});
    if (ans.greeting && !(cfg0.voice && cfg0.voice.greeting)) cfg0.voice = Object.assign({}, cfg0.voice || {}, { greeting: String(ans.greeting).slice(0, 400) });
    cfg0.booking = Object.assign({}, cfg0.booking || {});
    if (!cfg0.booking.windows) cfg0.booking.windows = [['08:00', '12:00'], ['12:00', '16:00']];
    let cfg = window.OnboardingConfig ? window.OnboardingConfig.merge(cfg0, items) : cfg0;
    // calendar: the provider/link from the checklist even before OAuth (the old merge did the same)
    const cal = get('calendar'); if (cal.provider) cfg.booking = Object.assign({}, cfg.booking, { provider: cal.provider });
    return cfg;
  }

  window.AdminTenants = { render, fromOnboarding, allowanceOf };
})();
