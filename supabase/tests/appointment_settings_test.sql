-- Appointment length and parallel appointments, set by the owner (20261203100000_us_appointment_settings.sql):
--   A  booking.slot_minutes (15..240) and booking.max_parallel (1..20) are saved from the checklist's faq step (the portal
--      form, the setup assistant) and shown by the preview; anything else is refused with invalid_setting:booking.<key>
--      and writes nothing; the meeting type, the other general keys and Apple Calendar still work through the same chain.
--   B  an admin's edit of the two values in the tenant editor survives the owner's next save of the step.
--   C  access: the new private functions are not callable by clients.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with APPOINTMENT_SETTINGS_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/appointment_settings_run.ts
do $$
declare
  ug uuid := gen_random_uuid(); ad uuid := gen_random_uuid(); r jsonb; cg uuid; tg uuid; faq public.onboarding_items;
  cal public.onboarding_items; cfg jsonb; before jsonb; t public.tenants; c int := 0; failed boolean; bad text;
begin
  insert into auth.users (id, email) values (ug, 'appt-owner@example.com'), (ad, 'appt-admin@example.com');
  update public.profiles set is_admin = true where id = ad;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  update public.profiles set company = 'Luna Hair Studio', phone = '(312) 555-0100', niche = 'general', trade = 'hair salon' where id = ug;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update private.settings set billing_mock_enabled = true where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14);
  cg := (r ->> 'client_id')::uuid; tg := (r ->> 'tenant_id')::uuid;
  select * into faq from public.onboarding_items where client_id = cg and key = 'faq';
  select * into cal from public.onboarding_items where client_id = cg and key = 'calendar';

  -- ================================================================ A: the owner saves the two settings
  cfg := public.setup_preview_step(faq.id, '{"slot_minutes": 45, "max_parallel": 2}'::jsonb);
  if (cfg #>> '{booking,slot_minutes}')::int <> 45 or (cfg #>> '{booking,max_parallel}')::int <> 2 then raise exception 'FAIL preview: %', cfg -> 'booking'; end if; c := c + 1;
  if (select config -> 'booking' ? 'slot_minutes' from public.tenants where id = tg) then raise exception 'FAIL the preview wrote'; end if; c := c + 1;
  perform public.update_onboarding_item(faq.id, 'todo', '{"slot_minutes": 60}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if jsonb_typeof(cfg #> '{booking,slot_minutes}') <> 'number' or (cfg #>> '{booking,slot_minutes}') <> '60' or cfg -> 'booking' ? 'max_parallel' then
    raise exception 'FAIL slot_minutes: %', cfg -> 'booking'; end if; c := c + 1;
  perform public.update_onboarding_item(faq.id, 'todo', '{"max_parallel": 3, "location_mode": "business_site", "services": ["Haircut", "Color"], "trade": "hair and beauty"}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if (cfg #>> '{booking,max_parallel}') <> '3' or (cfg #>> '{booking,slot_minutes}') <> '60' or cfg #>> '{booking,location_mode}' <> 'business_site'
     or cfg #> '{booking,job_types}' <> '["Haircut", "Color"]'::jsonb or cfg #>> '{business,trade}' <> 'hair and beauty'
     or jsonb_array_length(cfg #> '{booking,windows}') < 1 then raise exception 'FAIL with the other keys: %', cfg; end if; c := c + 1;
  -- the limits
  perform public.update_onboarding_item(faq.id, 'todo', '{"slot_minutes": 15, "max_parallel": 20}'::jsonb);
  perform public.update_onboarding_item(faq.id, 'todo', '{"slot_minutes": 240, "max_parallel": 1}'::jsonb);
  select config into before from public.tenants where id = tg;
  if (before #>> '{booking,slot_minutes}') <> '240' or (before #>> '{booking,max_parallel}') <> '1' then raise exception 'FAIL limits: %', before -> 'booking'; end if; c := c + 1;
  foreach bad in array array['{"slot_minutes": 14}', '{"slot_minutes": 241}', '{"slot_minutes": 30.5}', '{"slot_minutes": "30"}', '{"slot_minutes": null}',
                             '{"slot_minutes": [30]}', '{"slot_minutes": 30, "location_mode": "zoom"}'] loop
    begin perform public.update_onboarding_item(faq.id, 'todo', bad::jsonb); failed := false;
    exception when others then failed := sqlerrm in ('invalid_setting:booking.slot_minutes', 'invalid_setting:booking.location_mode'); end;
    if not failed then raise exception 'FAIL accepted %', bad; end if; c := c + 1;
  end loop;
  foreach bad in array array['{"max_parallel": 0}', '{"max_parallel": 21}', '{"max_parallel": 1.5}', '{"max_parallel": "2"}', '{"max_parallel": null}', '{"max_parallel": true}'] loop
    begin perform public.update_onboarding_item(faq.id, 'todo', bad::jsonb); failed := false;
    exception when others then failed := sqlerrm = 'invalid_setting:booking.max_parallel'; end;
    if not failed then raise exception 'FAIL accepted %', bad; end if; c := c + 1;
  end loop;
  if (select config from public.tenants where id = tg) is distinct from before then raise exception 'FAIL a refused save wrote'; end if; c := c + 1;
  -- another step is not read for these keys, and the rest of the chain still answers (meeting type, Apple Calendar)
  select * into cal from public.onboarding_items where client_id = cg and key = 'hours';
  perform public.update_onboarding_item(cal.id, null, '{"timezone": "America/Denver", "slot_minutes": 5}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if cfg #>> '{business,timezone}' <> 'America/Denver' or (cfg #>> '{booking,slot_minutes}') <> '240' then raise exception 'FAIL hours step: %', cfg -> 'booking'; end if; c := c + 1;
  perform public.update_onboarding_item(faq.id, 'todo', '{"location_mode": "video"}'::jsonb);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if private.onboarding_patch('calendar', '{"provider": "apple"}'::jsonb, '{}'::jsonb) #>> '{booking,provider}' <> 'apple' then raise exception 'FAIL apple through the chain'; end if; c := c + 1;
  if private.onboarding_patch('faq', '{"slot_minutes": 30, "max_parallel": 2, "location_mode": "phone"}'::jsonb, '{"booking": {"enabled": true}}'::jsonb)
       <> '{"booking": {"enabled": true, "location_mode": "phone", "slot_minutes": 30, "max_parallel": 2}}'::jsonb then raise exception 'FAIL direct'; end if; c := c + 1;
  if private.onboarding_patch('faq', null, '{"a": 1}'::jsonb) <> '{"a": 1}'::jsonb then raise exception 'FAIL null data'; end if; c := c + 1;

  -- ================================================================ B: the admin's edit survives the owner's next save
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  select * into t from public.tenants where id = tg;
  cfg := jsonb_set(jsonb_set(jsonb_set(t.config, '{booking,slot_minutes}', '90'), '{booking,max_parallel}', '4'), '{business,trade}', '"barbershop"');
  perform public.admin_save_tenant(t.id, t.client_id, t.slug, t.status, t.twilio_number, cfg);
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  perform public.update_onboarding_item(faq.id, 'done', '{"services": ["Haircut"], "faq": [{"q": "Walk-ins?", "a": "Yes."}]}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if (cfg #>> '{booking,slot_minutes}') <> '90' or (cfg #>> '{booking,max_parallel}') <> '4' or cfg #>> '{booking,location_mode}' <> 'video'
     or cfg #>> '{business,trade}' <> 'barbershop' then   -- the older copies (trade) are still rebuilt by the wrapped function
    raise exception 'FAIL the admin''s values were reverted: %', cfg -> 'booking'; end if; c := c + 1;
  select * into faq from public.onboarding_items where id = faq.id;
  if (faq.data ->> 'slot_minutes') <> '90' or (faq.data ->> 'max_parallel') <> '4' then raise exception 'FAIL step copies: %', faq.data; end if; c := c + 1;
  -- the owner can still change them
  perform public.update_onboarding_item(faq.id, 'done', '{"slot_minutes": 30}'::jsonb);
  if (select config #>> '{booking,slot_minutes}' from public.tenants where id = tg) <> '30' then raise exception 'FAIL the owner''s change after the admin edit'; end if; c := c + 1;
  -- an admin edit that takes the values away: the step copies go too, so the old numbers do not come back
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  select * into t from public.tenants where id = tg;
  perform public.admin_save_tenant(t.id, t.client_id, t.slug, t.status, t.twilio_number, t.config #- '{booking,slot_minutes}' #- '{booking,max_parallel}');
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  perform public.update_onboarding_item(faq.id, 'done', '{"services": ["Haircut", "Color"]}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if cfg -> 'booking' ? 'slot_minutes' or cfg -> 'booking' ? 'max_parallel' then raise exception 'FAIL removed values came back: %', cfg -> 'booking'; end if; c := c + 1;

  -- ================================================================ C: access
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if has_function_privilege('authenticated', 'private.onboarding_patch(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('authenticated', 'private.onboarding_patch_before_appointment_settings(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('anon', 'private.onboarding_account_keys(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('authenticated', 'private.onboarding_account_keys_v1(text, jsonb, jsonb)', 'execute')
     or not has_function_privilege('service_role', 'private.onboarding_patch(text, jsonb, jsonb)', 'execute') then
    raise exception 'FAIL function privileges'; end if; c := c + 1;

  raise exception 'APPOINTMENT_SETTINGS_TESTS_PASSED (% checks)', c;
end $$;
