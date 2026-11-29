-- FirstRing prices v2.1 (owner decision 2026-11-29): four plans, a 7-day trial capped at 50 minutes, a shorter number
-- hold after a trial that never paid. Prices, minutes and features stay in the price book (config/pricebook.json); the
-- database only knows plan codes and day counts. Additive and idempotent; no row is rewritten, old plan codes stay valid.
--
--   private.plan_rank                    four plans: FR_STARTER 1, FR_PLUS 2 (new), FR_PRO 3, FR_BUSINESS 4 (= the price book's
--                                        plan order; supabase/functions/_shared/paddle.ts planRank reads the same order).
--                                        Ranks only compare two codes (upgrade now vs downgrade next period), so existing rows
--                                        need nothing.
--   private.settings
--     .number_release_unpaid_trial_days  14: a number from a trial that never became a paid plan (ended unpaid, or cancelled
--                                        during the trial) is kept 14 days; paying customers keep number_release_days (30).
--     .trial_reminder_days_before        2: the "your trial ends soon" e-mail, 2 days before a 7-day trial ends (was a fixed
--                                        3 days for a 14-day trial).
--   private.number_hold_days(sub)        which of the two applies (never paid = no paid period and no first payment).
--   private.number_release_sync          same as 20261125200000_us_firstring_p2.sql, but the hold comes from number_hold_days.
--                                        The cancellation e-mail's "reserved until" date reads that release row.
--   private.billing_sync                 same as 20261125100000_us_subscriptions.sql, the reminder window from the setting.
--   public.billing_mock_checkout         same as 20261125100000_us_subscriptions.sql, default trial 7 days (the price book's
--                                        rules.subscription.trial_days; tools/pricebook_test.py checks every default here).
-- private.plan_has_spanish is unchanged: Plus has no Spanish (Pro and Business only).
set check_function_bodies = off;

alter table private.settings add column if not exists number_release_unpaid_trial_days int not null default 14;
alter table private.settings add column if not exists trial_reminder_days_before int not null default 2;

-- ================================================================ plan order
create or replace function private.plan_rank(p_code text) returns int
language sql immutable set search_path = '' as $$
  select case p_code when 'FR_STARTER' then 1 when 'FR_PLUS' then 2 when 'FR_PRO' then 3 when 'FR_BUSINESS' then 4 else 99 end
$$;

-- ================================================================ number hold
-- Days a FirstRing number stays reserved after the service ended: a subscription that never had a paid period and never a
-- first payment (a trial that ended unpaid, or was cancelled in the trial) -> number_release_unpaid_trial_days (14),
-- otherwise number_release_days (30).
create or replace function private.number_hold_days(sub public.subscriptions) returns int
language plpgsql stable security definer set search_path = '' as $$
declare st private.settings;
begin
  select * into st from private.settings where id = 1;
  if sub.id is not null and sub.first_paid_at is null and sub.current_period_start is null then
    return greatest(coalesce(st.number_release_unpaid_trial_days, 14), 1);
  end if;
  return greatest(coalesce(st.number_release_days, 30), 1);
end $$;

