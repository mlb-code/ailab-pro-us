/* Apple Calendar (iCloud) connection form: one component, used by the Setup checklist's calendar step (portal-b.js) and by
   the setup assistant's "Open the Apple Calendar form" button (setup-chat.js).

   Apple has no OAuth for calendars. The owner creates an app-specific password in their Apple Account and enters it here
   with their Apple Account email. Rules this file keeps:
   - the two values go ONLY to Backend.appleCalendar (Edge Function calendar-apple -> the runtime, which stores them
     encrypted). They never enter the setup chat (chat text is sent to the AI provider), the page state, the URL,
     localStorage or sessionStorage, and the password box is emptied as soon as the request is sent;
   - after saving, the page shows only "Connected as a…@icloud.com": the password is never shown again;
   - "Disconnect" deletes the saved sign-in on the server.

   window.AppleCalendar.mount(host, { backend, tenantId, item, book, onChange })
     host      the element to render into
     backend   window.Backend
     tenantId  the tenant id, or '' while the receptionist is not set up yet
     item      the calendar onboarding item {id, status, data}
     book      wording for what gets booked ("book visits" | "book meetings" | "book appointments")
     onChange  called after a connect / disconnect with 'connected' | 'disconnected' */
(function () {
  'use strict';
  const HELP_URL = 'https://account.apple.com/';
  // what Apple shows: 16 letters in four groups. Spaces instead of dashes, capitals and no separators are accepted.
  const normalize = v => { const s = String(v || '').replace(/[\s-]+/g, '').toLowerCase(); return /^[a-z]{16}$/.test(s) ? s.match(/.{4}/g).join('-') : null; };
  const EMAIL_RX = /^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$/;
  const MSG = {
    bad_apple_id: 'Enter the email address of your Apple Account, like name@icloud.com.',
    bad_password_format: 'That isn’t an app-specific password. It has 16 letters in four groups, like abcd-efgh-ijkl-mnop. Please don’t enter your regular Apple Account password here.',
    auth_failed: 'Apple didn’t accept that email and app-specific password. Check the email, then create a new app-specific password and paste it exactly. App-specific passwords only work when two-factor authentication is on for your Apple Account.',
    no_calendars: 'We signed in, but found no calendar we can add events to. In your Calendar app, make sure iCloud calendars are on and that you have at least one calendar of your own (not only subscribed or read-only ones).',
    unknown_calendar: 'That calendar is no longer in your Apple Account. Pick another one.',
    calendar_read_only: 'We signed in, but Apple didn’t let us add an event to that calendar, so nothing was saved. Pick a calendar of your own (not a shared or read-only one), or try again.',
    apple_unreachable: 'We couldn’t reach Apple’s calendar service just now. Nothing was saved. Please try again in a few minutes.',
    too_many_attempts: 'Apple refused several tries in a row. To protect your Apple Account, wait 15 minutes, then try again with a new app-specific password.',
    not_connected: 'Apple Calendar isn’t connected yet.',
  };
  const UNAVAILABLE = 'Apple Calendar connection isn’t available right now. Please try again later or use “Need help”.';
  const errText = e => {
    const code = String((e && (e.error || e.message)) || '');
    if (MSG[code]) return MSG[code];
    if (/not configured|503|runtime_unreachable|runtime_error|server_not_configured/.test(code)) return UNAVAILABLE;
    if (/not_signed_in/.test(code)) return 'Please sign in again, then try once more.';
    if (/not_your/.test(code)) return 'You can only change your own settings.';
    return 'That didn’t work. Please try again or use “Need help”.';
  };

  function el(tag, cls, text) { const x = document.createElement(tag); if (cls) x.className = cls; if (text != null) x.textContent = text; return x; }
  function msg(box, text, kind) {
    box.textContent = '';
    if (!text) return;
    const p = el('div', 'notice notice--' + (kind || 'info'), text); p.setAttribute('role', kind === 'err' ? 'alert' : 'status'); box.appendChild(p);
  }
  let seq = 0;

  function mount(host, opts) {
    const B = opts.backend, book = opts.book || 'book visits', uid = 'ac' + (++seq);
    const item = opts.item || {}, data = item.data || {};
    let st = { connected: data.provider === 'apple' && !!data.connected_at, account: data.apple_account || '', calendar: data.apple_calendar || '',
      calendars: [], at: data.connected_at || '', form: false, confirm: false, busy: false, note: null };
    const call = async (action, payload) => {
      const r = await B.appleCalendar(opts.tenantId, action, payload || {});
      if (!r || r.ok !== true) throw (r || { error: 'runtime_error' });
      return r;
    };
    const take = r => { st.connected = !!r.connected; st.account = r.account || st.account; st.calendar = (r.calendar && r.calendar.name) || st.calendar;
      st.calendars = Array.isArray(r.calendars) ? r.calendars : st.calendars; st.calId = (r.calendar && r.calendar.id) || st.calId; st.at = r.connected_at || st.at; };
    const itemData = () => ({ provider: 'apple', connected_at: st.at || new Date().toISOString(), booking_mode: null, apple_account: st.account, apple_calendar: st.calendar });

    function howTo() {
      const box = el('div', 'applecal__how');
      box.appendChild(el('p', null, 'Apple doesn’t offer a “Sign in with Apple” button for calendars. Instead you create an app-specific password in your Apple Account and enter it here. It takes about 2 minutes.'));
      const ol = el('ol', 'applecal__steps');
      const s1 = el('li'); s1.appendChild(document.createTextNode('On your iPhone or computer, open '));
      const a = el('a', null, 'account.apple.com'); a.href = HELP_URL; a.target = '_blank'; a.rel = 'noopener noreferrer'; s1.appendChild(a);
      s1.appendChild(document.createTextNode(' and sign in.')); ol.appendChild(s1);
      const step = parts => { const li = el('li'); parts.forEach(p => li.appendChild(typeof p === 'string' ? document.createTextNode(p) : el(p[0], p[2] || null, p[1]))); ol.appendChild(li); };
      step(['Open ', ['b', 'Sign-In and Security'], ', then ', ['b', 'App-Specific Passwords'], '.']);
      step(['Choose ', ['b', 'Generate an app-specific password'], ' (the + button), name it “Receptionist” and confirm.']);
      step(['Apple shows a password like ', ['span', 'abcd-efgh-ijkl-mnop', 'mono'], '. Copy it and paste it below.']);
      box.appendChild(ol);
      box.appendChild(el('p', 'hint', 'Don’t see App-Specific Passwords? Turn on two-factor authentication for your Apple Account first (Sign-In and Security → Two-Factor Authentication).'));
      const n = el('p', 'notice', 'Good to know: Apple doesn’t let an app-specific password be limited to the calendar. We use it only for your calendar: to see when you’re busy and to add the bookings your receptionist makes. We store it encrypted, never show it again, and you can delete it here or at account.apple.com at any time. It is not your Apple Account password: never enter that one here.');
      n.setAttribute('role', 'note'); box.appendChild(n);
      return box;
    }

    function form() {
      const f = el('form', 'applecal__form'); f.noValidate = true; f.autocomplete = 'off'; f.dataset.applecal = 'form';
      const field = (id, label, hint, attrs) => {
        const w = el('div', 'field'), l = el('label', null, label); l.htmlFor = id; w.appendChild(l);
        const h = el('span', 'hint', hint); h.id = id + 'H'; w.appendChild(h);
        const i = el('input', 'input'); i.id = id; i.setAttribute('aria-describedby', h.id); Object.keys(attrs).forEach(k => i.setAttribute(k, attrs[k])); w.appendChild(i);
        f.appendChild(w); return i;
      };
      const email = field(uid + 'Id', 'Apple Account email (your Apple ID)', 'The email you sign in to iCloud with, for example name@icloud.com.',
        { type: 'email', inputmode: 'email', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', maxlength: '320', 'data-applecal': 'id' });
      const pw = field(uid + 'Pw', 'App-specific password', '16 letters in four groups, like abcd-efgh-ijkl-mnop. Not your regular Apple Account password.',
        { type: 'password', autocomplete: 'off', autocapitalize: 'none', autocorrect: 'off', spellcheck: 'false', maxlength: '64', 'data-applecal': 'pw' });
      const show = el('label', 'check applecal__show'), cb = el('input'); cb.type = 'checkbox'; cb.dataset.applecal = 'show';
      show.appendChild(cb); show.appendChild(el('span', null, 'Show the password while I type'));
      cb.addEventListener('change', () => { pw.type = cb.checked ? 'text' : 'password'; });
      f.appendChild(show);
      const row = el('div', 'btn-row'), go = el('button', 'btn btn--primary btn--sm', 'Test and connect'); go.type = 'submit'; go.dataset.applecal = 'connect'; row.appendChild(go);
      if (st.connected) { const back = el('button', 'btn btn--ghost btn--sm', 'Cancel'); back.type = 'button'; back.addEventListener('click', () => { st.form = false; render(); }); row.appendChild(back); }
      f.appendChild(row);
      const out = el('div', 'applecal__msg'); out.setAttribute('aria-live', 'polite'); out.dataset.applecal = 'msg'; f.appendChild(out);
      f.addEventListener('submit', async e => {
        e.preventDefault();
        if (st.busy) return;
        st.note = null;
        const id = email.value.trim(), secret = normalize(pw.value);
        if (!EMAIL_RX.test(id)) { msg(out, MSG.bad_apple_id, 'err'); email.focus(); return; }
        if (!secret) { pw.value = ''; msg(out, MSG.bad_password_format, 'err'); pw.focus(); return; }   // never sent anywhere
        st.busy = true; go.disabled = true; msg(out, 'Checking with Apple…', 'info');
        pw.value = ''; cb.checked = false; pw.type = 'password';   // the box is emptied before the answer comes back
        try {
          take(await call('connect', { apple_id: id, app_password: secret }));
          await B.updateOnboarding(item.id, 'done', itemData());
          st.form = false; st.busy = false;
          st.note = { text: 'Connected. Your receptionist can now ' + book + ' into your Apple Calendar.', kind: 'ok' };
          render();
          if (opts.onChange) opts.onChange('connected');
        } catch (err) { st.busy = false; go.disabled = false; msg(out, errText(err), 'err'); }
      });
      return f;
    }

    function connectedView() {
      const box = el('div', 'applecal__on');
      const p = el('div', 'notice notice--ok'), line = el('span'); p.setAttribute('role', 'status'); p.dataset.applecal = 'status';
      line.appendChild(document.createTextNode('Connected as ')); line.appendChild(el('b', null, st.account || 'your Apple Account'));
      line.appendChild(document.createTextNode(st.calendar ? '. Your receptionist books into “' + st.calendar + '”.' : '.'));
      p.appendChild(line); box.appendChild(p);
      if (st.calendars.length > 1) {
        const w = el('div', 'field'), l = el('label', null, 'Calendar to book into'), sel = el('select', 'input'); sel.id = uid + 'Cal'; l.htmlFor = sel.id; sel.dataset.applecal = 'calendar';
        st.calendars.forEach(c => { const o = el('option', null, c.name); o.value = c.id; if (c.id === st.calId || (!st.calId && c.name === st.calendar)) o.selected = true; sel.appendChild(o); });
        w.appendChild(l); w.appendChild(sel); box.appendChild(w);
        sel.addEventListener('change', async () => {
          sel.disabled = true; st.note = null;
          try { take(await call('calendar', { calendar_id: sel.value })); await B.updateOnboarding(item.id, null, itemData()); st.note = { text: 'Saved. New bookings go into “' + st.calendar + '”.', kind: 'ok' }; }
          catch (err) { st.note = { text: errText(err), kind: 'err' }; }
          render();
        });
      }
      const row = el('div', 'btn-row');
      const test = el('button', 'btn btn--ghost btn--sm', 'Test connection'); test.type = 'button'; test.dataset.applecal = 'test';
      const again = el('button', 'btn btn--ghost btn--sm', 'Use a new password'); again.type = 'button'; again.dataset.applecal = 'again';
      const off = el('button', 'btn btn--ghost btn--sm', 'Disconnect'); off.type = 'button'; off.dataset.applecal = 'disconnect';
      row.appendChild(test); row.appendChild(again); row.appendChild(off); box.appendChild(row);
      const out = el('div', 'applecal__msg'); out.setAttribute('aria-live', 'polite'); out.dataset.applecal = 'msg'; box.appendChild(out);
      if (st.note) msg(out, st.note.text, st.note.kind);   // the last result stays until the next action (a later redraw keeps it)
      test.addEventListener('click', async () => {
        if (st.busy) return;
        st.busy = true; st.note = null; test.disabled = true; msg(out, 'Checking with Apple…', 'info');
        try {
          const r = await call('test'); take(r);
          const n = r.events_next_7_days;
          st.note = { text: 'It works. We can read your calendar' + (typeof n === 'number' ? ': ' + n + (n === 1 ? ' event' : ' events') + ' in the next 7 days' : '') + '.', kind: 'ok' };
        } catch (err) {
          st.note = { text: (err && err.error) === 'auth_failed' ? 'Apple no longer accepts the saved app-specific password (it may have been removed in your Apple Account). Press “Use a new password” and enter a new one.' : errText(err), kind: 'err' };
        }
        st.busy = false; render();
      });
      again.addEventListener('click', () => { st.note = null; st.form = true; render(); });
      off.addEventListener('click', () => { st.note = null; st.confirm = true; render(); });
      if (st.confirm) {
        const c = el('div', 'notice applecal__confirm'); c.setAttribute('role', 'group'); c.setAttribute('aria-label', 'Disconnect Apple Calendar');
        c.appendChild(el('p', null, 'Disconnect Apple Calendar? We delete the saved email and app-specific password. Your receptionist stops booking and takes messages until you connect a calendar again.'));
        const r2 = el('div', 'btn-row');
        const yes = el('button', 'btn btn--primary btn--sm', 'Yes, disconnect'); yes.type = 'button'; yes.dataset.applecal = 'disconnect-yes';
        const no = el('button', 'btn btn--ghost btn--sm', 'Keep it connected'); no.type = 'button';
        r2.appendChild(yes); r2.appendChild(no); c.appendChild(r2); box.appendChild(c);
        no.addEventListener('click', () => { st.confirm = false; render(); });
        yes.addEventListener('click', async () => {
          yes.disabled = true; no.disabled = true;
          try {
            // first the setting (the receptionist stops offering times), then the saved sign-in is deleted
            await B.updateOnboarding(item.id, 'done', { booking_mode: 'messages_only', provider: null, connected_at: null, apple_account: null, apple_calendar: null });
            await call('disconnect');
            st = Object.assign(st, { connected: false, account: '', calendar: '', calendars: [], at: '', confirm: false, form: false,
              note: { text: 'Disconnected. We deleted your saved Apple sign-in, and your receptionist now takes messages only. You can also remove the app-specific password at account.apple.com.', kind: 'ok' } });
            render();
            if (opts.onChange) opts.onChange('disconnected');
          } catch (err) { st.confirm = false; st.note = { text: errText(err), kind: 'err' }; render(); }
        });
      }
      return box;
    }

    function render() {
      host.textContent = '';
      host.classList.add('applecal');
      if (!opts.tenantId) { host.appendChild(el('p', 'muted', 'This form turns on once we’ve set up your receptionist — we’ll email you.')); return; }
      if (st.connected && !st.form) { host.appendChild(connectedView()); return; }
      if (st.note) { const o = el('div', 'applecal__msg'); o.dataset.applecal = 'msg'; msg(o, st.note.text, st.note.kind); host.appendChild(o); }
      host.appendChild(howTo());
      host.appendChild(form());
    }
    render();
    // the calendar list (for the "Calendar to book into" choice) comes from the server: names and ids only
    if (st.connected && opts.tenantId) call('status').then(r => {
      if (st.form || st.confirm || st.busy) return;
      if (r.connected) take(r);
      else { st.connected = false; st.note = { text: 'Apple Calendar is no longer connected. Enter a new app-specific password to connect it again.', kind: 'err' }; }
      render();
    }).catch(() => { /* the saved line stays */ });
    return { refresh: render };
  }

  window.AppleCalendar = { mount, normalize, errText, MSG };
})();
