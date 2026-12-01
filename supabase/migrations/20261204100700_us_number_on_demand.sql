-- The receptionist number is bought when the customer needs it, not at sign-up (owner decision 2026-12-01: a fake sign-up
-- whose card was declined minutes later still cost a real Twilio number). Additive and idempotent.
--
-- Nothing before call forwarding uses the number (hours, services & FAQ, alerts by e-mail, calendar, other tools and the
-- optional texting step do not; the go-live check runs only after forwarding is done; the sign-up e-mails do not print it).
-- So a new subscription queues its 'number' job as status 'deferred': the runtime's tick (POST /jobs/tick) and the instant
-- kick (20261204100400_us_provisioning_kick.sql) only ever run 'pending' jobs, and a BEFORE trigger refuses to start a
-- purchase for a deferred job even if something tried (defence in depth). The job becomes 'pending' (and so is kicked at
-- once) through public.request_my_number(): the signed-in customer, for their own account only, when the forwarding step
-- opens in the portal or the setup assistant reaches call forwarding. One locked transition deferred -> pending makes
-- repeated calls, two tabs, or the chat and the portal at once request it exactly once; the runtime's atomic claim and every
-- guard of 20261204100500_us_number_guards.sql (daily limit, failed-payment hold, owner approval) and TWILIO_PROVISION_LIVE /
-- dry run apply unchanged after the request.
--
-- Deferred only for a first number: a client whose number was released before (a restart after the plan ended) or whose
-- forwarding step is already done gets it at once, as before. A duplicate free trial is still 'held' at sign-up (the owner
-- decides). Existing jobs are not touched: a number already bought, a pending / running / held / failed job stay as they are.
--
-- Kill switch: private.settings.number_on_demand (default true). false = new subscriptions queue 'pending' again (bought at
-- sign-up, the behaviour before this migration); jobs already deferred stay deferred until their customer requests them (no
-- mass purchase when the switch is flipped). The admin's "Retry" on a deferred job buys it now.
-- No number = nothing to release: private.number_release_sync only schedules a release for a tenant that has a number.
-- Roll back: update private.settings set number_on_demand = false where id = 1; (then "Retry" in the admin for deferred jobs)
set check_function_bodies = off;

-- ================================================================ settings + the new job status
alter table private.settings add column if not exists number_on_demand boolean not null default true;

alter table public.provisioning_jobs drop constraint if exists provisioning_jobs_status_check;
alter table public.provisioning_jobs add constraint provisioning_jobs_status_check
  check (status in ('pending', 'running', 'done', 'failed', 'held', 'deferred'));

