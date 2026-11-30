/* /start/ portal phase B (task B7): Setup checklist (onboarding), My receptionist, Requests, and the usage card on Billing.
   Loaded after home.js's dependencies; home.js asks window.PortalB for extra tabs once the client has a `clients` row.
   Data only through window.Backend (mock or Supabase, same method names). Tenant settings are validated against
   /assets/tenant_schema.json (TenantSchema, a copy of runtime/app/tenant_schema.json) and written ONLY through
   Backend.updateTenantSettings = the update_tenant_settings RPC (whitelist of 6 keys: hours, faq, notify, paused,
   after_hours, on_call_number). Everything else (time zone, emergency words, calendar link, services, SMS registration, ...)
   is saved as the checklist item's data (update_onboarding_item RPC) and merged into the tenant config by the owner in
   the admin. The go-live request is gated on the server too (private.onboarding_go_live_gate).
   Client-facing text: US English. No prices or brand strings typed here (pricebook/brand JSON only).
   FirstRing monthly plans (2026-11-25, clients.billing_mode = 'subscription', Backend.getBilling = RPC client_billing):
   every checklist save goes straight into the live config on the server (private.onboarding_apply; no owner merge), the
   checklist order is hours -> FAQ -> alerts -> calendar -> (tools) -> forward calls last -> (texting, optional; hidden while
   brand.json texting.enabled is off), go-live
   is automatic (simulator checks, no "Request go-live", no final payment), and Billing shows the plan, this period's
   minutes, days left, Upgrade / Start now / Cancel / Restart (Backend.changePlan / cancelPlan / resumePlan). Message
   mode (trial ended, cancelled, past due, paused, minutes used up) is shown at the top of every tab. After the service
   ended, while the number release is scheduled (client_billing.number_release), the plan card says until when the number
   is kept, with the restart button (numberRelease; home.js adds the same line to the home status). */
