-- Setup assistant: the per-account daily budget (20261206100100_us_setup_agent_client_budget.sql). One account that spent
-- its own budget today gets {error: budget, scope: client} for turns that need the model; other accounts keep going; turns
-- without the model still work; yesterday's spend does not count; 0 = off; the global budget is unchanged.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with SETUP_AGENT_CLIENT_BUDGET_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/setup_agent_client_budget_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); ub uuid := gen_random_uuid();
  r jsonb; conv_a uuid; conv_b uuid; c int := 0;
  svc constant text := 'service_role';
begin
  insert into auth.users (id, email) values (ua, 'cb-a@example.com'), (ub, 'cb-b@example.com');
  update public.profiles set company = 'Spender Co', phone = '(713) 555-0160' where id = ua;
  update public.profiles set company = 'Other Co', phone = '(713) 555-0161' where id = ub;
  update private.settings set billing_mock_enabled = true, setup_agent_enabled = true where id = 1;
  if (select setup_agent_client_daily_budget_usd from private.settings where id = 1) <> 3 then
    raise exception 'FAIL default per-account budget'; end if; c := c + 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  perform public.billing_mock_checkout('FR_PRO', 14);
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  perform public.billing_mock_checkout('FR_STARTER', 14);
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  conv_a := (public.setup_agent_open(ua) #>> '{conversation,id}')::uuid;
  conv_b := (public.setup_agent_open(ub) #>> '{conversation,id}')::uuid;

  -- account A spent $3 today (the cost sits on its input rows, as setup_agent_finish_turn records it)
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  insert into public.setup_messages (conversation_id, seq, role, text, client_turn_id, cost_usd)
    values (conv_a, 1, 'user', 'a', 'spent-0001', 1.75), (conv_a, 2, 'user', 'b', 'spent-0002', 1.25);
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.setup_agent_begin_turn(conv_a, ua, 'cbud-0001', 'user', 'hours?', '[]', true);
  if r ->> 'error' is distinct from 'budget' or r ->> 'scope' is distinct from 'client'
     or (r ->> 'retry_after_s')::int not between 1 and 86400 then raise exception 'FAIL per-account budget %', r; end if; c := c + 1;
  if exists (select 1 from public.setup_messages where client_turn_id = 'cbud-0001') then raise exception 'FAIL a refused turn stored the text'; end if; c := c + 1;
  -- another account is not affected (the global budget, 30, is far away)
  r := public.setup_agent_begin_turn(conv_b, ub, 'cbud-0002', 'user', 'hours?', '[]', true);
  if not coalesce((r ->> 'ok')::boolean, false) then raise exception 'FAIL another account was blocked %', r; end if; c := c + 1;
  perform public.setup_agent_finish_turn(conv_b, (r ->> 'lock')::uuid, '{"messages": []}');
  -- a turn without the model (a button) still works for A
  r := public.setup_agent_begin_turn(conv_a, ua, 'cbud-0003', 'user', 'Looks right', '[]', false);
  if not coalesce((r ->> 'ok')::boolean, false) then raise exception 'FAIL per-account budget blocked a no-model turn %', r; end if; c := c + 1;
  perform public.setup_agent_finish_turn(conv_a, (r ->> 'lock')::uuid, '{"messages": []}');
  -- the cost recorded by finish_turn counts toward it (here: B reaches its own cap through its usage)
  r := public.setup_agent_begin_turn(conv_b, ub, 'cbud-0004', 'user', 'and faq?', '[]', true);
  perform public.setup_agent_finish_turn(conv_b, (r ->> 'lock')::uuid,
    jsonb_build_object('messages', '[]'::jsonb, 'input_seq', (r ->> 'seq')::int, 'usage', jsonb_build_object('model', 'm', 'tokens_in', 10, 'tokens_out', 5, 'cost_usd', 3)));
  r := public.setup_agent_begin_turn(conv_b, ub, 'cbud-0005', 'user', 'more?', '[]', true);
  if r ->> 'scope' is distinct from 'client' then raise exception 'FAIL recorded usage did not count %', r; end if; c := c + 1;

  -- yesterday's spend does not count
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.setup_messages set created_at = now() - interval '2 days' where conversation_id = conv_a;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.setup_agent_begin_turn(conv_a, ua, 'cbud-0006', 'user', 'hours?', '[]', true);
  if not coalesce((r ->> 'ok')::boolean, false) then raise exception 'FAIL yesterday''s spend counted %', r; end if; c := c + 1;
  perform public.setup_agent_finish_turn(conv_a, (r ->> 'lock')::uuid, '{"messages": []}');

  -- 0 = no per-account cap; the global budget still applies to everyone, without a scope
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update private.settings set setup_agent_client_daily_budget_usd = 0, setup_agent_daily_budget_usd = 100 where id = 1;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.setup_agent_begin_turn(conv_b, ub, 'cbud-0007', 'user', 'more?', '[]', true);
  if not coalesce((r ->> 'ok')::boolean, false) then raise exception 'FAIL cap 0 is not off %', r; end if; c := c + 1;
  perform public.setup_agent_finish_turn(conv_b, (r ->> 'lock')::uuid, '{"messages": []}');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update private.settings set setup_agent_daily_budget_usd = 2 where id = 1;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.setup_agent_begin_turn(conv_a, ua, 'cbud-0008', 'user', 'hours?', '[]', true);
  if r ->> 'error' is distinct from 'budget' or r ? 'scope' then raise exception 'FAIL global budget %', r; end if; c := c + 1;
  -- the helper is not callable by the API roles
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if has_function_privilege('authenticated', 'private.setup_agent_conv_spent_today(uuid)', 'execute') then
    raise exception 'FAIL helper granted to clients'; end if; c := c + 1;

  raise exception 'SETUP_AGENT_CLIENT_BUDGET_TESTS_PASSED (% checks)', c;
end $$;
