-- Call forwarding, the fast path (2026-11-29): an automatic check call instead of "call your business from another phone",
-- a truthful status for the owner and the admin, the forwarding e-mails, the reminder and the "no calls reached your
-- receptionist" notice. Additive: new columns on private.settings, new functions, three functions of earlier forwarding
-- migrations replaced with the same rules plus the new ones, and two wrappers (private.email_templates,
-- private.email_context: the earlier bodies are renamed and called, never copied). private.onboarding_patch is untouched.
--
-- The forward_calls checklist item (onboarding_items.data) now also holds:
--   mode            'missed' | 'all' | 'own_number'   what the owner chose ("Only calls I miss" / "Every call" / our number
--                                                     is the business number); written by the owner
--   carrier         key of config/carriers.json; lookup {carrier, line_type, at} = what detection said (owner-written)
--   probe           {id, status 'requested' | 'ringing' | 'done', outcome, started_at, finished_at, from, silent, proof}
--                   outcome: forwarded | answered_elsewhere | no_answer | busy | failed | blocked_number | manual
--   probe_log       timestamps of the checks of the last 24 hours (the rate limit)
--   verified        'probe' | 'forwarded_from' | 'own_number' (proof)  |  'self_confirmed' | 'owner_said' (no proof)
--   connected_at, lost_at (a later check or the monitor found forwarding off), check_attempts, check_fails
-- STATUS (private.forwarding_state, the one rule for the portal, the admin and the e-mails):
--   connected      item done + verified is a proof + no lost_at
--   unconfirmed    item done without proof ("Not confirmed yet")
--   not_connected  everything else
-- The proof keys are SERVER-OWNED: a client call (update_onboarding_item) cannot write them and cannot mark the item done;
-- only the functions below do (private.forwarding_write sets a transaction-local flag the guard trigger reads).
--
-- GO-LIVE RULES: unchanged gate (every required checklist item done). What marks forward_calls done:
--   proof (check call returned / a real call with ForwardedFrom = the business line / own number), or
--   the owner saying it is set after at least one check or test was tried (done but "Not confirmed yet"; the admin is told).
--   "Skip for now" leaves the item to do, so the account does not go live on a skipped step (as before).
--
-- public (signed-in owner or admin):
--   forwarding_check_begin(item)          rate limit + stamps the probe + opens the manual test window; -> what the runtime needs
--   forwarding_mark_set(item)             "I've set it up": done, unconfirmed (needs one tried check or test)
--   forwarding_use_own_number(item)       our number is the business number: connected
--   forwarding_reset(item)                back to "to do" (the owner changes the way calls arrive)
--   forwarding_send_steps(item, to)       queue the steps e-mail (to the owner, or to another address = the account owner)
--   start_forwarding_test / confirm_forwarding_test   as before, written through the server-owned path
-- public (service role, the runtime):
--   runtime_forwarding_result(tenant, probe, outcome, detail)     the check call's result
--   runtime_forwarding_due(limit)                                 silent re-checks that are due ("every call" accounts only)
-- cron: ailab-us-forwarding-reminder (hourly), ailab-us-forwarding-quiet (daily).
-- Roll back: restore the three replaced functions from 20261129100200 / 20261125100000 / 20261011101700, drop the new
-- functions, triggers and cron jobs, rename the two *_before_forwarding functions back.
set check_function_bodies = off;

alter table private.settings add column if not exists forwarding_probe_min_gap_s int not null default 20;
alter table private.settings add column if not exists forwarding_probe_max_per_hour int not null default 10;
alter table private.settings add column if not exists forwarding_probe_max_per_day int not null default 25;
alter table private.settings add column if not exists forwarding_reminder_enabled boolean not null default true;
alter table private.settings add column if not exists forwarding_reminder_delay_hours int not null default 24;
alter table private.settings add column if not exists forwarding_monitor_enabled boolean not null default true;
alter table private.settings add column if not exists forwarding_quiet_business_days int not null default 3;
alter table private.settings add column if not exists forwarding_quiet_min_calls_30d int not null default 5;
alter table private.settings add column if not exists forwarding_quiet_repeat_days int not null default 14;
alter table private.settings add column if not exists forwarding_silent_probe_days int not null default 7;

-- ================================================================ the status rule
create or replace function private.forwarding_state(p_status text, d jsonb) returns text
language sql immutable set search_path = '' as $$
  select case
    when p_status is distinct from 'done' or (d ->> 'lost_at') is not null then 'not_connected'
    when d ->> 'verified' in ('probe', 'forwarded_from', 'own_number') then 'connected'
    else 'unconfirmed' end
$$;

-- ================================================================ server-owned keys
create or replace function private.forwarding_server_keys() returns text[]
language sql immutable set search_path = '' as $$
  select array['verified', 'unverified', 'connected_at', 'lost_at', 'probe', 'probe_log', 'check_attempts', 'check_fails',
               'test_started_at', 'test_number', 'test_call_at', 'test_call_id', 'test_unverified_at', 'test_mismatch_at',
               'test_mismatch_from', 'test_direct', 'self_confirmed_at', 'self_confirmed_by', 'last_verified_at',
               'reminder_queued_at', 'quiet_alert_at', 'steps_sent_at']
