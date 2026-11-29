-- Meeting type chosen by the owner (2026-11-29): a general account's appointments may be a phone call or a video call, and
-- an admin's edit of the kind of business is never undone by the owner's next checklist save.
--
--   booking.location_mode            'phone' (the business calls the customer at the booked time) and 'video' (the business
--                                    sends the link) are accepted next to 'auto' | 'customer_site' | 'business_site' |
--                                    'remote' (runtime/app/tenants.py Booking.location_mode). The checklist's faq step key
--                                    location_mode is how the owner sets it (portal form, setup assistant).
--      private.onboarding_patch      the general-account wrapper keeps its body under a new name,
--                                    private.onboarding_patch_before_meeting_type, and the new private.onboarding_patch
--                                    calls it first (without the location_mode key), then writes location_mode itself. No
--                                    rule is copied; every other key keeps working exactly as before. Callers (the
--                                    onboarding_apply trigger, public.setup_preview_step) keep calling private.onboarding_patch.
--                                    Mirrored by site/start/assets/onboarding-config.js (onboarding_parity_run.ts).
--
--   The revert: a checklist step's stored data keeps every key ever saved with it (update_onboarding_item merges), and
--   onboarding_apply re-applies the whole stored data at each save. The setup assistant stores the kind of business in the
--   faq step (trade, niche, location_mode, call_rules) and the 911 mode in the alerts step (life_safety). After an admin
--   changed one of those in the tenant config (public.admin_save_tenant), the owner's next save of the step (which does not
--   send those keys) re-applied the old stored copy and silently undid the admin's edit.
--      private.onboarding_account_keys(step, data, config)   the step's copies of those keys, rebuilt from a config (only the
--                                    keys the step already carries; a key the config does not set gets its default)
--      public.admin_save_tenant      the same function as before, plus: before the new config is written, the client's faq
--                                    and alerts steps get their copies rebuilt from it, so a later save applies the admin's
--                                    values (the same way public.admin_set_call_rules already did for the call rules).
--                                    The steps are updated BEFORE the config, so the onboarding_apply run they cause works on
--                                    the old config and the admin's config, written right after, is what stays.
--
-- Additive and idempotent: one renamed function (once), two new functions, one replaced function body. No row is rewritten.
set check_function_bodies = off;

-- ================================================================ location_mode: phone and video
do $$ begin
  if to_regprocedure('private.onboarding_patch_before_meeting_type(text, jsonb, jsonb)') is null then
    alter function private.onboarding_patch(text, jsonb, jsonb) rename to onboarding_patch_before_meeting_type;
  end if;
end $$;

create or replace function private.onboarding_patch(p_key text, d jsonb, cfg jsonb) returns jsonb
language plpgsql stable set search_path = '' as $$
declare t text;
begin
  if p_key = 'faq' and jsonb_typeof(d) = 'object' and d ? 'location_mode' then
    t := d ->> 'location_mode';
    if jsonb_typeof(d -> 'location_mode') <> 'string'
       or t not in ('auto', 'customer_site', 'business_site', 'remote', 'phone', 'video') then
      raise exception 'invalid_setting:booking.location_mode' using errcode = 'P0001'; end if;
    cfg := private.onboarding_patch_before_meeting_type(p_key, d - 'location_mode', cfg);
    return cfg || jsonb_build_object('booking', coalesce(cfg -> 'booking', '{}'::jsonb) || jsonb_build_object('location_mode', t));
  end if;
  return private.onboarding_patch_before_meeting_type(p_key, d, cfg);
end $$;

