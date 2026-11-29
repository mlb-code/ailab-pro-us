-- The owner's meeting type and the admin's edits (20261201100500_us_meeting_type.sql):
--   A  booking.location_mode 'phone' and 'video' are saved from the checklist's faq step (the portal form, the setup
--      assistant), the preview shows them, anything else is refused with invalid_setting:booking.location_mode; the
--      older values still work.
--   B  an admin's edit of the kind of business (trade, location_mode) and of the 911 mode (life_safety) in the tenant editor
--      survives the owner's next save of the faq and alerts steps (which do not send those keys), and the owner can still
--      change the meeting type after it.
--   C  access: the new private functions are not callable by clients.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with MEETING_TYPE_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/meeting_type_run.ts
do $$
declare
  ug uuid := gen_random_uuid(); ad uuid := gen_random_uuid(); r jsonb; cg uuid; tg uuid; faq public.onboarding_items;
  al public.onboarding_items; cfg jsonb; before jsonb; t public.tenants; c int := 0; failed boolean;
begin
  insert into auth.users (id, email) values (ug, 'meeting-owner@example.com'), (ad, 'meeting-admin@example.com');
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
  select * into al from public.onboarding_items where client_id = cg and key = 'alerts';

  -- ================================================================ A: phone and video are meeting types the owner can save
  cfg := public.setup_preview_step(faq.id, '{"location_mode": "phone"}'::jsonb);
  if cfg #>> '{booking,location_mode}' is distinct from 'phone' then raise exception 'FAIL preview phone: %', cfg -> 'booking'; end if; c := c + 1;
  perform public.update_onboarding_item(faq.id, 'todo', '{"location_mode": "phone"}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if cfg #>> '{booking,location_mode}' is distinct from 'phone' then raise exception 'FAIL phone not saved: %', cfg -> 'booking'; end if; c := c + 1;
  perform public.update_onboarding_item(faq.id, 'todo', '{"location_mode": "video", "services": ["Trial lesson"]}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if cfg #>> '{booking,location_mode}' is distinct from 'video' or cfg #> '{booking,job_types}' is distinct from '["Trial lesson"]'::jsonb then
    raise exception 'FAIL video with services: %', cfg -> 'booking'; end if; c := c + 1;
  -- the older values and the other general keys work as before, through the same save
  perform public.update_onboarding_item(faq.id, 'todo', '{"location_mode": "remote", "trade": "tutoring"}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if cfg #>> '{booking,location_mode}' is distinct from 'remote' or cfg #>> '{business,trade}' is distinct from 'tutoring' then
    raise exception 'FAIL remote / trade: % %', cfg -> 'booking', cfg -> 'business'; end if; c := c + 1;
  select config into before from public.tenants where id = tg;
  begin
    perform public.update_onboarding_item(faq.id, 'todo', '{"location_mode": "zoom"}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:booking.location_mode'; end;
  if not failed then raise exception 'FAIL an unknown meeting type was accepted'; end if; c := c + 1;
  begin
    perform public.update_onboarding_item(faq.id, 'todo', '{"location_mode": ["phone"]}'::jsonb); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:booking.location_mode'; end;
  if not failed then raise exception 'FAIL a list was accepted as a meeting type'; end if; c := c + 1;
  if (select config from public.tenants where id = tg) is distinct from before then raise exception 'FAIL a refused save wrote'; end if; c := c + 1;

  -- ================================================================ B: the admin's edit survives the owner's next form save
  -- what the setup assistant stores with the profession (the step copies of the kind of business and the 911 mode)
  perform public.update_onboarding_item(faq.id, 'todo', '{"trade": "hair and beauty", "niche": "general", "location_mode": "business_site", "services": ["Haircut"]}'::jsonb);
  perform public.update_onboarding_item(al.id, 'todo', '{"life_safety": "present_danger"}'::jsonb);
  -- the admin's tenant editor: a barbershop whose appointments are phone calls, the word-based 911 line, a new name
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  select * into t from public.tenants where id = tg;
  cfg := jsonb_set(jsonb_set(jsonb_set(jsonb_set(t.config, '{business,trade}', '"barbershop"'), '{booking,location_mode}', '"phone"'),
                             '{emergency,life_safety}', '"words"', true), '{business,name}', '"Luna Barbers"');
  perform public.admin_save_tenant(t.id, t.client_id, t.slug, t.status, t.twilio_number, cfg);
  if (select config from public.tenants where id = tg) is distinct from cfg then raise exception 'FAIL the admin save did not stick'; end if; c := c + 1;
  -- the owner saves the two forms: they send only what they show
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  perform public.update_onboarding_item(faq.id, 'done', '{"services": ["Haircut", "Beard trim"], "faq": [{"q": "Walk-ins?", "a": "Yes."}], "service_area": null}'::jsonb);
  perform public.update_onboarding_item(al.id, 'todo', '{"notify": {"sms": [], "email": ["owner@example.com"], "daily_summary": "19:00"}, "on_call_number": null, "emergency": {"keywords": [], "dial": null}}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if cfg #>> '{business,trade}' is distinct from 'barbershop' then raise exception 'FAIL the admin''s trade was reverted: %', cfg #>> '{business,trade}'; end if; c := c + 1;
  if cfg #>> '{booking,location_mode}' is distinct from 'phone' then raise exception 'FAIL the admin''s meeting type was reverted: %', cfg #>> '{booking,location_mode}'; end if; c := c + 1;
  if cfg #>> '{emergency,life_safety}' is distinct from 'words' then raise exception 'FAIL the admin''s 911 mode was reverted: %', cfg -> 'emergency'; end if; c := c + 1;
  if cfg #> '{booking,job_types}' is distinct from '["Haircut", "Beard trim"]'::jsonb or cfg #>> '{business,name}' is distinct from 'Luna Barbers'
     or cfg #> '{notify,email}' is distinct from '["owner@example.com"]'::jsonb then
    raise exception 'FAIL the owner''s own save or the admin''s name: %', cfg; end if; c := c + 1;
  select * into faq from public.onboarding_items where id = faq.id;
  select * into al from public.onboarding_items where id = al.id;
  if faq.data ->> 'trade' is distinct from 'barbershop' or faq.data ->> 'location_mode' is distinct from 'phone' or faq.data ->> 'niche' is distinct from 'general'
     or al.data ->> 'life_safety' is distinct from 'words' then raise exception 'FAIL step copies: % / %', faq.data, al.data; end if; c := c + 1;
  -- the owner can still choose: a meeting type sent by the form is applied
  perform public.update_onboarding_item(faq.id, 'done', '{"location_mode": "video"}'::jsonb);
  if (select config #>> '{booking,location_mode}' from public.tenants where id = tg) is distinct from 'video' then
    raise exception 'FAIL the owner''s choice after the admin edit'; end if; c := c + 1;
  -- an admin edit that takes a key away: the step copy gets the default, so it is not brought back either
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  select * into t from public.tenants where id = tg;
  cfg := t.config #- '{booking,location_mode}' #- '{emergency,life_safety}';
  perform public.admin_save_tenant(t.id, t.client_id, t.slug, t.status, t.twilio_number, cfg);
  perform set_config('request.jwt.claims', json_build_object('sub', ug, 'role', 'authenticated')::text, true);
  perform public.update_onboarding_item(faq.id, 'done', '{"services": ["Haircut"]}'::jsonb);
  perform public.update_onboarding_item(al.id, 'todo', '{"notify": {"sms": [], "email": ["owner@example.com"], "daily_summary": "18:00"}}'::jsonb);
  select config into cfg from public.tenants where id = tg;
  if coalesce(cfg #>> '{booking,location_mode}', 'auto') <> 'auto' or coalesce(cfg #>> '{emergency,life_safety}', '') <> '' then
    raise exception 'FAIL a removed value came back: % / %', cfg -> 'booking', cfg -> 'emergency'; end if; c := c + 1;
  -- a client cannot use the admin editor
  begin
    perform public.admin_save_tenant(t.id, t.client_id, t.slug, t.status, t.twilio_number, cfg); failed := false;
  exception when others then failed := sqlerrm = 'not_admin'; end;
  if not failed then raise exception 'FAIL a client saved through the admin editor'; end if; c := c + 1;

  -- ================================================================ C: access
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if has_function_privilege('authenticated', 'private.onboarding_patch(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('authenticated', 'private.onboarding_patch_before_meeting_type(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('anon', 'private.onboarding_account_keys(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('authenticated', 'private.onboarding_account_keys(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('anon', 'public.admin_save_tenant(uuid, uuid, text, public.tenant_status, text, jsonb)', 'execute')
     or not has_function_privilege('service_role', 'private.onboarding_patch(text, jsonb, jsonb)', 'execute') then
    raise exception 'FAIL function privileges'; end if; c := c + 1;

  raise exception 'MEETING_TYPE_TESTS_PASSED (% checks)', c;
end $$;
