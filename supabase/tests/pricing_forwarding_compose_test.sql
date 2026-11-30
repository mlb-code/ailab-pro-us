-- The pricing migration (20261204100000_us_pricing_2026_12.sql: number_release_sync, billing_sync, billing_mock_checkout
-- redefined) and the forwarding migration (20261204100100_us_forwarding_fast_path.sql: a guard trigger on the checklist,
-- email_templates / email_context wrapped, the reminder) applied together, in that order. One account goes through a 7-day
-- trial that began its forwarding step and ended unpaid:
--   the default mock trial is 7 days; the forwarding guard does not get in the way of billing_sync / number_release_sync;
--   the reminder is queued while the service is on and is skipped once the trial ended unpaid (at queue and at send time);
--   the trial-ending e-mail still gets its context through the wrapped email_context; the number is kept 14 days.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with PRICING_FORWARDING_COMPOSE_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/pricing_forwarding_compose_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); ub uuid := gen_random_uuid();
  r jsonb; ca uuid; ta uuid; cb uuid; tb uuid; ia uuid; ib uuid; sub public.subscriptions; rel public.number_releases;
  oid bigint; ctx jsonb; n int; c int := 0; d timestamptz;
begin
  insert into auth.users (id, email) values (ua, 'pf-a@example.com'), (ub, 'pf-b@example.com');
  update public.profiles set company = 'Compose Plumbing', phone = '(713) 555-0151', full_name = 'Pat Compose' where id = ua;
  update public.profiles set company = 'Compose Roofing', phone = '(713) 555-0152' where id = ub;
  update private.settings set billing_mock_enabled = true where id = 1;

  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PLUS'); ca := (r ->> 'client_id')::uuid; ta := (r ->> 'tenant_id')::uuid;
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_STARTER'); cb := (r ->> 'client_id')::uuid; tb := (r ->> 'tenant_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into sub from public.subscriptions where client_id = ca;
  if sub.trial_ends_at is distinct from now() + interval '7 days' then raise exception 'FAIL the mock trial is not 7 days %', to_jsonb(sub); end if; c := c + 1;
  update public.tenants set twilio_number = '+17135550193' where id = ta;
  update public.tenants set twilio_number = '+17135550194' where id = tb;
  select id into ia from public.onboarding_items where client_id = ca and key = 'forward_calls';
  select id into ib from public.onboarding_items where client_id = cb and key = 'forward_calls';
  if ia is null or ib is null then raise exception 'FAIL no forwarding step for a plan account'; end if; c := c + 1;

  -- both owners began the forwarding step (chose their line), then left it
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  perform public.update_onboarding_item(ia, null, '{"carrier": "verizon", "mode": "missed"}'::jsonb);
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  perform public.update_onboarding_item(ib, null, '{"carrier": "tmobile", "mode": "missed"}'::jsonb);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  -- the pricing jobs run with the forwarding guard in place
  perform private.billing_sync(); perform private.number_release_sync_all();
  if (select config #>> '{plan,service}' from public.tenants where id = ta) is distinct from 'full' then raise exception 'FAIL service during the trial'; end if; c := c + 1;

  -- B: the reminder is queued while the service is on, then B's trial ends unpaid before it is sent
  update public.clients set status = 'testing' where id in (ca, cb);
  n := private.enqueue_forwarding_reminders(now() + interval '25 hours');
  if n <> 2 then raise exception 'FAIL reminders while both trials run: %', n; end if; c := c + 1;
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_reminder' and o.entity_id = cb;
  ctx := private.email_context(oid);
  if ctx ? 'skip' or ctx ->> 'tenant_number' <> '+17135550194' or ctx #>> '{forwarding,carrier}' <> 'tmobile' then
    raise exception 'FAIL reminder context during the trial %', ctx; end if; c := c + 1;
  d := now() - interval '1 day';
  update public.subscriptions set trial_ends_at = d where client_id = cb;
  perform private.billing_sync(); perform private.number_release_sync_all();
  if (select config #>> '{plan,service}' from public.tenants where id = tb) is distinct from 'message_only' then
    raise exception 'FAIL an unpaid trial is still full service %', (select config -> 'plan' from public.tenants where id = tb); end if; c := c + 1;
  if private.email_context(oid) ->> 'skip' is distinct from 'service_ended' then raise exception 'FAIL reminder sent after the trial ended unpaid'; end if; c := c + 1;
  -- and none is queued for it any more
  delete from private.email_outbox where template = 'forwarding_reminder' and entity_id = cb;
  update public.onboarding_items set data = data - 'reminder_queued_at' where id = ib;
  if private.enqueue_forwarding_reminders(now() + interval '25 hours') <> 0 then raise exception 'FAIL reminder queued for an ended trial'; end if; c := c + 1;
  -- the pricing rule for the number still applies: 14 days after a trial that never paid
  select * into rel from public.number_releases where client_id = cb;
  if rel.status is distinct from 'scheduled' or rel.release_at is distinct from d + interval '14 days' then
    raise exception 'FAIL 14-day hold with the forwarding migration in place %', to_jsonb(rel); end if; c := c + 1;

  -- A: the trial-ending mail (billing_sync, 2 days before) goes through the wrapped email_context unchanged
  update public.subscriptions set trial_ends_at = now() + interval '40 hours' where client_id = ca;
  perform private.billing_sync();
  select o.id into oid from private.email_outbox o where o.template = 'trial_ending' and o.entity_id = ca;
  if oid is null then raise exception 'FAIL no trial-ending mail'; end if;
  ctx := private.email_context(oid);
  if ctx ? 'skip' or ctx -> 'client' ->> 'id' <> ca::text or ctx -> 'subscription' is null then
    raise exception 'FAIL trial-ending context through the wrapper %', ctx; end if; c := c + 1;
  select count(*) into n from unnest(private.email_templates()) x where x in ('trial_ending', 'forwarding_steps', 'forwarding_reminder', 'forwarding_quiet');
  if n <> 4 then raise exception 'FAIL template list % ', private.email_templates(); end if; c := c + 1;
  -- A's own reminder is still due (its service is on)
  select o.id into oid from private.email_outbox o where o.template = 'forwarding_reminder' and o.entity_id = ca;
  if private.email_context(oid) ? 'skip' then raise exception 'FAIL reminder skipped for a running trial'; end if; c := c + 1;

  raise exception 'PRICING_FORWARDING_COMPOSE_PASSED (% checks)', c;
end $$;