-- ================================================================ the step's copies of the account keys, from a config
create or replace function private.onboarding_account_keys(p_key text, data jsonb, cfg jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare v jsonb;
begin
  if data is null or jsonb_typeof(data) <> 'object' then return data; end if;
  cfg := coalesce(cfg, '{}'::jsonb);
  if p_key = 'faq' then
    if data ? 'trade' then
      data := data || jsonb_build_object('trade', case when jsonb_typeof(cfg #> '{business,trade}') = 'string'
                                                       then to_jsonb(left(btrim(cfg #>> '{business,trade}'), 60)) else '""'::jsonb end);
    end if;
    if data ? 'niche' then
      -- the checklist only moves between these two; a real-estate (or unknown) account type is never written back
      data := case when (cfg #>> '{business,niche}') in ('general', 'home_services')
                   then data || jsonb_build_object('niche', cfg #>> '{business,niche}') else data - 'niche' end;
    end if;
    if data ? 'location_mode' then
      v := to_jsonb(coalesce(cfg #>> '{booking,location_mode}', 'auto'));
      data := case when (v #>> '{}') in ('auto', 'customer_site', 'business_site', 'remote', 'phone', 'video')
                   then data || jsonb_build_object('location_mode', v) else data - 'location_mode' end;
    end if;
    if data ? 'call_rules' then
      data := data || jsonb_build_object('call_rules', case when jsonb_typeof(cfg #> '{guard,rules}') = 'array'
                                                            then cfg #> '{guard,rules}' else '[]'::jsonb end);
    end if;
  elsif p_key = 'alerts' then
    if data ? 'life_safety' then
      v := cfg #> '{emergency,life_safety}';
      data := data || jsonb_build_object('life_safety', case when jsonb_typeof(v) = 'string' and (v #>> '{}') in ('words', 'present_danger')
                                                             then v else 'null'::jsonb end);
    end if;
  end if;
  return data;
end $$;

-- ================================================================ admin tenant editor: the steps follow the admin's edit
-- As in 20261011101700_us_portal_b7.sql, plus the step copies (UPDATE path only: a new tenant has no edit to protect).
create or replace function public.admin_save_tenant(p_id uuid, p_client_id uuid, p_slug text, p_status public.tenant_status,
                                                    p_twilio_number text, p_config jsonb)
returns public.tenants
language plpgsql security definer set search_path = '' as $$
declare
  t public.tenants;
begin
  if (select auth.uid()) is null or not private.is_admin() then raise exception 'not_admin' using errcode = '42501'; end if;
  if p_config is null or jsonb_typeof(p_config) <> 'object' then raise exception 'config_must_be_object' using errcode = 'P0001'; end if;
  if p_id is null then
    insert into public.tenants (client_id, slug, status, twilio_number, config)
    values (p_client_id, p_slug, coalesce(p_status, 'sandbox'), nullif(p_twilio_number, ''), p_config)
    returning * into t;
  else
    select * into t from public.tenants x where x.id = p_id for update;
    if not found then raise exception 'not_found' using errcode = 'P0002'; end if;
    -- before the config: the checklist steps' copies of the kind of business and the 911 mode become the admin's values
    -- (a step whose other stored values the old config refuses keeps its copies, as before; the edit is still saved)
    begin
      update public.onboarding_items o set data = private.onboarding_account_keys(o.key, o.data, p_config)
       where o.client_id = t.client_id and o.key in ('faq', 'alerts')
         and o.data is distinct from private.onboarding_account_keys(o.key, o.data, p_config);
    exception when sqlstate 'P0001' then
      perform private.log_event('tenant', t.id, null, 'onboarding_copy_not_updated', jsonb_build_object('error', left(sqlerrm, 200)), false);
    end;
    update public.tenants x
       set slug = coalesce(p_slug, x.slug), status = coalesce(p_status, x.status),
           twilio_number = nullif(p_twilio_number, ''), config = p_config
     where x.id = p_id returning * into t;
    if not found then raise exception 'not_found' using errcode = 'P0002'; end if;
  end if;
  perform private.log_event('tenant', t.id, (select c.user_id from public.clients c where c.id = t.client_id),
    case when p_id is null then 'tenant_created' else 'tenant_saved' end,
    jsonb_build_object('slug', t.slug, 'status', t.status), false);
  return t;
end $$;

-- same access as before: never callable by clients; the service role (Edge Functions) may call the patch functions
revoke all on function private.onboarding_patch(text, jsonb, jsonb), private.onboarding_patch_before_meeting_type(text, jsonb, jsonb),
  private.onboarding_account_keys(text, jsonb, jsonb) from public, anon, authenticated;
grant execute on function private.onboarding_patch(text, jsonb, jsonb), private.onboarding_patch_before_meeting_type(text, jsonb, jsonb)
  to service_role;
revoke all on function public.admin_save_tenant(uuid, uuid, text, public.tenant_status, text, jsonb) from public, anon;
grant execute on function public.admin_save_tenant(uuid, uuid, text, public.tenant_status, text, jsonb) to authenticated, service_role;
