-- Setup assistant playbooks (20261201100300_us_setup_agent_playbooks.sql): a new conversation starts with no playbook; the
-- playbook is chosen once by the lock holder; one correction; an exclusion is final, logged for the admin and e-mailed once
-- per client; legacy rows never change; the RPC is service-only and validates its input.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with SETUP_AGENT_PLAYBOOKS_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/setup_agent_playbooks_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); ub uuid := gen_random_uuid(); r jsonb; ca uuid; cv uuid; cvb uuid; lk uuid; c int := 0; msg text;
  svc constant text := 'service_role';
begin
  insert into auth.users (id, email) values (ua, 'pb-a@example.com'), (ub, 'pb-b@example.com');
  update public.profiles set company = 'Studio Nine', phone = '(713) 555-0100', full_name = 'Nina Ray' where id = ua;
  update public.profiles set company = 'Smile Bright Dental', phone = '(713) 555-0101' where id = ub;
  update private.settings set billing_mock_enabled = true, setup_agent_enabled = true where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14); ca := (r ->> 'client_id')::uuid;
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  perform public.billing_mock_checkout('FR_STARTER', 14);

  -- ================================================================ privileges
  begin perform public.setup_agent_set_playbook(gen_random_uuid(), gen_random_uuid(), 'plumbing', 'business_name');
    raise exception 'FAIL authenticated called setup_agent_set_playbook';
  exception when insufficient_privilege then null; end; c := c + 1;
  if has_function_privilege('anon', 'public.setup_agent_set_playbook(uuid, uuid, text, text, text)', 'execute')
     or has_function_privilege('authenticated', 'public.setup_agent_set_playbook(uuid, uuid, text, text, text)', 'execute') then
    raise exception 'FAIL clients may call setup_agent_set_playbook'; end if; c := c + 1;

  -- ================================================================ a new conversation: no playbook yet, the columns are in open()
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.setup_agent_open(ua); cv := (r #>> '{conversation,id}')::uuid;
  if not (r -> 'conversation' ? 'playbook') or r #>> '{conversation,playbook}' is not null or r #>> '{conversation,excluded_audience}' is not null then
    raise exception 'FAIL a new conversation must start with playbook null: %', r -> 'conversation'; end if; c := c + 1;
  r := public.setup_agent_begin_turn(cv, ua, null, 'none', '', '[]', false); lk := (r ->> 'lock')::uuid;

  -- ================================================================ the lock, the input
  begin perform public.setup_agent_set_playbook(cv, gen_random_uuid(), 'plumbing', 'business_name'); raise exception 'FAIL set without the lock';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'lock_lost' then raise; end if; end; c := c + 1;
  begin perform public.setup_agent_set_playbook(cv, lk, 'plumbing', 'guess'); raise exception 'FAIL unknown source';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'bad_input' then raise; end if; end; c := c + 1;
  begin perform public.setup_agent_set_playbook(cv, lk, 'Plumbing; drop table x', 'business_name'); raise exception 'FAIL bad playbook id';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'bad_input' then raise; end if; end; c := c + 1;
  begin perform public.setup_agent_set_playbook(cv, lk, 'legacy', 'business_name'); raise exception 'FAIL legacy chosen';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'bad_input' then raise; end if; end; c := c + 1;
  begin perform public.setup_agent_set_playbook(cv, lk, 'hvac', 'correction'); raise exception 'FAIL a correction before any choice';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'playbook_final' then raise; end if; end; c := c + 1;

  -- ================================================================ chosen once, corrected once
  r := public.setup_agent_set_playbook(cv, lk, 'salon_barber', 'opening_question');
  if r <> '{"playbook": "salon_barber", "source": "opening_question", "excluded": null}'::jsonb then raise exception 'FAIL choose %', r; end if; c := c + 1;
  begin perform public.setup_agent_set_playbook(cv, lk, 'plumbing', 'business_name'); raise exception 'FAIL chosen twice';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'playbook_final' then raise; end if; end; c := c + 1;
  r := public.setup_agent_set_playbook(cv, lk, 'pet_groomer_trainer', 'correction');
  if r ->> 'playbook' <> 'pet_groomer_trainer' or r ->> 'source' <> 'correction' then raise exception 'FAIL correction %', r; end if; c := c + 1;
  begin perform public.setup_agent_set_playbook(cv, lk, 'tutor', 'correction'); raise exception 'FAIL a second correction';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'playbook_final' then raise; end if; end; c := c + 1;
  if (public.setup_agent_open(ua) #>> '{conversation,playbook}') <> 'pet_groomer_trainer' then raise exception 'FAIL open does not show the playbook'; end if; c := c + 1;

  -- ================================================================ an excluded audience: final, logged, one admin e-mail per client
  r := public.setup_agent_open(ub); cvb := (r #>> '{conversation,id}')::uuid;
  r := public.setup_agent_begin_turn(cvb, ub, null, 'none', '', '[]', false); lk := (r ->> 'lock')::uuid;
  begin perform public.setup_agent_set_playbook(cvb, lk, null, 'business_name', 'Health Care'); raise exception 'FAIL bad audience id';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'bad_input' then raise; end if; end; c := c + 1;
  r := public.setup_agent_set_playbook(cvb, lk, null, 'business_name', 'healthcare');
  if r ->> 'excluded' <> 'healthcare' or r ->> 'playbook' is not null then raise exception 'FAIL exclude %', r; end if; c := c + 1;
  begin perform public.setup_agent_set_playbook(cvb, lk, 'plumbing', 'opening_question'); raise exception 'FAIL a playbook after the stop';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'playbook_final' then raise; end if; end; c := c + 1;
  begin perform public.setup_agent_set_playbook(cvb, lk, null, 'correction', 'legal'); raise exception 'FAIL excluded twice';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'playbook_final' then raise; end if; end; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if (select count(*) from public.events e where e.type = 'setup_agent_excluded' and e.payload ->> 'audience' = 'healthcare' and e.user_id = ub) <> 1 then
    raise exception 'FAIL the admin event'; end if; c := c + 1;
  if (select count(*) from private.email_outbox o where o.payload ->> 'step' = 'setup_agent_excluded' and o.payload ->> 'error' like '%healthcare%') <> 1 then
    raise exception 'FAIL the admin e-mail'; end if; c := c + 1;

  -- ================================================================ a legacy row never gets a playbook
  update public.setup_conversations set playbook = 'legacy', playbook_source = 'legacy', excluded_audience = null,
    lock_until = null, lock_token = null where id = cv;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.setup_agent_begin_turn(cv, ua, 'turn-legacy1', 'user', 'hi', '[]', false); lk := (r ->> 'lock')::uuid;
  begin perform public.setup_agent_set_playbook(cv, lk, 'plumbing', 'correction'); raise exception 'FAIL a legacy row changed';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'playbook_final' then raise; end if; end; c := c + 1;
  begin perform public.setup_agent_set_playbook(cv, lk, null, 'business_name', 'legal'); raise exception 'FAIL a legacy row excluded';
  exception when others then get stacked diagnostics msg = message_text; if msg <> 'playbook_final' then raise; end if; end; c := c + 1;

  -- ================================================================ the column checks
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  begin update public.setup_conversations set playbook_source = 'model' where id = cv; raise exception 'FAIL any source accepted';
  exception when check_violation then null; end; c := c + 1;

  raise exception 'SETUP_AGENT_PLAYBOOKS_TESTS_PASSED (% checks)', c;
end $$;