$$;

-- A client call may not write the proof keys or mark the step done. Admin and service calls pass.
create or replace function private.onboarding_forwarding_guard() returns trigger
language plpgsql security definer set search_path = '' as $$
declare k text;
begin
  if new.key <> 'forward_calls' or not private.is_client_call()
     or coalesce(current_setting('app.forwarding_writer', true), '') = '1' then
    return new;
  end if;
  foreach k in array private.forwarding_server_keys() loop
    if (new.data -> k) is distinct from (old.data -> k) then
      new.data := case when old.data ? k then jsonb_set(new.data, array[k], old.data -> k, true) else new.data - k end;
    end if;
  end loop;
  -- "our number is the business number" is a choice with its own function
  if new.data ->> 'mode' = 'own_number' and old.data ->> 'mode' is distinct from 'own_number' then
    new.data := case when old.data ? 'mode' then jsonb_set(new.data, '{mode}', old.data -> 'mode', true) else new.data - 'mode' end;
  end if;
  if new.status = 'done' and old.status <> 'done' then
    raise exception 'forwarding_not_verified' using errcode = 'P0001';
  end if;
  return new;
end $$;
drop trigger if exists onboarding_forwarding_guard on public.onboarding_items;
create trigger onboarding_forwarding_guard before update on public.onboarding_items
  for each row execute function private.onboarding_forwarding_guard();

-- The one write path for the server-owned keys: merge p_data, drop p_remove, optionally set the status.
create or replace function private.forwarding_write(p_item uuid, p_status public.onboarding_status, p_data jsonb,
                                                    p_remove text[] default '{}') returns public.onboarding_items
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items;
begin
  perform set_config('app.forwarding_writer', '1', true);
  update public.onboarding_items o
     set status = coalesce(p_status, o.status), data = (o.data || coalesce(p_data, '{}'::jsonb)) - coalesce(p_remove, '{}')
   where o.id = p_item and o.key = 'forward_calls' returning * into it;
  perform set_config('app.forwarding_writer', '', true);
  return it;
exception when others then
  perform set_config('app.forwarding_writer', '', true);
  raise;
end $$;

-- The signed-in owner's (or an admin's) forward_calls item, or an error.
create or replace function private.forwarding_item(p_item uuid) returns public.onboarding_items
language plpgsql stable security definer set search_path = '' as $$
declare it public.onboarding_items;
begin
  if (select auth.uid()) is null then raise exception 'not_signed_in' using errcode = '42501'; end if;
  select * into it from public.onboarding_items o where o.id = p_item;
  if not found or it.key <> 'forward_calls' or not (private.owns_client(it.client_id) or private.is_admin()) then
    raise exception 'not_your_item' using errcode = '42501';
  end if;
  return it;
end $$;

