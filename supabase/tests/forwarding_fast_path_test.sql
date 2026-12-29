-- Call forwarding, the fast path (20261204100100_us_forwarding_fast_path.sql): the check call's begin / result, the three
-- states, the server-owned proof keys, the rate limit, own number, "I've set it up", a real forwarded call as proof, the
-- steps e-mail, the one reminder, the quiet notice, silent re-checks and the admin read.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with FORWARDING_FAST_PATH_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/forwarding_fast_path_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); ub uuid := gen_random_uuid(); uc uuid := gen_random_uuid(); ad uuid := gen_random_uuid();
  ud uuid := gen_random_uuid(); cd uuid; td uuid; idd uuid; cl public.clients;
  r jsonb; ca uuid; ta uuid; cb uuid; tb uuid; cc uuid; tc uuid; it public.onboarding_items; ia uuid; ib uuid; ic uuid;
  n int; c int := 0; pid text; ctx jsonb; oid bigint; i int;
  svc constant text := 'service_role';
begin
  insert into auth.users (id, email) values (ua, 'fp-a@example.com'), (ub, 'fp-b@example.com'), (uc, 'fp-c@example.com'), (ad, 'fp-admin@example.com');
  update public.profiles set company = 'Probe HVAC', phone = '(713) 555-0130', full_name = 'Dana Probe' where id = ua;
  update public.profiles set company = 'Own Number Salon', phone = '(713) 555-0131' where id = ub;
  update public.profiles set company = 'Every Call Plumbing', phone = '(713) 555-0132' where id = uc;
  update public.profiles set is_admin = true where id = ad;
  update private.settings set billing_mock_enabled = true, forwarding_probe_min_gap_s = 20 where id = 1;

  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14); ca := (r ->> 'client_id')::uuid; ta := (r ->> 'tenant_id')::uuid;
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_STARTER', 14); cb := (r ->> 'client_id')::uuid; tb := (r ->> 'tenant_id')::uuid;
  perform set_config('request.jwt.claims', json_build_object('sub', uc, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_STARTER', 14); cc := (r ->> 'client_id')::uuid; tc := (r ->> 'tenant_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select id into ia from public.onboarding_items where client_id = ca and key = 'forward_calls';
  select id into ib from public.onboarding_items where client_id = cb and key = 'forward_calls';
  select id into ic from public.onboarding_items where client_id = cc and key = 'forward_calls';

  -- ================================================================ no number yet: nothing can be checked
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  begin perform public.forwarding_check_begin(ia); raise exception 'FAIL check without a number';
  exception when sqlstate 'P0001' then if sqlerrm <> 'no_forwarding_number' then raise; end if; end; c := c + 1;
  begin perform public.forwarding_use_own_number(ia); raise exception 'FAIL own number without a number';
  exception when sqlstate 'P0001' then if sqlerrm <> 'no_forwarding_number' then raise; end if; end; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.tenants set twilio_number = '+17135550190' where id = ta;
  update public.tenants set twilio_number = '+17135550191' where id = tb;
  update public.tenants set twilio_number = '+17135550192' where id = tc;

  -- ================================================================ the proof keys are server-owned
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  begin perform public.update_onboarding_item(ia, 'done', '{}'::jsonb); raise exception 'FAIL a client marked forwarding done by hand';
  exception when sqlstate 'P0001' then if sqlerrm <> 'forwarding_not_verified' then raise; end if; end; c := c + 1;
  it := public.update_onboarding_item(ia, null, '{"verified": "probe", "connected_at": "2026-01-01", "probe": {"outcome": "forwarded"}, "mode": "own_number", "carrier": "verizon", "skipped_at": "2026-12-01T10:00:00Z"}'::jsonb);
  if it.data ? 'verified' or it.data ? 'connected_at' or it.data ? 'probe' or it.data ? 'mode' then raise exception 'FAIL a client wrote a proof key %', it.data; end if; c := c + 1;
  if it.data ->> 'carrier' <> 'verizon' or it.data ->> 'skipped_at' is null then raise exception 'FAIL the owner''s own keys were dropped %', it.data; end if; c := c + 1;
  it := public.update_onboarding_item(ia, null, '{"mode": "all"}'::jsonb);
  if it.data ->> 'mode' <> 'all' then raise exception 'FAIL the owner cannot choose every call'; end if; c := c + 1;
  it := public.update_onboarding_item(ia, null, '{"mode": "missed"}'::jsonb);
  if private.forwarding_state(it.status::text, it.data) <> 'not_connected' then raise exception 'FAIL fresh state'; end if; c := c + 1;
  -- another client's item is not theirs
  begin perform public.forwarding_check_begin(ib); raise exception 'FAIL checked another client''s item';
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform public.forwarding_mark_set(ia); raise exception 'FAIL said "it is set" before any check';
  exception when sqlstate 'P0001' then if sqlerrm <> 'check_first' then raise; end if; end; c := c + 1;

  -- ================================================================ the check call: begin, rate limit, result
  r := public.forwarding_check_begin(ia); pid := r ->> 'probe_id';
  if r ->> 'business_phone' <> '+17135550130' or r ->> 'number' <> '+17135550190' or r ->> 'mode' <> 'missed' or (r ->> 'tenant_id')::uuid <> ta then
    raise exception 'FAIL begin answer %', r; end if; c := c + 1;
  select * into it from public.onboarding_items where id = ia;
  if it.data #>> '{probe,id}' <> pid or it.data #>> '{probe,status}' <> 'requested' or it.data ->> 'test_started_at' is null
     or (it.data ->> 'check_attempts')::int <> 1 or jsonb_array_length(it.data -> 'probe_log') <> 1 then raise exception 'FAIL begin stamp %', it.data; end if; c := c + 1;
  begin perform public.forwarding_check_begin(ia); raise exception 'FAIL two checks back to back';
  exception when sqlstate 'P0001' then if sqlerrm <> 'check_too_soon' then raise; end if; end; c := c + 1;
  -- the result is the runtime's to write
  begin perform public.runtime_forwarding_result(ta, pid, 'forwarded', '{}'::jsonb); raise exception 'FAIL a client wrote a check result';
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform public.runtime_forwarding_due(5); raise exception 'FAIL a client read the due list';
  exception when insufficient_privilege then null; end; c := c + 1;

  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  if not public.runtime_forwarding_result(ta, pid, 'ringing', '{"from": "+12025550143"}'::jsonb) then raise exception 'FAIL ringing'; end if;
  select * into it from public.onboarding_items where id = ia;
  if it.data #>> '{probe,status}' <> 'ringing' or it.data #>> '{probe,from}' <> '+12025550143' or it.status = 'done' then raise exception 'FAIL ringing stamp %', it.data; end if; c := c + 1;
  if public.runtime_forwarding_result(ta, 'another-probe', 'forwarded', '{}'::jsonb) then raise exception 'FAIL an old check''s result was taken'; end if; c := c + 1;
  -- it rang out: not connected, a fail is counted, nothing is marked done
  if not public.runtime_forwarding_result(ta, pid, 'no_answer', '{"call_status": "no-answer"}'::jsonb) then raise exception 'FAIL no_answer'; end if;
  select * into it from public.onboarding_items where id = ia;
  if it.status = 'done' or it.data #>> '{probe,outcome}' <> 'no_answer' or (it.data ->> 'check_fails')::int <> 1 or it.data ? 'lost_at' then
    raise exception 'FAIL no_answer stamp %', it.data; end if; c := c + 1;
  if public.runtime_forwarding_result(ta, pid, 'forwarded', '{}'::jsonb) then raise exception 'FAIL a second result for one check'; end if; c := c + 1;
  begin perform public.runtime_forwarding_result(ta, pid, 'hacked', '{}'::jsonb); raise exception 'FAIL unknown outcome';
  exception when sqlstate 'P0001' then if sqlerrm <> 'bad_outcome' then raise; end if; end; c := c + 1;

  -- "I've set it up" after a tried check: done for go-live, shown as not confirmed, the admin is told once
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  it := public.forwarding_mark_set(ia);
  if it.status <> 'done' or it.data ->> 'verified' <> 'owner_said' or private.forwarding_state(it.status::text, it.data) <> 'unconfirmed' then
    raise exception 'FAIL owner said %', it.data; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select count(*) into n from private.email_outbox o where o.template = 'admin_provisioning_alert' and o.entity_id = ca
     and o.payload ->> 'error' like '%UNVERIFIED%' and o.payload ->> 'error' like '%Not confirmed yet%';
  if n <> 1 then raise exception 'FAIL admin mail for an unconfirmed step (%)', n; end if; c := c + 1;
  select count(*) into n from public.events e where e.type = 'forwarding_self_confirmed' and e.entity_id = ca and not e.client_visible and e.payload ->> 'how' = 'owner_said';
  if n <> 1 then raise exception 'FAIL admin-only event (%)', n; end if; c := c + 1;

  -- the next check comes back: connected, with the proof
  update public.onboarding_items set data = data - 'probe_log' where id = ia;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(ia); pid := r ->> 'probe_id';
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  perform public.runtime_forwarding_result(ta, pid, 'ringing', '{"from": "+12025550143"}'::jsonb);
  perform public.runtime_forwarding_result(ta, pid, 'forwarded', '{"proof": {"caller_id": true, "forwarded_from": null}}'::jsonb);
  select * into it from public.onboarding_items where id = ia;
  if it.status <> 'done' or it.data ->> 'verified' <> 'probe' or it.data ? 'unverified' or it.data ->> 'connected_at' is null
     or (it.data #>> '{probe,proof,caller_id}')::boolean is not true or private.forwarding_state(it.status::text, it.data) <> 'connected' then
    raise exception 'FAIL connected by the check %', it.data; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select count(*) into n from public.events e where e.type = 'forwarding_test_passed' and e.entity_id = ia and e.payload ->> 'verified' = 'probe' and e.client_visible;
  if n <> 1 then raise exception 'FAIL passed event (%)', n; end if; c := c + 1;

  -- a later check that does not come back ("Not connected"): the step goes back to "to do" (20261204100300), no longer shown as
  -- working; nothing is un-lived
  update public.onboarding_items set data = data - 'probe_log' where id = ia;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(ia); pid := r ->> 'probe_id';
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  perform public.runtime_forwarding_result(ta, pid, 'answered_elsewhere', '{"answered_by": "machine_start"}'::jsonb);
  select * into it from public.onboarding_items where id = ia;
  if it.status <> 'todo' or it.data ->> 'lost_at' is null or private.forwarding_state(it.status::text, it.data) <> 'not_connected'
     or it.data #>> '{probe,answered_by}' <> 'machine_start' or it.data ->> 'verified' <> 'probe' then raise exception 'FAIL lost %', it.data; end if; c := c + 1;
  -- a step still done with lost_at (written before 20261204100300, or by an admin) is never shown as connected either
  if private.forwarding_state('done', '{"verified": "probe", "lost_at": "2026-12-01T10:00:00Z"}'::jsonb) <> 'not_connected' then
    raise exception 'FAIL a done step with lost_at shown as connected'; end if; c := c + 1;
  -- (the next block expects the connected step it had: put it back as the check left it before)
  perform private.forwarding_write(ia, 'done', '{}'::jsonb);
  -- a result that says nothing (dry run / could not be placed / a number we do not dial) changes no proof
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.onboarding_items set data = (data - 'probe_log' - 'lost_at') where id = ia;
  foreach pid in array array['manual', 'failed', 'blocked_number'] loop
    update public.onboarding_items set data = data - 'probe_log' where id = ia;
    perform set_config('role', 'authenticated', true);
    perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
    r := public.forwarding_check_begin(ia);
    perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
    perform public.runtime_forwarding_result(ta, r ->> 'probe_id', pid, '{}'::jsonb);
    select * into it from public.onboarding_items where id = ia;
    if private.forwarding_state(it.status::text, it.data) <> 'connected' or it.data #>> '{probe,outcome}' <> pid then raise exception 'FAIL % changed the proof %', pid, it.data; end if;
    perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  end loop; c := c + 1;

  -- the cap per hour
  update private.settings set forwarding_probe_min_gap_s = 1 where id = 1;
  update public.onboarding_items set data = data || jsonb_build_object('probe_log', (select jsonb_agg(now() - make_interval(mins => g)) from generate_series(2, 11) g)) where id = ia;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  begin perform public.forwarding_check_begin(ia); raise exception 'FAIL eleventh check in an hour';
  exception when sqlstate 'P0001' then if sqlerrm <> 'check_limit' then raise; end if; end; c := c + 1;
  -- the cap per day: 10 checks (20261204100200, was 25), even when no hour reaches its own cap
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if (select forwarding_probe_max_per_day from private.settings where id = 1) <> 10 then raise exception 'FAIL daily cap is not 10'; end if; c := c + 1;
  select data into ctx from public.onboarding_items where id = ia;
  update public.onboarding_items set data = data || jsonb_build_object('probe_log', (select jsonb_agg(now() - make_interval(hours => g)) from generate_series(2, 10) g)) where id = ia;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  perform public.forwarding_check_begin(ia);   -- nine earlier today, none in the last hour: the tenth is allowed
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.onboarding_items set data = data || jsonb_build_object('probe_log', (select jsonb_agg(now() - make_interval(hours => g)) from generate_series(2, 11) g)) where id = ia;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  begin perform public.forwarding_check_begin(ia); raise exception 'FAIL an eleventh check in a day';
  exception when sqlstate 'P0001' then if sqlerrm <> 'check_limit' then raise; end if; end; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.onboarding_items set data = ctx where id = ia;   -- as the hourly test left it
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);

  -- ================================================================ B: our number is the business number
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  it := public.forwarding_use_own_number(ib);
  if it.status <> 'done' or it.data ->> 'mode' <> 'own_number' or private.forwarding_state(it.status::text, it.data) <> 'connected' then
    raise exception 'FAIL own number %', it.data; end if; c := c + 1;
  begin perform public.forwarding_check_begin(ib); raise exception 'FAIL a check call for an own-number account';
  exception when sqlstate 'P0001' then if sqlerrm <> 'own_number' then raise; end if; end; c := c + 1;
  it := public.forwarding_reset(ib);
  if it.status <> 'todo' or it.data ? 'mode' or it.data ? 'verified' then raise exception 'FAIL reset %', it.data; end if; c := c + 1;
  it := public.forwarding_use_own_number(ib);

  -- ================================================================ C: a real call through the business line is proof, any time
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  insert into public.calls (tenant_id, call_sid, from_e164, started_at, forwarded_from) values (tc, 'CA-fp-real', '+12815550177', now(), '7135550132');
  select * into it from public.onboarding_items where id = ic;
  if it.status <> 'done' or it.data ->> 'verified' <> 'forwarded_from' or private.forwarding_state(it.status::text, it.data) <> 'connected' then
    raise exception 'FAIL a real forwarded call outside any test %', it.data; end if; c := c + 1;
  -- a call without forwarding data proves nothing; one from another line neither
  select count(*) into n from public.events e where e.type = 'forwarding_test_passed' and e.entity_id = ic;
  insert into public.calls (tenant_id, call_sid, from_e164, started_at) values (tc, 'CA-fp-plain', '+12815550178', now());
  insert into public.calls (tenant_id, call_sid, from_e164, started_at, forwarded_from) values (tc, 'CA-fp-real2', '+12815550179', now(), '7135550132');
  if (select count(*) from public.events e where e.type = 'forwarding_test_passed' and e.entity_id = ic) <> n then raise exception 'FAIL passed event repeated per call'; end if; c := c + 1;
  -- own-number accounts are never touched by the trigger
  insert into public.calls (tenant_id, call_sid, from_e164, started_at) values (tb, 'CA-fp-own', '+12815550170', now());
  select * into it from public.onboarding_items where id = ib;
  if it.data ->> 'verified' <> 'own_number' then raise exception 'FAIL own number touched %', it.data; end if; c := c + 1;

  -- ================================================================ go-live: proof or the owner's word completes the step; a skip does not
  select status into pid from public.clients where id = ca;
  if (select count(*) from public.onboarding_items o where o.client_id = ca and o.key not in ('tools', 'sms') and o.status <> 'done') = 0 then
    raise exception 'FAIL test setup: other steps should still be open'; end if;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  perform public.forwarding_reset(ia);
  it := public.update_onboarding_item(ia, null, jsonb_build_object('skipped_at', now()));
  if it.status <> 'todo' or private.forwarding_state(it.status::text, it.data) <> 'not_connected' then raise exception 'FAIL a skip completed the step'; end if; c := c + 1;

  -- ================================================================ the steps e-mail
  it := public.update_onboarding_item(ia, null, '{"carrier": "tmobile", "mode": "missed"}'::jsonb);
  r := public.forwarding_send_steps(ia);
  if (r ->> 'queued')::boolean is not true or (r ->> 'to_other')::boolean then raise exception 'FAIL steps mail %', r; end if; c := c + 1;
  r := public.forwarding_send_steps(ia);
  if (r ->> 'queued')::boolean then raise exception 'FAIL the same mail twice in an hour'; end if; c := c + 1;
  r := public.forwarding_send_steps(ia, 'Owner@Example.com ');
  if (r ->> 'queued')::boolean is not true or (r ->> 'to_other')::boolean is not true then raise exception 'FAIL steps to the account owner %', r; end if; c := c + 1;
  begin perform public.forwarding_send_steps(ia, 'not an email'); raise exception 'FAIL bad address';
  exception when sqlstate 'P0001' then if sqlerrm <> 'bad_email' then raise; end if; end; c := c + 1;
  for i in 1..3 loop perform public.forwarding_send_steps(ia, 'o' || i || '@example.com'); end loop;
  begin perform public.forwarding_send_steps(ia, 'sixth@example.com'); raise exception 'FAIL sixth steps mail in a day';
  exception when sqlstate 'P0001' then if sqlerrm <> 'email_limit' then raise; end if; end; c := c + 1;

  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_steps' and o.entity_id = ca and not (o.payload ? 'to_email');
  ctx := private.email_context(oid);
  if ctx ->> 'to' <> 'fp-a@example.com' or ctx ->> 'tenant_number' <> '+17135550190' or ctx #>> '{forwarding,carrier}' <> 'tmobile'
     or ctx #>> '{forwarding,mode}' <> 'missed' or ctx #>> '{profile,full_name}' <> 'Dana Probe' or ctx #> '{forwarding,asked_by}' <> 'null'::jsonb then
    raise exception 'FAIL steps mail context %', ctx; end if; c := c + 1;
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_steps' and o.payload ->> 'to_email' = 'owner@example.com';
  ctx := private.email_context(oid);
  if ctx ->> 'to' <> 'owner@example.com' or ctx #>> '{forwarding,asked_by}' <> 'Dana Probe' or ctx #> '{profile,full_name}' <> 'null'::jsonb then
    raise exception 'FAIL account-owner mail context %', ctx; end if; c := c + 1;
  if (select audience from private.email_outbox where id = oid) <> 'client' then raise exception 'FAIL audience'; end if; c := c + 1;
  -- every other template still goes through the earlier context function
  select o.id into oid from private.email_outbox o where o.template = 'admin_provisioning_alert' and o.entity_id = ca limit 1;
  if private.email_context(oid) -> 'client' ->> 'id' <> ca::text then raise exception 'FAIL earlier templates lost their context'; end if; c := c + 1;
  if not ('trial_welcome' = any (private.email_templates()) and 'forwarding_reminder' = any (private.email_templates())) then raise exception 'FAIL template list'; end if; c := c + 1;

  -- ================================================================ ONE automatic reminder, after the delay, only while not connected
  delete from private.email_outbox where template = 'forwarding_reminder';
  if private.enqueue_forwarding_reminders(now() + interval '2 hours') <> 0 then raise exception 'FAIL reminder before the delay'; end if; c := c + 1;
  -- an account that has not started the step (and still has other steps open) gets no forwarding steps yet
  select data into r from public.onboarding_items where id = ia;
  update public.onboarding_items set data = data - 'carrier' - 'skipped_at' - 'check_attempts' where id = ia;
  if private.enqueue_forwarding_reminders(now() + interval '25 hours') <> 0 then raise exception 'FAIL reminder for a setup that has not begun'; end if; c := c + 1;
  update public.onboarding_items set data = r where id = ia;
  n := private.enqueue_forwarding_reminders(now() + interval '25 hours');
  if n <> 1 then raise exception 'FAIL reminders queued: % (A is not connected; B is own number; C is connected)', n; end if; c := c + 1;
  if private.enqueue_forwarding_reminders(now() + interval '30 days') <> 0 then raise exception 'FAIL a second automatic reminder'; end if; c := c + 1;
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_reminder' and o.entity_id = ca;
  if private.email_context(oid) ? 'skip' then raise exception 'FAIL reminder skipped while not connected'; end if; c := c + 1;
  update private.settings set forwarding_reminder_enabled = false where id = 1;
  update public.onboarding_items set data = data - 'reminder_queued_at' where id = ia; delete from private.email_outbox where template = 'forwarding_reminder';
  if private.enqueue_forwarding_reminders(now() + interval '25 hours') <> 0 then raise exception 'FAIL reminder with the switch off'; end if; c := c + 1;
  update private.settings set forwarding_reminder_enabled = true where id = 1;
  perform private.enqueue_forwarding_reminders(now() + interval '25 hours');
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_reminder' and o.entity_id = ca;
  -- connected before the mail goes out: skipped at send time
  perform private.forwarding_write(ia, 'done', '{"verified": "probe"}'::jsonb);
  if private.email_context(oid) ->> 'skip' is distinct from 'not_needed' then raise exception 'FAIL reminder sent to a connected account'; end if; c := c + 1;

  -- ================================================================ the quiet notice (C: connected, live, used to get calls)
  update public.clients set status = 'live' where id = cc;
  delete from public.calls where tenant_id = tc;
  insert into public.calls (tenant_id, call_sid, from_e164, started_at)
    select tc, 'CA-fp-q' || g, '+12815550100', timestamptz '2026-12-07 15:00+00' - make_interval(days => g) from generate_series(0, 9) g;   -- last call Monday Dec 7
  if private.business_days_between(timestamptz '2026-12-04 15:00+00', timestamptz '2026-12-08 15:00+00') <> 2 then raise exception 'FAIL business days over a weekend'; end if; c := c + 1;
  if private.enqueue_forwarding_quiet(timestamptz '2026-12-09 15:00+00') <> 0 then raise exception 'FAIL quiet notice after two business days'; end if; c := c + 1;
  -- 10 calls in 30 days: usual gap 3 days, so the notice waits for 4 x 3 = 12 -> capped at 10 business days
  if private.enqueue_forwarding_quiet(timestamptz '2026-12-16 15:00+00') <> 0 then raise exception 'FAIL quiet notice ignores the account''s rhythm'; end if; c := c + 1;
  if private.enqueue_forwarding_quiet(timestamptz '2026-12-21 15:00+00') <> 1 then raise exception 'FAIL quiet notice not queued'; end if; c := c + 1;
  if private.enqueue_forwarding_quiet(timestamptz '2026-12-22 15:00+00') <> 0 then raise exception 'FAIL quiet notice repeated'; end if; c := c + 1;
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_quiet' and o.entity_id = cc;
  ctx := private.email_context(oid);
  if ctx #>> '{forwarding,reason}' <> 'quiet' or (ctx #>> '{forwarding,since}')::timestamptz <> timestamptz '2026-12-07 15:00+00' then raise exception 'FAIL quiet context %', ctx; end if; c := c + 1;
  -- a busy account (a call every day) is told after 3 business days; an account with few calls never
  delete from private.email_outbox where template = 'forwarding_quiet'; update public.onboarding_items set data = data - 'quiet_alert_at' where id = ic;
  insert into public.calls (tenant_id, call_sid, from_e164, started_at)
    select tc, 'CA-fp-r' || g, '+12815550100', timestamptz '2026-12-07 16:00+00' - make_interval(hours => g * 12) from generate_series(0, 39) g;
  if private.enqueue_forwarding_quiet(timestamptz '2026-12-09 16:00+00') <> 0 or private.enqueue_forwarding_quiet(timestamptz '2026-12-10 16:00+00') <> 1 then
    raise exception 'FAIL busy account: notice after 3 business days'; end if; c := c + 1;
  -- own-number accounts and accounts that are not connected are never told
  update public.clients set status = 'live' where id = cb;
  delete from public.calls where tenant_id = tb;   -- the own-number call above was made at now(): the result must not depend on today's date
  insert into public.calls (tenant_id, call_sid, from_e164, started_at)
    select tb, 'CA-fp-o' || g, '+12815550100', timestamptz '2026-12-07 16:00+00' - make_interval(hours => g * 12) from generate_series(0, 39) g;
  delete from private.email_outbox where template = 'forwarding_quiet'; update public.onboarding_items set data = data - 'quiet_alert_at' where id = ic;
  if private.enqueue_forwarding_quiet(timestamptz '2026-12-20 16:00+00') <> 1 then raise exception 'FAIL an own-number account got a quiet notice'; end if; c := c + 1;

  -- ================================================================ silent re-checks: "every call" accounts only
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  if jsonb_array_length(public.runtime_forwarding_due(5)) <> 0 then raise exception 'FAIL a missed-calls account is re-checked silently'; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.onboarding_items set data = data || '{"mode": "all"}'::jsonb where id = ic;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.runtime_forwarding_due(5);
  if jsonb_array_length(r) <> 1 or r #>> '{0,tenant_id}' <> tc::text or r #>> '{0,mode}' <> 'all' or r #>> '{0,business_phone}' <> '+17135550132' then
    raise exception 'FAIL due list %', r; end if; c := c + 1;
  if jsonb_array_length(public.runtime_forwarding_due(5)) <> 0 then raise exception 'FAIL the same re-check handed out twice'; end if; c := c + 1;
  -- it does not come back: the owner is told, the state is red
  perform public.runtime_forwarding_result(tc, r #>> '{0,probe_id}', 'no_answer', '{}'::jsonb);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into it from public.onboarding_items where id = ic;
  if private.forwarding_state(it.status::text, it.data) <> 'not_connected' then raise exception 'FAIL silent re-check failed but still connected'; end if; c := c + 1;
  select count(*) into n from private.email_outbox o where o.template = 'forwarding_quiet' and o.entity_id = cc and o.payload ->> 'reason' = 'check_failed';
  if n <> 1 then raise exception 'FAIL no mail after a failed silent re-check (%)', n; end if; c := c + 1;
  if it.status <> 'todo' then raise exception 'FAIL a failed silent re-check left the step done (%)', it.status; end if; c := c + 1;
  if (select status from public.clients where id = cc) <> 'live' then raise exception 'FAIL a failed re-check un-lived the account'; end if; c := c + 1;
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_quiet' and o.entity_id = cc and o.payload ->> 'reason' = 'check_failed';
  ctx := private.email_context(oid);
  if ctx ? 'skip' or ctx #>> '{forwarding,reason}' <> 'check_failed' then raise exception 'FAIL check_failed mail skipped with the step to do %', ctx; end if; c := c + 1;

  -- ================================================================ the admin sees the same three states
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  r := public.admin_subscriptions_extra();
  if (select x #>> '{forwarding,state}' from jsonb_array_elements(r) x where x ->> 'client_id' = cb::text) <> 'connected'
     or (select x #>> '{forwarding,mode}' from jsonb_array_elements(r) x where x ->> 'client_id' = cb::text) <> 'own_number'
     or (select x #>> '{forwarding,state}' from jsonb_array_elements(r) x where x ->> 'client_id' = cc::text) <> 'not_connected'
     or (select x #>> '{forwarding,probe_outcome}' from jsonb_array_elements(r) x where x ->> 'client_id' = cc::text) <> 'no_answer' then
    raise exception 'FAIL admin read %', r; end if; c := c + 1;
  -- an admin may close the step by hand (their own call), and it is still not shown as proven
  it := public.update_onboarding_item(ic, 'done', '{"note": "checked by phone"}'::jsonb);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  -- ================================================================ D: go-live never follows a failed check (20261204100300)
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  insert into auth.users (id, email) values (ud, 'fp-d@example.com');
  update public.profiles set company = 'Golive Roofing', phone = '(713) 555-0133' where id = ud;
  update private.settings set forwarding_probe_min_gap_s = 1 where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ud, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_STARTER', 14); cd := (r ->> 'client_id')::uuid; td := (r ->> 'tenant_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.tenants set twilio_number = '+17135550193' where id = td;
  update public.onboarding_items set status = 'done' where client_id = cd and key not in ('forward_calls', 'tools', 'sms');
  select id into idd from public.onboarding_items where client_id = cd and key = 'forward_calls';
  -- a first check that rings out, then "I've set it up": done but "Not confirmed yet" (unchanged) -> testing, the go-live check runs
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ud, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(idd);
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  perform public.runtime_forwarding_result(td, r ->> 'probe_id', 'no_answer', '{}'::jsonb);
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ud, 'role', 'authenticated')::text, true);
  it := public.forwarding_mark_set(idd);
  select * into cl from public.clients where id = cd;
  if it.status <> 'done' or private.forwarding_state(it.status::text, it.data) <> 'unconfirmed' or cl.status <> 'testing' then
    raise exception 'FAIL owner said -> testing: % % %', it.status, private.forwarding_state(it.status::text, it.data), cl.status; end if; c := c + 1;
  -- the next check says "Not connected": the step is "to do" again
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.onboarding_items set data = data - 'probe_log' where id = idd;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ud, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(idd); pid := r ->> 'probe_id';
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  perform public.runtime_forwarding_result(td, pid, 'busy', '{}'::jsonb);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into it from public.onboarding_items where id = idd;
  if it.status <> 'todo' or private.forwarding_state(it.status::text, it.data) <> 'not_connected' or it.data ->> 'lost_at' is null then
    raise exception 'FAIL a failed check left the step %', it; end if; c := c + 1;
  -- the go-live check passes meanwhile: still not live, because call forwarding is not done
  update public.provisioning_jobs set status = 'done', result = '{"passed": true, "failed": []}' where tenant_id = td and kind = 'golive_sim';
  if (select status from public.clients where id = cd) = 'live' then raise exception 'FAIL live after a failed forwarding check'; end if; c := c + 1;
  -- a check that comes back connects it, and go-live follows on its own
  update public.onboarding_items set data = data - 'probe_log' where id = idd;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ud, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(idd); pid := r ->> 'probe_id';
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  perform public.runtime_forwarding_result(td, pid, 'forwarded', '{"proof": {"caller_id": true}}'::jsonb);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into it from public.onboarding_items where id = idd;
  if it.status <> 'done' or private.forwarding_state(it.status::text, it.data) <> 'connected' or (select status from public.clients where id = cd) <> 'live' then
    raise exception 'FAIL connected -> live: % %', it.status, (select status from public.clients where id = cd); end if; c := c + 1;
  -- the service area is an optional extra (the short setup): this home-service account went live without one
  if (select coalesce(jsonb_array_length(t.config #> '{business,service_area_zips}'), 0) + coalesce(jsonb_array_length(t.config #> '{business,service_area_places}'), 0)
        from public.tenants t where t.id = td) <> 0 or (select t.config #>> '{business,niche}' from public.tenants t where t.id = td) is distinct from 'home_services' then
    raise exception 'FAIL expected a home-service account with no service area'; end if; c := c + 1;

  raise exception 'FORWARDING_FAST_PATH_TESTS_PASSED (% checks)', c;
end $$;
