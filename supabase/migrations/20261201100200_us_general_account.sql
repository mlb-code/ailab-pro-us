-- General account type (2026-11-28): a FirstRing account for any business that needs a receptionist and is neither a
-- home-service trade nor real estate (a salon, a bookkeeper, a photographer, an insurance agency...). The receptionist
-- runtime reads it from the tenant config (runtime/app/tenant_schema.json): business.niche = 'general', business.trade
-- (the kind of business in a few words), booking.location_mode and guard.rules. This migration makes the database ACCEPT
-- and WRITE those values; nothing here offers the type at sign-up (the picker still shows the two niches of brand.json).
--
--   public.niche 'general'            the previous migration; here: its private.niches row (not visible, not early access)
--   public.profiles.trade             the kind of business, optional, client-editable like the rest of the profile
--   private.default_tenant_config     a profile / questionnaire niche of 'general' gives a general tenant; the trade comes
--                                     from the questionnaire answer or the profile; the default service is "Appointment"
--   private.onboarding_patch          the checklist-step -> config rules, plus these optional keys:
--        step 'faq'    : trade (text, 60), niche ('general' | 'home_services'; never to or from real_estate),
--                        location_mode ('auto' | 'customer_site' | 'business_site' | 'remote'),
--                        call_rules (array of 'fair_housing' | 'lending' | 'insurance' | 'tax_financial'): ADD-ONLY. The
--                        rules already in the config are kept and the listed ones are added; a shorter list or [] removes
--                        nothing. Profession rules are locked for the business owner: only an admin removes one, with
--                        public.admin_set_call_rules(tenant, rules) below.
--        step 'alerts' : handoff_number (the number to ring when a caller asks for a person; null = take a message),
--                        urgent_number  (the number to ring for the owner's urgent words; null = none)
--                        Both are applied after on_call_number, which still sets the two together as before.
--                        life_safety ('words' | 'present_danger' | null = by account type): WHEN the 911 line is said.
--                        There is no value that switches the 911 line off.
--   public.admin_set_call_rules       admin only: sets a tenant's profession rules exactly (the one way to remove a rule)
--      The existing rules are untouched: the function that held them is renamed to private.onboarding_patch_base and the
--      new private.onboarding_patch calls it first, then applies the keys above. Callers (the onboarding_apply trigger,
--      public.setup_preview_step) keep calling private.onboarding_patch. Mirrored by site/start/assets/onboarding-config.js;
--      supabase/tests/offline/onboarding_parity_run.ts compares the two.
--
-- Additive and idempotent: one nullable column, one catalogue row, one renamed function, two replaced function bodies.
-- No existing row is rewritten and a home_services / real_estate tenant's config comes out exactly as before.
set check_function_bodies = off;

insert into private.niches (key, label, visible, early_access) values ('general', 'Other business', false, false)
on conflict (key) do update set label = excluded.label, visible = excluded.visible, early_access = excluded.early_access;

alter table public.profiles add column if not exists trade text check (length(trade) <= 60);
comment on column public.profiles.trade is 'The kind of business in a few words (e.g. "hair salon"); copied to the tenant config as business.trade at provisioning. Optional, client-editable.';

-- ================================================================ tenant config from the sign-up profile
-- As in 20261125100000_us_subscriptions.sql, plus: niche 'general' is kept (anything else that is not real_estate is still
-- home_services), the trade also comes from the profile, and a general tenant's default service is "Appointment".
create or replace function private.default_tenant_config(p_client uuid, p_phone text) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  cl public.clients; p public.profiles; q public.questionnaires; tz text; v_phone text; niche text; svc jsonb; trade text;
  email text;
begin
  select * into cl from public.clients where id = p_client;
  select * into p from public.profiles where id = cl.user_id;
  select * into q from public.questionnaires x where x.user_id = cl.user_id order by x.updated_at desc limit 1;
  v_phone := coalesce(private.us_e164(p_phone), private.us_e164(p.phone));
  tz := case when private.valid_tz(p.timezone) then p.timezone end;
  tz := coalesce(tz, private.area_code_tz(v_phone), 'America/New_York');
  niche := case coalesce(q.niche::text, p.niche::text) when 'real_estate' then 'real_estate' when 'general' then 'general'
                                                       else 'home_services' end;
  trade := left(btrim(coalesce(nullif(btrim(q.answers ->> 'trade'), ''), p.trade, '')), 60);
  svc := case when jsonb_typeof(q.answers -> 'services') = 'array'
              then (select jsonb_agg(y) from (select left(btrim(x), 80) y from jsonb_array_elements_text(q.answers -> 'services') x
                     where btrim(x) <> '' limit 30) z) end;
  if svc is null or jsonb_array_length(svc) = 0 then
    svc := case niche when 'real_estate' then '["Buyer consultation", "Listing consultation", "Home showing"]'::jsonb
                      when 'general' then '["Appointment"]'::jsonb
                      else jsonb_build_array(coalesce(nullif(trade, '') || ' service call', 'Service call'), 'Estimate') end;
  end if;
  email := lower(coalesce(nullif(btrim(p.contact_email), ''), nullif(btrim(p.email), '')));
  return jsonb_build_object(
    'business', jsonb_build_object('name', left(coalesce(nullif(btrim(cl.business_name), ''), nullif(btrim(p.company), ''),
                                                         nullif(btrim(p.full_name), ''), 'Your business'), 120),
                                   'niche', niche, 'trade', trade, 'timezone', tz, 'service_area_zips', '[]'::jsonb)
                || case when v_phone is not null then jsonb_build_object('main_phone', v_phone) else '{}'::jsonb end,
    'voice', jsonb_build_object('greeting', ''),  -- empty = the runtime greets with the business name + the call notice
    'hours', jsonb_build_object('mon', jsonb_build_array('08:00', '17:00'), 'tue', jsonb_build_array('08:00', '17:00'),
                                'wed', jsonb_build_array('08:00', '17:00'), 'thu', jsonb_build_array('08:00', '17:00'),
                                'fri', jsonb_build_array('08:00', '17:00'), 'sat', null, 'sun', null),
    'booking', jsonb_build_object('provider', 'calendly', 'enabled', true, 'job_types', svc,
                                  'windows', '[["08:00", "12:00"], ["12:00", "16:00"]]'::jsonb),
    'notify', jsonb_build_object('sms', '[]'::jsonb, 'email', case when email is not null then jsonb_build_array(email) else '[]'::jsonb end,
                                 'daily_summary', '19:00'),
    'paused', false);
end $$;

-- ================================================================ checklist step -> config: the general-account keys
-- The existing function keeps its body under a new name (once: a second run finds it already renamed and leaves it).
do $$ begin
  if to_regprocedure('private.onboarding_patch_base(text, jsonb, jsonb)') is null then
    alter function private.onboarding_patch(text, jsonb, jsonb) rename to onboarding_patch_base;
  end if;
end $$;

create or replace function private.onboarding_patch(p_key text, d jsonb, cfg jsonb) returns jsonb
language plpgsql stable set search_path = '' as $$
declare v jsonb; t text;
begin
  cfg := private.onboarding_patch_base(p_key, d, cfg);
  d := coalesce(d, '{}'::jsonb);
  if p_key = 'faq' then
    if d ? 'trade' then
      if jsonb_typeof(d -> 'trade') <> 'string' or length(btrim(d ->> 'trade')) > 60 then
        raise exception 'invalid_setting:business.trade' using errcode = 'P0001'; end if;
      cfg := cfg || jsonb_build_object('business', coalesce(cfg -> 'business', '{}'::jsonb) || jsonb_build_object('trade', btrim(d ->> 'trade')));
    end if;
    if d ? 'niche' then
      -- only between the two account types that share a checklist; a real-estate account is never switched here
      t := d ->> 'niche';
      if jsonb_typeof(d -> 'niche') <> 'string' or t not in ('general', 'home_services') or (cfg #>> '{business,niche}') = 'real_estate' then
        raise exception 'invalid_setting:business.niche' using errcode = 'P0001'; end if;
      cfg := cfg || jsonb_build_object('business', coalesce(cfg -> 'business', '{}'::jsonb) || jsonb_build_object('niche', t));
    end if;
    if d ? 'location_mode' then
      t := d ->> 'location_mode';
      if jsonb_typeof(d -> 'location_mode') <> 'string' or t not in ('auto', 'customer_site', 'business_site', 'remote') then
        raise exception 'invalid_setting:booking.location_mode' using errcode = 'P0001'; end if;
      cfg := cfg || jsonb_build_object('booking', coalesce(cfg -> 'booking', '{}'::jsonb) || jsonb_build_object('location_mode', t));
    end if;
    if d ? 'call_rules' then
      v := d -> 'call_rules';
      if jsonb_typeof(v) <> 'array' or jsonb_array_length(v) > 8
         or exists (select 1 from jsonb_array_elements(v) x where jsonb_typeof(x) <> 'string'
                     or (x #>> '{}') not in ('fair_housing', 'lending', 'insurance', 'tax_financial'))
         or (select count(distinct e.x) from jsonb_array_elements_text(v) as e(x)) <> jsonb_array_length(v) then
        raise exception 'invalid_setting:guard.rules' using errcode = 'P0001'; end if;
      -- add-only (locked for the owner): the rules already set stay, in their order; new ones are appended
      v := coalesce((select jsonb_agg(o.x order by o.n) from jsonb_array_elements_text(
                       case when jsonb_typeof(cfg #> '{guard,rules}') = 'array' then cfg #> '{guard,rules}' else '[]'::jsonb end)
                       with ordinality as o(x, n)), '[]'::jsonb)
           || coalesce((select jsonb_agg(a.x order by a.n) from jsonb_array_elements_text(v) with ordinality as a(x, n)
                         where not coalesce(cfg #> '{guard,rules}', '[]'::jsonb) ? a.x), '[]'::jsonb);
      cfg := cfg || jsonb_build_object('guard', coalesce(cfg -> 'guard', '{}'::jsonb) || jsonb_build_object('rules', v));
    end if;
  elsif p_key = 'alerts' then
    if d ? 'handoff_number' then
      v := d -> 'handoff_number';
      if not (jsonb_typeof(v) = 'null' or private.is_us_e164(v)) then raise exception 'invalid_setting:handoff.number' using errcode = 'P0001'; end if;
      cfg := cfg || jsonb_build_object('handoff', coalesce(cfg -> 'handoff', '{}'::jsonb)
               || jsonb_build_object('mode', case when jsonb_typeof(v) = 'null' then 'message' else 'dial' end, 'number', v));
    end if;
    if d ? 'urgent_number' then
      v := d -> 'urgent_number';
      if not (jsonb_typeof(v) = 'null' or private.is_us_e164(v)) then raise exception 'invalid_setting:emergency.dial' using errcode = 'P0001'; end if;
      cfg := cfg || jsonb_build_object('emergency', coalesce(cfg -> 'emergency', '{}'::jsonb) || jsonb_build_object('dial', v));
    end if;
    if d ? 'life_safety' then
      -- when the 911 line is said, never whether: only these two modes exist (null = by account type)
      v := d -> 'life_safety';
      if not (jsonb_typeof(v) = 'null' or (jsonb_typeof(v) = 'string' and (v #>> '{}') in ('words', 'present_danger'))) then
        raise exception 'invalid_setting:emergency.life_safety' using errcode = 'P0001'; end if;
      cfg := cfg || jsonb_build_object('emergency', coalesce(cfg -> 'emergency', '{}'::jsonb) || jsonb_build_object('life_safety', v));
    end if;
  end if;
  return cfg;
end $$;

-- ================================================================ admin: set a tenant's profession rules exactly
-- The checklist path only ever adds rules. Removing one is an admin decision: this sets guard.rules to exactly p_rules and
-- writes the same list into the client's Services step, so a later save of that step does not bring a removed rule back.
create or replace function public.admin_set_call_rules(p_tenant uuid, p_rules jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare t public.tenants; was jsonb;
begin
  if (select auth.uid()) is null or not private.is_admin() then raise exception 'not_admin' using errcode = '42501'; end if;
  if p_rules is null or jsonb_typeof(p_rules) <> 'array' or jsonb_array_length(p_rules) > 8
     or exists (select 1 from jsonb_array_elements(p_rules) x where jsonb_typeof(x) <> 'string'
                 or (x #>> '{}') not in ('fair_housing', 'lending', 'insurance', 'tax_financial'))
     or (select count(distinct e.x) from jsonb_array_elements_text(p_rules) as e(x)) <> jsonb_array_length(p_rules) then
    raise exception 'invalid_setting:guard.rules' using errcode = 'P0001'; end if;
  select * into t from public.tenants x where x.id = p_tenant for update;
  if not found then raise exception 'tenant_missing' using errcode = 'P0002'; end if;
  was := coalesce(t.config #> '{guard,rules}', '[]'::jsonb);
  update public.onboarding_items o set data = o.data || jsonb_build_object('call_rules', p_rules)
   where o.client_id = t.client_id and o.key = 'faq' and o.data ? 'call_rules';
  update public.tenants x set config = x.config || jsonb_build_object('guard', coalesce(x.config -> 'guard', '{}'::jsonb)
                                                                  || jsonb_build_object('rules', p_rules))
   where x.id = p_tenant;
  perform private.log_event('tenant', p_tenant, (select auth.uid()), 'call_rules_set_by_admin',
                            jsonb_build_object('from', was, 'to', p_rules), false);
  return jsonb_build_object('ok', true, 'rules', p_rules);
end $$;

-- same access as before the rename: never callable by clients; the service role (Edge Functions) may call both
revoke all on function private.onboarding_patch(text, jsonb, jsonb), private.onboarding_patch_base(text, jsonb, jsonb),
  private.default_tenant_config(uuid, text) from public, anon, authenticated;
grant execute on function private.onboarding_patch(text, jsonb, jsonb), private.onboarding_patch_base(text, jsonb, jsonb) to service_role;
revoke all on function public.admin_set_call_rules(uuid, jsonb) from public, anon;
grant execute on function public.admin_set_call_rules(uuid, jsonb) to authenticated, service_role;