-- ================================================================ the check call: begin
create or replace function public.forwarding_check_begin(p_item uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; s private.settings; t public.tenants; biz text; pid text := gen_random_uuid()::text;
        recent jsonb; last_at timestamptz; n_hour int; n_day int; md text;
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
  it := private.forwarding_write(it.id, null, jsonb_build_object(
      'probe', jsonb_build_object('id', pid, 'status', 'requested', 'started_at', now(), 'mode', md),
      'probe_log', recent || to_jsonb(now()), 'check_attempts', coalesce((it.data ->> 'check_attempts')::int, 0) + 1,
      'test_started_at', now(), 'test_number', t.twilio_number),
    array['test_unverified_at', 'test_mismatch_at', 'test_mismatch_from', 'test_direct']);
  return jsonb_build_object('probe_id', pid, 'tenant_id', t.id, 'business_phone', biz, 'number', t.twilio_number, 'mode', md,
                            'started_at', now(), 'window_minutes', 30);
end $$;

-- ================================================================ the check call: result (runtime, service role)
create or replace function public.runtime_forwarding_result(p_tenant uuid, p_probe text, p_outcome text,
                                                            p_detail jsonb default '{}'::jsonb) returns boolean
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; uid uuid; cid uuid; pr jsonb; was text; d jsonb := coalesce(p_detail, '{}'::jsonb);
begin
  perform private.require_service();
  if p_outcome is null or p_outcome not in ('ringing', 'forwarded', 'answered_elsewhere', 'no_answer', 'busy', 'failed',
                                             'blocked_number', 'manual') then
    raise exception 'bad_outcome' using errcode = 'P0001';
  end if;
  select o.* into it from public.onboarding_items o join public.tenants t on t.client_id = o.client_id
   where t.id = p_tenant and o.key = 'forward_calls' limit 1;
  if not found or it.data #>> '{probe,id}' is distinct from p_probe then return false; end if;   -- an older check: ignored
  cid := it.client_id;
  select c.user_id into uid from public.clients c where c.id = cid;
  pr := it.data -> 'probe';
  if pr ->> 'status' = 'done' then return false; end if;   -- one result per check
  was := private.forwarding_state(it.status::text, it.data);
  if p_outcome = 'ringing' then
    perform private.forwarding_write(it.id, null, jsonb_build_object('probe', pr || jsonb_build_object('status', 'ringing', 'from', d ->> 'from')));
    return true;
  end if;
  pr := pr || jsonb_build_object('status', 'done', 'outcome', p_outcome, 'finished_at', now())
           || case when d ? 'proof' then jsonb_build_object('proof', d -> 'proof') else '{}'::jsonb end
           || case when d ? 'answered_by' then jsonb_build_object('answered_by', left(d ->> 'answered_by', 40)) else '{}'::jsonb end;
  if p_outcome = 'forwarded' then
    perform private.forwarding_write(it.id, 'done', jsonb_build_object('probe', pr, 'verified', 'probe', 'last_verified_at', now(),
        'connected_at', coalesce(it.data ->> 'connected_at', now()::text), 'check_fails', 0),
      array['lost_at', 'unverified', 'skipped_at']);
    if was <> 'connected' then
      perform private.log_event('onboarding_item', it.id, uid, 'forwarding_test_passed', jsonb_build_object('verified', 'probe'), true);
    end if;
    return true;
  end if;
  if p_outcome in ('answered_elsewhere', 'no_answer', 'busy') then
    -- a real check that did not come back: a step that was done is no longer shown as working
    perform private.forwarding_write(it.id, null, jsonb_build_object('probe', pr,
        'check_fails', coalesce((it.data ->> 'check_fails')::int, 0) + 1)
      || case when it.status = 'done' and it.data ->> 'verified' is distinct from 'own_number' and (it.data ->> 'lost_at') is null
              then jsonb_build_object('lost_at', now()) else '{}'::jsonb end);
    if it.status = 'done' and was <> 'not_connected' then
      perform private.log_event('onboarding_item', it.id, uid, 'forwarding_lost', jsonb_build_object('outcome', p_outcome,
        'silent', coalesce((pr ->> 'silent')::boolean, false)), true);
      if coalesce((pr ->> 'silent')::boolean, false) then
        perform private.enqueue_email_safe('forwarding_quiet', 'forwarding_quiet:check:' || it.id || ':' || to_char(now(), 'YYYYMMDD'),
          'client', cid, uid, jsonb_build_object('reason', 'check_failed'));
      end if;
    end if;
    return true;
  end if;
  -- failed / blocked_number / manual: no call told us anything; the proof state stays as it was
  perform private.forwarding_write(it.id, null, jsonb_build_object('probe', pr));
  return true;
end $$;

-- Silent re-checks that are due: only "every call" accounts (their phone does not ring), connected, live.
create or replace function public.runtime_forwarding_due(p_limit int default 5) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare s private.settings; r record; out jsonb := '[]'::jsonb; pid text; biz text;
begin
  perform private.require_service();
  select * into s from private.settings where id = 1;
  if not s.forwarding_monitor_enabled then return out; end if;
  for r in select o.id, o.data, t.id as tenant_id, t.twilio_number, t.config
             from public.onboarding_items o join public.clients c on c.id = o.client_id
             join public.tenants t on t.client_id = c.id
            where o.key = 'forward_calls' and o.data ->> 'mode' = 'all' and c.status = 'live' and c.anonymized_at is null
              and t.twilio_number is not null and coalesce(t.config #>> '{plan,service}', 'full') = 'full'
              and private.forwarding_state(o.status::text, o.data) = 'connected'
              and coalesce((o.data #>> '{probe,started_at}')::timestamptz, 'epoch') < now() - make_interval(days => greatest(s.forwarding_silent_probe_days, 1))
            order by coalesce((o.data #>> '{probe,started_at}')::timestamptz, 'epoch') limit greatest(least(p_limit, 20), 0) loop
    biz := private.us_e164(r.config #>> '{business,main_phone}');
    continue when biz is null or biz = r.twilio_number;
    pid := gen_random_uuid()::text;
    perform private.forwarding_write(r.id, null, jsonb_build_object('probe', jsonb_build_object('id', pid, 'status', 'requested',
      'started_at', now(), 'mode', 'all', 'silent', true)));
    out := out || jsonb_build_object('probe_id', pid, 'tenant_id', r.tenant_id, 'business_phone', biz, 'number', r.twilio_number,
                                     'mode', 'all', 'silent', true);
  end loop;
  return out;
end $$;

-- ================================================================ a real call through the business line is proof, any time
-- Same trigger as 20261125100000_us_subscriptions.sql, plus: a call whose ForwardedFrom is the business line proves
-- forwarding whenever it arrives (not only inside a test window), and lifts "Not confirmed yet" / a lost state.
create or replace function private.calls_forwarding_test() returns trigger
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; main text; fwd text; was text;
begin
  begin
    select o.* into it from public.onboarding_items o join public.tenants t on t.client_id = o.client_id
     where t.id = new.tenant_id and o.key = 'forward_calls' limit 1;
    if not found or it.data ->> 'mode' = 'own_number' then return new; end if;
    select private.us_e164(t.config #>> '{business,main_phone}') into main from public.tenants t where t.id = new.tenant_id;
    fwd := private.us_e164(new.forwarded_from);
    was := private.forwarding_state(it.status::text, it.data);
    if fwd is not null and fwd = main then
      if was <> 'connected' then
        perform private.forwarding_write(it.id, 'done', jsonb_build_object('test_call_at', new.started_at, 'test_call_id', new.id,
            'verified', 'forwarded_from', 'last_verified_at', new.started_at,
            'connected_at', coalesce(it.data ->> 'connected_at', new.started_at::text)),
          array['lost_at', 'unverified', 'skipped_at']);
        perform private.log_event('onboarding_item', it.id, (select c.user_id from public.clients c where c.id = it.client_id),
          'forwarding_test_passed', jsonb_build_object('call_id', new.id, 'verified', 'forwarded_from'), true);
      end if;
    elsif it.status <> 'done' and (it.data ->> 'test_started_at') is not null
          and new.started_at between (it.data ->> 'test_started_at')::timestamptz - interval '1 minute'
                                 and (it.data ->> 'test_started_at')::timestamptz + interval '30 minutes' then
      if fwd is not null then
        perform private.forwarding_write(it.id, null, jsonb_build_object('test_mismatch_at', new.started_at, 'test_mismatch_from', fwd,
          'test_call_id', new.id));
      else
        perform private.forwarding_write(it.id, null, jsonb_build_object('test_unverified_at', new.started_at, 'test_call_id', new.id,
          'test_direct', coalesce(private.us_e164(new.from_e164) = main, false)));
      end if;
    end if;
  exception when others then
    null;
  end;
  return new;
end $$;

-- ================================================================ the manual test (kept: the path while no check number exists)
create or replace function public.start_forwarding_test(p_item uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; num text;
begin
  it := private.forwarding_item(p_item);
  select t.twilio_number into num from public.tenants t where t.client_id = it.client_id and t.twilio_number is not null
   order by t.created_at limit 1;
  if num is null then raise exception 'no_forwarding_number' using errcode = 'P0001'; end if;
  perform private.forwarding_write(p_item, null, jsonb_build_object('test_started_at', now(), 'test_number', num));
  return jsonb_build_object('number', num, 'started_at', now(), 'window_minutes', 30);
end $$;

-- The admin is told once per item that the step was closed without proof.
create or replace function private.forwarding_unverified_alert(it public.onboarding_items, uid uuid, by_admin boolean, how text) returns void
language plpgsql security definer set search_path = '' as $$
begin
  perform private.log_event('client', it.client_id, uid, 'forwarding_self_confirmed',
    jsonb_build_object('item', it.id, 'test_call_id', it.data ->> 'test_call_id', 'test_call_at', it.data ->> 'test_unverified_at',
                       'how', how, 'by', case when by_admin then 'admin' else 'client' end), false);
  perform private.enqueue_email_safe('admin_provisioning_alert', 'admin_provisioning_alert:forwarding_self_confirmed:' || it.id,
    'client', it.client_id, uid, jsonb_build_object('step', 'forwarding_self_confirmed',
      'error', 'Call forwarding: UNVERIFIED, self-confirmed by the ' || case when by_admin then 'admin' else 'client' end
               || '. ' || case when how = 'self_confirmed'
                    then 'The test call reached the line without carrier forwarding data, so we cannot tell whether calls to the business line are really forwarded.'
                    else 'The owner says forwarding is set, but no check call and no forwarded call has proved it.' end
               || ' The portal shows the owner "Not confirmed yet". Call the business line yourself (or ask the client to) before relying on it.'));
end $$;

-- Same rules as 20261129100200_us_forwarding_self_confirmed.sql; the step is done but shown as "Not confirmed yet".
create or replace function public.confirm_forwarding_test(p_item uuid) returns public.onboarding_items
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; uid uuid; by_admin boolean;
begin
  it := private.forwarding_item(p_item);
  if (it.data ->> 'test_unverified_at') is null then raise exception 'no_test_call' using errcode = 'P0001'; end if;
  if coalesce((it.data ->> 'test_direct')::boolean, false) then raise exception 'called_directly' using errcode = 'P0001'; end if;
  if (it.data ->> 'test_unverified_at')::timestamptz < (it.data ->> 'test_started_at')::timestamptz - interval '1 minute' then
    raise exception 'no_test_call' using errcode = 'P0001';
  end if;
  by_admin := not private.owns_client(it.client_id);
  if private.forwarding_state(it.status::text, it.data) = 'connected' then return it; end if;
  it := private.forwarding_write(p_item, 'done', jsonb_build_object('test_call_at', it.data ->> 'test_unverified_at', 'verified', 'self_confirmed',
                                                              'unverified', true, 'self_confirmed_at', now(),
                                                              'self_confirmed_by', case when by_admin then 'admin' else 'client' end),
                                 array['skipped_at']);
  uid := (select c.user_id from public.clients c where c.id = it.client_id);
  perform private.log_event('onboarding_item', it.id, uid,
    'forwarding_test_passed', jsonb_build_object('verified', 'self_confirmed', 'unverified', true), true);
  perform private.forwarding_unverified_alert(it, uid, by_admin, 'self_confirmed');
  return it;
end $$;

-- "I've set it up": allowed once a check or a test was tried; done, unconfirmed, the admin is told.
create or replace function public.forwarding_mark_set(p_item uuid) returns public.onboarding_items
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; uid uuid; by_admin boolean;
begin
  it := private.forwarding_item(p_item);
  if it.data ->> 'mode' = 'own_number' or private.forwarding_state(it.status::text, it.data) = 'connected' then return it; end if;
  if coalesce((it.data ->> 'check_attempts')::int, 0) < 1 and (it.data ->> 'test_started_at') is null then
    raise exception 'check_first' using errcode = 'P0001';
  end if;
  by_admin := not private.owns_client(it.client_id);
  it := private.forwarding_write(p_item, 'done', jsonb_build_object('verified', 'owner_said', 'unverified', true, 'self_confirmed_at', now(),
                                                                    'self_confirmed_by', case when by_admin then 'admin' else 'client' end),
                                 array['skipped_at', 'lost_at']);
  uid := (select c.user_id from public.clients c where c.id = it.client_id);
  perform private.log_event('onboarding_item', it.id, uid, 'forwarding_owner_said', jsonb_build_object('unverified', true), true);
  perform private.forwarding_unverified_alert(it, uid, by_admin, 'owner_said');
  return it;
end $$;

-- "My new number is my business number": nothing to forward, connected at once.
create or replace function public.forwarding_use_own_number(p_item uuid) returns public.onboarding_items
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items;
begin
  it := private.forwarding_item(p_item);
  if not exists (select 1 from public.tenants t where t.client_id = it.client_id and t.twilio_number is not null) then
    raise exception 'no_forwarding_number' using errcode = 'P0001';
  end if;
  it := private.forwarding_write(p_item, 'done', jsonb_build_object('mode', 'own_number', 'verified', 'own_number',
      'connected_at', now(), 'last_verified_at', now()), array['lost_at', 'unverified', 'skipped_at', 'probe']);
  perform private.log_event('onboarding_item', it.id, (select c.user_id from public.clients c where c.id = it.client_id),
    'forwarding_test_passed', jsonb_build_object('verified', 'own_number'), true);
  return it;
end $$;

-- Back to "to do": the owner wants calls to arrive another way (for example to forward the old number after all).
create or replace function public.forwarding_reset(p_item uuid) returns public.onboarding_items
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items;
begin
  it := private.forwarding_item(p_item);
  it := private.forwarding_write(p_item, 'todo', '{}'::jsonb,
    array['mode', 'verified', 'unverified', 'connected_at', 'lost_at', 'probe', 'self_confirmed_at', 'self_confirmed_by', 'test_call_at',
          'test_started_at', 'test_unverified_at', 'test_mismatch_at', 'test_mismatch_from', 'test_direct', 'check_fails']);
  perform private.log_event('onboarding_item', it.id, (select c.user_id from public.clients c where c.id = it.client_id),
    'forwarding_reset', '{}'::jsonb, true);
  return it;
end $$;

-- ================================================================ e-mails
-- forwarding_steps     the steps for the owner's phone company, on request (to the owner, or to the account owner's address)
-- forwarding_reminder  the same steps, ONE automatic reminder when setup was left with forwarding not connected
-- forwarding_quiet     "no calls reached your receptionist": the monitor, or a silent re-check that failed
do $$
begin
  if to_regprocedure('private.email_templates_before_forwarding()') is null then
    alter function private.email_templates() rename to email_templates_before_forwarding;
  end if;
end $$;
create or replace function private.email_templates() returns text[]
language sql immutable set search_path = '' as $$
  select private.email_templates_before_forwarding() || array['forwarding_steps', 'forwarding_reminder', 'forwarding_quiet']
$$;

do $$
begin
  if to_regprocedure('private.email_context_before_forwarding(bigint)') is null then
    alter function private.email_context(bigint) rename to email_context_before_forwarding;
  end if;
end $$;
-- The three forwarding mails get their own context; every other template goes to the earlier function unchanged.
create or replace function private.email_context(p_id bigint) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare o private.email_outbox; cl public.clients; p public.profiles; it public.onboarding_items; t public.tenants;
        st text; biz text; too text;
begin
  select * into o from private.email_outbox where id = p_id;
  if not found or o.template not in ('forwarding_steps', 'forwarding_reminder', 'forwarding_quiet') then
    return private.email_context_before_forwarding(p_id);
  end if;
  select * into cl from public.clients where id = o.entity_id;
  if not found or cl.anonymized_at is not null then return jsonb_build_object('skip', 'client_missing'); end if;
  select * into t from public.tenants x where x.client_id = cl.id order by x.created_at limit 1;
  if t.twilio_number is null then return jsonb_build_object('skip', 'no_number'); end if;
  select * into it from public.onboarding_items i where i.client_id = cl.id and i.key = 'forward_calls' limit 1;
  if it.id is null then return jsonb_build_object('skip', 'item_missing'); end if;
  st := private.forwarding_state(it.status::text, it.data);
  biz := private.us_e164(t.config #>> '{business,main_phone}');
  -- send-time checks: nothing to remind once it is connected, the owner said it is set, asked for help or chose our number
  if o.template = 'forwarding_reminder' and (st <> 'not_connected' or it.status = 'need_help' or it.data ->> 'mode' = 'own_number'
       or cl.status not in ('onboarding', 'building', 'testing')) then
    return jsonb_build_object('skip', 'not_needed');
  end if;
  -- the service ended (trial over unpaid, cancelled, past due, paused): no automatic forwarding mail
  if o.template in ('forwarding_reminder', 'forwarding_quiet') and coalesce(t.config #>> '{plan,service}', 'full') <> 'full' then
    return jsonb_build_object('skip', 'service_ended');
  end if;
  if o.template = 'forwarding_quiet' and (it.data ->> 'mode' = 'own_number' or it.status <> 'done'
       or (o.payload ->> 'reason' is distinct from 'check_failed'
           and exists (select 1 from public.calls k where k.tenant_id = t.id and k.started_at > o.created_at))) then
    return jsonb_build_object('skip', 'calls_arrived');
  end if;
  select * into p from public.profiles where id = coalesce(cl.user_id, o.user_id);
  too := coalesce(nullif(btrim(o.payload ->> 'to_email'), ''), nullif(btrim(p.contact_email), ''), nullif(btrim(p.email), ''));
  return jsonb_build_object(
    'to', too,
    'profile', jsonb_build_object('full_name', case when o.payload ? 'to_email' then null else p.full_name end, 'company', p.company,
                                  'email', coalesce(nullif(btrim(p.contact_email), ''), p.email)),
    'client', jsonb_build_object('id', cl.id, 'status', cl.status, 'products', to_jsonb(cl.products), 'monthly_cents', cl.monthly_cents,
                                 'business_name', cl.business_name, 'go_live_at', cl.go_live_at, 'next_bill_on', cl.next_bill_on,
                                 'billing_mode', cl.billing_mode),
    'tenant_number', t.twilio_number,
    'forwarding', jsonb_build_object('carrier', coalesce(o.payload ->> 'carrier', it.data ->> 'carrier', 'other'),
      'mode', coalesce(o.payload ->> 'mode', case when it.data ->> 'mode' = 'all' then 'all' else 'missed' end),
      'business_phone', biz, 'state', st,
      'asked_by', case when o.payload ? 'to_email' then coalesce(nullif(btrim(p.full_name), ''), nullif(btrim(cl.business_name), '')) end,
      'since', o.payload ->> 'since', 'reason', o.payload ->> 'reason'));
end $$;

-- "E-mail me these steps" / "Send these steps to the account owner". One per hour per address, five a day per account.
create or replace function public.forwarding_send_steps(p_item uuid, p_to text default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare it public.onboarding_items; uid uuid; too text := nullif(btrim(coalesce(p_to, '')), ''); n int; ok boolean; md text;
begin
  it := private.forwarding_item(p_item);
  if too is not null and (too !~ '^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$' or length(too) > 320) then
    raise exception 'bad_email' using errcode = 'P0001';
  end if;
  if not exists (select 1 from public.tenants t where t.client_id = it.client_id and t.twilio_number is not null) then
    raise exception 'no_forwarding_number' using errcode = 'P0001';
  end if;
  select count(*) into n from private.email_outbox x where x.template = 'forwarding_steps' and x.entity_id = it.client_id
     and x.created_at > now() - interval '24 hours';
  if n >= 5 then raise exception 'email_limit' using errcode = 'P0001'; end if;
  uid := (select c.user_id from public.clients c where c.id = it.client_id);
  md := case when it.data ->> 'mode' = 'all' then 'all' else 'missed' end;
  ok := private.enqueue_email('forwarding_steps',
    'forwarding_steps:' || it.id || ':' || to_char(now(), 'YYYYMMDDHH24') || ':' || left(md5(lower(coalesce(too, 'self'))), 12),
    'client', it.client_id, uid,
    jsonb_build_object('carrier', coalesce(it.data ->> 'carrier', 'other'), 'mode', md)
      || case when too is not null then jsonb_build_object('to_email', lower(too)) else '{}'::jsonb end);
  if ok then perform private.forwarding_write(it.id, null, jsonb_build_object('steps_sent_at', now())); end if;
  return jsonb_build_object('queued', ok, 'to_other', too is not null);
end $$;

-- ONE automatic reminder per account (the outbox key is the item): a plan client with its service on (not a trial that ended
-- unpaid, cancelled, past due or paused) whose setup was left with forwarding not
-- connected, nothing touched in the checklist for forwarding_reminder_delay_hours, and a number to forward to. Only when
-- forwarding is what is left (every other required step is done) or the owner already started it (chose the line, tried a
-- check, or skipped): an account that has not begun its setup gets the general setup mails, not forwarding steps.
create or replace function private.enqueue_forwarding_reminders(p_now timestamptz default now()) returns int
language plpgsql security definer set search_path = '' as $$
declare s private.settings; r record; n int := 0;
begin
  select * into s from private.settings where id = 1;
  if not s.forwarding_reminder_enabled then return 0; end if;
  for r in select o.id, o.client_id, c.user_id
             from public.onboarding_items o join public.clients c on c.id = o.client_id
            where o.key = 'forward_calls' and c.billing_mode = 'subscription' and c.anonymized_at is null
              and c.status in ('onboarding', 'building', 'testing') and o.status = 'todo'
              and coalesce(o.data ->> 'mode', '') <> 'own_number' and (o.data ->> 'reminder_queued_at') is null
              and exists (select 1 from public.tenants t where t.client_id = c.id and t.twilio_number is not null
                            and coalesce(t.config #>> '{plan,service}', 'full') = 'full')   -- a trial that ended unpaid: no reminder
              and (o.data ? 'carrier' or (o.data ->> 'skipped_at') is not null or coalesce((o.data ->> 'check_attempts')::int, 0) > 0
                   or not exists (select 1 from public.onboarding_items i where i.client_id = c.id
                                   and i.key not in ('tools', 'sms', 'forward_calls') and i.status <> 'done'))
              and (select max(i.updated_at) from public.onboarding_items i where i.client_id = c.id)
                  < p_now - make_interval(hours => greatest(s.forwarding_reminder_delay_hours, 1)) loop
    if private.enqueue_email_safe('forwarding_reminder', 'forwarding_reminder:' || r.id, 'client', r.client_id, r.user_id, '{}'::jsonb) then
      n := n + 1;
    end if;
    -- stamped without touching updated_at's meaning for the next run: the key above already makes it once
    perform private.forwarding_write(r.id, null, jsonb_build_object('reminder_queued_at', p_now));
  end loop;
  return n;
end $$;

-- Whole business days (Mon-Fri) between two moments.
create or replace function private.business_days_between(a timestamptz, b timestamptz) returns int
language sql immutable set search_path = '' as $$
  select count(*)::int from generate_series(a::date + 1, b::date, interval '1 day') d where extract(isodow from d) < 6
$$;

-- The monitor: a connected account (not "own number") that normally gets calls and has had none for several business days,
-- measured against its own rhythm (four times its usual gap between calls, never fewer than forwarding_quiet_business_days,
-- never more than 10). One mail per quiet stretch, and not more often than forwarding_quiet_repeat_days.
create or replace function private.enqueue_forwarding_quiet(p_now timestamptz default now()) returns int
language plpgsql security definer set search_path = '' as $$
declare s private.settings; r record; n int := 0; need int;
begin
  select * into s from private.settings where id = 1;
  if not s.forwarding_monitor_enabled then return 0; end if;
  for r in select o.id, o.client_id, c.user_id, k.last_at, k.n30
             from public.onboarding_items o join public.clients c on c.id = o.client_id
             join public.tenants t on t.client_id = c.id
             join lateral (select max(x.started_at) as last_at,
                                  count(*) filter (where x.started_at > (select max(y.started_at) from public.calls y where y.tenant_id = t.id) - interval '30 days') as n30
                             from public.calls x where x.tenant_id = t.id) k on true
            where o.key = 'forward_calls' and c.status = 'live' and c.anonymized_at is null and t.twilio_number is not null
              and coalesce(t.config #>> '{plan,service}', 'full') = 'full'
              and coalesce(o.data ->> 'mode', '') <> 'own_number'
              and private.forwarding_state(o.status::text, o.data) = 'connected'
              and k.last_at is not null and k.n30 >= s.forwarding_quiet_min_calls_30d
              and coalesce((o.data ->> 'quiet_alert_at')::timestamptz, 'epoch') < p_now - make_interval(days => greatest(s.forwarding_quiet_repeat_days, 1)) loop
    need := least(greatest(s.forwarding_quiet_business_days, ceil(4 * 30.0 / r.n30)::int), 10);
    continue when private.business_days_between(r.last_at, p_now) < need;
    if private.enqueue_email_safe('forwarding_quiet', 'forwarding_quiet:' || r.id || ':' || to_char(r.last_at, 'YYYYMMDD'), 'client', r.client_id,
                                  r.user_id, jsonb_build_object('reason', 'quiet', 'since', r.last_at)) then
      n := n + 1;
      perform private.forwarding_write(r.id, null, jsonb_build_object('quiet_alert_at', p_now));
      perform private.log_event('onboarding_item', r.id, r.user_id, 'forwarding_quiet', jsonb_build_object('since', r.last_at), true);
    end if;
  end loop;
  return n;
end $$;

select cron.schedule('ailab-us-forwarding-reminder', '37 * * * *', 'select private.enqueue_forwarding_reminders()');
select cron.schedule('ailab-us-forwarding-quiet', '10 15 * * *', 'select private.enqueue_forwarding_quiet()');

-- ================================================================ admin "Subscriptions": the same three states the owner sees
-- Same as 20261129100200_us_forwarding_self_confirmed.sql, with forwarding.state / mode / carrier / the last check added;
-- 'unverified' = done without proof (state 'unconfirmed').
create or replace function public.admin_subscriptions_extra() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
begin
  if (select auth.uid()) is null or not private.is_admin() then raise exception 'not_admin' using errcode = '42501'; end if;
  return coalesce((select jsonb_agg(jsonb_build_object(
      'client_id', c.id,
      'release', (select to_jsonb(r) - 'result' || jsonb_build_object('would_release', r.result ->> 'would_release')
                    from public.number_releases r where r.client_id = c.id order by r.created_at desc limit 1),
      'golive', (select jsonb_build_object('status', j.status, 'updated_at', j.updated_at, 'passed', j.result -> 'passed',
                                           'ai_check', j.result -> 'ai_check')
                   from public.provisioning_jobs j where j.client_id = c.id and j.kind = 'golive_sim'
                  order by j.updated_at desc limit 1),
      'forwarding', (select jsonb_build_object('status', o.status, 'verified', o.data ->> 'verified',
                                               'state', private.forwarding_state(o.status::text, o.data),
                                               'unverified', private.forwarding_state(o.status::text, o.data) = 'unconfirmed',
                                               'self_confirmed_at', o.data ->> 'self_confirmed_at',
                                               'self_confirmed_by', o.data ->> 'self_confirmed_by',
                                               'test_call_at', o.data ->> 'test_call_at',
                                               'mode', o.data ->> 'mode', 'carrier', o.data ->> 'carrier',
                                               'lost_at', o.data ->> 'lost_at', 'skipped_at', o.data ->> 'skipped_at',
                                               'probe_outcome', o.data #>> '{probe,outcome}',
                                               'probe_at', coalesce(o.data #>> '{probe,finished_at}', o.data #>> '{probe,started_at}'))
                       from public.onboarding_items o where o.client_id = c.id and o.key = 'forward_calls'
                      order by o.created_at desc limit 1)))
    from public.clients c where c.billing_mode = 'subscription'), '[]'::jsonb);
end $$;

revoke all on function private.forwarding_state(text, jsonb), private.forwarding_server_keys(), private.onboarding_forwarding_guard(),
  private.forwarding_write(uuid, public.onboarding_status, jsonb, text[]), private.forwarding_item(uuid),
  private.forwarding_unverified_alert(public.onboarding_items, uuid, boolean, text), private.email_templates(),
  private.email_templates_before_forwarding(), private.email_context(bigint), private.email_context_before_forwarding(bigint),
  private.enqueue_forwarding_reminders(timestamptz), private.enqueue_forwarding_quiet(timestamptz),
  private.business_days_between(timestamptz, timestamptz), private.calls_forwarding_test() from public, anon, authenticated;
grant execute on function private.forwarding_state(text, jsonb), private.forwarding_server_keys(), private.onboarding_forwarding_guard(),
  private.forwarding_write(uuid, public.onboarding_status, jsonb, text[]), private.forwarding_item(uuid),
  private.forwarding_unverified_alert(public.onboarding_items, uuid, boolean, text), private.email_templates(),
  private.email_templates_before_forwarding(), private.email_context(bigint), private.email_context_before_forwarding(bigint),
  private.enqueue_forwarding_reminders(timestamptz), private.enqueue_forwarding_quiet(timestamptz),
  private.business_days_between(timestamptz, timestamptz) to service_role;
revoke all on function public.forwarding_check_begin(uuid), public.forwarding_mark_set(uuid), public.forwarding_use_own_number(uuid),
  public.forwarding_reset(uuid), public.forwarding_send_steps(uuid, text), public.start_forwarding_test(uuid),
  public.confirm_forwarding_test(uuid), public.admin_subscriptions_extra(),
  public.runtime_forwarding_result(uuid, text, text, jsonb), public.runtime_forwarding_due(int) from public, anon;
grant execute on function public.forwarding_check_begin(uuid), public.forwarding_mark_set(uuid), public.forwarding_use_own_number(uuid),
  public.forwarding_reset(uuid), public.forwarding_send_steps(uuid, text), public.start_forwarding_test(uuid),
  public.confirm_forwarding_test(uuid), public.admin_subscriptions_extra() to authenticated, service_role;
revoke all on function public.runtime_forwarding_result(uuid, text, text, jsonb), public.runtime_forwarding_due(int) from authenticated;
grant execute on function public.runtime_forwarding_result(uuid, text, text, jsonb), public.runtime_forwarding_due(int) to service_role;
-- the status rule is a pure function of the item the owner can already read
grant execute on function private.forwarding_state(text, jsonb) to authenticated;
