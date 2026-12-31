-- The receptionist's voice, chosen by the owner (2026-12-31).
-- The runtime speaks in one of the voices of config/voices.json (runtime/app/voices.py). The owner may pick one in the
-- portal; the tenant config stores only its key (voice.voice_key), never a voice id:
--
--   private.receptionist_voices()         the keys an owner may choose. Keep in step with config/voices.json
--                                         (runtime/tests/test_voices.py compares the two).
--   public.set_receptionist_voice         the owner's (or an admin's) save: one key from that list, written to
--                                         config.voice.voice_key. Nothing else in the config changes.
--   public.update_tenant_settings         untouched: `voice` is not on its whitelist.
--
-- Optional for the owner: no key = the default voice. Not a checklist step, never part of go-live.
-- Mirrored by the mock backend (site/start/assets/mock/mock-backend.js).
-- Deploy the runtime first: an older runtime rejects voice.voice_key in the config (safe mode).
-- Additive and idempotent: two functions. No row is rewritten.
set check_function_bodies = off;

create or replace function private.receptionist_voices() returns text[]
language sql immutable set search_path = '' as $$
  select array['jessica', 'sarah', 'eric', 'chris']
$$;

create or replace function public.set_receptionist_voice(p_tenant_id uuid, p_voice text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  cfg jsonb;
begin
  if (select auth.uid()) is null then raise exception 'not_signed_in' using errcode = '42501'; end if;
  if not (private.owns_tenant(p_tenant_id) or private.is_admin()) then
    raise exception 'not_your_tenant' using errcode = '42501';
  end if;
  if p_voice is null or not (p_voice = any (private.receptionist_voices())) then
    raise exception 'invalid_setting:voice' using errcode = 'P0001';
  end if;
  update public.tenants t
     set config = t.config || jsonb_build_object('voice',
                    coalesce(t.config -> 'voice', '{}'::jsonb) || jsonb_build_object('voice_key', p_voice))
   where t.id = p_tenant_id returning t.config into cfg;
  perform private.log_event('tenant', p_tenant_id,
    (select c.user_id from public.tenants t join public.clients c on c.id = t.client_id where t.id = p_tenant_id),
    'settings_updated', jsonb_build_object('fields', jsonb_build_array('voice')), true);
  return cfg;
end $$;

revoke all on function private.receptionist_voices() from public, anon, authenticated;
revoke all on function public.set_receptionist_voice(uuid, text) from public, anon;
grant execute on function public.set_receptionist_voice(uuid, text) to authenticated, service_role;
