-- General account type (20261201100100_us_general_niche_enum.sql + 20261201100200_us_general_account.sql): a sign-up
-- profile with niche 'general' gives a general tenant (kind of business from the profile, default service "Appointment");
-- the checklist's general keys (trade, niche, location_mode, call_rules, handoff_number, urgent_number) reach the live
-- config; a real-estate account can never be switched; home-services and real-estate sign-ups come out as before.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with GENERAL_ACCOUNT_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/general_account_run.ts
do $$
declare
  ug uuid := gen_random_uuid(); uh uuid := gen_random_uuid(); ur uuid := gen_random_uuid(); ad uuid := gen_random_uuid(); n int;
  r jsonb; cg uuid; tg uuid; ch uuid; th uuid; cr uuid; tr uuid; it public.onboarding_items; cfg jsonb; before jsonb; c int := 0;
  failed boolean;
begin
  insert into auth.users (id, email) values (ug, 'gen-salon@example.com'), (uh, 'gen-hvac@example.com'), (ur, 'gen-realty@example.com'),
    (ad, 'gen-admin@example.com');
  update public.profiles set is_admin = true where id = ad;
  -- the sign-up form's own write (the customer's JWT): niche + the kind of business
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  update public.profiles set company = 'Luna Hair Studio', phone = '(312) 555-0100', niche = 'general', trade = '  hair salon ' where id = ug;
  perform set_config('request.jwt.claims', json_build_object('sub', uh, 'role', 'authenticated')::text, true);
  update public.profiles set company = 'Cool Breeze HVAC', phone = '(713) 555-0140', niche = 'home_services' where id = uh;
  perform set_config('request.jwt.claims', json_build_object('sub', ur, 'role', 'authenticated')::text, true);
  update public.profiles set company = 'Maple Realty', phone = '(512) 555-0141', niche = 'real_estate', trade = 'real estate' where id = ur;
  begin
    update public.profiles set trade = repeat('x', 61) where id = ur; failed := false;
  exception when check_violation then failed := true; end;
  if not failed then raise exception 'FAIL a 61-character trade was accepted'; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update private.settings set billing_mock_enabled = true where id = 1;

  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14);
  cg := (r ->> 'client_id')::uuid; tg := (r ->> 'tenant_id')::uuid;
  perform set_config('request.jwt.claims', json_build_object('sub', uh, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14);
  ch := (r ->> 'client_id')::uuid; th := (r ->> 'tenant_id')::uuid;
  perform set_config('request.jwt.claims', json_build_object('sub', ur, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14);
  cr := (r ->> 'client_id')::uuid; tr := (r ->> 'tenant_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  -- ================================================================ A: the new tenant's config
  select config into cfg from public.tenants where id = tg;
  if cfg #>> '{business,niche}' is distinct from 'general' or cfg #>> '{business,trade}' is distinct from 'hair salon' then
    raise exception 'FAIL general tenant not built from the profile: %', cfg -> 'business'; end if; c := c + 1;
  if cfg #> '{booking,job_types}' is distinct from '["Appointment"]'::jsonb or cfg #>> '{business,name}' is distinct from 'Luna Hair Studio' then
    raise exception 'FAIL general defaults: % / %', cfg #> '{booking,job_types}', cfg #>> '{business,name}'; end if; c := c + 1;
  if cfg::text ~* 'service call|estimate' then raise exception 'FAIL trade wording in a general config: %', cfg; end if; c := c + 1;
  select config into cfg from public.tenants where id = th;
  if cfg #>> '{business,niche}' is distinct from 'home_services' or cfg #> '{booking,job_types}' is distinct from '["Service call", "Estimate"]'::jsonb
     or cfg #>> '{business,trade}' is distinct from '' then raise exception 'FAIL home-services sign-up changed: %', cfg; end if; c := c + 1;
  select config into cfg from public.tenants where id = tr;
  if cfg #>> '{business,niche}' is distinct from 'real_estate' or cfg #> '{booking,job_types}' is distinct from '["Buyer consultation", "Listing consultation", "Home showing"]'::jsonb
     or cfg #>> '{business,trade}' is distinct from 'real estate' then raise exception 'FAIL real-estate sign-up changed: %', cfg; end if; c := c + 1;
  if not exists (select 1 from private.niches n where n.key = 'general' and not n.visible and not n.early_access) then
    raise exception 'FAIL private.niches row'; end if; c := c + 1;

  -- ================================================================ B: the checklist's general keys reach the live config
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', uh, 'role', 'authenticated')::text, true);
  select config into before from public.tenants where id = th;
  select * into it from public.onboarding_items where client_id = ch and key = 'faq';
  -- the preview says what saving would do, and writes nothing
  cfg := public.setup_preview_step(it.id, '{"niche": "general", "trade": "bookkeeping", "location_mode": "remote", "call_rules": ["tax_financial"]}'::jsonb);
  if cfg #>> '{business,niche}' is distinct from 'general' or cfg #>> '{booking,location_mode}' is distinct from 'remote' or cfg #> '{guard,rules}' is distinct from '["tax_financial"]'::jsonb then
    raise exception 'FAIL preview: %', cfg; end if; c := c + 1;
  if (select config from public.tenants where id = th) is distinct from before then raise exception 'FAIL the preview wrote'; end if; c := c + 1;
  perform public.update_onboarding_item(it.id, 'todo', '{"niche": "general", "trade": "bookkeeping", "location_mode": "remote", "call_rules": ["tax_financial"], "services": ["New client consultation"]}'::jsonb);
  select config into cfg from public.tenants where id = th;
  if cfg #>> '{business,niche}' is distinct from 'general' or cfg #>> '{business,trade}' is distinct from 'bookkeeping' or cfg #>> '{booking,location_mode}' is distinct from 'remote'
     or cfg #> '{guard,rules}' is distinct from '["tax_financial"]'::jsonb or cfg #> '{booking,job_types}' is distinct from '["New client consultation"]'::jsonb then
    raise exception 'FAIL general keys not applied: %', cfg; end if; c := c + 1;
  if cfg #>> '{business,name}' is distinct from 'Cool Breeze HVAC' or cfg -> 'hours' is distinct from before -> 'hours' or cfg -> 'notify' is distinct from before -> 'notify'
     or cfg -> 'plan' is distinct from before -> 'plan' then raise exception 'FAIL other settings moved'; end if; c := c + 1;
  -- "no urgent words" is a valid answer; the two numbers can be set apart
  select * into it from public.onboarding_items where client_id = ch and key = 'alerts';
  perform public.update_onboarding_item(it.id, 'todo', '{"emergency": {"keywords": []}, "on_call_number": "+17135550188", "urgent_number": null}'::jsonb);
  select config into cfg from public.tenants where id = th;
  if cfg #> '{emergency,keywords}' is distinct from '[]'::jsonb or cfg #>> '{handoff,number}' is distinct from '+17135550188' or cfg #>> '{handoff,mode}' is distinct from 'dial'
     or jsonb_typeof(cfg #> '{emergency,dial}') is distinct from 'null' then raise exception 'FAIL alerts keys: % / %', cfg -> 'emergency', cfg -> 'handoff'; end if; c := c + 1;
  -- bad values are refused with the field's path, and nothing is written
  select * into it from public.onboarding_items where client_id = ch and key = 'faq';
  select config into before from public.tenants where id = th;
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["hipaa"]}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL unknown rule accepted'; end if; c := c + 1;
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"niche": "real_estate"}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:business.niche'; end;
  if not failed then raise exception 'FAIL switch to real estate accepted'; end if; c := c + 1;
  if (select config from public.tenants where id = th) is distinct from before then raise exception 'FAIL a refused save wrote'; end if; c := c + 1;

  -- ================================================================ B2: profession rules are locked for the owner
  -- (the account has ["tax_financial"] from above) a shorter list or [] removes nothing; a new rule is added after it
  perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": []}'::jsonb);
  select config into cfg from public.tenants where id = th;
  if cfg #> '{guard,rules}' is distinct from '["tax_financial"]'::jsonb then raise exception 'FAIL the owner removed a rule with []: %', cfg -> 'guard'; end if; c := c + 1;
  perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["insurance"]}'::jsonb);
  select config into cfg from public.tenants where id = th;
  if cfg #> '{guard,rules}' is distinct from '["tax_financial", "insurance"]'::jsonb then raise exception 'FAIL add-only: %', cfg -> 'guard'; end if; c := c + 1;
  cfg := public.setup_preview_step(it.id, '{"call_rules": []}'::jsonb);
  if cfg #> '{guard,rules}' is distinct from '["tax_financial", "insurance"]'::jsonb then raise exception 'FAIL preview shows a removal: %', cfg -> 'guard'; end if; c := c + 1;
  begin
    perform public.admin_set_call_rules(th, '[]'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'not_admin'; end;
  if not failed then raise exception 'FAIL a client called the admin function'; end if; c := c + 1;
  -- the admin sets the list exactly; the owner's next save of the same step does not bring the removed rule back
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  begin
    perform public.admin_set_call_rules(th, '["hipaa"]'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:guard.rules'; end;
  if not failed then raise exception 'FAIL admin saved an unknown rule'; end if; c := c + 1;
  perform public.admin_set_call_rules(th, '["tax_financial"]'::jsonb);
  perform set_config('request.jwt.claims', json_build_object('sub', uh, 'role', 'authenticated')::text, true);
  select config into cfg from public.tenants where id = th;
  if cfg #> '{guard,rules}' is distinct from '["tax_financial"]'::jsonb then raise exception 'FAIL admin removal: %', cfg -> 'guard'; end if; c := c + 1;
  perform public.update_onboarding_item(it.id, 'todo', '{"services": ["New client consultation", "Payroll setup"]}'::jsonb);
  select config into cfg from public.tenants where id = th;
  if cfg #> '{guard,rules}' is distinct from '["tax_financial"]'::jsonb or jsonb_array_length(cfg #> '{booking,job_types}') is distinct from 2 then
    raise exception 'FAIL the removed rule came back: %', cfg -> 'guard'; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select count(*) into n from public.events e where e.type = 'call_rules_set_by_admin' and e.entity_id = th and not e.client_visible;
  if n <> 1 then raise exception 'FAIL admin event (%)', n; end if; c := c + 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', uh, 'role', 'authenticated')::text, true);
  -- when the 911 line is said: two modes or null, nothing that switches it off
  select * into it from public.onboarding_items where client_id = ch and key = 'alerts';
  perform public.update_onboarding_item(it.id, 'todo', '{"life_safety": "words"}'::jsonb);
  select config into cfg from public.tenants where id = th;
  if cfg #>> '{emergency,life_safety}' is distinct from 'words' then raise exception 'FAIL life_safety: %', cfg -> 'emergency'; end if; c := c + 1;
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"life_safety": "off"}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:emergency.life_safety'; end;
  if not failed then raise exception 'FAIL the 911 line could be switched off'; end if; c := c + 1;

  -- ================================================================ C: a real-estate account is never switched
  perform set_config('request.jwt.claims', json_build_object('sub', ur, 'role', 'authenticated')::text, true);
  select * into it from public.onboarding_items where client_id = cr and key = 'faq';
  begin
    perform public.update_onboarding_item(it.id, 'todo', '{"niche": "general"}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:business.niche'; end;
  if not failed then raise exception 'FAIL real-estate account switched'; end if; c := c + 1;
  perform public.update_onboarding_item(it.id, 'todo', '{"call_rules": ["lending"], "re_lead_types": ["renters"]}'::jsonb);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select config into cfg from public.tenants where id = tr;
  if cfg #>> '{business,niche}' is distinct from 'real_estate' or cfg #> '{guard,rules}' is distinct from '["lending"]'::jsonb or (cfg #>> '{real_estate,renters}')::boolean is not true then
    raise exception 'FAIL real-estate keys: %', cfg; end if; c := c + 1;

  -- ================================================================ D: access: clients cannot call the private functions
  if has_function_privilege('authenticated', 'private.onboarding_patch(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('anon', 'private.onboarding_patch_base(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('authenticated', 'private.default_tenant_config(uuid, text)', 'execute')
     or has_function_privilege('anon', 'public.admin_set_call_rules(uuid, jsonb)', 'execute')
     or not has_function_privilege('service_role', 'private.onboarding_patch(text, jsonb, jsonb)', 'execute') then
    raise exception 'FAIL function privileges'; end if; c := c + 1;

  raise exception 'GENERAL_ACCOUNT_TESTS_PASSED (% checks)', c;
end $$;