(function () {
  // content-hash version, filled in by tools/asset_version.py (no stale copy after a deploy)
  const AV = /*asset-v*/{"/assets/paypal_checkout.mjs":"e8c38070e2"}/*/asset-v*/;
  const S = window.Start, B = window.Backend, TS = window.TenantSchema, Q = window.StartQ;
  const esc = s => S.esc(s);
  const DAYS = [['mon', 'Monday'], ['tue', 'Tuesday'], ['wed', 'Wednesday'], ['thu', 'Thursday'], ['fri', 'Friday'], ['sat', 'Saturday'], ['sun', 'Sunday']];
  const OB_STATUS = { todo: 'To do', done: 'Done', need_help: 'Help requested' };
  const OUTCOME = { booked: 'Booked', message: 'Message taken', handoff: 'Transferred', emergency: 'Emergency', spam: 'Spam / silent', abandoned: 'Hung up early' };
  const REQ_STATUS = { queued: 'In queue', active: 'In progress', waiting_on_you: 'Waiting on you', done: 'Done', declined: 'Closed' };
  // video slot per step: data-video = slot id (video_url fills it), data-script = the B11 script that covers the step
  // video slot per step: data-video = slot id (video_url fills it), data-script = the folder in videos/ whose script.md covers it
  const VIDEO_SCRIPT = { forward_calls: '02-call-forwarding', calendar: '03-connect-calendar', hours: '04-hours-faq-alerts', faq: '04-hours-faq-alerts',
    alerts: '04-hours-faq-alerts', tools: '06-connect-other-tools', sms: '05-sms-registration', web_content: '09-website-handoff' };
  const AFTER_HOURS = [['book_next_day', 'Book the next open slot'], ['message_only', 'Take a message only'], ['emergency_dial', 'Take a message, and call my on-call number for emergencies']];
  // A general account (business.niche "general", 2026-11-28: a salon, a studio, an office...): the same forms with neutral
  // words. Only these strings change, and only for niche general; home services and real estate keep theirs byte for byte.
  const GEN_WORDS = {
    emergency_dial: 'Take a message, and call my number for urgent calls',
    on_call_label: 'Number to ring (optional)', on_call_hint: 'Who we try when a caller asks for a person or says something urgent. We ring it for 20 seconds, then take a message.',
    on_call_bad: 'The number to ring doesn’t look like a phone number.', on_call_what: 'Number to ring',
    alerts_lead: 'Who hears about every new lead and booking right away, and who we call when it’s urgent.',
    kw_label: 'Urgent words (optional)', kw_hint: 'Separated by commas, e.g. running late, cancel today. If a caller says one, you’re alerted right away. Leave it empty if nothing is urgent for your business; anyone in danger is still told to call 911 first.',
    area_label: 'Where you go to customers', area_hint: 'ZIP codes, cities, counties or neighborhoods, separated by commas. Callers from outside get a polite “we don’t cover that area”.',
    services_hint: 'Separated by commas, e.g. Haircut, Consultation, Lesson.', prices_hint: 'One per line, e.g. “Consultation: your price”. Anything not listed is handed to you.',
    prices_example: '“Consultation: $89”', no_book: 'book appointments', book: 'book appointments', job: 'Appointment', emergency: 'Urgent',
    req_placeholder: 'Add a question about parking', settings_oncall: ' and the number to ring', after_summary: 'After hours & number to ring',
    titles: { alerts: 'Alerts & urgent calls' }
  };
  /** the neutral word for a general account, else today's (null d / other niches = today's) */
  const genWord = (d, k, today) => (d && nicheOf(d) === 'general' ? GEN_WORDS[k] : today);
  /** General accounts only: the receptionist asks where the customer is (so the area field matters) when appointments are at the
      customer's place (booking.location_mode customer_site), or in "auto" mode once a service area is set; never for
      business_site / remote / phone / video. Home services and real estate always visit: true. `chosen` = the meeting type
      picked in the form right now (before it is saved). */
  function needsArea(d, data, chosen) {
    if (nicheOf(d) !== 'general') return true;
    const cfg = (d.tenant || {}).config || {}, mode = chosen || meetingOf(d, data), b = cfg.business || {};
    if (mode === 'customer_site') return true;
    if (mode !== 'auto') return false;
    return !!((b.service_area_zips || []).length || (b.service_area_places || []).length || String((data || {}).service_area || '').trim());
  }
  // Where a general account's appointments happen (booking.location_mode), the owner's choice (2026-11-29). "remote" (phone or
  // video, not said which) is the older value: shown only while a tenant still has it. "auto" = nothing chosen yet.
  const MEETING_TYPES = [['customer_site', 'At the customer’s address'], ['business_site', 'At my business'],
    ['phone', 'By phone: I call the customer'], ['video', 'By video call: I send the link']];
  const MEETING_LEGACY = [['remote', 'By phone or video call']];
  const meetingOf = (d, data) => ((((d.tenant || {}).config || {}).booking || {}).location_mode) || (data || {}).location_mode || 'auto';
  function meetingField(d, data) {
    const cur = meetingOf(d, data), opts = MEETING_TYPES.concat(MEETING_LEGACY.filter(o => o[0] === cur));
    return '<fieldset class="field" id="ob_meetBox" data-initial="' + esc(cur) + '"><legend class="label">Where do your appointments happen?</legend>' +
      '<span class="hint" id="ob_meetH">The receptionist asks for an address only when you go to the customer, and offers an arrival window. At your business, by phone or by video call it offers an exact time. By phone, it confirms the number you’ll call. By video call, it asks for the caller’s email so you can send the link.</span>' +
      choices('ob_meet', opts, cur) + '</fieldset>' + apptFields(d, cur);
  }
  // Exact-time accounts (appointments at the business, by phone or by video; runtime tenants.exact_times): how long one
  // appointment lasts (booking.slot_minutes, default 30) and how many can run at the same time (booking.max_parallel,
  // default 1). Shown only for those meeting types; each is sent only when the owner changed it (2026-11-29).
  const EXACT_MEETING = ['business_site', 'phone', 'video', 'remote'];
  const SLOT_MINUTES = [15, 30, 45, 60, 90, 120];
  const minutesText = m => (m === 60 ? '1 hour' : m === 90 ? '1 hour 30 minutes' : m === 120 ? '2 hours' : m + ' minutes');
  function apptFields(d, mode) {
    const b = ((d.tenant || {}).config || {}).booking || {};
    const len = Number.isInteger(b.slot_minutes) ? b.slot_minutes : 30, par = Number.isInteger(b.max_parallel) ? b.max_parallel : 1;
    const lens = SLOT_MINUTES.indexOf(len) === -1 ? SLOT_MINUTES.concat([len]).sort((x, y) => x - y) : SLOT_MINUTES;
    const opt = (v, cur, text) => '<option value="' + v + '"' + (v === cur ? ' selected' : '') + '>' + esc(text) + '</option>';
    let pars = ''; for (let i = 1; i <= 20; i++) pars += opt(i, par, String(i));
    return '<div id="ob_apptBox"' + (EXACT_MEETING.indexOf(mode) === -1 ? ' hidden' : '') + '>' +
      '<div class="field"><label for="ob_slot">How long is one appointment?</label><span class="hint" id="ob_slotH">Callers are offered start times this far apart, like 10:00 and 10:30.</span>' +
      '<select class="select" id="ob_slot" aria-describedby="ob_slotH" data-initial="' + len + '">' + lens.map(v => opt(v, len, minutesText(v))).join('') + '</select></div>' +
      '<div class="field"><label for="ob_par">How many appointments can you take at the same time?</label><span class="hint" id="ob_parH">For example 2 if two people take appointments. The receptionist books up to this many at one time. An event already on your own calendar always blocks that time, whatever this number is.</span>' +
      '<select class="select" id="ob_par" aria-describedby="ob_parH" data-initial="' + par + '">' + pars + '</select></div></div>';
  }
  const appleOn = () => !!(S.BRAND && S.BRAND.apple_calendar && S.BRAND.apple_calendar.enabled === true);
  const EIN_RX = /^[0-9]{2}-?[0-9]{7}$/;
  const EXT = ['png', 'jpg', 'jpeg', 'webp', 'gif', 'heic', 'heif', 'pdf', 'txt', 'csv', 'xls', 'xlsx', 'doc', 'docx', 'zip'];
  // carrier instructions for "forward when busy / no answer". {n} = 10-digit forwarding number, {N} = 1 + number.
  // [key, label, steps, optgroup?] — entries without a group are listed on their own ("Other / not sure").
  const LINES = 'Mobile & landline carriers', VOIP = 'Business phone systems (VoIP)';
  const CARRIERS = [
    ['verizon', 'Verizon', ['On your business phone, dial <b class="mono">*71{n}</b> and press Call. Wait for the confirmation tone, then hang up.', 'To turn it off later: dial <b class="mono">*73</b>.'], LINES],
    // AT&T publishes no dial codes: forwarding is set in the phone itself (att.com/support/article/wireless/KM1011513,
    // Android path from att.com/device-support/article/140337/Google/pixel-10). iOS has only "forward all calls".
    ['att', 'AT&T', ['AT&T sets this in your phone, not with a dial code. <b>Android:</b> Phone app → Settings → Calling accounts → your SIM → Call forwarding. Turn on <b>When unanswered</b> and <b>When busy</b> (and <b>When unreachable</b>) and enter <b class="mono">{fmt}</b> for each.', 'Leave <b>Always forward</b> off, so your phone still rings first.', '<b>iPhone:</b> Settings → Phone → Call Forwarding forwards <i>every</i> call. For “busy / no answer” only, use “Need help with this step?” below and we’ll set it up with you.', 'To turn it off later: switch the same options off.'], LINES],
    ['tmobile', 'T-Mobile', ['Dial <b class="mono">**61*{N}#</b> (no answer), then <b class="mono">**67*{N}#</b> (busy) and <b class="mono">**62*{N}#</b> (unreachable). Press Call after each.', 'To turn it off later: dial <b class="mono">##004#</b>.'], LINES],
    // Comcast Business VoiceEdge star codes (Comcast sheet SLS90624, 2018): busy *90 / off *91, no answer *92 / off *93.
    ['comcast', 'Comcast Business', ['On your Comcast Business (VoiceEdge) phone, dial <b class="mono">*92</b>, then <b class="mono">{n}</b> (no answer). Then dial <b class="mono">*90</b>, then <b class="mono">{n}</b> (busy). Wait for the confirmation after each.', 'Or in the Comcast Business app / VoiceEdge portal: Call Forwarding → turn on <b>No Answer</b> and <b>Busy</b>, forward to <b class="mono">{fmt}</b>. Save.', 'To turn it off later: dial <b class="mono">*93</b> (no answer) and <b class="mono">*91</b> (busy).', 'Other Comcast Business phone products use their own guide: use “Need help with this step?” if these don’t match your phone.'], LINES],
    // --- Business phone systems (VoIP): forwarding is set in the app / web portal, not with a dial code. 4th element = <optgroup>.
    // Sources checked 23.10.2026 (official help pages only):
    // RingCentral: support.ringcentral.com/s/article/4618 — Settings → Phone → Incoming call rules; "If no one answers" → "Forward the call"; ring settings 1–15 rings (5 s each).
    ['ringcentral', 'RingCentral', ['In the RingCentral app: Settings → Phone → <b>Incoming call rules</b> → Incoming calls (with a custom schedule: Work hours, then After hours).', 'Under <b>Ring settings</b> choose how long your phones ring (4 rings ≈ 20 seconds). Under <b>If no one answers</b> choose <b>Forward the call</b> and enter <b class="mono">{fmt}</b>. Save.', 'Admins can set this for any user: Admin Portal → Users → the user → Phone → Incoming call rules.', 'To turn it off later: set “If no one answers” back to Send to voicemail.'], VOIP],
    // Google Voice: support.google.com/voice/answer/165221 (linked numbers ring together; forwarding to an automated system unsupported);
    // knowledge.workspace.google.com/admin/voice/set-up-google-voice-ring-groups (updated 2026-10-22): "Unanswered calls" after 30 s → "Forward the caller" → Phone number.
    ['googlevoice', 'Google Voice', ['Personal and Starter Google Voice ring all your linked phones at once and can’t forward only the unanswered calls to an outside number.', '<b>Google Workspace Voice (Standard / Premier):</b> an admin opens Admin console → Apps → Google Workspace → Google Voice → <b>Ring groups</b> → Create. Add your people, and under <b>Unanswered calls</b> choose <b>Forward the caller</b> → <b>Phone number</b> and enter <b class="mono">{fmt}</b>. Calls forward after 30 seconds. Save.', 'Not sure which plan you have? Use “Need help with this step?” below and we’ll work it out with you in writing.'], VOIP],
    // Nextiva: help.nextiva.com/article/call-forward-no-answer (updated Sep 29, 2025) — Users → Actions → Voice Settings → Forwarding → Call forwarding (unanswered), number of rings; direct calls only.
    ['nextiva', 'Nextiva', ['In the Nextiva voice portal (admin): Users → hover your user → Actions → <b>Voice Settings</b> → <b>Forwarding</b> → <b>Call forwarding (unanswered)</b>.', 'Enter <b class="mono">{fmt}</b>, choose how many rings to wait (3–4 rings ≈ 15–20 seconds), Save.', 'This covers calls that come straight to your user, not call-center or call-group calls.', 'To turn it off later: switch the same option off.'], VOIP],
    // Grasshopper: support.grasshopper.com/help/forward-incoming-calls-for-an-extension (Call forwarding numbers → Add call forwarding; ring order; Direct connect)
    // and support.grasshopper.com/help/change-an-extensions-ring-time (default 25 s = lowest recommended; above 50 s not recommended).
    ['grasshopper', 'Grasshopper', ['Grasshopper rings your forwarding numbers in the order you set. Admin portal → Call management → <b>Extensions</b> → edit your extension → <b>Call forwarding numbers</b> → <b>Add call forwarding</b>: enter <b class="mono">{fmt}</b>, Status <b>Active</b>, Save.', 'Under <b>Preferences</b> choose <b>Ring in specific order</b> with your own phone first and the receptionist’s number last. Keep your own number’s <b>Ring duration</b> at about 25 seconds (Grasshopper’s default).', 'For the receptionist’s number pick <b>Direct connect</b> as the call-handling option, so the call connects without an announcement.', 'To turn it off later: set that forwarding number to Inactive or delete it.'], VOIP],
    // Ooma Office: ooma.ca/small-business-systems/how-to/how-to-direct-incoming-calls (updated Jan 6, 2026): "Then send to" = voicemail / extension / busy tone only;
    // ooma.ca/small-business-phone-systems/how-to/how-to-add-a-new-shared-external-line (Pro Plus, updated Jan 6, 2026): one shared external line, appears in Call Handling.
    ['ooma', 'Ooma Office', ['Ooma Office doesn’t forward one user’s unanswered calls to an outside number: the <b>Then send to</b> menu offers only voicemail, another extension or a busy tone.', '<b>Ooma Office Pro Plus:</b> sign in at office.ooma.com as admin → Settings → Add → <b>Shared External Line</b>, enter <b class="mono">{fmt}</b>, Save. Then in your ring group’s <b>Call Handling</b>: <b>Ring for</b> about 20 seconds, then send to the shared external line.', 'On other Ooma Office plans, use “Need help with this step?” below and we’ll set it up with you.'], VOIP],
    // Dialpad: help.dialpad.com/docs/manage-a-main-line (updated Oct 2026) — Main Line → Business Hours & Call Routing → Edit Call Routing → Ring Duration (15 s ≈ 4 rings);
    // Operators → Fallback Options → "To another team member, room phone or external number" (external numbers: Dialpad support must enable first).
    ['dialpad', 'Dialpad', ['Dialpad forwards unanswered calls from your <b>Main Line</b> (not from a personal number): Admin Settings → Office → Main Line → Business Hours & Call Routing → <b>Edit Call Routing</b>.', 'Set <b>Ring Duration</b> (about 15 seconds ≈ 4 rings). Under <b>Operators → Fallback Options</b> choose <b>To another team member, room phone or external number</b> and enter <b class="mono">{fmt}</b>. Save. Repeat under Closed Hours Routing if you want after-hours calls answered too.', 'Dialpad switches on forwarding to an outside number only after you ask their support team, so send them that one message first.', 'To turn it off later: set the fallback back to voicemail.'], VOIP],
    // Zoom Phone: support.zoom.com KB0069180 — Phone → Settings → Business Hours → Call Handling → Edit; "Add Phone Number" (external), Sequential / Ringing Duration for Each Device;
    // external forwarding needs a direct (DID) number; options can be locked by the admin (KB0069338: Admin Center → Phone system → Users & Rooms).
    ['zoom', 'Zoom Phone', ['Zoom web portal → Phone → Settings → Business Hours → <b>Call Handling</b> → Edit. Click <b>Add Phone Number</b> and enter <b class="mono">{fmt}</b>: Zoom treats an outside number as one more device.', 'Choose <b>Sequential</b> ring order with your own devices first and the receptionist’s number last, and set <b>Ringing Duration for Each Device</b> to about 20 seconds. Save. Repeat under Closed Hours if you want after-hours calls answered too.', 'Forwarding to an outside number needs a direct (DID) number on your Zoom Phone user. If the option is locked, your Zoom admin can change it (Admin Center → Phone system → Users &amp; Rooms).', 'To turn it off later: remove the added phone number.'], VOIP],
    // Vonage Business Communications: businesssupport.vonage.com/articles/answer/Follow-Me-24816 (updated Oct 7, 2025) — up to 5 numbers in sequence, 10–60 s each;
    // user: avatar → Settings → Call Forwarding → Follow Me; admin: Phone System → Extensions → pencil → Call Forwarding → Forward Calls on → Follow Me.
    ['vonage', 'Vonage Business', ['Sign in to your Vonage Business online account → your avatar → Settings → <b>Call Forwarding</b> → <b>Follow Me</b>.', 'Add your own extension first with a ring time of about 20 seconds, then <b class="mono">{fmt}</b> as the next number with 60 seconds (each number rings 10–60 seconds). Choose the voicemail extension and the caller ID, Save.', 'Admins: Admin Portal → Phone System → Extensions → pencil icon → Call Forwarding → turn <b>Forward Calls</b> on → <b>Follow Me</b>.', 'Don’t add the phone that runs the Vonage mobile app: Vonage warns it would ring twice and drop to that phone’s voicemail.', 'To turn it off later: turn Forward Calls off.'], VOIP],
    ['other', 'Other / not sure', ['Look for “conditional call forwarding” or “forward when busy / no answer” in your phone provider’s settings or support pages.', 'Forward to <b class="mono">{fmt}</b>.', 'Can’t find it? Use “Need help with this step?” below and we’ll set it up with you.']]];
  const SMS_CONSENT = 'I confirm that my business will text only people who contacted us first (a call or a text), to reply about their request, confirm a booking and send one reminder — no marketing. Every first message names my business and says “Reply STOP to opt out”, and anyone who replies STOP gets no more texts. I am responsible for my business’s use of text messages under the Service Agreement.';

  let state = { open: null, testPoll: null, calendarReturn: null };
  // ------------------------------------------------------------ FirstRing plan helpers (numbers from the price book)
  const isPlan = d => !!(d.client && d.client.billing_mode === 'subscription');
  // setup assistant (setup-chat.js): plan clients only, brand.json setup_agent.enabled on; otherwise the checklist as before
  const chatOn = d => !!(window.PortalSetupChat && window.PortalSetupChat.on(d));
  // brand.json texting.enabled: business texting is off until US carriers approve our registration (A2P 10DLC); the
  // runtime's SMS_ENABLED is the twin switch. Off = a plan client's 'sms' step ("Texting registration") is not shown or counted.
  const textingOn = () => !!(S.BRAND.texting && S.BRAND.texting.enabled === true);
  const OPTIONAL_STEPS = ['tools', 'sms'];   // automatic go-live never waits for these (same list as the server's go-live checks)
  /** Setup checklist progress, one count for the checklist tab and the home status. Plan clients count the required steps
      (what automatic go-live waits for; optional ones listed apart), quote clients every step, as before. */
  function obProgress(d) {
    const items = (d.ob || []).slice().sort((a, b) => a.sort - b.sort);
    const optional = isPlan(d) ? items.filter(o => OPTIONAL_STEPS.indexOf(o.key) !== -1) : [];
    const counted = items.filter(o => optional.indexOf(o) === -1);
    return { items, optional, done: counted.filter(o => o.status === 'done').length, total: counted.length };
  }
  const plansPB = () => (S.PB && S.PB.plans) || [];
  const planOf = code => plansPB().find(p => p.code === code) || null;
  const subOf = d => (d.billing && d.billing.subscription) || null;
  function planTerms(d) {
    const sub = subOf(d); if (!sub) return null;
    const p = planOf(sub.plan_code) || {}, trial = sub.status === 'trialing';
    const included = trial ? (p.trial_minutes || ((S.PB.rules || {}).subscription || {}).trial_minutes || 0) : ((p.included_usage || {}).voice_minutes || 0);
    const used = ((d.billing || {}).usage || {}).voice_minutes || 0;
    const end = (d.billing.period || {}).end || (trial ? sub.trial_ends_at : sub.current_period_end);
    const days = end ? Math.max(0, Math.ceil((Date.parse(end) - Date.now()) / 86400000)) : null;
    return { sub, plan: p, trial, included, used, end, days, next: planOf(p.upgrade_to), capped: !!included && used >= included };
  }
  // why calls get the short message flow right now ('' = full answering); the minutes cap mirrors the runtime (app/message_mode.py)
  function messageMode(d) {
    if (!isPlan(d) || !d.billing) return '';
    const sv = d.billing.service || {};
    if (sv.mode === 'message_only') return sv.reason || 'message_only';
    const t = planTerms(d);
    return t && t.capped ? (t.trial ? 'trial_minutes_used' : 'plan_minutes_used') : '';
  }
  const MM_WHY = { trial_ended: 'Your free trial ended and no paid plan has started.', canceled: 'Your plan has ended.',
    past_due: 'We couldn’t collect your monthly payment and the grace period is over.', paused: 'Your plan is paused.',
    trial_minutes_used: 'You’ve used all the minutes included in your free trial. This lasts until your trial ends or you start your paid plan.',
    plan_minutes_used: 'You’ve used all the minutes included in your plan this billing period. This lasts until your next billing date or until you upgrade.' };
  // the plan ended and the number is kept for a while (client_billing.number_release, only while a release is scheduled)
  function numberRelease(d) {
    const r = isPlan(d) && d.billing && d.billing.number_release;
    return r && r.number && r.release_at ? { number: r.number, release_at: r.release_at,
      text: 'Your ' + ((((S.PB || {}).rules || {}).subscription || {}).product || 'FirstRing') + ' number ' + fmtPhone(r.number) + ' is kept until ' + S.fmtDate(r.release_at) + '. Restart your plan to keep it.' } : null;
  }
  // the notice's button restarts the plan (not "Start my plan now" / "Upgrade" for a minutes cap)
  const RESTART_WHY = why => !!why && why !== 'trial_minutes_used' && why !== 'plan_minutes_used';
  function messageModeHtml(d, noAct) {
    const why = messageMode(d); if (!why) return '';
    const t = planTerms(d);
    const act = noAct ? '' : why === 'trial_minutes_used' ? '<button type="button" class="btn btn--primary btn--sm" data-plan-act="start">Start my plan now</button>'
      : why === 'plan_minutes_used' ? (t && t.next ? '<button type="button" class="btn btn--primary btn--sm" data-plan-act="upgrade" data-plan="' + esc(t.next.code) + '">Upgrade to ' + esc(t.next.name) + '</button>' : '')
      : '<button type="button" class="btn btn--primary btn--sm" data-plan-act="resume">' + (why === 'past_due' ? 'Update payment and restart' : 'Restart my plan') + '</button>';
    return '<section class="card mmode" role="status" aria-labelledby="mmH"><h2 class="h-card" id="mmH">Your receptionist is in message mode</h2>' +
      '<p>' + esc(MM_WHY[why] || 'Your plan isn’t active right now.') + '</p>' +
      '<p>Calls are still answered: it takes the caller’s name, number and reason and emails them to you. It doesn’t ' + genWord(d, 'book', 'book visits') + ' or answer other questions.</p>' +
      '<p class="muted small">Don’t want calls to reach it at all? Turn off call forwarding on your business phone (the “Forward your missed calls” step shows how for your provider).</p>' +
      '<div id="msg_plan_mm" aria-live="polite"></div>' + (act ? '<div class="btn-row">' + act + '</div>' : '') + '</section>';
  }

  // ------------------------------------------------------------ data
  const isRcp = d => !!(d.client && (d.client.products || []).some(p => p === 'RCP' || p === 'BNDL'));
  const nicheOf = d => (((d.tenant || {}).config || {}).business || {}).niche || ((d.qs || []).map(q => q.niche).find(Boolean)) || (window.__profile || {}).niche || 'home_services';
  const isRE = d => nicheOf(d) === 'real_estate';
  // asked in the checklist since 2026-10-29 (used to be questionnaire fields; same option values, kept in onboarding_items.data)
  const PRICE_ON_PHONE = [['no', 'No — our team gives prices'], ['fixed', 'Yes, a few fixed prices (like a service-call fee)']];
  const RE_LEAD_TYPES = [['buyers', 'Buyers'], ['sellers', 'Sellers'], ['renters', 'Renters'], ['investors', 'Investors']];
  const RE_QUALIFY = [['timeline', 'When they plan to buy, sell or move'], ['preapproval', 'Mortgage pre-approval status'], ['budget', 'Budget or price range'],
    ['areas', 'Neighborhoods they want'], ['property', 'Address of the property to sell']];
  const YES_NO_UNSURE = [['yes', 'Yes'], ['no', 'No'], ['unsure', 'Not sure']];
  const WEB_TONE = [['friendly', 'Friendly and local'], ['professional', 'Professional and polished'], ['bold', 'Bold and modern']];
  const CONTENT_HAVE = [['logo', 'Logo'], ['photos', 'Photos of our work'], ['reviews', 'Customer reviews'], ['colors', 'Brand colors'], ['none', 'Nothing yet']];
  const choices = (name, opts, cur, multi) => '<div class="choices choices--compact"' + (multi ? '' : ' role="radiogroup"') + '>' + opts.map(([v, l]) =>
    '<label class="choice"><input type="' + (multi ? 'checkbox' : 'radio') + '" name="' + name + '" value="' + v + '"' + ((multi ? (cur || []).indexOf(v) !== -1 : cur === v) ? ' checked' : '') + '><span class="choice__t">' + esc(l) + '</span></label>').join('') + '</div>';
  const picked = name => S.$$('input[name="' + name + '"]:checked').map(i => i.value);
  async function load(d) {
    Object.assign(d, { ob: [], tenant: null, requests: [], usage: null, calls: [], sms: [], bookings: [], reqFiles: {} });
    if (!d.client) return d;
    try { await TS.load(); d.schemaOk = true; } catch (e) { d.schemaOk = false; }
    const [ob, tenant, reqs] = await Promise.all([B.listOnboarding(), B.getTenant().catch(() => null), B.listRequests()]);
    d.ob = (ob || []).filter(o => o.client_id === d.client.id || !o.client_id); d.tenant = tenant; d.requests = reqs || [];
    if (isPlan(d) && !textingOn()) d.ob = d.ob.filter(o => o.key !== 'sms');   // texting off: no texting step (it is optional for go-live)
    d.billing = isPlan(d) && B.getBilling ? await B.getBilling().catch(() => null) : null;
    if (tenant && isRcp(d)) {
      const [usage, calls, sms, bookings] = await Promise.all([B.getUsage(tenant.id).catch(() => null), B.listCalls(tenant.id), B.listSms(tenant.id), B.listBookings(tenant.id)]);
      Object.assign(d, { usage, calls: calls || [], sms: sms || [], bookings: bookings || [] });
      if (window.PortalDispatch) await window.PortalDispatch.load(d);   // ADD-DISPATCH (portal-dispatch.js)
      if (window.PortalResults) await window.PortalResults.load(d);   // Results tab (portal-results.js)
    }
    return d;
  }
  function tabs(d) {
    if (!d.client) return [];
    const t = [];
    if (d.ob.length) t.push(['onboarding', d.client.status === 'live' || chatOn(d) ? 'Setup' : 'Setup checklist', chatOn(d) ? window.PortalSetupChat.html : onboardingHtml]);
    if (isRcp(d) && d.tenant && ['testing', 'live', 'paused'].indexOf(d.client.status) !== -1) t.push(['receptionist', 'My receptionist', receptionistHtml]);
    if (isRcp(d) && d.tenant && window.PortalResults && ['testing', 'live', 'paused'].indexOf(d.client.status) !== -1) t.push(['results', 'Results', window.PortalResults.html]);
    t.push(['requests', 'Requests', requestsHtml]);
    return t;
  }

  // ------------------------------------------------------------ small helpers
  function toE164(s) {
    s = String(s || '').trim(); if (!s) return null;
    const digits = s.replace(/\D/g, '');
    if (s.charAt(0) === '+') return '+' + digits;
    if (digits.length === 10) return '+1' + digits;
    if (digits.length === 11 && digits.charAt(0) === '1') return '+' + digits;
    return 'invalid:' + s;
  }
  const fmtPhone = e => { const m = /^\+1(\d{3})(\d{3})(\d{4})$/.exec(e || ''); return m ? '(' + m[1] + ') ' + m[2] + '-' + m[3] : (e || ''); };
  const list = s => String(s || '').split(/[,\n]/).map(x => x.trim()).filter(Boolean);
  const tz = d => (d.tenant && d.tenant.config && d.tenant.config.business && d.tenant.config.business.timezone) || (window.__profileTz || undefined);
  const when = (iso, d) => S.fmtDate(iso, true, tz(d));
  const pill = (cls, text) => '<span class="pill pill--' + esc(cls) + '">' + esc(text) + '</span>';
  const errBox = (id, errs) => { const el = S.$('#' + id); if (el) el.innerHTML = errs && errs.length ? '<div class="notice notice--err" role="alert"><ul class="errs">' + errs.map(e => '<li>' + esc(e) + '</li>').join('') + '</ul></div>' : ''; };
  const okBox = (id, text) => { const el = S.$('#' + id); if (el) el.innerHTML = S.msgHtml(text, 'ok'); };
  const schemaErrs = (value, pointer, label) => TS.validate(value, pointer).map(e => (label ? label + ': ' : '') + TS.messageEn(e));
  const depPct = () => (S.PB.rules && S.PB.rules.deposit_pct) || 50;
  const tzLabel = v => { const o = (Q.US_TZ || []).find(x => x.v === v); return o ? o.l : (v || '').replace(/_/g, ' '); };

  // ------------------------------------------------------------ shared editors (checklist + receptionist settings)
  function hoursEditor(px, hours) {
    // nothing saved yet -> a weekday starting point the client adjusts
    hours = hours && Object.keys(hours).length ? hours : { mon: ['08:00', '17:00'], tue: ['08:00', '17:00'], wed: ['08:00', '17:00'], thu: ['08:00', '17:00'], fri: ['08:00', '17:00'] };
    return '<fieldset class="field hours"><legend class="label">Opening hours</legend><p class="hint">Uncheck the days you’re closed. Times are in your business’s time zone.</p>' +
      DAYS.map(([k, l]) => {
        const v = Array.isArray(hours[k]) ? hours[k] : null;
        return '<div class="hrow"><label class="check"><input type="checkbox" id="' + px + '_' + k + '_on"' + (v ? ' checked' : '') + '> <span>' + l + '</span></label>' +
          '<label class="sr-only" for="' + px + '_' + k + '_o">' + l + ' opens</label><input class="input" type="time" id="' + px + '_' + k + '_o" value="' + esc(v ? v[0] : '08:00') + '"' + (v ? '' : ' disabled') + '>' +
          '<span class="muted" aria-hidden="true">to</span><label class="sr-only" for="' + px + '_' + k + '_c">' + l + ' closes</label><input class="input" type="time" id="' + px + '_' + k + '_c" value="' + esc(v ? v[1] : '17:00') + '"' + (v ? '' : ' disabled') + '></div>';
      }).join('') + '</fieldset>';
  }
  function bindHours(px) {
    DAYS.forEach(([k]) => {
      const on = S.$('#' + px + '_' + k + '_on'); if (!on) return;
      on.addEventListener('change', () => { S.$('#' + px + '_' + k + '_o').disabled = !on.checked; S.$('#' + px + '_' + k + '_c').disabled = !on.checked; });
    });
  }
  function readHours(px) {
    const hours = {}, errs = [];
    DAYS.forEach(([k, l]) => {
      if (!S.$('#' + px + '_' + k + '_on').checked) { hours[k] = null; return; }
      const o = S.$('#' + px + '_' + k + '_o').value, c = S.$('#' + px + '_' + k + '_c').value;
      hours[k] = [o, c];
      if (o && c && o >= c) errs.push(l + ': opening time must be before closing time.');
    });
    if (!DAYS.some(([k]) => hours[k])) errs.push('Pick at least one open day.');
    return { hours, errs: errs.concat(schemaErrs(hours, '#/$defs/Hours', 'Hours')) };
  }
  function faqEditor(px, faq) {
    faq = (faq && faq.length ? faq : [{ q: '', a: '' }]);
    return '<div class="faq" id="' + px + '_faq">' + faq.map((f, i) => faqRow(px, i, f)).join('') + '</div>' +
      '<div class="row"><button type="button" class="btn btn--ghost btn--sm" id="' + px + '_faqAdd">Add a question</button><span class="muted small" id="' + px + '_faqCnt"></span></div>';
  }
  function faqRow(px, i, f) {
    return '<div class="faqrow" data-i="' + i + '"><div class="field"><label for="' + px + '_q' + i + '">Question ' + (i + 1) + '</label><input class="input" id="' + px + '_q' + i + '" maxlength="300" value="' + esc(f.q || '') + '" placeholder="Do you service Trane units?"></div>' +
      '<div class="field"><label for="' + px + '_a' + i + '">Answer</label><textarea class="textarea short" id="' + px + '_a' + i + '" maxlength="600" placeholder="Yes, all major brands.">' + esc(f.a || '') + '</textarea></div>' +
      '<button type="button" class="linkbtn" data-faqrm="' + i + '" aria-label="Remove question ' + (i + 1) + '">Remove</button></div>';
  }
  function readFaq(px) {
    const rows = S.$$('#' + px + '_faq .faqrow').map(r => {
      const i = r.dataset.i; return { q: S.$('#' + px + '_q' + i).value.trim(), a: S.$('#' + px + '_a' + i).value.trim() };
    }).filter(f => f.q || f.a);
    const errs = [];
    rows.forEach((f, i) => { if (!f.q || !f.a) errs.push('Question ' + (i + 1) + ' needs both a question and an answer.'); });
    return { faq: rows, errs: errs.length ? errs : schemaErrs(rows, 'faq', 'FAQ') };
  }
  function bindFaq(px) {
    const max = ((TS.schema && TS.schema.properties && TS.schema.properties.faq) || {}).maxItems || 25;
    const box = S.$('#' + px + '_faq'), add = S.$('#' + px + '_faqAdd'), cnt = S.$('#' + px + '_faqCnt');
    const sync = () => { const n = S.$$('.faqrow', box).length; cnt.textContent = n + ' of ' + max; add.disabled = n >= max; };
    add.addEventListener('click', () => {
      const cur = readFaqRaw(px); if (cur.length >= max) return;
      cur.push({ q: '', a: '' }); box.innerHTML = cur.map((f, i) => faqRow(px, i, f)).join(''); wireRm(); sync();
      S.$('#' + px + '_q' + (cur.length - 1)).focus();
    });
    function wireRm() {
      S.$$('[data-faqrm]', box).forEach(b => b.addEventListener('click', () => {
        const cur = readFaqRaw(px); cur.splice(+b.dataset.faqrm, 1); if (!cur.length) cur.push({ q: '', a: '' });
        box.innerHTML = cur.map((f, i) => faqRow(px, i, f)).join(''); wireRm(); sync(); add.focus();
      }));
    }
    wireRm(); sync();
  }
  const readFaqRaw = px => S.$$('#' + px + '_faq .faqrow').map(r => ({ q: S.$('#' + px + '_q' + r.dataset.i).value, a: S.$('#' + px + '_a' + r.dataset.i).value }));
  function notifyEditor(px, n) {
    n = n || {};
    const ds = n.daily_summary === undefined ? '19:00' : n.daily_summary;
    return '<div class="field"><label for="' + px + '_sms">Mobile numbers for text alerts</label><span class="hint" id="' + px + '_smsH">Up to 5, separated by commas. US numbers like (713) 555-0100. Text alerts start once business texting is live (after US carrier registration); until then, alerts come by email.</span>' +
      '<input class="input" id="' + px + '_sms" inputmode="tel" autocomplete="tel" aria-describedby="' + px + '_smsH" value="' + esc((n.sms || []).map(fmtPhone).join(', ')) + '"></div>' +
      '<div class="field"><label for="' + px + '_email">Emails for lead alerts</label><span class="hint" id="' + px + '_emH">Up to 5, separated by commas.</span>' +
      '<input class="input" id="' + px + '_email" inputmode="email" aria-describedby="' + px + '_emH" value="' + esc((n.email || []).join(', ')) + '"></div>' +
      '<div class="field"><span class="label" id="' + px + '_dsL">Daily summary</span><div class="row"><label class="check"><input type="checkbox" id="' + px + '_dsOn"' + (ds ? ' checked' : '') + '> <span>Send me a summary every day at</span></label>' +
      '<label class="sr-only" for="' + px + '_ds">Daily summary time</label><input class="input input--time" type="time" id="' + px + '_ds" value="' + esc(ds || '19:00') + '"' + (ds ? '' : ' disabled') + '></div></div>';
  }
  function bindNotify(px) { const on = S.$('#' + px + '_dsOn'); on.addEventListener('change', () => { S.$('#' + px + '_ds').disabled = !on.checked; }); }
  function readNotify(px) {
    const errs = [];
    const sms = list(S.$('#' + px + '_sms').value).map(toE164);
    sms.filter(x => /^invalid:/.test(x)).forEach(x => errs.push('“' + x.slice(8) + '” doesn’t look like a phone number.'));
    const email = list(S.$('#' + px + '_email').value).map(x => x.toLowerCase());
    const notify = { sms: sms.filter(x => !/^invalid:/.test(x)), email, daily_summary: S.$('#' + px + '_dsOn').checked ? S.$('#' + px + '_ds').value : null };
    if (!notify.sms.length && !notify.email.length) errs.push('Add at least one mobile number or email, so lead alerts reach someone.');
    return { notify, errs: errs.length ? errs : schemaErrs(notify, '#/$defs/Notify', 'Alerts') };
  }

  function afterHoursEditor(px, mode, d) {
    mode = mode || 'book_next_day';
    return '<fieldset class="field"><legend class="label">After hours</legend><div class="choices" role="radiogroup" aria-label="After hours">' +
      AFTER_HOURS.map(([v, l]) => '<label class="choice"><input type="radio" name="' + px + '" value="' + v + '"' + (v === mode ? ' checked' : '') + '><span class="choice__t">' + esc(v === 'emergency_dial' ? genWord(d, 'emergency_dial', l) : l) + '</span></label>').join('') + '</div></fieldset>';
  }
  function readAfterHours(px) {
    const v = (S.$('input[name=' + px + ']:checked') || {}).value;
    const after_hours = { mode: v };
    return { after_hours, errs: v ? schemaErrs(after_hours, '#/$defs/AfterHours', 'After hours') : ['Choose what happens after hours.'] };
  }
  function onCallEditor(px, num, d) {
    return '<div class="field"><label for="' + px + '">' + esc(genWord(d, 'on_call_label', 'On-call number (optional)')) + '</label><span class="hint" id="' + px + 'H">' +
      esc(genWord(d, 'on_call_hint', 'Who we try for urgent jobs and when a caller asks for a person. We ring it for 20 seconds, then take a message.')) + '</span>' +
      '<input class="input" id="' + px + '" inputmode="tel" autocomplete="tel" aria-describedby="' + px + 'H" value="' + esc(fmtPhone(num || '')) + '"></div>';
  }
  function readOnCall(px, d) {
    const raw = S.$('#' + px).value.trim(); if (!raw) return { number: null, errs: [] };
    const n = toE164(raw);
    if (/^invalid:/.test(n)) return { number: null, errs: [genWord(d, 'on_call_bad', 'The on-call number doesn’t look like a phone number.')] };
    return { number: n, errs: schemaErrs(n, '#/$defs/Handoff/properties/number/anyOf/0', genWord(d, 'on_call_what', 'On-call number')) };
  }

  // ------------------------------------------------------------ Setup checklist
  /** a step's title as stored (onboarding_items.title), or its neutral title on a general account ("Emergencies & alerts") */
  const stepTitle = (it, d) => (nicheOf(d) === 'general' && GEN_WORDS.titles[it.key]) || it.title;
  function videoSlot(it) {
    const url = it.video_url && /^https:\/\//.test(it.video_url) ? it.video_url : '';
    const inner = url ? (/\.mp4(\?|$)/i.test(url) ? '<video controls preload="none" src="' + esc(url) + '" aria-label="Video: ' + esc(it.title) + '"></video>'
      : '<a class="btn btn--ghost btn--sm" href="' + esc(url) + '" target="_blank" rel="noopener">Watch the 2-minute video</a>')
      : '';   // no video yet: the slot stays empty and hidden (no "coming soon" placeholder)
    return '<div class="vslot" data-video="onb-' + esc(it.key) + '" data-script="' + esc(VIDEO_SCRIPT[it.key] || '') + '"' + (inner ? '' : ' hidden') + '>' + inner + '</div>';
  }
  function onboardingHtml(d) {
    const pr = obProgress(d), done = pr.done;
    const pct = pr.total ? Math.round(done / pr.total * 100) : 0;
    const opt = pr.optional.length ? ' Optional: ' + pr.optional.map(o => '“' + esc(stepTitle(o, d)) + '”').join(', ') + '.' : '';
    return messageModeHtml(d) + '<section class="card obhead"><h2 class="h-card">Your setup checklist</h2><p id="obCount">' + done + ' of ' + pr.total + ' steps done.' + opt + ' Each step saves as you go. Stuck? Use “Need help” in the step and we’ll answer in writing.</p>' +
      '<div class="bar" role="progressbar" aria-label="Setup checklist progress" aria-valuemin="0" aria-valuemax="' + pr.total + '" aria-valuenow="' + done + '"><i style="width:' + pct + '%"></i></div>' +
      '<div class="vslot spaced" data-video="onb-welcome" data-script="01-welcome" hidden></div></section>' +
      (d.schemaOk === false ? S.msgHtml('Some settings can’t be checked right now. Please reload the page.') : '') + autoGoLiveHtml(d) + stepsHtml(d, false);
  }
  /** The checklist steps (one <details> per item). noVideo: the setup assistant's "Edit manually" view (no video slots). */
  function stepsHtml(d, noVideo) {
    const items = obProgress(d).items;
    if (!state.open || !items.some(i => i.key === state.open)) state.open = (items.find(i => i.status !== 'done') || {}).key || null;
    return '<div id="calReturn"></div><ol class="obsteps">' + items.map((it, i) => '<li><details class="obstep" id="ob-' + esc(it.key) + '" data-key="' + esc(it.key) + '"' + (state.open === it.key ? ' open' : '') + '>' +
        '<summary><span class="obstep__n" aria-hidden="true">' + (i + 1) + '</span><span class="obstep__t">' + esc(stepTitle(it, d)) + '</span>' + pill(it.status, OB_STATUS[it.status] || it.status) + '</summary>' +
        '<div class="obstep__b">' + (noVideo ? '' : videoSlot(it)) + stepBody(it, d) + helpBox(it) + '</div></details></li>').join('') + '</ol>';
  }
  // plan clients: no "Request go-live" and no final payment; the server goes live after the automatic test calls
  function autoGoLiveHtml(d) {
    if (!isPlan(d)) return '';
    const pr = obProgress(d), left = pr.total - pr.done;
    const job = k => ((d.billing || {}).setup || []).find(j => j.kind === k) || {};
    const num = job('number'), sim = job('golive_sim'), st = d.client.status;
    let text, kind = 'info';
    if (st === 'live') { text = 'You’re live. Calls forwarded from your business line are answered.'; kind = 'ok'; }
    else if (!(d.tenant && d.tenant.twilio_number)) text = num.status === 'delayed' ? 'Getting your receptionist’s phone number is taking longer than usual. We’re on it and will email you.' : 'We’re getting your receptionist’s phone number (usually a few minutes). You can fill in the other steps now.';
    else if (left) text = 'Go-live is automatic: finish the ' + left + ' step' + (left === 1 ? '' : 's') + ' left (the test call through your business line is the last one), then we run test calls against your settings and switch you live. No extra payment.';
    else if (sim.status === 'delayed') text = 'Our final checks found something to fix. We’re looking at it and will email you shortly.';
    else text = 'All steps done. We’re running automatic test calls against your settings now; you’ll be live within minutes and get an email.';
    return '<div class="golive golive--auto" id="autoGoLive">' + S.msgHtml(text, kind) + '</div>';
  }
  function helpBox(it) {
    const sent = it.status === 'need_help' && it.data && it.data.help_message;
    return '<div class="help">' + (sent ? S.msgHtml('We got your message and will reply in writing ' + S.sla() + '.', 'info') : '') +
      '<details class="help__d"><summary>Need help with this step?</summary><div class="field"><label for="help_' + esc(it.key) + '">Tell us what’s unclear — no call needed.</label>' +
      '<textarea class="textarea short" id="help_' + esc(it.key) + '" maxlength="2000"></textarea></div>' +
      '<button type="button" class="btn btn--ghost btn--sm" data-help="' + esc(it.id) + '">Send to our team</button><div id="helpMsg_' + esc(it.key) + '"></div></details></div>';
  }
  const saveBtn = (it, label) => '<div id="msg_' + esc(it.key) + '" aria-live="polite"></div><div class="btn-row"><button type="button" class="btn btn--primary btn--sm" data-save="' + esc(it.key) + '">' + esc(label || 'Save this step') + '</button></div>';
  // the go-live request sits in the LAST checklist item (sms for the receptionist, web_content for websites)
  const lastItem = d => d.ob.slice().sort((x, y) => x.sort - y.sort).pop();
  function goLiveHtml(it, d) {
    if (lastItem(d) !== it || isPlan(d)) return '';   // plan clients: go-live is automatic (autoGoLiveHtml)
    const data = it.data || {};
    const left = d.ob.filter(o => o.status !== 'done' && o.key !== 'tools' && o.key !== 'sms');   // 'tools' (Zapier) and texting are optional
    const testing = d.client && d.client.status === 'testing';
    const why = left.length ? 'Finish the checklist first (' + left.length + ' step' + (left.length === 1 ? '' : 's') + ' left).' : !testing ? 'This opens once your receptionist is ready to test — we’ll email you.' : '';
    const fp = finalPay(d);   // card / PayPal checkout for the final payment (null = Upwork / a link from us, as before)
    const how = fp ? 'Then you pay the final payment here, by card or PayPal (' + (100 - depPct()) + '% of setup); you’re switched live once it’s paid.'
      : 'We send the final payment link (' + (100 - depPct()) + '% of setup); you’re switched live once it’s paid.';
    return '<div class="golive"><h3 class="h-sub">Request go-live</h3><p>When everything is done and you’ve tried your test number, request go-live (the day your ' + (isRcp(d) ? 'receptionist' : 'website') + ' starts working for real customers). ' + how + '</p>' +
      (data.go_live_requested_at
        ? (fp ? S.msgHtml('Go-live requested on ' + S.fmtDate(data.go_live_requested_at) + '. Last step: the final payment.', 'ok') + finalPayHtml(fp, 'golive')
          : S.msgHtml('Go-live requested on ' + S.fmtDate(data.go_live_requested_at) + '. Watch your email for the final payment link.', 'ok'))
        : '<div id="msg_golive" aria-live="polite">' + (why ? '<p class="muted small" id="golWhy">' + esc(why) + '</p>' : '') + '</div><div class="btn-row"><button type="button" class="btn btn--primary btn--sm" id="ob_golive" data-item="' + esc(it.id) + '"' + (why ? ' disabled aria-describedby="golWhy"' : '') + '>Request go-live</button></div>') + '</div>';
  }

  // ------------------------------------------------------------ final payment by card / PayPal (Edge Functions pay-create /
  // pay-capture with which=final). Only for a quote paid by PayPal checkout while brand.json payments.paypal is on; the
  // amount comes from our payment row. Same rule as paypalOn() in /assets/quote_view.mjs.
  const ppOn = () => { const p = S.BRAND.payments && S.BRAND.payments.paypal; return !!(p && p.enabled === true && /^[A-Za-z0-9_-]{16,128}$/.test(p.client_id || '')); };
  function finalPay(d) {
    if (!d.client || !ppOn() || isPlan(d)) return null;
    const quotes = d.quotes || [];
    const q = quotes.find(x => x.id === d.client.quote_id) || quotes.find(x => x.status === 'accepted');
    if (!q || q.pay_method !== 'paypal_checkout' || !q.public_token) return null;
    const row = (d.payments || []).find(p => p.kind === 'final') || null;
    const amount = row ? row.amount_cents : (q.setup_cents || 0) - (q.deposit_cents || 0);
    const state = !row ? 'due' : row.status === 'due' && row.provider_capture_id ? 'pending' : row.status;
    return { quote: q, row, amount, state };
  }
  function finalPayHtml(fp, where) {
    if (fp.state === 'paid') return S.msgHtml('Final payment received' + (fp.row && fp.row.paid_at ? ' on ' + S.fmtDate(fp.row.paid_at) : '') + '. Thank you! Next, we set your go-live date and email you when it’s live.', 'ok');
    if (fp.state === 'pending') return S.msgHtml('PayPal is processing your final payment. We’ll email you as soon as it clears. No need to pay again.', 'info');
    if (fp.state === 'refunded') return S.msgHtml('Your final payment was refunded. Questions? Reply to any of our emails.', 'info');
    return '<div class="ppay" data-final-pay="' + esc(where) + '"><h3 class="h-sub">Pay the final ' + S.money(fp.amount) + '</h3>' +
      '<div class="ppay__btns" data-pp-wrap><div data-pp="card"></div><div data-pp="paypal"></div><p class="muted small" data-pp-loading>Loading secure checkout…</p></div>' +
      '<p class="small muted">Secure checkout by PayPal. No PayPal account needed. Receipt by email within a minute.</p>' +
      '<div class="ppay__msg" aria-live="polite"></div></div>';
  }
  /** Mount the buttons of a finalPayHtml block found under `root`; `after` reloads the page data once paid. */
  async function mountFinalPay(d, root, after) {
    const block = root && root.querySelector('[data-final-pay]');
    const fp = finalPay(d);
    if (!block || !fp) return;
    const box = block.querySelector('[data-pp-wrap]'), msg = block.querySelector('.ppay__msg');
    const say = (t, k) => { msg.innerHTML = t ? S.msgHtml(t, k || 'err') : ''; };
    const alt = 'Or reply to any of our emails and we’ll send you a payment link.';
    let PC = null;
    try {
      PC = await import('/assets/paypal_checkout.mjs' + (AV['/assets/paypal_checkout.mjs'] ? '?v=' + AV['/assets/paypal_checkout.mjs'] : ''));
      await PC.mount(box, {
        brand: S.BRAND, currency: (S.PB && S.PB.currency) || 'USD',
        create: async () => { say(''); S.trackFunnel(['pay', 'click'], { method: 'paypal', which: 'final' }); return (await B.payCreate(fp.quote.public_token, 'final')).order_id; },
        capture: orderId => B.payCapture(fp.quote.public_token, 'final', orderId),
        onResult: async r => {
          S.toast(r && r.status === 'pending' ? 'Payment processing' : 'Final payment received');
          try { d.payments = await B.listPayments(); } catch (e) { /* the refresh below shows the old state */ }
          after();
        },
        onFail: async code => {
          if (/already_paid|payment_pending/.test(code)) { try { d.payments = await B.listPayments(); after(); return; } catch (e) { /* message below */ } }
          say(PC.messageFor(code, alt));
        },
        onCancel: () => say(PC.messageFor('cancel', ''), 'info'),
      });
    } catch (e) {
      say(PC ? PC.messageFor(String(e && e.message || e), alt) : 'The secure checkout didn’t load. Check your connection and try again. ' + alt);
    }
  }
  function stepBody(it, d) {
    const data = it.data || {}, cfg = (d.tenant && d.tenant.config) || {};
    const prof = window.__profile || {};
    switch (it.key) {
      case 'forward_calls': {
        const num = d.tenant && d.tenant.twilio_number;
        const car = data.carrier || '';
        return '<p>Send the calls you miss to your receptionist. Your phone still rings first; only unanswered or busy calls are forwarded.</p>' +
          // Service Agreement section 8, "Your own privacy notice" (legal decisions 2026-11-27, item 5)
          '<p class="notice" role="note" id="ob_privnote">Your privacy notice to your customers (for example on your website) needs to say that you use service providers, including AI providers, to answer, transcribe and record calls and messages for your business. You may use this sentence: <i>“We use service providers, including AI assistants, to answer, transcribe and record calls and messages on our behalf.”</i></p>' +
          (num ? '<p>Your receptionist’s number: <b class="mono bignum" id="ob_fwdnum">' + esc(fmtPhone(num)) + '</b></p>' : S.msgHtml('Your receptionist’s number appears here when your receptionist is ready to test. We’ll email you. You can do the other steps first.', 'info')) +
          '<div class="field"><label for="ob_car">Your phone provider</label><select class="select" id="ob_car"><option value="">Choose…</option>' + carrierOptions(car) + '</select></div>' +
          '<div id="ob_carhow">' + carrierHow(car, num) + '</div>' +
          (num ? '<h3 class="h-sub">Try it first</h3><p>Call <b class="mono">' + esc(fmtPhone(num)) + '</b> yourself and talk to your receptionist like a customer would. Then turn on forwarding above.</p>' : '') +
          '<div class="field"><label for="ob_bizphone">Your business phone number</label><span class="hint" id="ob_bizphoneH">The number your customers call, the one you forward. The test below checks the call really comes from this line.</span>' +
          '<input class="input" id="ob_bizphone" inputmode="tel" autocomplete="tel" aria-describedby="ob_bizphoneH" value="' + esc(fmtPhone(data.business_phone || ((cfg.business || {}).main_phone) || '')) + '"></div>' +
          '<div id="msg_bizphone" aria-live="polite"></div><div class="btn-row"><button type="button" class="btn btn--ghost btn--sm" id="ob_bizsave">Save business number</button></div>' +
          (num ? '<h3 class="h-sub">Test call</h3><p>Press “Test call”. You then have 30 minutes: from another phone, call your <b>business</b> number (not the receptionist’s number), let it ring out, and say a few words to the receptionist. This step turns to Done when the call arrives through your business line.</p>' +
            '<p class="notice" role="note" id="ob_textback">Heads-up: once business texting is live (after US carrier registration), hanging up without speaking sends the phone you called from our “Sorry we missed your call” text-back message. That’s expected during a test. Until then, nothing is texted.</p>' +
            '<div class="btn-row"><button type="button" class="btn btn--primary btn--sm" id="ob_test"' + (it.status === 'done' ? ' disabled' : '') + ' aria-describedby="ob_textback">Test call</button>' +
            (B.mode === 'mock' ? '<button type="button" class="btn btn--ghost btn--sm" id="ob_testsim" hidden>Simulate the forwarded call (demo mode)</button>' : '') + '</div><div id="msg_forward_calls" aria-live="polite">' +
            (data.test_call_at ? S.msgHtml('Call received ' + when(data.test_call_at, d) + ' through your business line. Forwarding works.', 'ok') : forwardStateHtml(it, data, d)) + '</div>' : '');
      }
      case 'calendar': {
        // Google Calendar (OAuth) or Apple Calendar (iCloud: the form in apple-calendar.js). A provider saved before 2026-11-29
        // that is no longer offered reads as "nothing chosen yet".
        // Apple Calendar kill switch (brand.json apple_calendar.enabled; absent or anything but true = off): with it off the
        // step offers Google Calendar or messages only, and a saved "apple" reads as nothing chosen.
        const provs = appleOn() ? ['google', 'apple'] : ['google'];
        const prov = provs.indexOf(data.provider) !== -1 ? data.provider : '';
        const g = data.provider === 'google' && data.connected_at;
        return '<p>Your receptionist books into your calendar: <b>' + (appleOn() ? 'Google Calendar or Apple Calendar (iCloud)' : 'Google Calendar') + '</b>.</p>' +
          '<fieldset class="field"><legend class="label">Your calendar</legend><div class="choices choices--compact" role="radiogroup" aria-label="Your calendar">' +
          provs.concat(['none']).map(v => '<label class="choice"><input type="radio" name="ob_prov" value="' + v + '"' + ((v === 'none' ? data.booking_mode === 'messages_only' && !prov : prov === v) ? ' checked' : '') + '><span class="choice__t">' + (v === 'google' ? 'Google Calendar' : v === 'apple' ? 'Apple Calendar (iCloud)' : 'No calendar: take messages only') + '</span></label>').join('') + '</div></fieldset>' +
          '<div id="ob_cal_none"' + (data.booking_mode === 'messages_only' && !prov ? '' : ' hidden') + '><p>Your receptionist won’t offer times or ' + genWord(d, 'no_book', 'book visits') + '. It takes every caller’s name, number and what they need, and emails it to you. You can connect a calendar later.</p>' +
          (data.booking_mode === 'messages_only' && it.status === 'done' ? S.msgHtml('Messages only: nothing is booked.', 'ok') : '') +
          '<div id="msg_calnone" aria-live="polite"></div><div class="btn-row"><button type="button" class="btn btn--primary btn--sm" id="ob_calnone" data-item="' + esc(it.id) + '">Use messages only</button></div></div>' +
          '<div id="ob_cal_google"' + (prov === 'google' ? '' : ' hidden') + '>' + (g ? S.msgHtml('Connected — Google Calendar, ' + S.fmtDate(data.connected_at) + '.', 'ok') : '') +
          (d.tenant ? '<p>You’ll sign in with Google and allow access to calendar events only. We never see your password.</p><div class="btn-row"><button type="button" class="btn btn--primary btn--sm" id="ob_google">' + (g ? 'Reconnect Google Calendar' : 'Connect Google Calendar') + '</button></div><div id="msg_google" aria-live="polite"></div>'
            : '<p class="muted">This button turns on once we’ve set up your receptionist — we’ll email you.</p>') + '</div>' +
          (appleOn() ? '<div id="ob_cal_apple"' + (prov === 'apple' ? '' : ' hidden') + '></div>' : '');   // filled by window.AppleCalendar.mount (bindOnboarding)
      }
      case 'hours': {
        const tzv = data.timezone || (cfg.business || {}).timezone || prof.timezone || '';
        const opts = (Q.US_TZ || []).slice(); if (tzv && !opts.some(o => o.v === tzv)) opts.unshift({ v: tzv, l: tzv.replace(/_/g, ' ') });
        return '<p>When is someone usually there to answer, and what should happen after hours?</p>' +
          '<div class="field"><label for="ob_tz">Time zone</label><select class="select" id="ob_tz"><option value="">Choose…</option>' + opts.map(o => '<option value="' + esc(o.v) + '"' + (o.v === tzv ? ' selected' : '') + '>' + esc(o.l) + '</option>').join('') + '</select></div>' +
          hoursEditor('obh', data.hours || cfg.hours) + afterHoursEditor('obah', (data.after_hours || cfg.after_hours || {}).mode, d) + saveBtn(it);
      }
      case 'faq': {
        const re = isRE(d);
        return '<p>What do callers ask most? Your receptionist answers only from this list and hands anything else to you.</p>' +
          '<div class="field"><label for="ob_services">Services you book</label><span class="hint" id="ob_servicesH">' + esc(genWord(d, 'services_hint', 'Separated by commas, e.g. AC repair, Furnace repair, Maintenance.')) + '</span>' +
          '<input class="input" id="ob_services" aria-describedby="ob_servicesH" value="' + esc((data.services || (cfg.booking || {}).job_types || []).join(', ')) + '"></div>' +
          (nicheOf(d) === 'general' ? meetingField(d, data) : '') +
          '<div class="field" id="ob_areaBox"' + (needsArea(d, data) ? '' : ' hidden') + '><label for="ob_area">' + esc(re ? 'Areas you cover' : genWord(d, 'area_label', 'Where you work')) + '</label><span class="hint" id="ob_areaH">' +
            esc(genWord(d, 'area_hint', 'ZIP codes, cities, counties or neighborhoods, separated by commas. Callers from outside get a polite “we don’t cover that area”.')) + '</span>' +
          '<input class="input" id="ob_area" aria-describedby="ob_areaH" maxlength="500" value="' + esc(data.service_area || '') + '"></div>' +
          (re ? '<fieldset class="field"><legend class="label">Which leads call you?</legend><span class="hint">Pick all that apply.</span>' + choices('ob_relead', RE_LEAD_TYPES, data.re_lead_types, true) + '</fieldset>' +
            '<fieldset class="field"><legend class="label">What should every caller be asked?</legend><span class="hint">Pick all that apply. You get the answers with each lead.</span>' + choices('ob_requal', RE_QUALIFY, data.re_qualify, true) + '</fieldset>'
          : '<fieldset class="field"><legend class="label">Should the receptionist mention prices?</legend>' + choices('ob_price', PRICE_ON_PHONE, data.price_on_phone) + '</fieldset>' +
            '<div class="field" id="ob_pricesBox"' + (data.price_on_phone === 'fixed' ? '' : ' hidden') + '><label for="ob_prices">Fixed prices it may say</label><span class="hint" id="ob_pricesH">' + esc(genWord(d, 'prices_hint', 'One per line, e.g. “Service call: your price”. Anything not listed is handed to you.')) + '</span>' +
            '<textarea class="textarea short" id="ob_prices" aria-describedby="ob_pricesH" maxlength="2000">' + esc((data.fixed_prices || []).join('\n')) + '</textarea></div>') +
          '<h3 class="h-sub">Frequently asked questions <span class="muted small">(optional)</span></h3>' + faqEditor('obf', data.faq || cfg.faq) + saveBtn(it);
      }
      case 'alerts': {
        const em = data.emergency || cfg.emergency || {};
        const oc = data.on_call_number !== undefined ? data.on_call_number : ((cfg.handoff || {}).number || em.dial || '');
        return '<p>' + esc(genWord(d, 'alerts_lead', 'Who hears about every new lead and booking right away, and who we call for urgent jobs.')) + '</p>' + notifyEditor('obn', data.notify || cfg.notify) +
          onCallEditor('oboc', oc, d) +
          '<div class="field"><label for="ob_kw">' + esc(genWord(d, 'kw_label', 'Emergency words')) + '</label><span class="hint" id="ob_kwH">' +
            esc(genWord(d, 'kw_hint', 'Separated by commas, e.g. gas smell, carbon monoxide, flooding, no heat. If a caller says one, you’re alerted right away (and anyone in danger is told to call 911 first).')) + '</span>' +
          '<textarea class="textarea short" id="ob_kw" aria-describedby="ob_kwH">' + esc((em.keywords || []).join(', ')) + '</textarea></div>' + saveBtn(it);
      }
      case 'tools':
        return '<p>Optional. If you use other tools (a CRM, a spreadsheet), we can send each new lead and booking to them through Zapier (an app that connects apps). Don’t use Zapier? Skip this step.</p>' +
          '<div class="field"><label for="ob_zap">Zapier webhook URL</label><span class="hint" id="ob_zapH">From “Webhooks by Zapier → Catch Hook”. Starts with https://</span>' +
          '<input class="input" id="ob_zap" inputmode="url" aria-describedby="ob_zapH" value="' + esc(data.zapier_webhook_url || '') + '"></div>' +
          (data.skipped ? S.msgHtml('Skipped. You can add a webhook later here or with a Request.', 'info') : '') +
          '<div id="msg_tools" aria-live="polite"></div><div class="btn-row"><button type="button" class="btn btn--primary btn--sm" data-save="tools">Save webhook</button>' +
          '<button type="button" class="btn btn--ghost btn--sm" id="ob_skip" data-item="' + esc(it.id) + '">Skip — I don’t use other tools</button></div>';
      case 'sms':
        return '<p>Phone carriers require every business that texts to register (called A2P 10DLC). We file it for you once US carrier registration for business texting opens. Until it is approved, calls are answered and alerts come by email.</p>' +
          '<div class="pgrid"><div class="field"><label for="ob_legal">Legal business name <span class="req">required</span></label><input class="input" id="ob_legal" maxlength="200" value="' + esc(data.legal_name || '') + '"></div>' +
          '<div class="field half"><label for="ob_ein">EIN <span class="req">required</span></label><input class="input" id="ob_ein" inputmode="numeric" placeholder="12-3456789" maxlength="10" value="' + esc(data.ein || '') + '"></div>' +
          '<div class="field half"><label for="ob_web">Website (optional)</label><input class="input" id="ob_web" inputmode="url" maxlength="200" value="' + esc(data.website || '') + '"></div>' +
          '<div class="field"><label for="ob_addr">Business address <span class="req">required</span></label><input class="input" id="ob_addr" autocomplete="street-address" maxlength="300" value="' + esc(data.address || '') + '"></div></div>' +
          '<label class="check consent"><input type="checkbox" id="ob_consent"' + (data.consent ? ' checked' : '') + '> <span>' + esc(SMS_CONSENT) + '</span></label>' + saveBtn(it) + goLiveHtml(it, d);
      case 'web_content':
        return '<p>Tell us what your website should say and show. Rough is fine — you review every page before it goes live. Photos and your logo: attach them below, or paste a link (Google Drive, Dropbox).</p>' +
          '<div class="field"><label for="ob_about">About your business</label><textarea class="textarea" id="ob_about" maxlength="4000">' + esc(data.about || '') + '</textarea></div>' +
          '<div class="pgrid"><div class="field"><label for="ob_whours">Business hours to show</label><input class="input" id="ob_whours" maxlength="200" placeholder="e.g. Mon–Fri 7am–6pm, Sat 8am–noon, 24/7 emergencies" value="' + esc(data.web_hours || '') + '"></div>' +
          '<div class="field"><label for="ob_waddr">Address to show</label><span class="hint" id="ob_waddrH">Leave empty if you only list your service area.</span><input class="input" id="ob_waddr" aria-describedby="ob_waddrH" maxlength="300" placeholder="Street, city, state, ZIP" value="' + esc(data.web_address || '') + '"></div></div>' +
          '<div class="field"><label for="ob_domain">Domain you already own (optional)</label><input class="input" id="ob_domain" maxlength="200" value="' + esc(data.domain || '') + '"></div>' +
          '<fieldset class="field"><legend class="label">Do you have a Google Business Profile?</legend>' + choices('ob_gbp', YES_NO_UNSURE, data.gbp) + '</fieldset>' +
          '<fieldset class="field"><legend class="label">Tone of voice</legend>' + choices('ob_tone', WEB_TONE, data.web_tone) + '</fieldset>' +
          '<div class="field"><label for="ob_colors">Brand colors (optional)</label><input class="input" id="ob_colors" maxlength="200" placeholder="e.g. navy and orange, or “match my logo”" value="' + esc(data.web_colors || '') + '"></div>' +
          '<div class="field"><label for="ob_reviews">Paste 2–3 customer reviews (optional)</label><span class="hint" id="ob_reviewsH">First name and town with each one is perfect.</span><textarea class="textarea" id="ob_reviews" aria-describedby="ob_reviewsH" maxlength="4000">' + esc(data.web_reviews || '') + '</textarea></div>' +
          '<fieldset class="field"><legend class="label">What can you send us?</legend><span class="hint">Pick all that apply.</span>' + choices('ob_have', CONTENT_HAVE, data.content_have, true) + '</fieldset>' +
          '<div class="field"><label for="ob_assets">Link to photos / logo (optional)</label><input class="input" id="ob_assets" inputmode="url" maxlength="500" value="' + esc(data.assets_link || '') + '"></div>' +
          '<div class="field"><label for="ob_wfiles">Attach files (optional, up to 5)</label><span class="hint" id="ob_wfilesH">Logo, photos, a price list. They arrive as a Request with files, so we can reply to you about them.' + (data.files_request_at ? ' Files sent ' + S.fmtDate(data.files_request_at) + '.' : '') + '</span>' +
          '<input class="input" type="file" id="ob_wfiles" aria-describedby="ob_wfilesH" multiple accept=".' + EXT.join(',.') + '"></div>' + saveBtn(it) + goLiveHtml(it, d);
      default:
        return saveBtn(it, 'Mark as done');
    }
  }
  // the test call arrived, but not (provably) through the business line
  function forwardStateHtml(it, data, d) {
    if (it.status === 'done') return '';
    if (data.test_mismatch_from && (!data.test_unverified_at || data.test_mismatch_at >= data.test_unverified_at)) {
      return S.msgHtml('A call reached your receptionist forwarded from ' + fmtPhone(data.test_mismatch_from) + ', not from your business number ' +
        fmtPhone(((d.tenant || {}).config || {}).business ? d.tenant.config.business.main_phone : '') + '. If that is your business line, save it as your business number above and test again.', 'err');
    }
    if (data.test_unverified_at) {
      if (data.test_direct) return S.msgHtml('That call came straight from your business phone to the receptionist’s number, so it doesn’t test forwarding. From another phone, call your business number and let it ring out.', 'err');
      return S.msgHtml('A call reached your receptionist, but your phone company didn’t tell us which line forwarded it. Did you call your business number (not the receptionist’s number) and let it ring out?', 'info') +
        '<div class="btn-row"><button type="button" class="btn btn--primary btn--sm" id="ob_fwdconfirm" data-item="' + esc(it.id) + '">Yes, I called my business number</button></div>';
    }
    return '';
  }
  // <option>s grouped by CARRIERS[i][3] (optgroup label) in first-seen order; ungrouped entries stand alone
  function carrierOptions(car) {
    const opt = c => '<option value="' + c[0] + '"' + (c[0] === car ? ' selected' : '') + '>' + esc(c[1]) + '</option>';
    const groups = [...new Set(CARRIERS.map(c => c[3]).filter(Boolean))];
    return groups.map(g => '<optgroup label="' + esc(g) + '">' + CARRIERS.filter(c => c[3] === g).map(opt).join('') + '</optgroup>').join('') + CARRIERS.filter(c => !c[3]).map(opt).join('');
  }
  function carrierHow(car, num) {
    const c = CARRIERS.find(x => x[0] === car); if (!c) return '';
    const digits = (num || '').replace(/^\+1/, '').replace(/\D/g, '');
    const fill = s => s.replace(/\{n\}/g, digits ? esc(digits) : 'your-forwarding-number').replace(/\{N\}/g, digits ? '1' + esc(digits) : 'your-forwarding-number').replace(/\{fmt\}/g, num ? esc(fmtPhone(num)) : 'your forwarding number');
    return '<ol class="how">' + c[2].map(s => '<li>' + fill(s) + '</li>').join('') + '</ol><p class="muted small">Codes and menu names can differ by plan and app version; your provider’s support page has the final word.</p>';
  }

  // save handlers per step -> {status, data, settings?} or {errs}
  function collect(key, d) {
    switch (key) {
      case 'hours': {
        const h = readHours('obh'); const tzv = S.$('#ob_tz').value; const ah = readAfterHours('obah');
        const errs = h.errs.concat(ah.errs); if (!tzv) errs.unshift('Pick your time zone.');
        return errs.length ? { errs } : { data: { hours: h.hours, timezone: tzv, after_hours: ah.after_hours }, settings: { hours: h.hours, after_hours: ah.after_hours } };
      }
      case 'faq': {
        const services = list(S.$('#ob_services').value);
        const f = readFaq('obf');
        const errs = (services.length ? schemaErrs(services, '#/$defs/Booking/properties/job_types', 'Services') : ['Add at least one service you book.']).concat(f.errs);
        // questions and answers are optional (2026-12-04, the short setup, setup_rules.ts LATER_TOPICS): the step is done with
        // the services alone, as in the setup chat; go-live never needed one (try_go_live, runtime/app/golive.py faq_answer)
        if (errs.length) return { errs };
        const data = { services, faq: f.faq, service_area: S.$('#ob_area').value.trim() || null };
        // the meeting type goes along only when the owner changed it here: an untouched form never sends a value it may have
        // loaded before an admin's edit (the kind of business and the 911 mode are not sent at all)
        const meet = S.$('#ob_meetBox'), chosen = picked('ob_meet')[0];
        if (meet && chosen && chosen !== meet.dataset.initial) data.location_mode = chosen;
        // the appointment length and the number at the same time: only when shown and changed here
        const appt = S.$('#ob_apptBox');
        if (appt && !appt.hidden) [['#ob_slot', 'slot_minutes'], ['#ob_par', 'max_parallel']].forEach(([sel, k]) => {
          const el = S.$(sel); if (el && el.value !== el.dataset.initial) data[k] = Number(el.value); });
        if (isRE(d)) { data.re_lead_types = picked('ob_relead'); data.re_qualify = picked('ob_requal'); }
        else {
          data.price_on_phone = picked('ob_price')[0] || null;
          data.fixed_prices = data.price_on_phone === 'fixed' ? S.$('#ob_prices').value.split('\n').map(x => x.trim()).filter(Boolean) : [];
          if (data.price_on_phone === 'fixed' && window.OnboardingConfig) {   // same reader as the server (private.parse_price_lines)
            const bad = data.fixed_prices.filter(l => !window.OnboardingConfig.parsePrices([l]).length);
            const ex = genWord(d, 'prices_example', '“Service call: $89”');
            if (!data.fixed_prices.length) return { errs: ['Add at least one price, like ' + ex + ', or choose “No”.'] };
            if (bad.length) return { errs: bad.map(l => 'Fixed prices: “' + l + '” needs a name and a price, like ' + ex + '.') };
          }
        }
        return { data, settings: { faq: f.faq } };
      }
      case 'alerts': {
        const n = readNotify('obn'), oc = readOnCall('oboc', d);
        const keywords = list(S.$('#ob_kw').value);
        const errs = n.errs.concat(oc.errs);
        // a general account may have no urgent words (tenant schema and onboarding_patch accept []); the trades keep at least one
        if (!keywords.length && nicheOf(d) !== 'general') errs.push('Add at least one emergency word.');
        if (errs.length) return { errs };
        const emergency = { keywords, dial: oc.number };
        const e2 = schemaErrs(emergency, '#/$defs/Emergency', 'Emergency');
        return e2.length ? { errs: e2 } : { data: { notify: n.notify, on_call_number: oc.number, emergency }, settings: { notify: n.notify, on_call_number: oc.number } };
      }
      case 'tools': {
        const zap = S.$('#ob_zap').value.trim();
        if (!zap) return { errs: ['Paste your Zapier webhook URL, or press “Skip”.'] };
        const errs = schemaErrs(zap, '#/$defs/Zapier/properties/webhook_url/anyOf/0', 'Zapier webhook URL');
        return errs.length ? { errs } : { data: { zapier_webhook_url: zap, skipped: false } };
      }
      case 'sms': {
        const legal = S.$('#ob_legal').value.trim(), ein = S.$('#ob_ein').value.trim(), addr = S.$('#ob_addr').value.trim(), web = S.$('#ob_web').value.trim();
        const errs = [];
        if (!legal) errs.push('Legal business name is required.');
        if (!EIN_RX.test(ein)) errs.push('EIN has 9 digits, like 12-3456789.');
        if (addr.length < 8) errs.push('Business address is required.');
        if (web && !/^(https?:\/\/)?[^\s.]+\.[^\s]{2,}$/i.test(web)) errs.push('Website doesn’t look right.');
        if (!S.$('#ob_consent').checked) errs.push('Please confirm the texting rules (checkbox).');
        return errs.length ? { errs } : { data: { legal_name: legal, ein, address: addr, website: web || null, consent: true, consent_text: SMS_CONSENT, consent_at: new Date().toISOString() } };
      }
      case 'web_content': {
        const about = S.$('#ob_about').value.trim(), assets = S.$('#ob_assets').value.trim();
        if (about.length < 20) return { errs: ['Tell us a little more about your business (a few sentences).'] };
        if (assets && !/^https:\/\//.test(assets)) return { errs: ['The photos link should start with https://'] };
        const txt = id => S.$(id).value.trim() || null;
        return { data: { about, domain: txt('#ob_domain'), assets_link: assets || null, web_hours: txt('#ob_whours'), web_address: txt('#ob_waddr'), gbp: picked('ob_gbp')[0] || null,
          web_tone: picked('ob_tone')[0] || null, web_colors: txt('#ob_colors'), web_reviews: txt('#ob_reviews'), content_have: picked('ob_have') } };
      }
      default: return { data: {} };
    }
  }

  async function saveStep(d, key, api) {
    const it = d.ob.find(o => o.key === key); if (!it) return;
    const r = collect(key, d);
    if (r.errs) { errBox('msg_' + key, r.errs); const first = S.$('#msg_' + key + ' [role=alert]'); if (first) first.scrollIntoView({ block: 'nearest' }); return; }
    if (JSON.stringify(Object.assign({}, it.data, r.data)).length >= 19000) { errBox('msg_' + key, ['This is too long to save. Please shorten some answers.']); return; }
    const btn = S.$('[data-save="' + key + '"]'); if (btn) btn.disabled = true;
    try {
      // whitelisted receptionist settings go to the live config too (only once a tenant exists)
      if (r.settings && d.tenant && !isPlan(d)) await B.updateTenantSettings(d.tenant.id, r.settings);   // plan clients: the server merges the step
      const wf = key === 'web_content' ? S.$('#ob_wfiles') : null;
      if (wf && wf.files && wf.files.length) {
        const req = await B.createRequest({ title: 'Website content files', body: 'Files for my website, sent from the Website content step.' });
        const errs = await uploadFiles(req.id, wf.files);
        if (errs.length) { errBox('msg_' + key, ['Some files weren’t attached: ' + errs.join(' ')]); if (btn) btn.disabled = false; return; }
        r.data.files_request_at = new Date().toISOString();
      }
      await B.updateOnboarding(it.id, r.status || 'done', Object.assign({ saved_at: new Date().toISOString() }, r.data));
      S.toast('Saved');
      if (r.saved) { state.open = key; state.savedNote = { key, text: r.saved }; await api.refresh('onboarding', ['#ob-' + key + ' > summary']); return; }
      const next = d.ob.slice().sort((a, b) => a.sort - b.sort).find(o => o.status !== 'done' && o.key !== key);
      state.open = next ? next.key : key;
      await api.refresh('onboarding', ['#ob-' + state.open + ' > summary']);
    } catch (e) { if (btn) btn.disabled = false; errBox('msg_' + key, [settingsErr(e)]); }
  }
  function settingsErr(e) {
    const m = (e && [e.code, e.message].filter(Boolean).join(' ')) || '';
    if (/field_not_allowed/.test(m)) return 'That setting can’t be changed here. Send us a Request instead.';
    if (/not_your/.test(m)) return 'You can only change your own settings.';
    const inv = /invalid_setting:([\w.\[\]]+)/.exec(m);
    if (inv) {
      const p = inv[1], n = /\[(\d+)\]/.exec(p), num = n ? ' #' + (+n[1] + 1) : '';
      const what = /^faq/.test(p) ? 'FAQ' + num + (/\.a$/.test(p) ? ' answer (max 600 characters)' : /\.q$/.test(p) ? ' question (max 300 characters)' : ' (up to 25 questions)')
        : /^hours/.test(p) ? 'Hours for ' + (p.split('.')[1] || 'a day') + ' (opening must be before closing, HH:MM)'
        : /^notify\.sms/.test(p) ? 'Text-alert number' + num + ' (a US mobile number, up to 5)'
        : /^notify\.email/.test(p) ? 'Alert email' + num + ' (up to 5)'
        : /^notify\.daily/.test(p) ? 'Daily summary time' : /^notify/.test(p) ? 'Alerts (add at least one mobile number or email)'
        : /^booking\.slot_minutes/.test(p) ? 'Appointment length (15 to 240 minutes)' : /^booking\.max_parallel/.test(p) ? 'Appointments at the same time (1 to 20)'
        : /^after_hours/.test(p) ? 'After-hours choice' : /^on_call/.test(p) ? 'On-call number (a US phone number)' : p;
      return what + ' wasn’t accepted. Please check it and save again.';
    }
    if (/data_too_large/.test(m)) return 'This is too long to save. Please shorten some answers.';
    if (/calendar_not_connected/.test(m)) return 'Connect your calendar account first (the button below), or choose “No calendar: take messages only”.';
    if (/called_directly/.test(m)) return 'That call came straight from your business phone, so it doesn’t test forwarding. Call your business number from another phone.';
    if (/no_test_call/.test(m)) return 'We haven’t seen a test call yet. Press “Test call” and call your business number.';
    const inv2 = /invalid_setting:(business\.timezone|booking\.job_types|emergency\.keywords|booking\.booking_link|booking\.provider|zapier\.webhook_url|business\.main_phone)/.exec(m);
    if (inv2) return ({ 'business.timezone': 'Time zone wasn’t accepted. Pick one from the list.', 'booking.job_types': 'Services weren’t accepted (1 to 30 services, each up to 80 characters).',
      'emergency.keywords': 'Emergency words weren’t accepted (up to 40 words, each up to 60 characters).', 'booking.booking_link': 'That booking link wasn’t accepted.',
      'booking.provider': appleOn() ? 'Choose Google Calendar or Apple Calendar.' : 'Choose Google Calendar, or take messages only.', 'zapier.webhook_url': 'The Zapier webhook URL must start with https://',
      'business.main_phone': 'Your business number should be a US phone number, like (713) 555-0100.' })[inv2[1]];
    if (/go_live_not_ready/.test(m)) return 'Go-live opens once every step is done and your receptionist is ready to test.';
    if (/no_forwarding_number/.test(m)) return 'Your forwarding number isn’t ready yet. We’ll email you when it is.';
    return S.errText(e);
  }

  function bindOnboarding(d, api) {
    S.$$('.obstep').forEach(det => det.addEventListener('toggle', () => { if (det.open) state.open = det.dataset.key; }));
    S.$$('[data-save]').forEach(b => b.addEventListener('click', () => saveStep(d, b.dataset.save, api)));
    if (S.$('#obh_mon_on')) bindHours('obh');
    if (S.$('#obf_faq')) bindFaq('obf');
    S.$$('input[name=ob_price]').forEach(r => r.addEventListener('change', () => { S.$('#ob_pricesBox').hidden = picked('ob_price')[0] !== 'fixed'; }));
    // the area field follows the meeting type picked (only "At the customer's address" asks callers where they are)
    S.$$('input[name=ob_meet]').forEach(r => r.addEventListener('change', () => {
      const box = S.$('#ob_areaBox'); if (box) box.hidden = !needsArea(d, { service_area: S.$('#ob_area').value }, picked('ob_meet')[0]);
      const appt = S.$('#ob_apptBox'); if (appt) appt.hidden = EXACT_MEETING.indexOf(picked('ob_meet')[0]) === -1;
    }));
    if (S.$('#obn_sms')) bindNotify('obn');
    S.$$('input[name=ob_prov]').forEach(r => r.addEventListener('change', () => {
      const v = (S.$('input[name=ob_prov]:checked') || {}).value;
      if (S.$('#ob_cal_apple')) S.$('#ob_cal_apple').hidden = v !== 'apple';
      S.$('#ob_cal_google').hidden = v !== 'google';
      if (S.$('#ob_cal_none')) S.$('#ob_cal_none').hidden = v !== 'none';
    }));
    const cn = S.$('#ob_calnone');
    if (cn) cn.addEventListener('click', async () => {
      cn.disabled = true;
      try { await B.updateOnboarding(cn.dataset.item, 'done', { booking_mode: 'messages_only', provider: null, saved_at: new Date().toISOString() }); S.toast('Saved'); state.open = null; await api.refresh('onboarding', ['#ob-calendar > summary']); }
      catch (e) { cn.disabled = false; errBox('msg_calnone', [settingsErr(e)]); }
    });
    const bz = S.$('#ob_bizsave');
    if (bz) bz.addEventListener('click', async () => {
      const it = d.ob.find(o => o.key === 'forward_calls'), n = toE164(S.$('#ob_bizphone').value);
      if (!n || /^invalid:/.test(n) || !/^\+1[2-9]\d{9}$/.test(n)) { errBox('msg_bizphone', ['Your business number should be a US phone number, like (713) 555-0100.']); return; }
      bz.disabled = true;
      try { await B.updateOnboarding(it.id, null, { business_phone: n }); S.toast('Saved'); state.open = 'forward_calls'; await api.refresh('onboarding', ['#ob_bizphone']); }
      catch (e) { bz.disabled = false; errBox('msg_bizphone', [settingsErr(e)]); }
    });
    const fc = S.$('#ob_fwdconfirm');
    if (fc) fc.addEventListener('click', async () => {
      fc.disabled = true;
      try { await B.confirmForwardingTest(fc.dataset.item); S.toast('Forwarding confirmed'); state.open = null; await api.refresh('onboarding', ['#ob-forward_calls > summary']); }
      catch (e) { fc.disabled = false; errBox('msg_forward_calls', [settingsErr(e)]); }
    });
    bindPlanActions(d, api, 'onboarding');
    if (state.savedNote && S.$('#msg_' + state.savedNote.key)) { okBox('msg_' + state.savedNote.key, state.savedNote.text); state.savedNote = null; }
    const gb = S.$('#ob_google');
    if (gb) gb.addEventListener('click', async () => {
      gb.disabled = true;
      try { const r = await B.calendarConnectUrl(d.tenant.id, 'google'); location.assign(r.url); }
      catch (e) { gb.disabled = false; errBox('msg_google', [/not configured|503/.test(String(e && e.message)) ? 'Google Calendar connection isn’t available yet. You can choose “No calendar: take messages only” for now, or use “Need help”.' : settingsErr(e)]); }
    });
    // Apple Calendar (iCloud): the form posts its two fields to Backend.appleCalendar and marks the step done itself
    const ac = S.$('#ob_cal_apple'), calItem = d.ob.find(o => o.key === 'calendar');
    if (ac && calItem && window.AppleCalendar) {
      window.AppleCalendar.mount(ac, { backend: B, tenantId: d.tenant ? d.tenant.id : '', item: calItem, book: genWord(d, 'book', 'book visits'),
        onChange: async kind => {
          state.calendarReturn = kind === 'connected' ? { text: 'Apple Calendar connected. Thank you!', kind: 'ok' }
            : { text: 'Apple Calendar disconnected. We deleted your saved Apple sign-in. Your receptionist takes messages until you connect a calendar again.', kind: 'info' };
          S.toast(kind === 'connected' ? 'Apple Calendar connected' : 'Apple Calendar disconnected'); state.open = 'calendar';
          await api.refresh('onboarding', ['#ob-calendar > summary']);
        } });
    }
    const car = S.$('#ob_car');
    if (car) car.addEventListener('change', async () => {
      S.$('#ob_carhow').innerHTML = carrierHow(car.value, d.tenant && d.tenant.twilio_number);
      const it = d.ob.find(o => o.key === 'forward_calls');
      try { await B.updateOnboarding(it.id, null, { carrier: car.value || null }); } catch (e) { /* carrier choice is a convenience */ }
    });
    const tb = S.$('#ob_test');
    if (tb) tb.addEventListener('click', async () => {
      const it = d.ob.find(o => o.key === 'forward_calls');
      tb.disabled = true;
      try {
        const r = await B.startForwardingTest(it.id);
        S.$('#msg_forward_calls').innerHTML = S.msgHtml('Test started. Call your business number now from another phone and don’t answer. Waiting for the call to reach ' + fmtPhone(r.number) + '…', 'info');
        const sim = S.$('#ob_testsim'); if (sim) sim.hidden = false;
        pollTest(d, it.id, api);
      } catch (e) { tb.disabled = false; errBox('msg_forward_calls', [settingsErr(e)]); }
    });
    const sim = S.$('#ob_testsim');
    if (sim) sim.addEventListener('click', () => { try { window.StartMock.admin.simulateCall(d.tenant.id); } catch (e) { /* demo only */ } });
    const gl = S.$('#ob_golive');
    if (gl) gl.addEventListener('click', async () => {
      const it = d.ob.find(o => o.id === gl.dataset.item);
      gl.disabled = true;
      try { await B.updateOnboarding(it.id, null, { go_live_requested_at: new Date().toISOString() }); S.toast('Go-live requested'); state.open = it.key; await api.refresh('onboarding', ['#ob-' + it.key + ' > summary']); }
      catch (e) { gl.disabled = false; errBox('msg_golive', [settingsErr(e)]); }
    });
    const sk = S.$('#ob_skip');
    if (sk) sk.addEventListener('click', async () => {
      sk.disabled = true;
      try { await B.updateOnboarding(sk.dataset.item, 'done', { skipped: true, zapier_webhook_url: null }); S.toast('Step skipped'); state.open = null; await api.refresh('onboarding', ['#ob-tools > summary']); }
      catch (e) { sk.disabled = false; errBox('msg_tools', [settingsErr(e)]); }
    });
    bindHelp(d, it => { state.open = it.key; return api.refresh('onboarding', ['#ob-' + it.key + ' > summary']); });
    if (state.calendarReturn) { const r = state.calendarReturn; state.calendarReturn = null; S.$('#calReturn').innerHTML = S.msgHtml(r.text, r.kind); }
    const last = lastItem(d);
    if (last) mountFinalPay(d, document, () => { state.open = last.key; api.refresh('onboarding', ['#ob-' + last.key + ' > summary']); });
  }
  // "Need help with this step?" (helpBox): the request goes to our team as the item's need_help status; `after(it)` redraws
  function bindHelp(d, after) {
    S.$$('[data-help]').forEach(b => b.addEventListener('click', async () => {
      const it = d.ob.find(o => o.id === b.dataset.help); const ta = S.$('#help_' + it.key);
      const text = ta.value.trim();
      if (text.length < 5) { errBox('helpMsg_' + it.key, ['Please write a few words about what you need.']); ta.focus(); return; }
      b.disabled = true;
      try { await B.updateOnboarding(it.id, 'need_help', { help_message: text, help_at: new Date().toISOString() }); S.toast('Sent — we’ll reply in writing'); await after(it); }
      catch (e) { b.disabled = false; errBox('helpMsg_' + it.key, [settingsErr(e)]); }
    }));
  }
  function pollTest(d, itemId, api) {
    clearInterval(state.testPoll);
    const until = Date.now() + 30 * 60000;
    state.testPoll = setInterval(async () => {
      if (Date.now() > until || !S.$('#ob_test')) { clearInterval(state.testPoll); return; }
      try {
        const ob = await B.listOnboarding(); const it = ob.find(o => o.id === itemId);
        if (it && it.status === 'done') { clearInterval(state.testPoll); S.toast('Test call received'); state.open = 'forward_calls'; await api.refresh('onboarding', ['#ob-forward_calls > summary']); }
        else if (it && ((it.data || {}).test_unverified_at || (it.data || {}).test_mismatch_at)) { clearInterval(state.testPoll); state.open = 'forward_calls'; await api.refresh('onboarding', ['#ob-forward_calls > summary']); }
      } catch (e) { /* keep polling */ }
    }, B.mode === 'mock' ? 700 : 5000);
  }
  // return from the runtime's OAuth callback: /start/?calendar=google&result=connected|cancelled|error
  async function handleCalendarReturn(d) {
    const p = new URLSearchParams(location.search);
    const prov = p.get('calendar'), res = p.get('result');
    if (!prov || !res) return false;
    history.replaceState(null, '', '/start/#onboarding');
    const it = d.ob.find(o => o.key === 'calendar');
    if (res === 'connected' && it && prov === 'google') {
      const at = new Date().toISOString();
      try { await B.updateOnboarding(it.id, 'done', { provider: prov, connected_at: at, booking_mode: null }); } catch (e) { /* shown below */ }
      state.calendarReturn = { text: 'Google Calendar connected. Thank you!', kind: 'ok' };
    } else state.calendarReturn = { text: res === 'cancelled' ? 'Calendar connection was cancelled. You can try again any time.' : 'The calendar didn’t connect. Please try again or use “Need help”.', kind: res === 'cancelled' ? 'info' : 'err' };
    state.open = 'calendar';
    return true;
  }

  // ------------------------------------------------------------ My receptionist
  function receptionistHtml(d) {
    const t = d.tenant, cfg = t.config || {};
    const paused = !!cfg.paused || t.status === 'paused';
    const st = t.status === 'live' ? (paused ? 'Paused' : 'Live') : t.status === 'paused' ? 'Paused' : 'Testing';
    const calls = d.calls.map(c => '<li class="call"><div class="call__h">' + pill(c.outcome || 'message', (c.outcome === 'emergency' ? genWord(d, 'emergency', OUTCOME.emergency) : OUTCOME[c.outcome]) || 'Call') +
      '<b class="mono">' + esc(fmtPhone(c.from_e164) || 'Unknown number') + '</b><span class="muted small">' + esc(when(c.started_at, d)) + (c.duration_s != null ? ' · ' + Math.max(1, Math.round(c.duration_s / 60)) + ' min' : '') + '</span></div>' +
      (c.summary ? '<p class="call__s">' + esc(c.summary) + '</p>' : '') +
      (c.transcript && c.transcript.length ? '<details class="tx"><summary>Transcript</summary><div class="tx__b">' + c.transcript.map(m =>
        '<div class="bubble ' + (m.who === 'customer' ? 'bubble--in' : 'bubble--out') + '"><span class="sr-only">' + (m.who === 'customer' ? 'Caller: ' : 'Receptionist: ') + '</span>' + esc(m.text) + '</div>').join('') + '</div></details>' : '') + '</li>').join('');
    const threads = {};
    d.sms.forEach(m => { (threads[m.contact_e164] = threads[m.contact_e164] || []).push(m); });
    const sms = Object.keys(threads).map(k => {
      const ms = threads[k].slice().sort((a, b) => a.created_at.localeCompare(b.created_at)), last = ms[ms.length - 1];
      return '<li><details class="tx"><summary><b class="mono">' + esc(fmtPhone(k)) + '</b> <span class="muted small">' + esc(when(last.created_at, d)) + ' · ' + ms.length + ' message' + (ms.length === 1 ? '' : 's') + '</span></summary><div class="tx__b">' +
        ms.map(m => '<div class="bubble ' + (m.direction === 'inbound' ? 'bubble--in' : 'bubble--out') + '"><span class="sr-only">' + (m.direction === 'inbound' ? 'Customer: ' : 'Receptionist: ') + '</span>' + esc(m.body) + '</div>').join('') + '</div></details></li>';
    }).join('');
    const bookings = d.bookings.map(b => '<li class="bk"><div><b>' + esc(b.job_type || genWord(d, 'job', 'Job')) + '</b> · ' + esc(b.customer_name || '') + '</div><div class="muted small">' + esc(when(b.start_at, d)) +
      (b.address ? ' · ' + esc(b.address) : '') + (b.contact_e164 ? ' · <span class="mono">' + esc(fmtPhone(b.contact_e164)) + '</span>' : '') + '</div>' + (b.status !== 'confirmed' || b.confirmed_at ? pill.apply(null, window.PortalResults ? window.PortalResults.statusOf(b) : [b.status, b.status]) : '') + '</li>').join('');
    return messageModeHtml(d) + '<section class="card rx"><div class="rx__h"><div><h2 class="h-card">Your receptionist</h2><p>' + pill(paused ? 'paused' : t.status, st) + (t.twilio_number ? ' <span class="mono">' + esc(fmtPhone(t.twilio_number)) + '</span>' : '') + '</p></div>' +
      '<button type="button" class="btn btn--sm ' + (paused ? 'btn--primary' : 'btn--ghost') + '" id="rxPause" aria-pressed="' + paused + '">' + (paused ? 'Resume AI' : 'Pause AI') + '</button></div>' +
      '<p class="muted small" id="rxPauseHint">While paused, the AI assistant doesn’t talk to callers or send texts. Resume any time.</p><div id="rxMsg" aria-live="polite"></div></section>' +
      '<h2 class="h-sec">Recent calls</h2>' + (calls ? '<ul class="calls">' + calls + '</ul>' : '<div class="empty">No calls yet. Calls your receptionist answers show up here with a summary and transcript.</div>') +
      '<h2 class="h-sec">Text messages</h2>' + (sms ? '<ul class="calls">' + sms + '</ul>' : '<div class="empty">No text conversations yet.</div>') +
      '<h2 class="h-sec">Bookings</h2>' + (bookings ? '<ul class="calls">' + bookings + '</ul>' : '<div class="empty">No bookings yet.</div>') +
      '<h2 class="h-sec">Settings</h2><p class="muted small">You can change hours, FAQ, who gets alerts, after-hours handling' + (isRealEstate(cfg) ? ', the on-call number and your lead screening questions' : genWord(d, 'settings_oncall', ' and the on-call number')) + ' here. For anything else, send a Request.</p>' +
      '<details class="card set" id="setHours"><summary>Opening hours</summary><p class="muted small">Time zone: ' + esc(tzLabel((cfg.business || {}).timezone)) + '</p>' + hoursEditor('rxh', cfg.hours) + '<div id="rxMsg_hours" aria-live="polite"></div><button type="button" class="btn btn--primary btn--sm" data-rxsave="hours">Save hours</button></details>' +
      '<details class="card set" id="setFaq"><summary>Frequently asked questions</summary>' + faqEditor('rxf', cfg.faq) + '<div id="rxMsg_faq" aria-live="polite"></div><button type="button" class="btn btn--primary btn--sm" data-rxsave="faq">Save FAQ</button></details>' +
      '<details class="card set" id="setNotify"><summary>Who gets alerts</summary>' + notifyEditor('rxn', cfg.notify) + '<div id="rxMsg_notify" aria-live="polite"></div><button type="button" class="btn btn--primary btn--sm" data-rxsave="notify">Save alerts</button></details>' +
      '<details class="card set" id="setAfter"><summary>' + esc(genWord(d, 'after_summary', 'After hours & on-call number')) + '</summary>' + afterHoursEditor('rxah', (cfg.after_hours || {}).mode, d) + onCallEditor('rxoc', (cfg.handoff || {}).number || (cfg.emergency || {}).dial, d) +
      '<div id="rxMsg_after" aria-live="polite"></div><button type="button" class="btn btn--primary btn--sm" data-rxsave="after">Save</button></details>' +
      spanishHtml(d, cfg) +
      (isRealEstate(cfg) ? screeningHtml(cfg) : '') + webchatHtml(t, planChat(d, cfg)) +
      (window.PortalDispatch ? window.PortalDispatch.html(d) : '');
  }
  function bindReceptionist(d, api) {
    bindHours('rxh'); bindFaq('rxf'); bindNotify('rxn'); bindScreening(); bindWebchat(); bindPlanActions(d, api, 'receptionist'); bindSpanish(d, api);
    if (window.PortalDispatch) window.PortalDispatch.bind(d, api);
    S.$('#rxPause').addEventListener('click', async e => {
      const b = e.currentTarget, next = b.getAttribute('aria-pressed') !== 'true';
      if (next && !confirm('Pause the AI assistant? It stops answering calls and texts until you resume.')) return;
      b.disabled = true;
      const patch = { paused: next };
      const errs = schemaErrs(next, 'paused');
      if (errs.length) { errBox('rxMsg', errs); b.disabled = false; return; }
      try { await B.updateTenantSettings(d.tenant.id, patch); S.toast(next ? 'AI paused' : 'AI resumed'); await api.refresh('receptionist', ['#rxPause']); }
      catch (er) { b.disabled = false; errBox('rxMsg', [settingsErr(er)]); }
    });
    S.$$('[data-rxsave]').forEach(b => b.addEventListener('click', async () => {
      const k = b.dataset.rxsave;
      let patch = {}, errs;
      if (k === 'after') {
        const ah = readAfterHours('rxah'), oc = readOnCall('rxoc', d);
        errs = ah.errs.concat(oc.errs); patch = { after_hours: ah.after_hours, on_call_number: oc.number };
      } else if (k === 'screen') {
        const r = readScreening(); errs = r.errs; patch = { real_estate: r.real_estate };   // never meetings / follow_up_boss
      } else {
        const r = k === 'hours' ? readHours('rxh') : k === 'faq' ? readFaq('rxf') : readNotify('rxn');
        errs = r.errs; patch[k] = r[k];
      }
      if (errs.length) { errBox('rxMsg_' + k, errs); return; }
      // on_call_number is a settings shortcut (-> handoff.number + emergency.dial), already checked by readOnCall
      const sp = Object.assign({}, patch); delete sp.on_call_number;
      const e2 = TS.validatePatch(sp).map(TS.messageEn);
      if (e2.length) { errBox('rxMsg_' + k, e2); return; }
      b.disabled = true;
      try { await B.updateTenantSettings(d.tenant.id, patch); S.toast('Saved'); await api.refresh('receptionist', ['[data-rxsave="' + k + '"]'], true); }
      catch (er) { b.disabled = false; errBox('rxMsg_' + k, [k === 'screen' ? screeningErr(er) : settingsErr(er)]); }
    }));
  }

  // ------------------------------------------------------------ "Answer in Spanish too" (FirstRing plans, 2026-11-25)
  // Plans whose price-book features include 'spanish' (Pro, Business): an on/off switch saved straight into the live config
  // (update_tenant_settings key `spanish` -> voice.languages + voice.spanish_off, the remembered choice). Other plans see it
  // locked with the name of the cheapest plan that has it. Quote clients: not shown (ADD-ES stays a Request).
  function spanishPlan(d) {
    if (!isPlan(d)) return null;
    const sub = subOf(d), p = sub && planOf(sub.plan_code);
    if (!p) return null;
    const has = pl => (pl.features || []).indexOf('spanish') !== -1;
    const first = plansPB().filter(has).sort((a, b) => (a.monthly_cents || 0) - (b.monthly_cents || 0))[0] || null;
    return { on: has(p), plan: p, first };
  }
  function spanishHtml(d, cfg) {
    const sp = spanishPlan(d); if (!sp) return '';
    const v = cfg.voice || {}, checked = sp.on && (v.languages || []).indexOf('es') !== -1;
    const hint = sp.on ? 'Your receptionist answers Spanish-speaking callers in Spanish, with the call notice in Spanish too. English stays on.'
      : 'Your ' + esc(sp.plan.name || 'current') + ' plan answers in English only.';
    return '<section class="card set" id="setSpanish" aria-labelledby="rxEsH"><h3 class="h-sub" id="rxEsH">Spanish</h3>' +
      '<label class="check spaced"><input type="checkbox" role="switch" id="rxEs"' + (checked ? ' checked' : '') + (sp.on ? '' : ' disabled aria-describedby="rxEsLock"') + '> <span>Answer in Spanish too</span></label>' +
      (sp.on ? '' : '<p class="small" id="rxEsLock"><span class="pill pill--todo">Locked</span> Available on ' + esc((sp.first && sp.first.name) || 'Pro') + '. <a href="#billing">See plans</a></p>') +
      '<p class="muted small" id="rxEsHint">' + hint + '</p><div id="rxMsg_es" aria-live="polite"></div></section>';
  }
  function bindSpanish(d, api) {
    const box = S.$('#rxEs'); if (!box || box.disabled) return;
    box.addEventListener('change', async () => {
      const on = box.checked;
      box.disabled = true;
      try { await B.updateTenantSettings(d.tenant.id, { spanish: on }); S.toast(on ? 'Spanish is on' : 'Spanish is off'); await api.refresh('receptionist', ['#rxEs']); }
      catch (er) {
        box.checked = !on; box.disabled = false;
        const m = (er && (er.code || er.message)) || '';
        const names = plansPB().filter(p => (p.features || []).indexOf('spanish') !== -1).map(p => p.name).join(' and ');
        errBox('rxMsg_es', [/spanish_not_in_plan/.test(m) ? 'Spanish is available on ' + (names || 'other plans') + '. See plans on the Billing tab.' : settingsErr(er)]);
      }
    });
  }

  // ------------------------------------------------------------ add-ons in "My receptionist": real-estate lead screening
  // (config.real_estate, only when business.niche is real_estate) and the website chat box snippet (config.webchat, ADD-CHAT).
  // The client edits agent_name / screening (order = the order asked) / renters; meetings and follow_up_boss are ours.
  const RE_QUESTIONS = [['intent', 'Buying, selling or renting?'], ['area', 'Which area or property?'], ['timeline', 'Timeline'], ['price_range', 'Price range / budget'],
    ['pre_approval', 'Pre-approved for a mortgage? (buyers)'], ['property_address', 'Property address (sellers)'], ['has_agent', 'Already working with an agent?']];
  // 2026-11-27 (legal review): "What's prompting the move?" retired (the runtime drops it from saved configs)
  const FAIR_HOUSING = 'We never ask about race or color, religion, national origin, sex, family status, disability or source of income, or why someone is moving, and the assistant never steers callers toward or away from an area (fair housing).';
  const isRealEstate = cfg => !!(cfg && cfg.business && cfg.business.niche === 'real_estate');
  const reLabel = k => (RE_QUESTIONS.find(q => q[0] === k) || [k, k])[1];
  function screeningHtml(cfg) {
    const re = cfg.real_estate || {};
    const max = ((TS.schema && TS.schema.$defs && TS.schema.$defs.RealEstate && TS.schema.$defs.RealEstate.properties.agent_name) || {}).maxLength || 80;
    const asked = Array.isArray(re.screening) ? re.screening.filter(k => RE_QUESTIONS.some(q => q[0] === k)) : RE_QUESTIONS.map(q => q[0]);
    const order = asked.concat(RE_QUESTIONS.map(q => q[0]).filter(k => asked.indexOf(k) === -1));   // skipped questions sit at the bottom, unchecked
    const rows = order.map((k, i) => '<li class="qreq" data-rek="' + esc(k) + '"><label class="check qreq__t"><input type="checkbox" id="rxre_q_' + esc(k) + '"' + (asked.indexOf(k) !== -1 ? ' checked' : '') + '> <span>' + esc(reLabel(k)) + '</span></label>' +
      '<div class="qreq__a"><button type="button" class="btn btn--ghost btn--sm" data-reup="' + esc(k) + '"' + (i === 0 ? ' disabled' : '') + ' aria-label="Move up: ' + esc(reLabel(k)) + '">↑</button>' +
      '<button type="button" class="btn btn--ghost btn--sm" data-redown="' + esc(k) + '"' + (i === order.length - 1 ? ' disabled' : '') + ' aria-label="Move down: ' + esc(reLabel(k)) + '">↓</button></div></li>').join('');
    return '<details class="card set" id="setScreen"><summary>Lead screening questions</summary>' +
      '<p class="muted small">What your assistant asks a new lead, in this order. Uncheck a question to skip it. Use the arrows to change the order — the list order is the order the assistant asks.</p>' +
      '<div class="field"><label for="rxre_agent">Agent name (optional)</label><span class="hint" id="rxre_agentH">The agent your assistant works for, e.g. “Jenna Harper”. Leave it empty to use your brokerage name only.</span>' +
      '<input class="input" id="rxre_agent" maxlength="' + max + '" autocomplete="off" aria-describedby="rxre_agentH" value="' + esc(re.agent_name || '') + '"></div>' +
      '<span class="label" id="rxre_listL">Questions, in the order asked</span><ol class="queue" id="rxre_list" aria-labelledby="rxre_listL">' + rows + '</ol>' +
      '<label class="check spaced"><input type="checkbox" id="rxre_renters"' + (re.renters ? ' checked' : '') + '> <span>Also take rental leads (otherwise a renter gets a message to your team)</span></label>' +
      '<p class="notice small" role="note" id="rxre_fair">' + esc(FAIR_HOUSING) + '</p>' +
      '<div id="rxMsg_screen" aria-live="polite"></div><button type="button" class="btn btn--primary btn--sm" data-rxsave="screen">Save screening questions</button></details>';
  }
  function bindScreening() {
    const box = S.$('#rxre_list'); if (!box) return;
    const sync = () => { const rows = S.$$('.qreq', box); rows.forEach((r, i) => { S.$('[data-reup]', r).disabled = i === 0; S.$('[data-redown]', r).disabled = i === rows.length - 1; }); };
    box.addEventListener('click', e => {
      const b = e.target.closest('[data-reup],[data-redown]'); if (!b || b.disabled) return;
      const row = b.closest('.qreq'), up = b.hasAttribute('data-reup');
      const other = up ? row.previousElementSibling : row.nextElementSibling; if (!other) return;
      box.insertBefore(up ? row : other, up ? other : row);   // move one step; checkbox states travel with the row
      sync(); (b.disabled ? S.$(up ? '[data-redown]' : '[data-reup]', row) : b).focus();
    });
  }
  function readScreening() {
    const errs = [];
    const screening = S.$$('#rxre_list .qreq').filter(r => S.$('input[type=checkbox]', r).checked).map(r => r.dataset.rek);
    const agent_name = S.$('#rxre_agent').value.trim();
    if (!screening.length) errs.push('Keep at least one question, so the assistant learns what the caller needs.');
    if (agent_name.length > 80) errs.push('Agent name is too long (max 80 characters).');
    const real_estate = { agent_name, screening, renters: S.$('#rxre_renters').checked };
    return { real_estate, errs: errs.length ? errs : schemaErrs(real_estate, 'real_estate', 'Screening') };
  }
  function screeningErr(e) {
    const m = (e && [e.code, e.message].filter(Boolean).join(' ')) || '';
    if (/invalid_setting:real_estate\.follow_up_boss|invalid_setting:real_estate\.meetings/.test(m)) return 'That part of the screening setup is managed by us. Send us a Request.';
    if (/invalid_setting:real_estate\.agent_name/.test(m)) return 'Agent name wasn’t accepted (up to 80 characters). Please check it and save again.';
    if (/invalid_setting:real_estate\.screening/.test(m)) return 'The question list wasn’t accepted (each question once, from the list above). Please reload and try again.';
    if (/invalid_setting:real_estate\.renters/.test(m)) return 'The rental-leads choice wasn’t accepted. Please try again.';
    if (/invalid_setting:real_estate/.test(m)) return 'Screening settings weren’t accepted. Please reload and try again.';
    return settingsErr(e);
  }
  // Chat box for the client's website (ADD-CHAT). The snippet is <script src="<runtime>/chat/widget.js" data-tenant="<slug>" async>
  // — the runtime URL comes from brand.json demo.runtime_url; allowed website addresses are set by us (Request).
  // FirstRing Pro / Business include the website chat (the runtime switches it on from the price book)
  const planChat = (d, cfg) => {
    const sub = subOf(d), p = sub && planOf(sub.plan_code);
    return p && (p.features || []).indexOf('web_chat') !== -1 ? Object.assign({}, cfg, { webchat: Object.assign({ allowed_origins: [] }, cfg.webchat || {}, { enabled: true }) }) : cfg;
  };
  function webchatHtml(t, cfg) {
    const wc = cfg.webchat; if (!wc || !wc.enabled) return '';
    const base = String((S.BRAND.demo && S.BRAND.demo.runtime_url) || '').replace(/\/+$/, '');
    const snippet = '<script src="' + base + '/chat/widget.js" data-tenant="' + (t.slug || '') + '" async></' + 'script>';
    const origins = Array.isArray(wc.allowed_origins) ? wc.allowed_origins : [];
    return '<details class="card set" id="setChat"><summary>Chat box for your website</summary>' +
      '<p class="muted small">Your assistant can also answer visitors on your website, with the same hours, FAQ and alerts. Add this one line to your site:</p>' +
      '<div class="field"><label for="rxwc_snip">Code to copy</label><textarea class="textarea short mono" id="rxwc_snip" rows="3" readonly spellcheck="false">' + esc(snippet) + '</textarea></div>' +
      '<div class="btn-row"><button type="button" class="btn btn--ghost btn--sm" id="rxwc_copy">Copy</button></div><div id="rxMsg_chat" aria-live="polite"></div>' +
      '<p class="small">Paste this line right before the closing <code class="mono">&lt;/body&gt;</code> tag on your website. It works on any site builder that lets you add custom HTML.</p>' +
      '<h3 class="h-sub">Allowed website addresses</h3>' + (origins.length ? '<ul class="small" id="rxwc_origins">' + origins.map(o => '<li class="mono">' + esc(o) + '</li>').join('') + '</ul>' : '<p class="muted small" id="rxwc_origins">No website address yet — send us a Request with your website address.</p>') +
      '<p class="muted small">Chat only works on these addresses. To add one, send us a Request.</p></details>';
  }
  function bindWebchat() {
    const cp = S.$('#rxwc_copy'), ta = S.$('#rxwc_snip'); if (!cp || !ta) return;
    cp.addEventListener('click', async () => {
      const done = () => okBox('rxMsg_chat', 'Copied. Now paste it into your website, just before </body>.');
      try { await navigator.clipboard.writeText(ta.value); done(); return; } catch (e) { /* no clipboard permission: fall back to selecting */ }
      ta.focus(); ta.select(); ta.setSelectionRange(0, ta.value.length);
      let ok = false; try { ok = document.execCommand && document.execCommand('copy'); } catch (e) { ok = false; }
      if (ok) done(); else errBox('rxMsg_chat', ['Copy didn’t work in this browser. The code is selected above — press Ctrl+C (or Cmd+C on a Mac) to copy it.']);
    });
  }

  // ------------------------------------------------------------ Requests
  function requestsHtml(d) {
    const rs = d.requests.slice().sort((a, b) => a.position - b.position);
    const cur = rs.filter(r => r.status === 'active' || r.status === 'waiting_on_you');
    const queue = rs.filter(r => r.status === 'queued');
    const past = rs.filter(r => r.status === 'done' || r.status === 'declined');
    const card = r => '<article class="card req" aria-labelledby="rq_' + esc(r.id) + '"><div class="req__h"><h3 id="rq_' + esc(r.id) + '">' + esc(r.title) + '</h3>' + pill(r.status, REQ_STATUS[r.status]) + '</div>' +
      (r.body ? '<p class="req__b">' + esc(r.body) + '</p>' : '') + (r.admin_reply ? '<div class="reply"><span class="eyebrow">Our reply</span><p>' + esc(r.admin_reply) + '</p></div>' : '') +
      (r.status === 'waiting_on_you' ? '<p class="small">We need something from you — see our reply above. You can add files below.</p>' + filesBox(r) : '') + '</article>';
    return '<section class="card"><h2 class="h-card">New request</h2><p class="muted small">Changes, new questions for your receptionist, anything. We work on one request at a time; the rest wait in the order you set.</p>' +
      '<form id="reqForm" novalidate><div class="field"><label for="reqTitle">What do you need? <span class="req">required</span></label><input class="input" id="reqTitle" maxlength="200" placeholder="' + esc(genWord(d, 'req_placeholder', 'Add a question about filter sizes')) + '"></div>' +
      '<div class="field"><label for="reqBody">Details</label><textarea class="textarea" id="reqBody" maxlength="10000"></textarea></div>' +
      '<div class="field"><label for="reqFiles">Files (optional, up to 5, 10 MB each)</label><input class="input" type="file" id="reqFiles" multiple accept=".' + EXT.join(',.') + '"></div>' +
      '<div id="reqMsg" aria-live="polite"></div><button type="submit" class="btn btn--primary btn--sm" id="reqSend">Send request</button></form></section>' +
      '<h2 class="h-sec">In progress</h2>' + (cur.length ? cur.map(card).join('') : '<div class="empty">Nothing in progress right now.</div>') +
      '<h2 class="h-sec">Queue</h2>' + (queue.length ? '<p class="muted small">Next up is at the top. Move requests up or down, pause one to skip it for now, or cancel it.</p><ol class="queue">' + queue.map((r, i) =>
        '<li class="qreq' + (r.paused ? ' is-paused' : '') + '" data-id="' + esc(r.id) + '"><div class="qreq__t"><b>' + esc(r.title) + '</b>' + (r.paused ? ' ' + pill('paused', 'Paused') : '') + (r.body ? '<span class="muted small">' + esc(r.body.slice(0, 160)) + (r.body.length > 160 ? '…' : '') + '</span>' : '') + '</div>' +
        '<div class="qreq__a"><button type="button" class="btn btn--ghost btn--sm" data-up="' + esc(r.id) + '"' + (i === 0 ? ' disabled' : '') + ' aria-label="Move up: ' + esc(r.title) + '">↑</button>' +
        '<button type="button" class="btn btn--ghost btn--sm" data-down="' + esc(r.id) + '"' + (i === queue.length - 1 ? ' disabled' : '') + ' aria-label="Move down: ' + esc(r.title) + '">↓</button>' +
        '<button type="button" class="btn btn--ghost btn--sm" data-pause="' + esc(r.id) + '" aria-pressed="' + !!r.paused + '">' + (r.paused ? 'Resume' : 'Pause') + '</button>' +
        '<button type="button" class="linkbtn" data-cancel="' + esc(r.id) + '" aria-label="Cancel: ' + esc(r.title) + '">Cancel</button></div></li>').join('') + '</ol>'
        : '<div class="empty">The queue is empty.</div>') +
      '<div id="qMsg" aria-live="polite"></div>' +
      (past.length ? '<details class="past"><summary>Finished (' + past.length + ')</summary>' + past.map(card).join('') + '</details>' : '');
  }
  function filesBox(r) {
    return '<div class="field"><label for="rf_' + esc(r.id) + '">Add files</label><input class="input" type="file" id="rf_' + esc(r.id) + '" data-rfiles="' + esc(r.id) + '" multiple accept=".' + EXT.join(',.') + '"></div><div id="rfMsg_' + esc(r.id) + '"></div>';
  }
  async function uploadFiles(rid, files) {
    const errs = [];
    for (const file of Array.from(files || []).slice(0, 5)) {
      const ext = (file.name.split('.').pop() || '').toLowerCase();
      if (EXT.indexOf(ext) === -1) { errs.push(file.name + ': file type not supported.'); continue; }
      if (file.size > 10 * 1048576) { errs.push(file.name + ': larger than 10 MB.'); continue; }
      const safe = (file.name.replace(/\.[^.]+$/, '').replace(/[^A-Za-z0-9_-]+/g, '_').replace(/_+/g, '_').replace(/^_|_$/g, '').slice(0, 60) || 'file') + '.' + ext;
      try { await B.uploadRequestAttachment(rid, file, safe, file.type || 'application/octet-stream'); } catch (e) { errs.push(file.name + ': ' + S.errText(e)); }
    }
    return errs;
  }
  const REQ_ERR = { request_locked: 'This request is already being worked on, so it can’t be changed.', too_many_requests: 'You have 25 open requests — that’s the limit. Cancel one or wait for us to finish one.',
    request_title_length: 'Please give the request a short title (up to 200 characters).', no_client: 'Requests open once your project has started.' };
  const reqErr = e => { const m = (e && [e.code, e.message].filter(Boolean).join(' ')) || ''; for (const k in REQ_ERR) if (m.indexOf(k) !== -1) return REQ_ERR[k]; return S.errText(e); };
  function bindRequests(d, api) {
    S.$('#reqForm').addEventListener('submit', async e => {
      e.preventDefault();
      const title = S.$('#reqTitle').value.trim(), body = S.$('#reqBody').value.trim();
      if (!title) { errBox('reqMsg', ['Please write what you need in the first box.']); S.$('#reqTitle').focus(); return; }
      const btn = S.$('#reqSend'); btn.disabled = true;
      try {
        const r = await B.createRequest({ title, body });
        const errs = await uploadFiles(r.id, S.$('#reqFiles').files);
        S.toast('Request sent');
        await api.refresh('requests', ['#reqTitle']);
        if (errs.length) errBox('qMsg', ['Your request was saved, but some files weren’t: ' + errs.join(' ')]);
      } catch (er) { btn.disabled = false; errBox('reqMsg', [reqErr(er)]); }
    });
    const queue = () => d.requests.filter(r => r.status === 'queued').sort((a, b) => a.position - b.position);
    async function move(id, dir) {
      const q = queue(), i = q.findIndex(r => r.id === id), j = i + dir;
      if (i < 0 || j < 0 || j >= q.length) return;
      const order = q.slice(); const [x] = order.splice(i, 1); order.splice(j, 0, x);
      const base = Math.min.apply(null, q.map(r => r.position));
      try {
        for (let k = 0; k < order.length; k++) if (order[k].position !== base + k) await B.saveRequest(order[k].id, { position: base + k });
        await api.refresh('requests', ['[data-' + (dir < 0 ? 'up' : 'down') + '="' + id + '"]', '[data-' + (dir < 0 ? 'down' : 'up') + '="' + id + '"]']);
      } catch (er) { errBox('qMsg', [reqErr(er)]); }
    }
    S.$$('[data-up]').forEach(b => b.addEventListener('click', () => move(b.dataset.up, -1)));
    S.$$('[data-down]').forEach(b => b.addEventListener('click', () => move(b.dataset.down, 1)));
    S.$$('[data-pause]').forEach(b => b.addEventListener('click', async () => {
      b.disabled = true;
      try { await B.saveRequest(b.dataset.pause, { paused: b.getAttribute('aria-pressed') !== 'true' }); await api.refresh('requests', ['[data-pause="' + b.dataset.pause + '"]']); }
      catch (er) { b.disabled = false; errBox('qMsg', [reqErr(er)]); }
    }));
    S.$$('[data-cancel]').forEach(b => b.addEventListener('click', async () => {
      if (!confirm('Cancel this request? It will be removed from your queue.')) return;
      b.disabled = true;
      try { await B.cancelRequest(b.dataset.cancel); S.toast('Request cancelled'); await api.refresh('requests', ['#reqTitle']); }
      catch (er) { b.disabled = false; errBox('qMsg', [reqErr(er)]); }
    }));
    S.$$('[data-rfiles]').forEach(inp => inp.addEventListener('change', async () => {
      const errs = await uploadFiles(inp.dataset.rfiles, inp.files);
      if (errs.length) errBox('rfMsg_' + inp.dataset.rfiles, errs); else { okBox('rfMsg_' + inp.dataset.rfiles, 'Files added.'); inp.value = ''; }
    }));
  }

  // ------------------------------------------------------------ Billing: usage card
  function planHtml(d) {
    const t = planTerms(d); if (!t) return '';
    const sub = t.sub, p = t.plan, fmt = v => v ? S.fmtDate(v) : '', paddle = sub.provider === 'paddle';
    const pct = t.included ? Math.min(100, Math.round(t.used / t.included * 100)) : 0;
    // the service ended and the number is kept until a date: that box holds the only action (restart), the rest is hidden
    const rl = numberRelease(d);
    const relBox = rl ? '<div class="notice notice--info plan-release" id="planRelease" role="status"><p id="planReleaseText">' + esc(rl.text) + '</p>' +
      '<div class="btn-row"><button type="button" class="btn btn--primary btn--sm" data-plan-act="resume" id="planReleaseRestart">Restart my plan</button></div></div>' : '';
    const statusLine = sub.status === 'trialing' ? (rl ? 'Free trial ended ' + fmt(sub.trial_ends_at) + '.' : 'Free trial until ' + fmt(sub.trial_ends_at) + '. No charge before then.')
      : sub.status === 'active' ? (sub.cancel_at_period_end ? (Date.parse(sub.current_period_end) < Date.now() ? 'Ended ' : 'Cancelled: works until ') + fmt(sub.current_period_end) + '.' : 'Renews ' + fmt(sub.current_period_end) + '.')
      : sub.status === 'past_due' ? 'Payment due: please update your card.' : sub.status === 'paused' ? 'Paused.' : 'Ended ' + fmt(sub.ends_at) + '.';
    const live = ['trialing', 'active'].indexOf(sub.status) !== -1 && !sub.cancel_at_period_end && !rl;
    const mmRestart = !rl && RESTART_WHY(messageMode(d));   // the message-mode notice on Billing shows "Restart my plan"
    const ended = !!rl || sub.status === 'canceled' || mmRestart;
    const nextBtn = t.next && ['trialing', 'active', 'past_due'].indexOf(sub.status) !== -1
      ? '<button type="button" class="btn btn--primary btn--sm" data-plan-act="upgrade" data-plan="' + esc(t.next.code) + '">Upgrade to ' + esc(t.next.name) + ' · ' + S.money(t.next.monthly_cents) + '/mo · ' +
        Number((t.next.included_usage || {}).voice_minutes || 0).toLocaleString('en-US') + ' min</button>' : '';
    const acts = rl ? '' : [nextBtn,
      sub.status === 'trialing' ? '<button type="button" class="btn btn--ghost btn--sm" data-plan-act="start">Start my paid plan now</button>' : '',
      paddle && ['active', 'past_due', 'trialing'].indexOf(sub.status) !== -1 ? '<button type="button" class="btn btn--ghost btn--sm" data-plan-act="card">Update card</button>' : '',
      ['trialing', 'active'].indexOf(sub.status) !== -1 && !sub.cancel_at_period_end ? '<button type="button" class="linkbtn" data-plan-act="cancel">Cancel plan</button>' : '',
      // the plan ended (message mode): the notice above this card holds the one restart button, so none here
      !mmRestart && (sub.cancel_at_period_end || ['canceled', 'past_due', 'paused'].indexOf(sub.status) !== -1) ? '<button type="button" class="btn btn--ghost btn--sm" data-plan-act="resume">' + (sub.cancel_at_period_end ? 'Keep my plan' : 'Restart my plan') + '</button>' : ''].filter(Boolean).join('');
    const sched = sub.scheduled_plan_code && planOf(sub.scheduled_plan_code) ? '<p class="muted small" id="planSched">Changes to ' + esc(planOf(sub.scheduled_plan_code).name) + ' on ' + fmt(sub.current_period_end) + '.' +
      (paddle ? ' <button type="button" class="linkbtn" data-plan-act="keep" data-plan="' + esc(sub.plan_code) + '">Keep ' + esc(p.name || sub.plan_code) + '</button>' : '') + '</p>' : '';
    // every other plan: up = now (prorated in a paid month), down = from the next billing date (in the trial: now, still free)
    const others = live ? plansPB().filter(x => x.code !== sub.plan_code && x.code !== sub.scheduled_plan_code && (((S.PB.rules || {}).subscription || {}).plan_codes || []).indexOf(x.code) !== -1) : [];
    const change = others.length ? '<details class="plan-change" id="planChange"><summary>Change plan</summary><ul class="plist">' + others.map(x => {
      const up = (x.monthly_cents || 0) > (p.monthly_cents || 0);
      const when = t.trial ? 'now, still free in your trial' : up ? 'now, you pay the difference for this month' : 'from ' + fmt(sub.current_period_end);
      return '<li class="row"><span class="grow"><b>' + esc(x.name) + '</b> · ' + S.money(x.monthly_cents) + '/mo · ' + Number((x.included_usage || {}).voice_minutes || 0).toLocaleString('en-US') + ' min<br><span class="muted small">' + esc(when) + '</span></span>' +
        '<button type="button" class="btn btn--ghost btn--sm" data-plan-act="' + (up ? 'upgrade' : 'downgrade') + '" data-plan="' + esc(x.code) + '">Switch</button></li>';
    }).join('') + '</ul></details>' : '';
    // Paddle's customer portal: kept apart from the plan actions (a divider, small and plain), so it is never mistaken for them
    const manage = paddle ? '<div class="plan__records" id="planRecords"><button type="button" class="linkbtn" data-plan-act="manage">Receipts and invoices</button>' +
      '<p class="muted small">Opens Paddle in a new tab.</p></div>' : '';
    return '<section class="card usage plan" aria-labelledby="planH"><h2 class="h-card" id="planH">This month’s usage</h2>' +
      '<p class="plan__name"><b>' + esc(p.name || sub.plan_code) + '</b>' + (p.monthly_cents ? ' · ' + S.money(p.monthly_cents) + '/mo' : '') + ' · <span id="planStatus">' + esc(statusLine) + '</span></p>' + relBox + sched +
      '<div class="meter"><div class="meter__l"><span>' + (t.trial ? 'Trial minutes' : 'Call minutes') + '</span><span class="num" id="planMinutes">' + Math.round(t.used).toLocaleString('en-US') + ' of ' + Number(t.included).toLocaleString('en-US') + ' min</span></div>' +
      '<div class="bar" role="progressbar" aria-label="' + (t.trial ? 'Trial minutes used' : 'Call minutes used') + '" aria-valuemin="0" aria-valuemax="' + t.included + '" aria-valuenow="' + Math.round(t.used) + '"><i class="' + (pct >= 100 ? 'is-full' : pct >= 80 ? 'is-high' : '') + '" style="width:' + pct + '%"></i></div></div>' +
      (t.days != null && !ended ? '<p class="small" id="planDays">' + t.days + ' day' + (t.days === 1 ? '' : 's') + ' left in this ' + (t.trial ? 'trial' : 'billing period') + (t.end ? ' (until ' + fmt(t.end) + ')' : '') + '.</p>' : '') +
      '<p class="muted small">We never charge per minute. You get an email at 80% and 100%. At 100%, calls switch to message mode (name, number and reason, emailed to you) until ' + (t.trial ? 'your trial ends or you start your plan' : 'your next billing date or an upgrade') + '.</p>' +
      '<div id="msg_plan" aria-live="polite"></div>' + (acts ? '<div class="btn-row">' + acts + '</div>' : '') + change + manage + '</section>';
  }
  // Billing buttons. Mock / manual subscriptions: the phase-1 RPCs (applied at once). Paddle: Backend.paddleAction = the Edge
  // Function paddle-billing (server API key); the change reaches this page through Paddle's webhook a few seconds later.
  const PLAN_ERR = { same_plan: 'You’re already on that plan.', not_active: 'Restart your plan first.', past_due_update_card: 'Please update your card first.',
    paddle_off: 'Online plan changes open soon. Email us and we’ll do it for you.', not_trialing: 'Your paid plan has already started.',
    no_customer: 'Your card details aren’t ready yet. Please try again in a minute.', paddle_error: 'The payment provider couldn’t do that right now. Please try again in a minute.' };
  function confirmText(act, t, code) {
    const x = planOf(code) || {}, price = S.money(x.monthly_cents);
    if (act === 'cancel') return t.trial ? 'Cancel your free trial? Nothing is charged. Calls switch to message mode right away.' : 'Cancel your plan? It keeps working until ' + S.fmtDate(t.sub.current_period_end) + ', then calls switch to message mode.';
    if (act === 'start') return 'Start your paid plan now? Your card is charged ' + S.money(t.plan.monthly_cents) + ' today and your plan minutes start now.';
    if (act === 'upgrade') return t.trial ? 'Switch to ' + x.name + '? Your trial stays free until ' + S.fmtDate(t.sub.trial_ends_at) + ', then ' + price + '/mo.'
      : 'Upgrade to ' + x.name + ' now? Today you pay the difference for the rest of this month, then ' + price + '/mo.';
    if (act === 'downgrade') return t.trial ? 'Switch to ' + x.name + '? Your trial stays free until ' + S.fmtDate(t.sub.trial_ends_at) + ', then ' + price + '/mo.'
      : 'Switch to ' + x.name + ' from ' + S.fmtDate(t.sub.current_period_end) + '? Until then you keep ' + (t.plan.name || '') + '. Nothing is charged today.';
    return '';
  }
  function openLink(url) {   // Paddle's customer portal (temporary link): a new tab, this page stays
    if (!url) return;
    const w = window.open(url, '_blank', 'noopener');
    if (!w) location.href = url;
  }
  function bindPlanActions(d, api, tab) {
    S.$$('[data-plan-act]').forEach(b => b.addEventListener('click', async () => {
      const act = b.dataset.planAct, t = planTerms(d); if (!t) return;
      const paddle = t.sub.provider === 'paddle';
      const ask = confirmText(act, t, b.dataset.plan);
      if (ask && !confirm(ask)) return;
      b.disabled = true;
      const box = b.closest('.mmode') || !S.$('#msg_plan') ? 'msg_plan_mm' : 'msg_plan';   // the message next to the button pressed
      try {
        let r;
        if (paddle) {
          const map = { upgrade: ['change_plan', b.dataset.plan], downgrade: ['change_plan', b.dataset.plan], keep: ['change_plan', b.dataset.plan],
            start: ['start_now'], cancel: ['cancel'], resume: ['resume'], card: ['update_card'], manage: ['manage'] }[act];
          r = await B.paddleAction(map[0], map[1] ? { plan_code: map[1] } : {});
        } else {
          r = act === 'upgrade' || act === 'downgrade' ? await B.changePlan(b.dataset.plan, false) : act === 'start' ? await B.changePlan(t.sub.plan_code, true)
            : act === 'cancel' ? await B.cancelPlan() : await B.resumePlan();
        }
        if (r && (r.url || r.update_payment_method)) { b.disabled = false; okBox(box, 'We opened your secure billing page in a new tab.'); openLink(r.url || r.update_payment_method); return; }
        if (r && r.resubscribe) {   // an ended Paddle plan can't be restarted: a new sign-up, paid from today (no second trial)
          if (window.StartSignup) window.StartSignup.setIntent(t.sub.plan_code, nicheOf(d));
          location.href = '/start/?plan=' + encodeURIComponent(t.sub.plan_code); return;
        }
        if (r && r.pending && !paddle) { okBox(box, 'Request received. We’ll confirm by email shortly.'); return; }
        S.toast(act === 'upgrade' ? 'Plan upgraded' : act === 'downgrade' ? (t.trial ? 'Plan changed' : 'Plan change scheduled') : act === 'keep' ? 'Plan kept'
          : act === 'start' ? 'Your plan has started' : act === 'cancel' ? 'Plan cancelled' : 'Plan restarted');
        if (paddle) await new Promise(res => setTimeout(res, 2500));   // Paddle's webhook updates our records a moment later
        await api.refresh(tab, ['#planH', '#mmH']);
      } catch (e) {
        b.disabled = false;
        const m = (e && [e.code, e.message].filter(Boolean).join(' ')) || '';
        const k = Object.keys(PLAN_ERR).find(x => m.indexOf(x) !== -1);
        errBox(box, [k ? PLAN_ERR[k] : S.errText(e)]);
      }
    }));
  }
  function usageHtml(d) {
    // one restart button: in the plan card's release box while the number is kept, otherwise in the message-mode notice
    if (isPlan(d)) return messageModeHtml(d, !!numberRelease(d)) + planHtml(d);
    if (!d.usage || !isRcp(d)) return '';
    const inc = (S.PB.rules && S.PB.rules.included_usage) || {};
    const meter = (label, v, max, unit) => {
      const pct = max ? Math.min(100, Math.round(v / max * 100)) : 0;
      return '<div class="meter"><div class="meter__l"><span>' + esc(label) + '</span><span class="num">' + Math.round(v).toLocaleString('en-US') + (max ? ' of ' + Number(max).toLocaleString('en-US') + ' ' + unit : ' ' + unit) + '</span></div>' +
        '<div class="bar" role="progressbar" aria-label="' + esc(label) + '" aria-valuemin="0" aria-valuemax="' + (max || 0) + '" aria-valuenow="' + Math.round(v) + '"><i class="' + (pct >= 100 ? 'is-full' : pct >= 80 ? 'is-high' : '') + '" style="width:' + pct + '%"></i></div></div>';
    };
    const addon = (S.PB.items || []).find(i => i.code === 'ADD-USAGE');
    return '<section class="card usage"><h2 class="h-card">This month’s usage</h2>' + meter('Call minutes', d.usage.voice_minutes || 0, inc.voice_minutes, 'min') + meter('Text messages', d.usage.sms_segments || 0, inc.sms_segments, 'segments') +
      '<p class="muted small">We never charge for extra minutes or texts on our own. We alert you at 80% and 100% of your monthly minutes and texts. We add more' + (addon && addon.monthly_cents ? ' (' + S.money(addon.monthly_cents) + '/mo)' : '') + ' only if you say yes.</p>' +
      (d.usage.needs_addon_approval ? S.msgHtml('You’ve used everything included this month. Your receptionist keeps answering; we’ll email you about adding more minutes and texts.', 'info') : '') + '</section>';
  }

  // ------------------------------------------------------------ dispatch from home.js
  function bind(d, tab, api) {
    if (tab === 'onboarding') { if (chatOn(d)) window.PortalSetupChat.bind(d, api); else bindOnboarding(d, api); return true; }
    if (tab === 'receptionist') { bindReceptionist(d, api); return true; }
    if (tab === 'requests') { bindRequests(d, api); return true; }
    if (tab === 'results' && window.PortalResults) return window.PortalResults.bind(d, api);
    if (tab === 'billing') bindPlanActions(d, api, 'billing');   // home.js binds the rest of Billing
    return false;
  }
  // shared with the setup assistant (setup-chat.js): the same editors, wording and actions as the checklist, not copies
  const carrierLabel = car => (CARRIERS.find(x => x[0] === car) || [])[1] || '';
  const takeCalendarReturn = () => { const r = state.calendarReturn; state.calendarReturn = null; return r; };
  const setOpen = key => { state.open = key || null; };
  window.PortalB = { appleOn, load, tabs, bind, usageHtml, handleCalendarReturn, toE164, finalPay, finalPayHtml, mountFinalPay, isPlan, planTerms, messageMode, numberRelease, obProgress,
    messageModeHtml, autoGoLiveHtml, onboardingHtml, stepsHtml, bindOnboarding, bindPlanActions, carrierHow, carrierOptions, carrierLabel, forwardStateHtml, helpBox, bindHelp, settingsErr,
    fmtPhone, when, textingOn, takeCalendarReturn, setOpen, genWord };
})();