-- ================================================================ does a new number job wait for the customer?
create or replace function private.number_on_demand_for(p_client uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select coalesce((select s.number_on_demand from private.settings s where s.id = 1), true)
     and not exists (select 1 from public.number_releases r where r.client_id = p_client)          -- had a number before
     and not exists (select 1 from public.onboarding_items o where o.client_id = p_client
                       and o.key = 'forward_calls' and o.status = 'done')                           -- already past forwarding
$$;

-- the same as 20261125100000_us_subscriptions.sql, plus: a first number job is 'deferred' while number_on_demand is on
-- (a deferred job stays deferred on later subscription events; failed / held jobs are queued again as before)
create or replace function private.provision_client(p_sub uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare sub public.subscriptions; cl public.clients; t public.tenants; p public.profiles; cfg jsonb; first_status text;
begin
  select * into sub from public.subscriptions where id = p_sub;
  if not found then raise exception 'subscription_missing' using errcode = 'P0002'; end if;
  select * into cl from public.clients where id = sub.client_id for update;
  select * into p from public.profiles where id = cl.user_id;
  if cl.business_name is null and p.company is not null then
    update public.clients set business_name = left(p.company, 200) where id = cl.id returning * into cl;
  end if;
  select * into t from public.tenants x where x.client_id = cl.id order by x.created_at limit 1;
  if t.id is null then
    cfg := private.default_tenant_config(cl.id, sub.business_phone);
    insert into public.tenants (client_id, slug, status, config)
    values (cl.id, private.unique_slug(cfg #>> '{business,name}'), 'sandbox', cfg)
    returning * into t;
    perform private.log_event('tenant', t.id, cl.user_id, 'tenant_created', jsonb_build_object('slug', t.slug, 'auto', true), false);
  end if;
  perform private.seed_onboarding_subscription(cl.id);
  if t.twilio_number is null then
    first_status := case when sub.trial_duplicate then 'held' when private.number_on_demand_for(cl.id) then 'deferred' else 'pending' end;
    insert into public.provisioning_jobs (tenant_id, client_id, kind, status, last_error)
    values (t.id, cl.id, 'number', first_status,
            case when sub.trial_duplicate then 'duplicate_trial: this business phone already had a free trial' end)
    on conflict (tenant_id, kind) do update
      set status = case when excluded.status = 'held' then 'held'
                        when public.provisioning_jobs.status in ('failed', 'held') and not sub.trial_duplicate then 'pending'
                        else public.provisioning_jobs.status end,
          last_error = case when excluded.status = 'held' then excluded.last_error else public.provisioning_jobs.last_error end;
  end if;
  return jsonb_build_object('client_id', cl.id, 'tenant_id', t.id, 'slug', t.slug);
end $$;

-- ================================================================ never a purchase for a deferred job
-- BEFORE UPDATE OF status, named to run before provisioning_jobs_gate (triggers fire in name order): a claim of a deferred
-- job (status -> 'running') leaves it deferred. The runtime reads the row it got back and buys nothing (as for a held claim).
create or replace function private.provisioning_jobs_deferred_guard() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if new.kind = 'number' and old.status = 'deferred' and new.status = 'running' then
    new.status := old.status; new.attempts := old.attempts; new.last_error := old.last_error;
    new.next_attempt_at := old.next_attempt_at; new.purchase_started_at := old.purchase_started_at;
  end if;
  return new;
end $$;
drop trigger if exists provisioning_jobs_deferred_guard on public.provisioning_jobs;
create trigger provisioning_jobs_deferred_guard before update of status on public.provisioning_jobs
  for each row execute function private.provisioning_jobs_deferred_guard();

-- ================================================================ "request my number"
-- The customer's view of the number job, as in client_billing().setup: working | done | delayed | deferred (none = no job).
create or replace function private.number_job_view(p_status text) returns text
language sql immutable set search_path = '' as $$
  select case when p_status is null then 'none' when p_status = 'done' then 'done' when p_status in ('pending', 'running') then 'working'
              when p_status = 'deferred' then 'deferred' else 'delayed' end
$$;

-- deferred -> pending for one client (the kick trigger sends it to the runtime at once). Idempotent: the row lock serialises
-- concurrent requests, and only a deferred job changes. A plan that is not running (cancelled, paused) keeps it deferred.
create or replace function private.request_number(p_client uuid, p_source text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare t public.tenants; j public.provisioning_jobs; sub public.subscriptions; uid uuid; changed boolean := false;
begin
  select * into t from public.tenants x where x.client_id = p_client order by x.created_at limit 1;
  if t.id is null then return jsonb_build_object('status', 'none', 'requested', false); end if;
  if t.twilio_number is not null then return jsonb_build_object('status', 'done', 'requested', false); end if;
  select * into j from public.provisioning_jobs x where x.tenant_id = t.id and x.kind = 'number' for update;
  if j.id is null then return jsonb_build_object('status', 'none', 'requested', false); end if;
  if j.status = 'deferred' then
    sub := private.client_sub(p_client);
    if sub.status in ('trialing', 'active', 'past_due') then
      update public.provisioning_jobs x set status = 'pending', attempts = 0, next_attempt_at = null, last_error = null,
             result = x.result || jsonb_build_object('requested_at', now(), 'requested_via', p_source)
       where x.id = j.id and x.status = 'deferred' returning * into j;
      changed := found;
      if changed then
        uid := (select c.user_id from public.clients c where c.id = p_client);
        perform private.log_event('tenant', t.id, uid, 'number_requested', jsonb_build_object('via', p_source), false);
      end if;
    end if;
  end if;
  return jsonb_build_object('status', private.number_job_view(j.status), 'requested', changed);
end $$;

-- the portal (forwarding step) and the setup assistant (call forwarding), as the signed-in customer, for their own account
create or replace function public.request_my_number(p_source text default 'portal') returns jsonb
language plpgsql security definer set search_path = '' as $$
declare me public.clients;
begin
  if (select auth.uid()) is null then raise exception 'not_signed_in' using errcode = '42501'; end if;
  if p_source is null or p_source not in ('portal', 'setup_chat') then raise exception 'bad_source' using errcode = 'P0001'; end if;
  me := private.my_sub_client();
  if me.id is null then return jsonb_build_object('status', 'none', 'requested', false); end if;
  return private.request_number(me.id, p_source);
end $$;

-- ================================================================ the portal's billing read
-- the same as 20261204100500_us_number_guards.sql, plus: a deferred number job reads 'deferred' (not 'delayed': nothing is
-- taking longer, the number is bought when the customer opens call forwarding)
create or replace function public.client_billing() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare me public.clients; sub public.subscriptions; t public.tenants; per text; pre text; jobs jsonb; rel jsonb;
begin
  if (select auth.uid()) is null then raise exception 'not_signed_in' using errcode = '42501'; end if;
  me := private.my_sub_client();
  if me.id is null then return jsonb_build_object('subscription', null,
    'mock_checkout', coalesce((select s.billing_mock_enabled from private.settings s where s.id = 1), false)); end if;
  sub := private.client_sub(me.id);
  select * into t from public.tenants x where x.client_id = me.id order by x.created_at limit 1;
  per := case when t.config #>> '{plan,period_start}' is not null then 'p' || (t.config #>> '{plan,period_start}')
              else to_char(now() at time zone 'utc', 'YYYY-MM') end;
  pre := 'usage:' || t.id || ':' || per || ':';
  select coalesce(jsonb_agg(jsonb_build_object('kind', j.kind, 'status', private.number_job_view(j.status),
           'updated_at', j.updated_at) order by j.kind), '[]'::jsonb)
    into jobs from public.provisioning_jobs j where j.tenant_id = t.id;
  -- the number is kept until release_at; held (dry run) / released / canceled / failed rows are not shown
  select jsonb_build_object('number', r.number, 'release_at', r.release_at) into rel
    from public.number_releases r
   where r.client_id = me.id and r.tenant_id = t.id and r.status = 'scheduled' and r.reason <> 'payment_failed'
   order by r.created_at desc limit 1;
  return jsonb_build_object(
    'client_id', me.id, 'client_status', me.status, 'tenant_id', t.id, 'number', t.twilio_number,
    'subscription', jsonb_build_object('plan_code', sub.plan_code, 'scheduled_plan_code', sub.scheduled_plan_code, 'status', sub.status,
      'provider', sub.provider, 'card_on_file', sub.card_on_file, 'trial_ends_at', sub.trial_ends_at,
      'current_period_start', sub.current_period_start, 'current_period_end', sub.current_period_end,
      'cancel_at_period_end', sub.cancel_at_period_end, 'ends_at', sub.ends_at, 'trial_duplicate', sub.trial_duplicate),
    'service', jsonb_build_object('mode', coalesce(t.config #>> '{plan,service}', 'full'), 'reason', coalesce(t.config #>> '{plan,service_reason}', '')),
    'period', jsonb_build_object('label', per, 'start', t.config #>> '{plan,period_start}', 'end', t.config #>> '{plan,period_end}'),
    'usage', jsonb_build_object(
      'voice_minutes', coalesce((select private.rs_num(r.value) from public.runtime_state r where r.key = pre || 'voice_minutes'), 0),
      'needs_addon_approval', coalesce((select r.value = 'true'::jsonb from public.runtime_state r where r.key = pre || 'needs_addon_approval'), false)),
    'setup', jobs,
    'number_release', rel,
    'mock_checkout', coalesce((select s.billing_mock_enabled from private.settings s where s.id = 1), false));
end $$;

revoke all on function private.number_on_demand_for(uuid), private.provisioning_jobs_deferred_guard(), private.number_job_view(text),
  private.request_number(uuid, text) from public, anon, authenticated;
revoke all on function public.request_my_number(text) from public, anon;
grant execute on function public.request_my_number(text) to authenticated;
