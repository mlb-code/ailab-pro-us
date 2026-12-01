-- Results tab: "Worth calling back" over the last 30 days (owner decision 2026-12-01). Until now the list used the same
-- calendar month as the counters, so on the 1st of a month yesterday's caller disappeared from it. Only the list changes:
-- it now covers the 30 days before the anchor, measured on the tenant's local clock (config.business.timezone, as the
-- month bounds), where the anchor is now() for the current month and the end of the month for a past month (p_month).
-- Every other rule stays: outcome 'message', a job type, a caller number, one row per number (the newest), no booking
-- from that number created after the call (at any time), newest first, 10 at most. The month numbers (calls answered,
-- after hours, booked, messages, confirmations, moves, cancellations, no-shows, estimated value, previous month) stay
-- calendar-month (private.results_month, unchanged). Same signature, security and grants for public.client_results.
-- Mock parity: site/start/assets/mock/mock-backend.js resultsOf. runtime/app/reports.py results_data (not read by the
-- portal) keeps its month window.
-- Roll back: re-run the client_results definition from 20261023100100_us_appointments.sql; drop function if exists
-- private.results_call_back(uuid, timestamptz).
set check_function_bodies = off;

-- the call-back list for the 30 local days before p_until (exclusive): [p_until - 30 days, p_until) on the tenant's clock
create or replace function private.results_call_back(p_tenant uuid, p_until timestamptz) returns jsonb
language sql stable security definer set search_path = '' as $$
  with t as (
    select coalesce(x.config #>> '{business,timezone}', 'UTC') as tz from public.tenants x where x.id = p_tenant
  ), w as (
    select ((p_until at time zone t.tz) - interval '30 days') at time zone t.tz as since from t
  )
  select coalesce(jsonb_agg(jsonb_build_object('at', q.started_at, 'phone', q.from_e164, 'job_type', q.job_type,
                                               'summary', left(coalesce(q.summary, ''), 200)) order by q.started_at desc), '[]'::jsonb)
  from (
    select z.* from (
      select distinct on (k.from_e164) k.started_at, k.from_e164, k.job_type, k.summary
      from public.calls k
      where k.tenant_id = p_tenant and k.started_at >= (select w.since from w) and k.started_at < p_until and k.outcome = 'message'
        and coalesce(k.job_type, '') <> '' and coalesce(k.from_e164, '') <> ''
      order by k.from_e164, k.started_at desc
    ) z
    where not exists (select 1 from public.bookings b where b.tenant_id = p_tenant and b.contact_e164 = z.from_e164
                      and b.created_at > z.started_at)
    order by z.started_at desc
    limit 10
  ) q
$$;

create or replace function public.client_results(p_tenant_id uuid, p_month text default null) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  tz text;
  m text;
  s timestamptz; e timestamptz; ps timestamptz;
  cur jsonb; prev jsonb; avg numeric; back jsonb;
begin
  if (select auth.uid()) is null then raise exception 'not_signed_in' using errcode = '42501'; end if;
  if not (private.owns_tenant(p_tenant_id) or private.is_admin()) then raise exception 'not_your_tenant' using errcode = '42501'; end if;
  select coalesce(x.config #>> '{business,timezone}', 'UTC') into tz from public.tenants x where x.id = p_tenant_id;
  if tz is null then raise exception 'not_found' using errcode = 'P0002'; end if;
  m := coalesce(nullif(p_month, ''), to_char(now() at time zone tz, 'YYYY-MM'));
  if m !~ '^[0-9]{4}-[0-9]{2}$' then raise exception 'bad_month' using errcode = 'P0001'; end if;
  s := (m || '-01')::timestamp at time zone tz;
  e := ((m || '-01')::date + interval '1 month')::timestamp at time zone tz;
  ps := ((m || '-01')::date - interval '1 month')::timestamp at time zone tz;
  cur := private.results_month(p_tenant_id, s, e);
  prev := private.results_month(p_tenant_id, ps, s);
  select private.rs_num(r.value) into avg from public.runtime_state r where r.key = 'roi:' || p_tenant_id || ':avg_job_value_usd';
  -- last 30 days, not the calendar month: up to now (current month) or to the end of a past month
  back := private.results_call_back(p_tenant_id, least(now(), e));
  return cur || jsonb_build_object(
    'month', m, 'previous', prev || jsonb_build_object('month', to_char(ps at time zone tz, 'YYYY-MM')),
    'avg_job_value_usd', avg,
    'est_value_usd', case when avg is null then null else round((cur ->> 'booked')::numeric * avg, 2) end,
    'worth_calling_back', back);
end $$;

-- ------------------------------------------------------------------ privileges (explicit, as 20261023100100)
revoke all on function private.results_call_back(uuid, timestamptz) from public, anon, authenticated;
grant execute on function private.results_call_back(uuid, timestamptz) to service_role;
revoke all on function public.client_results(uuid, text) from public, anon;
grant execute on function public.client_results(uuid, text) to authenticated, service_role;
