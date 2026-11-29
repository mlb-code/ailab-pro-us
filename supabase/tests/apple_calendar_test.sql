-- Apple iCloud Calendar in the calendar step (20261202100000_us_apple_calendar_enum.sql + 20261202100100_us_apple_calendar.sql):
-- the step accepts provider 'apple' (booking.provider = apple, booking.enabled = true), can be marked done only when the
-- runtime stored the encrypted sign-in under provider 'apple', "messages only" still wins, every other step and value
-- behaves as before (the general-account wrapper included), and public.runtime_delete_credential really removes the row.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with APPLE_CALENDAR_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/apple_calendar_run.ts
do $$
declare
  ua uuid := gen_random_uuid();
  r jsonb; ca uuid; ta uuid; it public.onboarding_items; cfg jsonb; c int := 0; ok boolean;
  svc constant text := 'service_role';
begin
  insert into auth.users (id, email) values (ua, 'apple-cal@example.com');
  update public.profiles set company = 'Orchard Plumbing', phone = '(713) 555-0140' where id = ua;
  update private.settings set billing_mock_enabled = true where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14);
  ca := (r ->> 'client_id')::uuid; ta := (r ->> 'tenant_id')::uuid;
  select * into it from public.onboarding_items where client_id = ca and key = 'calendar';

  -- ================================================================ done needs a stored Apple credential
  begin perform public.update_onboarding_item(it.id, 'done', '{"provider": "apple"}');
    raise exception 'FAIL apple marked done without a stored sign-in';
  exception when sqlstate 'P0001' then if sqlerrm <> 'calendar_not_connected' then raise; end if; end; c := c + 1;
  begin perform public.setup_preview_step(it.id, '{"provider": "apple"}', 'done');
    raise exception 'FAIL preview: apple done without a stored sign-in';
  exception when sqlstate 'P0001' then if sqlerrm <> 'calendar_not_connected' then raise; end if; end; c := c + 1;
  -- a Google credential is not an Apple connection
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  perform public.runtime_put_credential(ta, 'google', 'v1.google-cipher');
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  begin perform public.update_onboarding_item(it.id, 'done', '{"provider": "apple"}');
    raise exception 'FAIL apple marked done with only a Google credential';
  exception when sqlstate 'P0001' then if sqlerrm <> 'calendar_not_connected' then raise; end if; end; c := c + 1;

  -- the runtime stores the encrypted sign-in (ciphertext only), then the portal marks the step done
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  perform public.runtime_put_credential(ta, 'apple', 'v1.apple-cipher');
  if public.runtime_get_credential(ta, 'apple') is distinct from 'v1.apple-cipher' then raise exception 'FAIL apple credential put/get'; end if; c := c + 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  cfg := public.setup_preview_step(it.id, '{"provider": "apple"}', 'done');
  if cfg #>> '{booking,provider}' <> 'apple' or (cfg #>> '{booking,enabled}')::boolean is not true then raise exception 'FAIL preview %', cfg -> 'booking'; end if; c := c + 1;
  if (select config #>> '{booking,provider}' from public.tenants where id = ta) = 'apple' then raise exception 'FAIL preview wrote the config'; end if; c := c + 1;
  perform public.update_onboarding_item(it.id, 'done', '{"provider": "apple", "connected_at": "2026-11-29T10:00:00Z", "booking_mode": null}');
  select config into cfg from public.tenants where id = ta;
  if cfg #>> '{booking,provider}' <> 'apple' or (cfg #>> '{booking,enabled}')::boolean is not true then raise exception 'FAIL config %', cfg -> 'booking'; end if; c := c + 1;
  if jsonb_array_length(cfg #> '{booking,windows}') < 1 or cfg #>> '{business,name}' is null then raise exception 'FAIL the rest of the config changed'; end if; c := c + 1;
  -- the client can never read the stored credential
  ok := false;
  begin perform public.runtime_get_credential(ta, 'apple'); exception when others then ok := true; end;
  if not ok then raise exception 'FAIL client read the credential'; end if; c := c + 1;

  -- ================================================================ messages only still wins; back to Apple re-enables booking
  perform public.update_onboarding_item(it.id, 'done', '{"booking_mode": "messages_only", "provider": null}');
  select config into cfg from public.tenants where id = ta;
  if (cfg #>> '{booking,enabled}')::boolean is not false or cfg #>> '{booking,provider}' <> 'apple' then raise exception 'FAIL messages only %', cfg -> 'booking'; end if; c := c + 1;
  perform public.update_onboarding_item(it.id, 'done', '{"booking_mode": "messages_only", "provider": "apple"}');
  if ((select config from public.tenants where id = ta) #>> '{booking,enabled}')::boolean is not false then raise exception 'FAIL messages only with a provider named'; end if; c := c + 1;
  perform public.update_onboarding_item(it.id, 'done', '{"provider": "apple", "booking_mode": null}');
  if ((select config from public.tenants where id = ta) #>> '{booking,enabled}')::boolean is not true then raise exception 'FAIL booking not re-enabled'; end if; c := c + 1;

  -- ================================================================ everything else as before
  begin perform public.update_onboarding_item(it.id, null, '{"provider": "outlook"}'); raise exception 'FAIL unknown provider accepted';
  exception when sqlstate 'P0001' then if sqlerrm <> 'invalid_setting:booking.provider' then raise; end if; end; c := c + 1;
  perform public.update_onboarding_item(it.id, 'done', '{"provider": "google", "booking_mode": null}');
  if (select config #>> '{booking,provider}' from public.tenants where id = ta) <> 'google' then raise exception 'FAIL google'; end if; c := c + 1;
  -- another step, and a general-account key (applied by private.onboarding_patch after the base): both still work
  select * into it from public.onboarding_items where client_id = ca and key = 'hours';
  perform public.update_onboarding_item(it.id, null, '{"timezone": "America/Denver"}');
  if (select config #>> '{business,timezone}' from public.tenants where id = ta) <> 'America/Denver' then raise exception 'FAIL hours step'; end if; c := c + 1;
  select * into it from public.onboarding_items where client_id = ca and key = 'faq';
  perform public.update_onboarding_item(it.id, null, '{"trade": "  hair salon "}');
  if (select config #>> '{business,trade}' from public.tenants where id = ta) <> 'hair salon' then raise exception 'FAIL general-account key lost'; end if; c := c + 1;
  -- the patch functions directly: null data, and the previous body is still reachable under its new name
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if private.onboarding_patch('calendar', null, '{"booking": {"provider": "google"}}'::jsonb) <> '{"booking": {"provider": "google"}}'::jsonb then
    raise exception 'FAIL null data'; end if; c := c + 1;
  if private.onboarding_patch_base('calendar', '{"provider": "apple", "booking_link": "https://calendly.com/a/b"}', '{"booking": {"enabled": false}}'::jsonb)
       <> '{"booking": {"provider": "apple", "enabled": true, "booking_link": "https://calendly.com/a/b"}}'::jsonb then
    raise exception 'FAIL apple beside the other calendar keys'; end if; c := c + 1;
  ok := false;
  begin perform private.onboarding_patch_base_v1('calendar', '{"provider": "apple"}', '{}'::jsonb); exception when sqlstate 'P0001' then ok := true; end;
  if not ok then raise exception 'FAIL the previous body changed'; end if; c := c + 1;
  if has_function_privilege('authenticated', 'private.onboarding_patch_base(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('anon', 'private.onboarding_patch_base_v1(text, jsonb, jsonb)', 'execute')
     or has_function_privilege('authenticated', 'public.runtime_delete_credential(uuid, text)', 'execute')
     or has_function_privilege('anon', 'public.runtime_delete_credential(uuid, text)', 'execute') then
    raise exception 'FAIL a client role may execute a private function'; end if; c := c + 1;

  -- ================================================================ Disconnect deletes the stored sign-in
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  ok := false;
  begin perform public.runtime_delete_credential(ta, 'apple'); exception when others then ok := true; end;
  if not ok then raise exception 'FAIL client deleted a credential'; end if; c := c + 1;
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  if public.runtime_get_credential(ta, 'apple') is null then raise exception 'FAIL the refused delete removed the row'; end if; c := c + 1;
  if public.runtime_delete_credential(ta, 'apple') is not true then raise exception 'FAIL delete'; end if; c := c + 1;
  if public.runtime_delete_credential(ta, 'apple') is not false then raise exception 'FAIL second delete'; end if; c := c + 1;
  if public.runtime_get_credential(ta, 'apple') is not null then raise exception 'FAIL credential still stored'; end if; c := c + 1;
  if public.runtime_get_credential(ta, 'google') is distinct from 'v1.google-cipher' then raise exception 'FAIL the other provider was deleted too'; end if; c := c + 1;
  if public.runtime_delete_credential(ta, 'no-such-provider') is not false then raise exception 'FAIL unknown provider'; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if exists (select 1 from private.tenant_credentials k where k.tenant_id = ta and k.provider::text = 'apple') then raise exception 'FAIL row left'; end if; c := c + 1;
  -- and without it the step cannot be marked done for Apple again
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  select * into it from public.onboarding_items where client_id = ca and key = 'calendar';
  perform public.update_onboarding_item(it.id, 'todo', '{"booking_mode": "messages_only", "provider": null}');
  begin perform public.update_onboarding_item(it.id, 'done', '{"provider": "apple", "booking_mode": null}');
    raise exception 'FAIL apple done after the sign-in was deleted';
  exception when sqlstate 'P0001' then if sqlerrm <> 'calendar_not_connected' then raise; end if; end; c := c + 1;

  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  raise exception 'APPLE_CALENDAR_TESTS_PASSED (% checks)', c;
end $$;
