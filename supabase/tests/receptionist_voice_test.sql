-- The receptionist's voice (20261231100000_us_receptionist_voice.sql): the owner saves one of the listed keys, never a
-- voice id; another owner cannot; nothing else in the config changes; tenant settings still refuse `voice`.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with RECEPTIONIST_VOICE_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/receptionist_voice_run.ts
do $$
declare
  uo uuid := gen_random_uuid(); ux uuid := gen_random_uuid(); ad uuid := gen_random_uuid(); n int;
  r jsonb; tn uuid; cfg jsonb; before jsonb; c int := 0; failed boolean; k text; bad text;
begin
  insert into auth.users (id, email) values (uo, 'voice-owner@example.com'), (ux, 'voice-other@example.com'), (ad, 'voice-admin@example.com');
  update public.profiles set is_admin = true where id = ad;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', uo, 'role', 'authenticated')::text, true);
  update public.profiles set company = 'Petal & Stem Flowers', phone = '(312) 555-0111', niche = 'general', trade = 'flower shop' where id = uo;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update private.settings set billing_mock_enabled = true where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', uo, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PRO', 14);
  tn := (r ->> 'tenant_id')::uuid;
  select config into before from public.tenants where id = tn;
  if before #> '{voice,voice_key}' is not null then raise exception 'FAIL a new tenant has a voice key: %', before -> 'voice'; end if; c := c + 1;

  -- ================================================================ A: each listed key is saved, and only the key changes
  foreach k in array array['sarah', 'eric', 'chris', 'jessica'] loop
    cfg := public.set_receptionist_voice(tn, k);
    if cfg #>> '{voice,voice_key}' is distinct from k or (select config #>> '{voice,voice_key}' from public.tenants where id = tn) is distinct from k then
      raise exception 'FAIL voice % not saved: %', k, cfg -> 'voice'; end if; c := c + 1;
  end loop;
  select config into cfg from public.tenants where id = tn;
  if (cfg #- '{voice,voice_key}') is distinct from before then raise exception 'FAIL the save changed more than the key'; end if; c := c + 1;

  -- ================================================================ B: a voice id or anything not listed is refused
  foreach bad in array array['cgSgspJ2msm6clMCkdW9', 'cgSgspJ2msm6clMCkdW9-v4', 'Polly.Joanna-Neural', 'JESSICA', 'nobody', ''] loop
    begin
      perform public.set_receptionist_voice(tn, bad); failed := false;
    exception when others then failed := sqlerrm = 'invalid_setting:voice'; end;
    if not failed then raise exception 'FAIL voice "%" was accepted', bad; end if; c := c + 1;
  end loop;
  begin
    perform public.set_receptionist_voice(tn, null); failed := false;
  exception when others then failed := sqlerrm = 'invalid_setting:voice'; end;
  if not failed then raise exception 'FAIL a null voice was accepted'; end if; c := c + 1;
  begin
    perform public.update_tenant_settings(tn, '{"voice": {"voice_key": "eric", "tts_voice": "cgSgspJ2msm6clMCkdW9"}}'::jsonb); failed := false;
  exception when others then failed := sqlerrm like 'field_not_allowed:%'; end;
  if not failed then raise exception 'FAIL tenant settings accepted a voice'; end if; c := c + 1;
  if (select config from public.tenants where id = tn) is distinct from cfg then raise exception 'FAIL a refused save wrote'; end if; c := c + 1;

  -- ================================================================ C: another owner cannot; an admin can; anon cannot
  perform set_config('request.jwt.claims', json_build_object('sub', ux, 'role', 'authenticated')::text, true);
  begin
    perform public.set_receptionist_voice(tn, 'eric'); failed := false;
  exception when others then failed := sqlerrm = 'not_your_tenant'; end;
  if not failed then raise exception 'FAIL another user changed the voice'; end if; c := c + 1;
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  cfg := public.set_receptionist_voice(tn, 'chris');
  if cfg #>> '{voice,voice_key}' <> 'chris' then raise exception 'FAIL the admin could not set the voice'; end if; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select count(*) into n from public.events e where e.type = 'settings_updated' and e.entity_id = tn and e.payload -> 'fields' = '["voice"]'::jsonb;
  if n <> 5 then raise exception 'FAIL voice events (%)', n; end if; c := c + 1;
  if has_function_privilege('anon', 'public.set_receptionist_voice(uuid, text)', 'execute')
     or has_function_privilege('authenticated', 'private.receptionist_voices()', 'execute')
     or not has_function_privilege('authenticated', 'public.set_receptionist_voice(uuid, text)', 'execute') then
    raise exception 'FAIL function privileges'; end if; c := c + 1;

  raise exception 'RECEPTIONIST_VOICE_TESTS_PASSED (% checks)', c;
end $$;
