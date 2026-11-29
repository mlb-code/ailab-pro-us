-- Apple iCloud Calendar as a calendar the receptionist books into, beside Google Calendar (2026-11-29).
-- Calendly is no longer offered anywhere (owner decision 2026-11-29); nothing about it is removed here: rows and configs
-- that name it keep reading the way they did, the runtime simply has no Calendly connection to use.
--
--   private.onboarding_patch_base         the calendar step also accepts {"provider": "apple"}: booking.provider = apple,
--                                         booking.enabled = true. Every other step and value goes to the previous body,
--                                         untouched, which now lives under private.onboarding_patch_base_v1 (renamed once,
--                                         the way 20261201100200 renamed private.onboarding_patch). private.onboarding_patch
--                                         itself is NOT replaced: it still calls private.onboarding_patch_base first and
--                                         then applies the general-account keys.
--   public.runtime_delete_credential      service role only: removes one stored credential (the portal's "Disconnect"
--                                         deletes the Apple sign-in for real, not just overwrites it).
--
-- The calendar step can be marked done only with a stored credential for the chosen provider (private.onboarding_apply
-- and public.setup_preview_step compare tenant_credentials.provider with the step's provider as text), so 'apple' needs
-- no change there: the runtime stores the encrypted sign-in under provider 'apple' before the portal marks the step done.
-- The Apple Account e-mail and the app-specific password never reach this database in clear: the runtime encrypts them
-- (AES-GCM, CRED_KEY) and stores ciphertext only, exactly like the OAuth tokens.
--
-- Additive and idempotent: one rename (once), one wrapper, one new function. Applying it twice is a no-op.
set check_function_bodies = off;

do $$ begin
  if to_regprocedure('private.onboarding_patch_base_v1(text, jsonb, jsonb)') is null then
    alter function private.onboarding_patch_base(text, jsonb, jsonb) rename to onboarding_patch_base_v1;
  end if;
end $$;

create or replace function private.onboarding_patch_base(p_key text, d jsonb, cfg jsonb) returns jsonb
language plpgsql stable set search_path = '' as $$
begin
  -- the one new value; "messages only" wins over a provider exactly as in the previous body
  if p_key = 'calendar' and d ->> 'provider' = 'apple' and coalesce(d ->> 'booking_mode', '') <> 'messages_only' then
    cfg := private.onboarding_patch_base_v1(p_key, d - 'provider', cfg);
    return jsonb_set(jsonb_set(cfg, '{booking,provider}', '"apple"'::jsonb, true), '{booking,enabled}', 'true'::jsonb, true);
  end if;
  return private.onboarding_patch_base_v1(p_key, d, cfg);
end $$;

revoke all on function private.onboarding_patch_base(text, jsonb, jsonb), private.onboarding_patch_base_v1(text, jsonb, jsonb)
  from public, anon, authenticated;
grant execute on function private.onboarding_patch_base(text, jsonb, jsonb), private.onboarding_patch_base_v1(text, jsonb, jsonb)
  to service_role;

-- ================================================================ runtime: delete one stored credential
-- runtime/app/store.py (SupabaseStore.delete_credential) calls this via /rest/v1/rpc. Returns whether a row was removed.
create or replace function public.runtime_delete_credential(p_tenant_id uuid, p_provider text)
returns boolean language plpgsql security definer set search_path = '' as $$
declare n int;
begin
  if private.api_role() not in ('service_role', '') then
    raise exception 'service_role_only' using errcode = '42501';
  end if;
  delete from private.tenant_credentials c where c.tenant_id = p_tenant_id and c.provider::text = p_provider;
  get diagnostics n = row_count;
  return n > 0;
end $$;

revoke all on function public.runtime_delete_credential(uuid, text) from public, anon, authenticated;
grant execute on function public.runtime_delete_credential(uuid, text) to service_role;
