-- Call forwarding: the automatic check call only dials the account's own verified business number (security review
-- 2026-12-06). On top of 20261204100100_us_forwarding_fast_path.sql. Additive and idempotent.
--
-- Before: the check call dialled whatever business.main_phone said, and the owner can change that number in the checklist,
-- so a signed-in account could make our probe number ring any US line up to the daily cap. Now the database decides,
-- server side, whether the number may be dialled (private.forwarding_dial_allowed). A number is verified when:
--   * it is the business phone given at sign-up (public.subscriptions.business_phone of this client), or
--   * a real call already came in forwarded FROM it (public.calls.forwarded_from of this tenant): the line demonstrably
--     forwards to us, or
--   * an admin starts the check (the admin set the number up).
-- Any other number: forwarding_check_begin still opens the manual test window (the owner calls the business line from
-- another phone), records the check as done with outcome 'blocked_number' and returns dial = false; the Edge Function
-- `forwarding` then answers {mode: "blocked"} without calling the runtime, and the portal shows its existing
-- "We can't call this number automatically. Test it yourself..." box. The silent re-checks (runtime_forwarding_due) skip
-- unverified numbers the same way.
-- Roll back: restore public.forwarding_check_begin and public.runtime_forwarding_due from
-- 20261204100100_us_forwarding_fast_path.sql, drop private.forwarding_dial_allowed.
set check_function_bodies = off;

create or replace function private.forwarding_dial_allowed(p_client uuid, p_tenant uuid, p_biz text) returns boolean
language sql stable security definer set search_path = '' as $$
  select p_biz is not null and (
    exists (select 1 from public.subscriptions s where s.client_id = p_client and s.business_phone = p_biz)
    or exists (select 1 from public.calls c where c.tenant_id = p_tenant and c.forwarded_from is not null
                and private.us_e164(c.forwarded_from) = p_biz))
$$;
revoke all on function private.forwarding_dial_allowed(uuid, uuid, text) from public, anon, authenticated;

-- ================================================================ the check call: begin (+ the verified-number rule)
create or replace function public.forwarding_check_begin(p_item uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; s private.settings; t public.tenants; biz text; pid text := gen_random_uuid()::text;
        recent jsonb; last_at timestamptz; n_hour int; n_day int; md text; dial boolean;
begin
  it := private.forwarding_item(p_item);
  select * into s from private.settings where id = 1;
  select * into t from public.tenants x where x.client_id = it.client_id and x.twilio_number is not null order by x.created_at limit 1;
  if t.id is null then raise exception 'no_forwarding_number' using errcode = 'P0001'; end if;
  biz := private.us_e164(t.config #>> '{business,main_phone}');
  if biz is null then raise exception 'no_business_number' using errcode = 'P0001'; end if;
  if biz = t.twilio_number or it.data ->> 'mode' = 'own_number' then raise exception 'own_number' using errcode = 'P0001'; end if;
  -- rate limit per account: a gap between checks, and a cap per hour and per day
  select coalesce(jsonb_agg(x order by x), '[]'::jsonb), max((x #>> '{}')::timestamptz),
         count(*) filter (where (x #>> '{}')::timestamptz > now() - interval '1 hour'), count(*)
    into recent, last_at, n_hour, n_day
    from jsonb_array_elements(case when jsonb_typeof(it.data -> 'probe_log') = 'array' then it.data -> 'probe_log' else '[]'::jsonb end) x
   where (x #>> '{}')::timestamptz > now() - interval '24 hours';
  if last_at is not null and last_at > now() - make_interval(secs => greatest(s.forwarding_probe_min_gap_s, 1)) then
    raise exception 'check_too_soon' using errcode = 'P0001';
  end if;
  if n_hour >= s.forwarding_probe_max_per_hour or n_day >= s.forwarding_probe_max_per_day then
    raise exception 'check_limit' using errcode = 'P0001';
  end if;
  md := case when it.data ->> 'mode' = 'all' then 'all' else 'missed' end;
  -- only the account's own verified business number is ever dialled (an admin may check any number they set up)
  dial := private.is_admin() or private.forwarding_dial_allowed(it.client_id, t.id, biz);
  it := private.forwarding_write(it.id, null, jsonb_build_object(
      'probe', case when dial then jsonb_build_object('id', pid, 'status', 'requested', 'started_at', now(), 'mode', md)
                    else jsonb_build_object('id', pid, 'status', 'done', 'outcome', 'blocked_number', 'started_at', now(),
                                            'finished_at', now(), 'mode', md, 'reason', 'unverified_number') end,
      'probe_log', recent || to_jsonb(now()), 'check_attempts', coalesce((it.data ->> 'check_attempts')::int, 0) + 1,
      'test_started_at', now(), 'test_number', t.twilio_number),
    array['test_unverified_at', 'test_mismatch_at', 'test_mismatch_from', 'test_direct']);
  return jsonb_build_object('probe_id', pid, 'tenant_id', t.id, 'business_phone', biz, 'number', t.twilio_number, 'mode', md,
                            'started_at', now(), 'window_minutes', 30, 'dial', dial);
end $$;

-- ================================================================ silent re-checks: verified numbers only
create or replace function public.runtime_forwarding_due(p_limit int default 5) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare s private.settings; r record; out jsonb := '[]'::jsonb; pid text; biz text;
begin
  perform private.require_service();
  select * into s from private.settings where id = 1;
  if not s.forwarding_monitor_enabled then return out; end if;
  -- every skip condition is in the WHERE, before the LIMIT: a row that cannot be checked (no number, our own number, a
  -- number that is not verified) never takes one of the p_limit places, so it cannot stall the re-checks of other accounts
  for r in select o.id, o.data, o.client_id, t.id as tenant_id, t.twilio_number, x.biz
             from public.onboarding_items o join public.clients c on c.id = o.client_id
             join public.tenants t on t.client_id = c.id
             cross join lateral (select private.us_e164(t.config #>> '{business,main_phone}') as biz) x
            where o.key = 'forward_calls' and o.data ->> 'mode' = 'all' and c.status = 'live' and c.anonymized_at is null
              and t.twilio_number is not null and coalesce(t.config #>> '{plan,service}', 'full') = 'full'
              and private.forwarding_state(o.status::text, o.data) = 'connected'
              and coalesce((o.data #>> '{probe,started_at}')::timestamptz, 'epoch') < now() - make_interval(days => greatest(s.forwarding_silent_probe_days, 1))
              and x.biz is not null and x.biz <> t.twilio_number
              and private.forwarding_dial_allowed(o.client_id, t.id, x.biz)
            order by coalesce((o.data #>> '{probe,started_at}')::timestamptz, 'epoch') limit greatest(least(p_limit, 20), 0) loop
    biz := r.biz;
    pid := gen_random_uuid()::text;
    perform private.forwarding_write(r.id, null, jsonb_build_object('probe', jsonb_build_object('id', pid, 'status', 'requested',
      'started_at', now(), 'mode', 'all', 'silent', true)));
    out := out || jsonb_build_object('probe_id', pid, 'tenant_id', r.tenant_id, 'business_phone', biz, 'number', r.twilio_number,
                                     'mode', 'all', 'silent', true);
  end loop;
  return out;
end $$;

revoke all on function public.forwarding_check_begin(uuid), public.runtime_forwarding_due(int) from public, anon;
grant execute on function public.forwarding_check_begin(uuid) to authenticated, service_role;
revoke all on function public.runtime_forwarding_due(int) from authenticated;
grant execute on function public.runtime_forwarding_due(int) to service_role;
