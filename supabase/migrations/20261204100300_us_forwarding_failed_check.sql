-- Call forwarding, owner decision of 2026-11-30 (on top of 20261204100100_us_forwarding_fast_path.sql): a check that comes
-- back "Not connected" (answered_elsewhere / no_answer / busy) puts a forward_calls step that was done back to "to do", so the
-- account is not treated as connected and does not go live on a failed check (try_go_live needs every required step done).
-- The step keeps lost_at ("not reaching your receptionist right now") and check_fails. "Not confirmed yet" (done on the
-- owner's word, no proof) is unchanged: it stays done until a check says otherwise. A live account is never un-lived: only
-- its checklist step reopens, as forwarding_reset does. The quiet notice after a failed silent re-check is still sent with
-- the step back to "to do" (private.email_context), and skipped once a later check or call connected it again.
-- Replaces public.runtime_forwarding_result and the forwarding wrapper private.email_context with the same bodies plus these
-- changes (the wrapper still hands every other template to private.email_context_before_forwarding).
-- Roll back: re-run the two functions from 20261204100100_us_forwarding_fast_path.sql.
set check_function_bodies = off;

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
    -- a real check that did not come back ("Not connected"): a step that was done goes back to "to do" (20261204100300), so the
    -- account is not counted as connected and does not go live on a failed check; lost_at keeps "not reaching right now"
    perform private.forwarding_write(it.id,
      case when it.status = 'done' and it.data ->> 'verified' is distinct from 'own_number' then 'todo'::public.onboarding_status end,
      jsonb_build_object('probe', pr,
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


-- ================================================================ e-mails: the forwarding wrapper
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
  -- the quiet notice: a failed check now puts the step back to "to do" (20261204100300), so its mail is still sent then, and
  -- skipped only when a later check or call connected it again; the monitor's mail needs the step done and no new calls
  if o.template = 'forwarding_quiet' and (it.data ->> 'mode' = 'own_number'
       or (o.payload ->> 'reason' = 'check_failed' and st = 'connected')
       or (o.payload ->> 'reason' is distinct from 'check_failed'
           and (it.status <> 'done' or exists (select 1 from public.calls k where k.tenant_id = t.id and k.started_at > o.created_at)))) then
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


revoke all on function private.email_context(bigint) from public, anon, authenticated;
grant execute on function private.email_context(bigint) to service_role;
revoke all on function public.runtime_forwarding_result(uuid, text, text, jsonb) from public, anon, authenticated;
grant execute on function public.runtime_forwarding_result(uuid, text, text, jsonb) to service_role;
