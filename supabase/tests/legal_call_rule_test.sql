-- The profession rule 'legal' (20261230100000_us_legal_call_rule.sql): an admin sets it and takes it off; the owner can
-- never add it (checklist step, step preview, tenant settings), and an owner's save on an account that has it neither
-- fails nor drops it. One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with
-- LEGAL_CALL_RULE_TESTS_PASSED. Offline: deno run -A --node-modules-dir=none supabase/tests/offline/legal_call_rule_run.ts
do $$
declare
  uo uuid := gen_random_uuid(); ad uuid := gen_random_uuid(); n int;
  r jsonb; co uuid; tn uuid; it public.onboarding_items; cfg jsonb; before jsonb; c int := 0; failed boolean;
begin
  insert into auth.users (id, email) values (uo, 'law-owner@example.com'), (ad, 'law-admin@example.com');
  update public.profiles set is_admin = true where id = ad;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', uo, 'role', 'authenticated')::text, true);
  update public.profiles set company = 'Lakeshore Injury Law', phone = '(312) 555-0109', niche = 'general', trade = 'law firm' where id = uo;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update private.settings set billing_mock_enabled = true where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', uo, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14);
  co := (r ->> 'client_id')::uuid; tn := (r ->> 'tenant_id')::uuid;
  select * into it from public.onboarding_items where client_id = co and key = 'faq';

  -- ================================================================ A: the owner cannot turn it on
  select config into before from public.tenants where id = tn;
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["legal"]}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL the owner added the legal rule from the checklist'; end if; c := c + 1;
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["insurance", "legal"]}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL the owner added the legal rule next to another'; end if; c := c + 1;
  begin
    cfg := public.setup_preview_step(it.id, '{"call_rules": ["legal"]}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL the preview accepted the legal rule'; end if; c := c + 1;
  begin
    perform public.update_tenant_settings(tn, '{"guard": {"rules": ["legal"]}}'::jsonb); failed := false;
  exception when others then failed := true; end;
  if not failed and (select config #> '{guard,rules}' from public.tenants where id = tn) ? 'legal' then
    raise exception 'FAIL the owner set the legal rule in tenant settings'; end if; c := c + 1;
  begin
    perform public.admin_set_call_rules(tn, '["legal"]'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'not_admin'; end;
  if not failed then raise exception 'FAIL a client called the admin function'; end if; c := c + 1;
  if (select config from public.tenants where id = tn) is distinct from before then raise exception 'FAIL a refused save wrote'; end if; c := c + 1;

  -- ================================================================ B: the admin turns it on
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  begin
    perform public.admin_set_call_rules(tn, '["legal", "legal"]'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL a repeated rule was saved'; end if; c := c + 1;
  begin
    perform public.admin_set_call_rules(tn, '["hipaa"]'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL an unknown rule was saved'; end if; c := c + 1;
  r := public.admin_set_call_rules(tn, '["legal"]'::jsonb);
  select config into cfg from public.tenants where id = tn;
  if cfg #> '{guard,rules}' is distinct from '["legal"]'::jsonb or r -> 'rules' is distinct from '["legal"]'::jsonb then
    raise exception 'FAIL the admin could not set the legal rule: %', cfg -> 'guard'; end if; c := c + 1;

  -- ================================================================ C: the owner's saves on that account work and keep it
  perform set_config('request.jwt.claims', json_build_object('sub', uo, 'role', 'authenticated')::text, true);
  -- a save that does not mention the rules
  perform public.update_onboarding_item(it.id, 'todo', '{"services": ["Free case review"]}'::jsonb);
  select config into cfg from public.tenants where id = tn;
  if cfg #> '{guard,rules}' is distinct from '["legal"]'::jsonb or cfg #> '{booking,job_types}' is distinct from '["Free case review"]'::jsonb then
    raise exception 'FAIL a services save on a legal account: %', cfg; end if; c := c + 1;
  -- a save that sends the step's copy of the rules back (what the portal form and the setup chat do)
  perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["legal"], "services": ["Free case review", "Callback"]}'::jsonb);
  select config into cfg from public.tenants where id = tn;
  if cfg #> '{guard,rules}' is distinct from '["legal"]'::jsonb or jsonb_array_length(cfg #> '{booking,job_types}') is distinct from 2 then
    raise exception 'FAIL the copy of the rule sent back: %', cfg; end if; c := c + 1;
  cfg := public.setup_preview_step(it.id, '{"call_rules": ["legal"]}'::jsonb);
  if cfg #> '{guard,rules}' is distinct from '["legal"]'::jsonb then raise exception 'FAIL preview on a legal account: %', cfg -> 'guard'; end if; c := c + 1;
  -- [] removes nothing; another rule is added after it; the legal rule is never repeated
  perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": []}'::jsonb);
  perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["legal", "insurance"]}'::jsonb);
  select config into cfg from public.tenants where id = tn;
  if cfg #> '{guard,rules}' is distinct from '["legal", "insurance"]'::jsonb then raise exception 'FAIL add-only next to legal: %', cfg -> 'guard'; end if; c := c + 1;
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["legal", "legal"]}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL legal twice accepted'; end if; c := c + 1;

  -- ================================================================ D: the admin takes it off; the owner cannot bring it back
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  perform public.admin_set_call_rules(tn, '["insurance"]'::jsonb);
  perform set_config('request.jwt.claims', json_build_object('sub', uo, 'role', 'authenticated')::text, true);
  perform public.update_onboarding_item(it.id, 'todo', '{"services": ["Callback"]}'::jsonb);
  select config into cfg from public.tenants where id = tn;
  if cfg #> '{guard,rules}' is distinct from '["insurance"]'::jsonb then raise exception 'FAIL the removed legal rule came back: %', cfg -> 'guard'; end if; c := c + 1;
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["insurance", "legal"]}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL the owner brought the legal rule back'; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select count(*) into n from public.events e where e.type = 'call_rules_set_by_admin' and e.entity_id = tn and not e.client_visible;
  if n <> 2 then raise exception 'FAIL admin events (%)', n; end if; c := c + 1;

  -- ================================================================ E: access
  if has_function_privilege('authenticated', 'private.onboarding_patch_general_keys(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('anon', 'private.onboarding_patch_before_meeting_type(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('anon', 'public.admin_set_call_rules(uuid, jsonb)', 'execute')
     or not has_function_privilege('service_role', 'private.onboarding_patch_general_keys(text, jsonb, jsonb)', 'execute') then
    raise exception 'FAIL function privileges'; end if; c := c + 1;

  raise exception 'LEGAL_CALL_RULE_TESTS_PASSED (% checks)', c;
end $$;
