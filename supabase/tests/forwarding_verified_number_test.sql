-- Call forwarding: the automatic check call dials only the account's own verified business number
-- (20261206100000_us_forwarding_verified_number.sql): the sign-up number, a number a real forwarded call came from, or
-- a check an admin starts. Any other number: no dial, the manual test window opens, the check is recorded as blocked.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with FORWARDING_VERIFIED_NUMBER_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/forwarding_verified_number_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); ad uuid := gen_random_uuid();
  r jsonb; ca uuid; ta uuid; ia uuid; it public.onboarding_items; c int := 0; ux uuid; cx uuid; tx uuid; i int;
  svc constant text := 'service_role';
begin
  insert into auth.users (id, email) values (ua, 'fv-a@example.com'), (ad, 'fv-admin@example.com');
  update public.profiles set company = 'Verified HVAC', phone = '(713) 555-0140' where id = ua;
  update public.profiles set is_admin = true where id = ad;
  update private.settings set billing_mock_enabled = true, forwarding_probe_min_gap_s = 20 where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14); ca := (r ->> 'client_id')::uuid; ta := (r ->> 'tenant_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.tenants set twilio_number = '+17135550199' where id = ta;
  select id into ia from public.onboarding_items where client_id = ca and key = 'forward_calls';
  if (select business_phone from public.subscriptions where client_id = ca) <> '+17135550140' then
    raise exception 'FAIL fixture: the sign-up number is not on the subscription'; end if;

  -- ================================================================ the sign-up number is dialled
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(ia);
  if (r ->> 'dial')::boolean is not true or r ->> 'business_phone' <> '+17135550140' then raise exception 'FAIL sign-up number not dialled %', r; end if; c := c + 1;
  select * into it from public.onboarding_items where id = ia;
  if it.data #>> '{probe,status}' <> 'requested' then raise exception 'FAIL probe not requested %', it.data; end if; c := c + 1;

  -- ================================================================ the owner points the business number at someone else
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.tenants set config = jsonb_set(config, '{business,main_phone}', '"+12125550199"') where id = ta;
  update public.onboarding_items set data = data - 'probe_log' where id = ia;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(ia);
  if (r ->> 'dial')::boolean is not false or r ->> 'business_phone' <> '+12125550199' then raise exception 'FAIL unverified number dialled %', r; end if; c := c + 1;
  select * into it from public.onboarding_items where id = ia;
  if it.data #>> '{probe,status}' <> 'done' or it.data #>> '{probe,outcome}' <> 'blocked_number'
     or it.data #>> '{probe,reason}' <> 'unverified_number' or it.data ->> 'test_started_at' is null then
    raise exception 'FAIL an unverified number must be blocked with the manual test open %', it.data; end if; c := c + 1;
  if private.forwarding_state(it.status::text, it.data) <> 'not_connected' then raise exception 'FAIL blocked check changed the state'; end if; c := c + 1;
  -- the runtime cannot be told about it afterwards either (the probe is done)
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  if public.runtime_forwarding_result(ta, it.data #>> '{probe,id}', 'forwarded', '{}'::jsonb) then
    raise exception 'FAIL a blocked check accepted a result'; end if; c := c + 1;

  -- ================================================================ an admin may check the number they set up
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.onboarding_items set data = data - 'probe_log' where id = ia;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(ia);
  if (r ->> 'dial')::boolean is not true then raise exception 'FAIL admin check not dialled %', r; end if; c := c + 1;

  -- ================================================================ a real call forwarded from the new number verifies it
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.onboarding_items set data = data - 'probe_log' where id = ia;
  insert into public.calls (tenant_id, call_sid, from_e164, started_at, forwarded_from) values (ta, 'CA-fv-1', '+12815550177', now(), '2125550199');
  if not private.forwarding_dial_allowed(ca, ta, '+12125550199') then raise exception 'FAIL forwarded call is not proof'; end if; c := c + 1;
  if private.forwarding_dial_allowed(ca, ta, '+13105550100') or private.forwarding_dial_allowed(ca, ta, null) then
    raise exception 'FAIL any other number allowed'; end if; c := c + 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.forwarding_check_begin(ia);
  if (r ->> 'dial')::boolean is not true then raise exception 'FAIL proven number not dialled %', r; end if; c := c + 1;
  -- the owner cannot read or call the helper
  begin perform private.forwarding_dial_allowed(ca, ta, '+13105550100'); raise exception 'FAIL the helper is callable by a client';
  exception when insufficient_privilege then null; end; c := c + 1;

  -- ================================================================ silent re-checks skip an unverified number
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.clients set status = 'live' where id = ca;
  perform private.forwarding_write(ia, 'done', jsonb_build_object('verified', 'probe', 'mode', 'all',
    'probe', jsonb_build_object('id', 'old', 'status', 'done', 'started_at', now() - interval '30 days')));
  update public.tenants set config = jsonb_set(config, '{business,main_phone}', '"+13105550100"') where id = ta;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  if jsonb_array_length(public.runtime_forwarding_due(5)) <> 0 then raise exception 'FAIL silent re-check of an unverified number'; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.tenants set config = jsonb_set(config, '{business,main_phone}', '"+17135550140"') where id = ta;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.runtime_forwarding_due(5);
  if jsonb_array_length(r) <> 1 or r #>> '{0,business_phone}' <> '+17135550140' then raise exception 'FAIL verified re-check missing %', r; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  -- ================================================================ unverified accounts never stall the queue
  -- six "every call" accounts whose number is not verified, each waiting LONGER than the verified one: with the skip after
  -- the LIMIT they would take every place of runtime_forwarding_due(5) forever
  for i in 1 .. 6 loop
    ux := gen_random_uuid();
    insert into auth.users (id, email) values (ux, 'fv-x' || i || '@example.com');
    update public.profiles set company = 'Unverified ' || i, phone = '(713) 555-02' || lpad(i::text, 2, '0') where id = ux;
    perform set_config('role', 'authenticated', true);
    perform set_config('request.jwt.claims', json_build_object('sub', ux, 'role', 'authenticated')::text, true);
    r := public.billing_mock_checkout('FR_STARTER', 14); cx := (r ->> 'client_id')::uuid; tx := (r ->> 'tenant_id')::uuid;
    perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
    update public.tenants set twilio_number = '+1713555031' || i, config = jsonb_set(config, '{business,main_phone}', to_jsonb('+1310555010' || i)) where id = tx;
    update public.clients set status = 'live' where id = cx;
    perform private.forwarding_write((select o.id from public.onboarding_items o where o.client_id = cx and o.key = 'forward_calls'), 'done',
      jsonb_build_object('verified', 'probe', 'mode', 'all', 'probe', jsonb_build_object('id', 'old' || i, 'status', 'done', 'started_at', now() - interval '60 days')));
  end loop;
  perform private.forwarding_write(ia, null, jsonb_build_object('probe', jsonb_build_object('id', 'old', 'status', 'done', 'started_at', now() - interval '30 days')));
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.runtime_forwarding_due(5);
  if jsonb_array_length(r) <> 1 or (r #>> '{0,tenant_id}')::uuid <> ta then raise exception 'FAIL unverified accounts stall the re-checks %', r; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  raise exception 'FORWARDING_VERIFIED_NUMBER_TESTS_PASSED (% checks)', c;
end $$;
