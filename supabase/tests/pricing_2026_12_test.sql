-- FirstRing prices v2.1 (20261204100000_us_pricing_2026_12.sql, owner decision 2026-11-29): four plan codes in upgrade
-- order, the 7-day mock trial by default, the trial reminder 2 days before the end, the number kept 14 days after a trial
-- that never paid and 30 days after a paid plan, old plan codes still valid. One DO block; ALWAYS ends with an error so it
-- rolls back. Success = message starts with PRICING_2026_12_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/pricing_2026_12_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); ub uuid := gen_random_uuid(); uc uuid := gen_random_uuid(); ud uuid := gen_random_uuid();
  r jsonb; ca uuid; cb uuid; cc uuid; cd uuid; sub public.subscriptions; rel public.number_releases; n int; c int := 0;
  d timestamptz;
  svc constant text := 'service_role';
begin
  insert into auth.users (id, email) values (ua, 'pr-a@example.com'), (ub, 'pr-b@example.com'), (uc, 'pr-c@example.com'), (ud, 'pr-d@example.com');
  update public.profiles set company = 'Plus Plumbing', phone = '(713) 555-0131' where id = ua;
  update public.profiles set company = 'Paid Plus HVAC', phone = '(713) 555-0132' where id = ub;
  update public.profiles set company = 'Trial Only Electric', phone = '(713) 555-0133' where id = uc;
  update public.profiles set company = 'Old Pro Roofing', phone = '(713) 555-0134' where id = ud;
  update private.settings set billing_mock_enabled = true where id = 1;

  -- ================================================================ plan order: four codes, unknown = 99
  if private.plan_rank('FR_STARTER') <> 1 or private.plan_rank('FR_PLUS') <> 2 or private.plan_rank('FR_PRO') <> 3
     or private.plan_rank('FR_BUSINESS') <> 4 or private.plan_rank('FR_GOLD') <> 99 or private.plan_rank(null) <> 99 then
    raise exception 'FAIL plan_rank % % % %', private.plan_rank('FR_STARTER'), private.plan_rank('FR_PLUS'), private.plan_rank('FR_PRO'),
      private.plan_rank('FR_BUSINESS'); end if; c := c + 1;
  if (select number_release_unpaid_trial_days from private.settings where id = 1) <> 14 or (select number_release_days from private.settings where id = 1) <> 30
     or (select trial_reminder_days_before from private.settings where id = 1) <> 2 then
    raise exception 'FAIL settings defaults'; end if; c := c + 1;

  -- ================================================================ Plus: the mock trial is 7 days by default, no Spanish
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.billing_mock_checkout('FR_PLUS');
  ca := (r ->> 'client_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into sub from public.subscriptions where client_id = ca;
  if sub.plan_code <> 'FR_PLUS' or sub.status <> 'trialing' or sub.trial_ends_at is distinct from now() + interval '7 days' then
    raise exception 'FAIL Plus 7-day trial %', to_jsonb(sub); end if; c := c + 1;
  if (select config #>> '{plan,code}' from public.tenants where client_id = ca) is distinct from 'FR_PLUS'
     or (select config #> '{voice,languages}' from public.tenants where client_id = ca) is distinct from '["en"]'::jsonb then
    raise exception 'FAIL Plus tenant %', (select config from public.tenants where client_id = ca); end if; c := c + 1;
  -- the sign-up RPC accepts the new code
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  r := public.billing_checkout_start('FR_PLUS', '(713) 555-0132', '2.2', 'I agree to the Terms of Service and the Service Agreement.', true);
  if r ->> 'ref' is null then raise exception 'FAIL checkout start FR_PLUS %', r; end if; c := c + 1;
  begin perform public.billing_checkout_start('FR_GOLD', '(713) 555-0132', '2.2', 'I agree to the Terms of Service and the Service Agreement.', true);
    raise exception 'FAIL unknown plan accepted';
  exception when sqlstate 'P0001' then if sqlerrm <> 'bad_plan_code' then raise exception 'FAIL unknown plan: %', sqlerrm; end if; end; c := c + 1;

  -- ================================================================ paid Plus: up to Pro now, down to Starter next period
  r := public.billing_mock_checkout('FR_PLUS', 0);
  cb := (r ->> 'client_id')::uuid;
  r := public.billing_change_plan('FR_STARTER');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into sub from public.subscriptions where client_id = cb;
  if sub.plan_code <> 'FR_PLUS' or sub.scheduled_plan_code is distinct from 'FR_STARTER' then
    raise exception 'FAIL Plus -> Starter is a downgrade at the next period %', to_jsonb(sub); end if; c := c + 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ub, 'role', 'authenticated')::text, true);
  r := public.billing_change_plan('FR_PRO');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into sub from public.subscriptions where client_id = cb;
  if sub.plan_code <> 'FR_PRO' or sub.scheduled_plan_code is not null then
    raise exception 'FAIL Plus -> Pro is an upgrade now %', to_jsonb(sub); end if; c := c + 1;

  -- ================================================================ trial reminder: 2 days before the end
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.billing_upsert_subscription('paddle', 'sub_pr_remind3', 'trialing', 'FR_STARTER', uc, 'ctm_pr', now() + interval '3 days');
  cc := (r ->> 'client_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  perform private.billing_sync();
  select count(*) into n from private.email_outbox where template = 'trial_ending' and entity_id = cc;
  if n <> 0 then raise exception 'FAIL reminder 3 days before a 7-day trial ends (too early)'; end if; c := c + 1;
  update public.subscriptions set trial_ends_at = now() + interval '47 hours' where client_id = cc;
  perform private.billing_sync(); perform private.billing_sync();
  select count(*) into n from private.email_outbox where template = 'trial_ending' and entity_id = cc;
  if n <> 1 then raise exception 'FAIL reminder 2 days before the end, once (% rows)', n; end if; c := c + 1;

  -- ================================================================ number hold: 14 days after a trial that never paid
  update public.tenants set twilio_number = '+17135550191' where client_id = cc;
  d := now() - interval '1 day';
  update public.subscriptions set trial_ends_at = d where client_id = cc;
  perform private.billing_sync(); perform private.number_release_sync_all();
  select * into rel from public.number_releases where client_id = cc;
  if rel.status is distinct from 'scheduled' or rel.reason is distinct from 'trial_ended' or rel.release_at is distinct from d + interval '14 days'
     or rel.warn_at is distinct from rel.release_at - interval '7 days' then
    raise exception 'FAIL unpaid trial: 14-day hold %', to_jsonb(rel); end if; c := c + 1;
  if private.number_hold_days((select s from public.subscriptions s where s.client_id = cc)) <> 14 then raise exception 'FAIL hold days unpaid'; end if; c := c + 1;

  -- a paid plan that ends: 30 days (an existing FR_PRO subscription: old plan codes stay valid)
  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  r := public.billing_upsert_subscription('paddle', 'sub_pr_paidpro', 'active', 'FR_PRO', ud, 'ctm_pd', null, now() - interval '20 days', now() + interval '10 days');
  cd := (r ->> 'client_id')::uuid;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.tenants set twilio_number = '+17135550192' where client_id = cd;
  d := now() - interval '2 hours';
  update public.subscriptions set status = 'canceled', canceled_at = d, ends_at = d where client_id = cd;
  select * into rel from public.number_releases where client_id = cd;
  if rel.status is distinct from 'scheduled' or rel.release_at is distinct from d + interval '30 days' then
    raise exception 'FAIL paid plan: 30-day hold %', to_jsonb(rel); end if; c := c + 1;
  -- a trial whose first payment went through (first_paid_at) counts as paid, even before a period row arrives
  update public.subscriptions set first_paid_at = now() - interval '1 day' where client_id = cc;
  if private.number_hold_days((select s from public.subscriptions s where s.client_id = cc)) <> 30 then raise exception 'FAIL first payment = paid hold'; end if; c := c + 1;
  -- the settings drive both numbers
  update private.settings set number_release_unpaid_trial_days = 10, number_release_days = 45 where id = 1;
  update public.subscriptions set first_paid_at = null where client_id = cc;
  if private.number_hold_days((select s from public.subscriptions s where s.client_id = cc)) <> 10
     or private.number_hold_days((select s from public.subscriptions s where s.client_id = cd)) <> 45 then
    raise exception 'FAIL hold days from the settings'; end if; c := c + 1;

  -- clients cannot call the helpers
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  begin perform private.number_hold_days(null::public.subscriptions); raise exception 'FAIL client ran number_hold_days';
  exception when insufficient_privilege then null; end; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  raise exception 'PRICING_2026_12_TESTS_PASSED (% checks)', c;
end $$;
