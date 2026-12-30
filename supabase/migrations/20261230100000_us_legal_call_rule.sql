-- Law-firm intake: the profession rule 'legal' (2026-12-30).
-- The runtime knows a fifth profession rule, 'legal' (runtime/app/guard.py: facts only, no legal advice, the "not a
-- lawyer" notice, injury and treatment details kept for the firm). It changes what the assistant asks and keeps, so it
-- is turned on by an admin only, never by the owner and never by the setup chat:
--
--   public.admin_set_call_rules           also accepts 'legal' (the admin page's "Legal intake" checkbox). Same body as
--                                         20261201100200_us_general_account.sql with the longer list.
--   private.onboarding_patch_before_meeting_type
--                                         the general-account body (the checklist's call_rules, add-only, four rules)
--                                         keeps its text under a new name, private.onboarding_patch_general_keys, and a
--                                         thin wrapper stands in its place. The owner's Services step carries a copy of
--                                         the account's rules (admin_set_call_rules and private.onboarding_account_keys
--                                         write it), so once an admin has set 'legal' the owner's next save sends
--                                         'legal' back. The wrapper lets that copy through when the account already has
--                                         the rule (the rule stays, nothing is added) and refuses 'legal' on an account
--                                         that does not have it (invalid_setting:guard.rules, as before). No rule is
--                                         copied; every other key keeps working exactly as before.
--   public.update_tenant_settings         untouched: guard.rules is not on its whitelist, so the owner cannot set it there.
--
-- Mirrored by site/start/assets/onboarding-config.js (onboarding_parity_run.ts) and the mock backend.
-- Deploy the runtime first: an older runtime rejects 'legal' in guard.rules (safe mode).
-- Additive and idempotent: one rename (once), one wrapper, one replaced function. No row is rewritten.
set check_function_bodies = off;

do $$ begin
  if to_regprocedure('private.onboarding_patch_general_keys(text, jsonb, jsonb)') is null then
    alter function private.onboarding_patch_before_meeting_type(text, jsonb, jsonb) rename to onboarding_patch_general_keys;
  end if;
end $$;

create or replace function private.onboarding_patch_before_meeting_type(p_key text, d jsonb, cfg jsonb) returns jsonb
language plpgsql stable set search_path = '' as $$
declare v jsonb;
begin
  if p_key = 'faq' and jsonb_typeof(d -> 'call_rules') = 'array' and (d -> 'call_rules') ? 'legal' then
    v := d -> 'call_rules';
    -- admin only: the owner's step may repeat 'legal' when the account has it, and can never add it
    if jsonb_array_length(v) > 8 or (select count(*) from jsonb_array_elements(v) x where x = '"legal"'::jsonb) <> 1
       or not coalesce(jsonb_typeof(cfg #> '{guard,rules}') = 'array' and (cfg #> '{guard,rules}') ? 'legal', false) then
      raise exception 'invalid_setting:guard.rules' using errcode = 'P0001'; end if;
    d := d || jsonb_build_object('call_rules', coalesce(
           (select jsonb_agg(e.x order by e.n) from jsonb_array_elements(v) with ordinality as e(x, n)
             where e.x <> '"legal"'::jsonb), '[]'::jsonb));
  end if;
  return private.onboarding_patch_general_keys(p_key, d, cfg);
end $$;

-- ================================================================ admin: 'legal' can be set (and taken off) here only
create or replace function public.admin_set_call_rules(p_tenant uuid, p_rules jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare t public.tenants; was jsonb;
begin
  if (select auth.uid()) is null or not private.is_admin() then raise exception 'not_admin' using errcode = '42501'; end if;
  if p_rules is null or jsonb_typeof(p_rules) <> 'array' or jsonb_array_length(p_rules) > 8
     or exists (select 1 from jsonb_array_elements(p_rules) x where jsonb_typeof(x) <> 'string'
                 or (x #>> '{}') not in ('fair_housing', 'lending', 'insurance', 'tax_financial', 'legal'))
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

-- same access as before: never callable by clients; the service role (Edge Functions) may call the patch functions
revoke all on function private.onboarding_patch_before_meeting_type(text, jsonb, jsonb),
  private.onboarding_patch_general_keys(text, jsonb, jsonb) from public, anon, authenticated;
grant execute on function private.onboarding_patch_before_meeting_type(text, jsonb, jsonb),
  private.onboarding_patch_general_keys(text, jsonb, jsonb) to service_role;
revoke all on function public.admin_set_call_rules(uuid, jsonb) from public, anon;
grant execute on function public.admin_set_call_rules(uuid, jsonb) to authenticated, service_role;
