-- Appointment length and parallel appointments, set by the owner (2026-11-29).
-- A general account whose appointments are at the business, by phone or by video is offered exact start times
-- (runtime/app/tenants.py exact_times). Two settings of that mode become the owner's, saved from the checklist's faq step
-- like the meeting type (the portal form, the setup assistant):
--
--   booking.slot_minutes     length of one appointment in minutes, a whole number 15..240 (default 30 in the runtime)
--   booking.max_parallel     how many appointments the business can take at the same time, a whole number 1..20
--                            (default 1). The runtime offers a time while fewer than that many of OUR bookings overlap it;
--                            an event the owner put on the calendar always blocks its time.
--
--      private.onboarding_patch          the meeting-type wrapper keeps its body under a new name,
--                                        private.onboarding_patch_before_appointment_settings, and the new
--                                        private.onboarding_patch checks the two keys, calls it without them, then writes
--                                        them itself. No rule is copied; every other key keeps working exactly as before.
--                                        Mirrored by site/start/assets/onboarding-config.js (onboarding_parity_run.ts).
--      private.onboarding_account_keys   the same for the step's copies an admin's tenant save rebuilds
--                                        (20261201100500_us_meeting_type.sql): the previous body is
--                                        private.onboarding_account_keys_v1; the wrapper adds the two keys, so an admin's
--                                        edit of them is not undone by the owner's next save of the step.
--
-- Deploy the runtime first: an older runtime rejects booking.max_parallel in a tenant config (safe mode).
-- Additive and idempotent: two renames (each once), two wrappers. No row is rewritten.
set check_function_bodies = off;

-- ================================================================ slot_minutes and max_parallel in the faq step
do $$ begin
  if to_regprocedure('private.onboarding_patch_before_appointment_settings(text, jsonb, jsonb)') is null then
    alter function private.onboarding_patch(text, jsonb, jsonb) rename to onboarding_patch_before_appointment_settings;
  end if;
end $$;

create or replace function private.onboarding_patch(p_key text, d jsonb, cfg jsonb) returns jsonb
language plpgsql stable set search_path = '' as $$
declare v jsonb; n numeric; add jsonb := '{}'::jsonb;
begin
  if p_key = 'faq' and jsonb_typeof(d) = 'object' and (d ? 'slot_minutes' or d ? 'max_parallel') then
    if d ? 'slot_minutes' then
      v := d -> 'slot_minutes';
      if jsonb_typeof(v) <> 'number' then raise exception 'invalid_setting:booking.slot_minutes' using errcode = 'P0001'; end if;
      n := (v #>> '{}')::numeric;
      if n <> trunc(n) or n < 15 or n > 240 then raise exception 'invalid_setting:booking.slot_minutes' using errcode = 'P0001'; end if;
      add := add || jsonb_build_object('slot_minutes', n::int);
    end if;
    if d ? 'max_parallel' then
      v := d -> 'max_parallel';
      if jsonb_typeof(v) <> 'number' then raise exception 'invalid_setting:booking.max_parallel' using errcode = 'P0001'; end if;
      n := (v #>> '{}')::numeric;
      if n <> trunc(n) or n < 1 or n > 20 then raise exception 'invalid_setting:booking.max_parallel' using errcode = 'P0001'; end if;
      add := add || jsonb_build_object('max_parallel', n::int);
    end if;
    cfg := private.onboarding_patch_before_appointment_settings(p_key, d - 'slot_minutes' - 'max_parallel', cfg);
    return cfg || jsonb_build_object('booking', coalesce(cfg -> 'booking', '{}'::jsonb) || add);
  end if;
  return private.onboarding_patch_before_appointment_settings(p_key, d, cfg);
end $$;

-- ================================================================ the step's copies follow an admin's edit
do $$ begin
  if to_regprocedure('private.onboarding_account_keys_v1(text, jsonb, jsonb)') is null then
    alter function private.onboarding_account_keys(text, jsonb, jsonb) rename to onboarding_account_keys_v1;
  end if;
end $$;

create or replace function private.onboarding_account_keys(p_key text, data jsonb, cfg jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare v jsonb; n numeric;
begin
  data := private.onboarding_account_keys_v1(p_key, data, cfg);
  if data is null or jsonb_typeof(data) <> 'object' or p_key <> 'faq' then return data; end if;
  cfg := coalesce(cfg, '{}'::jsonb);
  if data ? 'slot_minutes' then
    v := cfg #> '{booking,slot_minutes}';
    if v is null or jsonb_typeof(v) = 'null' then data := data - 'slot_minutes';   -- not set: the runtime's default applies
    else
      n := case when jsonb_typeof(v) = 'number' then (v #>> '{}')::numeric end;
      data := case when n is not null and n = trunc(n) and n between 15 and 240
                   then data || jsonb_build_object('slot_minutes', n::int) else data - 'slot_minutes' end;
    end if;
  end if;
  if data ? 'max_parallel' then
    v := cfg #> '{booking,max_parallel}';
    if v is null or jsonb_typeof(v) = 'null' then data := data - 'max_parallel';
    else
      n := case when jsonb_typeof(v) = 'number' then (v #>> '{}')::numeric end;
      data := case when n is not null and n = trunc(n) and n between 1 and 20
                   then data || jsonb_build_object('max_parallel', n::int) else data - 'max_parallel' end;
    end if;
  end if;
  return data;
end $$;

-- same access as before: never callable by clients; the service role (Edge Functions) may call the patch functions
revoke all on function private.onboarding_patch(text, jsonb, jsonb), private.onboarding_patch_before_appointment_settings(text, jsonb, jsonb),
  private.onboarding_account_keys(text, jsonb, jsonb), private.onboarding_account_keys_v1(text, jsonb, jsonb) from public, anon, authenticated;
grant execute on function private.onboarding_patch(text, jsonb, jsonb), private.onboarding_patch_before_appointment_settings(text, jsonb, jsonb)
  to service_role;