-- schedule / cancel the release of a client's number (idempotent). Returns the row's status, or null (no tenant).
create or replace function private.number_release_sync(p_client uuid, p_now timestamptz default now()) returns text
language plpgsql security definer set search_path = '' as $$
declare
  t public.tenants; sub public.subscriptions; w record; r public.number_releases; st private.settings;
  days int; warn int; rel timestamptz; uid uuid;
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
    rel := w.ended_at + make_interval(days => days);
    if r.id is null then
      insert into public.number_releases (tenant_id, client_id, subscription_id, number, reason, service_ended_at, warn_at, release_at)
      values (t.id, p_client, sub.id, t.twilio_number, w.reason, w.ended_at, rel - make_interval(days => warn), rel)
      returning * into r;
      perform private.log_event('tenant', t.id, uid, 'number_release_scheduled',
        jsonb_build_object('release_at', rel, 'reason', w.reason, 'hold_days', days), false);
    elsif r.status = 'canceled' or (r.status = 'released' and r.number is distinct from t.twilio_number) then
      update public.number_releases x set subscription_id = sub.id, number = t.twilio_number, reason = w.reason, status = 'scheduled',
             service_ended_at = w.ended_at, warn_at = rel - make_interval(days => warn), release_at = rel, warned_at = null,
             released_at = null, canceled_at = null, cancel_reason = null, force = false, postponed_count = 0, attempts = 0,
             last_error = null, next_attempt_at = null, dry_run = false, result = '{}'::jsonb
       where x.id = r.id returning * into r;
      perform private.log_event('tenant', t.id, uid, 'number_release_scheduled',
        jsonb_build_object('release_at', rel, 'reason', w.reason, 'hold_days', days), false);
    end if;   -- scheduled / held / failed / released: kept (postponements and Meir's decisions survive)
    return r.status;
  end if;
  if r.id is not null and r.status in ('scheduled', 'held', 'failed') then
    update public.number_releases x set status = 'canceled', canceled_at = p_now,
           cancel_reason = case when sub.status in ('active', 'trialing') and w.reason = '' then 'resubscribed'
                                when t.twilio_number is distinct from r.number then 'number_changed'
                                else 'service_not_ended' end
     where x.id = r.id returning * into r;
    perform private.log_event('tenant', t.id, uid, 'number_release_canceled', jsonb_build_object('why', r.cancel_reason), false);
  end if;
  return r.status;
end $$;

-- ================================================================ hourly: trial ends, grace periods, scheduled downgrades
create or replace function private.billing_sync(p_now timestamptz default now()) returns int
language plpgsql security definer set search_path = '' as $$
declare r record; n int := 0; remind int;
begin
  -- mock/manual subscriptions: a scheduled downgrade takes effect when the period ends (Paddle sends its own webhook)
  update public.subscriptions s set plan_code = s.scheduled_plan_code, scheduled_plan_code = null,
         current_period_start = s.current_period_end, current_period_end = s.current_period_end + interval '1 month'
   where s.provider in ('mock', 'manual') and s.scheduled_plan_code is not null and s.status = 'active'
     and s.current_period_end is not null and s.current_period_end <= p_now;
  -- reminder before the trial ends (once per subscription): private.settings.trial_reminder_days_before (2 for a 7-day trial)
  remind := greatest(coalesce((select st.trial_reminder_days_before from private.settings st where st.id = 1), 2), 1);
  for r in select s.id, s.client_id, c.user_id from public.subscriptions s join public.clients c on c.id = s.client_id
            where s.status = 'trialing' and s.trial_ends_at is not null and s.trial_ends_at > p_now
              and s.trial_ends_at <= p_now + make_interval(days => remind) loop
    perform private.enqueue_email_safe('trial_ending', 'trial_ending:' || r.id, 'client', r.client_id, r.user_id);
  end loop;
  for r in select distinct s.client_id from public.subscriptions s loop
    begin
      perform private.sync_client_billing(r.client_id);
      n := n + 1;
    exception when others then
      perform private.log_event('client', r.client_id, null, 'billing_sync_error', jsonb_build_object('error', left(sqlerrm, 300)), false);
    end;
  end loop;
  return n;
end $$;

-- ================================================================ mock checkout: the price book's trial by default
create or replace function public.billing_mock_checkout(p_plan_code text, p_trial_days int default 7,
                                                        p_business_phone text default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare el jsonb; me public.clients; sub public.subscriptions;
begin
  if (select auth.uid()) is null then raise exception 'not_signed_in' using errcode = '42501'; end if;
  if not coalesce((select s.billing_mock_enabled from private.settings s where s.id = 1), false) then
    raise exception 'mock_billing_disabled' using errcode = '42501';
  end if;
  if p_trial_days is null or p_trial_days not between 0 and 30 then raise exception 'bad_trial_days' using errcode = 'P0001'; end if;
  me := private.my_sub_client();
  if me.id is not null then
    sub := private.client_sub(me.id);
    if sub.id is not null and sub.status <> 'canceled' then raise exception 'already_subscribed' using errcode = 'P0001'; end if;
  end if;
  el := public.billing_trial_eligible(p_business_phone);
  if p_trial_days > 0 and not (el ->> 'eligible')::boolean then
    raise exception '%', el ->> 'reason' using errcode = 'P0001';
  end if;
  return private.upsert_subscription_core('mock', 'mock_' || replace(gen_random_uuid()::text, '-', ''),
    case when p_trial_days > 0 then 'trialing' else 'active' end, p_plan_code, (select auth.uid()), 'mock_cus',
    case when p_trial_days > 0 then now() + make_interval(days => p_trial_days) end,
    case when p_trial_days > 0 then null else now() end, case when p_trial_days > 0 then null else now() + interval '1 month' end,
    false, true, null, null, now(), p_business_phone);
end $$;

revoke all on function private.number_hold_days(public.subscriptions) from public, anon, authenticated;
revoke all on function private.plan_rank(text), private.billing_sync(timestamptz), private.number_release_sync(uuid, timestamptz)
  from public, anon, authenticated;
grant execute on function private.billing_sync(timestamptz), private.number_release_sync(uuid, timestamptz) to service_role;
revoke all on function public.billing_mock_checkout(text, int, text) from public, anon;
grant execute on function public.billing_mock_checkout(text, int, text) to authenticated, service_role;
