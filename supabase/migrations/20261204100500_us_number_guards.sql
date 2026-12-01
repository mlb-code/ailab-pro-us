-- Abuse and cost guards for the launch period (owner decision 2026-12-01, after the first real sign-up looked like card
-- testing: a real Twilio number was bought within seconds, the "end trial now" charge was declined 5 minutes later, zero
-- calls). Additive and idempotent; works with 20261204100400_us_provisioning_kick.sql (the instant kick) because the guard
-- sits at the one moment every runner passes: the runtime's claim of a 'number' job (status -> 'running').
--
-- 1. Daily limit on automatic number purchases. private.settings.number_auto_daily_cap (default 3; 0 = no limit): at most
--    that many 'number' jobs may START a purchase per UTC day (the runtime's global Twilio cost day is UTC too). The next
--    claim that day is turned into status 'held' (last_error 'needs_approval: daily_cap'), nothing reaches Twilio, and the
--    owner gets one admin e-mail with a link to the client in the admin's Subscriptions tab, where "Approve number" buys it
--    (public.admin_approve_number: signed-in admin only, like every other admin action; the link itself changes nothing).
--    The customer's forwarding step shows the existing "taking longer than usual" state (client_billing setup = delayed).
-- 2. Suspicious account = no number until the owner approves. Signal: a failed payment on the subscription
--    (subscriptions.last_payment_failed_at, from Paddle's transaction.payment_failed) with no successful charge after it,
--    before the number was bought. private.settings.number_hold_on_payment_failure (default true). The billing ZIP / state
--    is NOT checked: the Paddle webhook does not store the customer's address (no external lookups were added).
--    Same hold + admin e-mail (listing every reason) + approve action as in 1.
--    Approved jobs (provisioning_jobs.approved_at) are never held again; a purchase that started once (purchase_started_at)
--    is not re-checked on its retries. A row lock (advisory, per transaction) makes two claims at the same moment count
--    each other.
-- 3. Early release of a trial number: a subscription that never paid (no first_paid_at), with a failed payment and zero
--    calls on its tenant, still trialing / past due / paused: the release is scheduled through public.number_releases (reason
--    'payment_failed'): the warning e-mail goes out right away and the number is released early_release_days (default 3)
--    after the failed payment. Re-checked by the hourly sync and by the runtime at the moment of release: a successful
--    payment or any call cancels it. private.settings.early_release_enabled (default true) switches the rule off.
--    TWILIO_RELEASE_LIVE stays the runtime's switch (off = dry run).
-- 4. (runtime only) the admin e-mail when today's estimated Twilio spend passes TWILIO_DAILY_ALERT_USD: runtime/app/cost_caps.py.
-- Roll back: drop trigger if exists provisioning_jobs_gate on public.provisioning_jobs; update private.settings set
-- early_release_enabled = false; (the columns and functions are harmless when unused).
set check_function_bodies = off;

-- ================================================================ settings + columns
alter table private.settings add column if not exists number_auto_daily_cap int not null default 3;
alter table private.settings add column if not exists number_hold_on_payment_failure boolean not null default true;
alter table private.settings add column if not exists early_release_enabled boolean not null default true;
alter table private.settings add column if not exists early_release_days int not null default 3;
alter table private.settings drop constraint if exists settings_number_auto_daily_cap_check;
alter table private.settings add constraint settings_number_auto_daily_cap_check check (number_auto_daily_cap between 0 and 1000);
alter table private.settings drop constraint if exists settings_early_release_days_check;
alter table private.settings add constraint settings_early_release_days_check check (early_release_days between 1 and 60);

alter table public.provisioning_jobs add column if not exists purchase_started_at timestamptz;
alter table public.provisioning_jobs add column if not exists approved_at timestamptz;
alter table public.provisioning_jobs add column if not exists approved_by uuid;
create index if not exists provisioning_jobs_purchase_day_idx on public.provisioning_jobs (purchase_started_at) where kind = 'number';

alter table public.number_releases drop constraint if exists number_releases_reason_check;
alter table public.number_releases add constraint number_releases_reason_check check (reason in ('canceled', 'trial_ended', 'payment_failed'));

-- ================================================================ 1 + 2. the guard on the runtime's claim
-- Why a 'number' job must wait for the owner (empty = it may buy). p_job: the job being claimed (not counted itself).
create or replace function private.number_guard_reasons(p_client uuid, p_job uuid, p_now timestamptz default now()) returns text[]
language plpgsql stable security definer set search_path = '' as $$
declare st private.settings; sub public.subscriptions; cap int; n int; out text[] := '{}';
begin
  select * into st from private.settings where id = 1;
  sub := private.client_sub(p_client);
  if coalesce(st.number_hold_on_payment_failure, true) and sub.last_payment_failed_at is not null
     and (sub.first_paid_at is null or sub.last_payment_failed_at > sub.first_paid_at) then
    out := out || 'payment_failed'::text;
  end if;
  cap := coalesce(st.number_auto_daily_cap, 3);
  if cap > 0 then
    select count(*) into n from public.provisioning_jobs j
     where j.kind = 'number' and j.id is distinct from p_job
       and j.purchase_started_at >= (date_trunc('day', p_now at time zone 'utc') at time zone 'utc');
    if n >= cap then out := out || 'daily_cap'::text; end if;
  end if;
  return out;
end $$;

create or replace function private.provisioning_jobs_gate() returns trigger
language plpgsql security definer set search_path = '' as $$
declare reasons text[]; uid uuid; cap int; sub public.subscriptions;
begin
  if new.kind <> 'number' then return new; end if;
  -- a job waiting for the owner stays waiting: a later subscription event (provision_client re-queues held jobs), "Retry"
  -- or "Retry: setup" do not buy it; only admin_approve_number (approved_at) does
  if old.status = 'held' and coalesce((old.result ->> 'needs_approval')::boolean, false) and new.approved_at is null
     and new.status is distinct from 'held' then
    new.status := old.status; new.last_error := old.last_error; new.attempts := old.attempts; new.next_attempt_at := old.next_attempt_at;
    return new;
  end if;
  if new.status is distinct from 'running' or new.purchase_started_at is not null then return new; end if;
  if new.approved_at is null then
    perform pg_advisory_xact_lock(hashtext('ailab_us_number_purchase'));   -- two claims at once count each other
    reasons := private.number_guard_reasons(new.client_id, new.id);
    if cardinality(reasons) > 0 then
      uid := (select c.user_id from public.clients c where c.id = new.client_id);
      cap := coalesce((select s.number_auto_daily_cap from private.settings s where s.id = 1), 3);
      sub := private.client_sub(new.client_id);
      new.status := 'held';
      new.last_error := 'needs_approval: ' || array_to_string(reasons, ', ');
      new.result := coalesce(new.result, '{}'::jsonb) || jsonb_build_object('needs_approval', true, 'reasons', to_jsonb(reasons));
      perform private.log_event('tenant', new.tenant_id, uid, 'number_needs_approval', jsonb_build_object('reasons', to_jsonb(reasons)), false);
      perform private.enqueue_email_safe('admin_provisioning_alert',
        'admin_provisioning_alert:approve:' || new.id || ':' || array_to_string(reasons, '_') || ':' || to_char(now() at time zone 'utc', 'YYYYMMDD'),
        'client', new.client_id, uid,
        jsonb_build_object('step', 'number_approval', 'reasons', to_jsonb(reasons), 'cap', cap,
                           'payment_failed_at', sub.last_payment_failed_at, 'client_id', new.client_id,
                           'error', array_to_string(reasons, ', ')));
      return new;
    end if;
  end if;
  new.purchase_started_at := now();
  return new;
end $$;

drop trigger if exists provisioning_jobs_gate on public.provisioning_jobs;
create trigger provisioning_jobs_gate before update of status on public.provisioning_jobs
  for each row execute function private.provisioning_jobs_gate();

-- "Approve number" (admin, Subscriptions tab; the admin e-mail links there): the held job is queued again and never held
-- by the guard again; the instant kick buys it right away (20261204100400).
create or replace function public.admin_approve_number(p_client uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare cl public.clients; j public.provisioning_jobs;
begin
  if (select auth.uid()) is null or not private.is_admin() then raise exception 'not_admin' using errcode = '42501'; end if;
  select * into cl from public.clients where id = p_client;
  if not found then raise exception 'not_found' using errcode = 'P0002'; end if;
  select x.* into j from public.provisioning_jobs x join public.tenants t on t.id = x.tenant_id
   where t.client_id = p_client and x.kind = 'number' order by x.created_at limit 1;
  if j.id is null or j.status <> 'held' or coalesce((j.result ->> 'needs_approval')::boolean, false) is not true then
    raise exception 'nothing_to_approve' using errcode = 'P0001';
  end if;
  update public.provisioning_jobs set approved_at = now(), approved_by = (select auth.uid()), status = 'pending', attempts = 0,
         next_attempt_at = null, last_error = null, result = (result - 'needs_approval') || jsonb_build_object('approved', true)
   where id = j.id;
  perform private.log_event('client', p_client, cl.user_id, 'number_approved', jsonb_build_object('reasons', j.result -> 'reasons'), false);
  return jsonb_build_object('ok', true);
end $$;

-- ================================================================ 3. early release of a never-paid trial number
-- the same as 20261125200000_us_firstring_p2.sql, plus reason 'payment_failed' (checked after the two original reasons)
create or replace function private.number_release_window(sub public.subscriptions, p_now timestamptz default now())
returns table (eligible boolean, reason text, ended_at timestamptz)
language plpgsql stable security definer set search_path = '' as $$
declare sv record; st private.settings;
begin
  eligible := false; reason := ''; ended_at := null;
  if sub.id is null then return next; return; end if;
  select * into sv from private.sub_service(sub, p_now);
  if sv.service <> 'message_only' or sv.reason not in ('canceled', 'trial_ended') then
    -- the service has not ended: only the early release of a never-paid trial number (failed payment, no calls) applies
    select * into st from private.settings where id = 1;
    if coalesce(st.early_release_enabled, true) and sub.first_paid_at is null and sub.last_payment_failed_at is not null
       and sub.status in ('trialing', 'past_due', 'paused')
       and not exists (select 1 from public.calls c join public.tenants t on t.id = c.tenant_id where t.client_id = sub.client_id) then
      reason := 'payment_failed';
      ended_at := sub.last_payment_failed_at;
      eligible := ended_at <= p_now;
    end if;
    return next; return;
  end if;
  reason := sv.reason;
  ended_at := case when sv.reason = 'trial_ended' then sub.trial_ends_at
                   when sub.status = 'canceled' then coalesce(sub.ends_at, sub.canceled_at)
                   else sub.current_period_end end;                      -- active + cancel_at_period_end, period over
  eligible := ended_at is not null and ended_at <= p_now;
  return next;
end $$;

-- the same as 20261204100000_us_pricing_2026_12.sql, plus: reason 'payment_failed' = warn now, release early_release_days
-- after the failed payment; a cancelled early release says why (a payment or a call)
create or replace function private.number_release_sync(p_client uuid, p_now timestamptz default now()) returns text
language plpgsql security definer set search_path = '' as $$
declare
  t public.tenants; sub public.subscriptions; w record; r public.number_releases; st private.settings;
  days int; warn int; rel timestamptz; wat timestamptz; uid uuid;
begin
  select * into st from private.settings where id = 1;
  select * into t from public.tenants x where x.client_id = p_client order by x.created_at limit 1;
  if t.id is null then return null; end if;
  uid := (select c.user_id from public.clients c where c.id = p_client);
  sub := private.client_sub(p_client);
  days := private.number_hold_days(sub);
  warn := least(greatest(coalesce(st.number_release_warn_days, 7), 1), days);
  select * into w from private.number_release_window(sub, p_now);
  select * into r from public.number_releases x where x.tenant_id = t.id;
  if w.eligible and t.twilio_number is not null then
    if w.reason = 'payment_failed' then
      days := greatest(coalesce(st.early_release_days, 3), 1);
      rel := greatest(w.ended_at + make_interval(days => days), p_now + interval '1 day');   -- at least a day after the warning
      wat := p_now;
    else
      rel := w.ended_at + make_interval(days => days);
      wat := rel - make_interval(days => warn);
    end if;
    if r.id is null then
      insert into public.number_releases (tenant_id, client_id, subscription_id, number, reason, service_ended_at, warn_at, release_at)
      values (t.id, p_client, sub.id, t.twilio_number, w.reason, w.ended_at, wat, rel)
      returning * into r;
      perform private.log_event('tenant', t.id, uid, 'number_release_scheduled',
        jsonb_build_object('release_at', rel, 'reason', w.reason, 'hold_days', days), false);
    elsif r.status = 'canceled' or (r.status = 'released' and r.number is distinct from t.twilio_number) then
      update public.number_releases x set subscription_id = sub.id, number = t.twilio_number, reason = w.reason, status = 'scheduled',
             service_ended_at = w.ended_at, warn_at = wat, release_at = rel, warned_at = null,
             released_at = null, canceled_at = null, cancel_reason = null, force = false, postponed_count = 0, attempts = 0,
             last_error = null, next_attempt_at = null, dry_run = false, result = '{}'::jsonb
       where x.id = r.id returning * into r;
      perform private.log_event('tenant', t.id, uid, 'number_release_scheduled',
        jsonb_build_object('release_at', rel, 'reason', w.reason, 'hold_days', days), false);
    elsif r.status = 'scheduled' and r.reason = 'payment_failed' and w.reason <> 'payment_failed' then
      -- the trial ended / was cancelled meanwhile: the regular hold (from the end of the service) takes over
      update public.number_releases x set reason = w.reason, service_ended_at = w.ended_at, warn_at = wat, release_at = rel,
             warned_at = null, attempts = 0, next_attempt_at = null
       where x.id = r.id returning * into r;
    end if;   -- scheduled / held / failed / released: kept (postponements and Meir's decisions survive)
    return r.status;
  end if;
  if r.id is not null and r.status in ('scheduled', 'held', 'failed') then
    update public.number_releases x set status = 'canceled', canceled_at = p_now,
           cancel_reason = case when r.reason = 'payment_failed' and sub.first_paid_at is not null then 'paid'
                                when r.reason = 'payment_failed'
                                     and exists (select 1 from public.calls c where c.tenant_id = t.id) then 'had_calls'
                                when sub.status in ('active', 'trialing') and w.reason = '' then 'resubscribed'
                                when t.twilio_number is distinct from r.number then 'number_changed'
                                else 'service_not_ended' end
     where x.id = r.id returning * into r;
    perform private.log_event('tenant', t.id, uid, 'number_release_canceled', jsonb_build_object('why', r.cancel_reason), false);
  end if;
  return r.status;
end $$;

-- a call on a tenant with an early release scheduled cancels it at once (not only at the next hourly sync)
create or replace function private.calls_cancel_early_release() returns trigger
language plpgsql security definer set search_path = '' as $$
declare cid uuid;
begin
  select r.client_id into cid from public.number_releases r
   where r.tenant_id = new.tenant_id and r.reason = 'payment_failed' and r.status in ('scheduled', 'held', 'failed');
  if cid is not null then
    begin
      perform private.number_release_sync(cid);
    exception when others then
      perform private.log_event('client', cid, null, 'number_release_sync_error', jsonb_build_object('error', left(sqlerrm, 300)), false);
    end;
  end if;
  return null;
end $$;
drop trigger if exists calls_cancel_early_release on public.calls;
create trigger calls_cancel_early_release after insert on public.calls
  for each row execute function private.calls_cancel_early_release();

-- the portal's billing read: the same as 20261127100000_us_firstring_p3.sql, but an early release (reason 'payment_failed')
-- is not shown there: its line says "Restart your plan to keep it", which is not what such a customer can do (their plan
-- has not ended; paying cancels the release). The warning e-mail tells them; the two shown fields stay number + date.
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
  select coalesce(jsonb_agg(jsonb_build_object('kind', j.kind,
           'status', case j.status when 'done' then 'done' when 'pending' then 'working' when 'running' then 'working' else 'delayed' end,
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

revoke all on function private.number_guard_reasons(uuid, uuid, timestamptz), private.provisioning_jobs_gate(),
  private.calls_cancel_early_release() from public, anon, authenticated;
revoke all on function public.admin_approve_number(uuid) from public, anon;
grant execute on function public.admin_approve_number(uuid) to authenticated;
