-- Number guards (20261204100500_us_number_guards.sql): the daily limit on automatic number purchases, no number on a failed
-- payment until the owner approves, the approve action, and the early release of a never-paid trial number.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with NUMBER_GUARDS_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/number_guards_run.ts (pg_net / Vault stand-ins).
do $$
declare
  u uuid[] := array[gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(),
                    gen_random_uuid(), gen_random_uuid(), gen_random_uuid()];
  ad uuid := gen_random_uuid();
  cl uuid[] := '{}'; tn uuid[] := '{}'; jb uuid[] := '{}';
  r jsonb; j public.provisioning_jobs; rel public.number_releases; n int; c int := 0; i int; k int;
begin
  insert into vault.decrypted_secrets (name, decrypted_secret)
  values ('ailab_us_project_url', 'https://ref.supabase.co'), ('ailab_us_service_role_key', 'sb_secret_test')
  on conflict (name) do update set decrypted_secret = excluded.decrypted_secret;
  insert into auth.users (id, email) values (ad, 'guard-admin@example.com');
  update public.profiles set is_admin = true where id = ad;
  for i in 1..8 loop
    insert into auth.users (id, email) values (u[i], 'guard-' || i || '@example.com');
    update public.profiles set company = 'Guard ' || i, phone = '(713) 555-01' || lpad((40 + i)::text, 2, '0') where id = u[i];
  end loop;
  update private.settings set number_auto_daily_cap = 2, number_hold_on_payment_failure = true,
         early_release_enabled = true, early_release_days = 3 where id = 1;
  if (select number_auto_daily_cap from private.settings where id = 1) <> 2 then raise exception 'FAIL settings'; end if;
  -- the shipped defaults
  if (select column_default from information_schema.columns where table_schema = 'private' and table_name = 'settings' and column_name = 'number_auto_daily_cap') is distinct from '3'
     or (select column_default from information_schema.columns where table_schema = 'private' and table_name = 'settings' and column_name = 'early_release_days') is distinct from '3' then
    raise exception 'FAIL defaults'; end if; c := c + 1;
  delete from net._calls;

  -- four Paddle sign-ups (1..4); their customers ask for the number: the jobs are queued (and kicked)
  for i in 1..4 loop
    r := public.billing_upsert_subscription('paddle', 'sub_guard_' || i, 'trialing', 'FR_STARTER', u[i], 'ctm_' || i, now() + interval '7 days');
    cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
    jb := jb || (select x.id from public.provisioning_jobs x where x.tenant_id = (r ->> 'tenant_id')::uuid and x.kind = 'number');
    -- the number is bought when the customer opens call forwarding (20261204100700_us_number_on_demand.sql): the request
    perform private.request_number(cl[i], 'portal');
  end loop;

  -- ---------------------------------------------------------------- 1. daily limit (2 here): the third claim of the day waits
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[1] and status = 'pending';
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[2] and status = 'pending';
  select count(*) into n from public.provisioning_jobs where id in (jb[1], jb[2]) and status = 'running' and purchase_started_at is not null;
  if n <> 2 then raise exception 'FAIL first two claims: %', n; end if; c := c + 1;
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[3] and status = 'pending';
  select * into j from public.provisioning_jobs where id = jb[3];
  if j.status is distinct from 'held' or j.last_error is distinct from 'needs_approval: daily_cap' or (j.result ->> 'needs_approval')::boolean is not true
     or j.purchase_started_at is not null then raise exception 'FAIL third claim not held: % %', j.status, j.last_error; end if; c := c + 1;
  select count(*) into n from private.email_outbox o where o.template = 'admin_provisioning_alert' and o.entity_id = cl[3]
     and o.payload ->> 'step' = 'number_approval' and o.payload -> 'reasons' = '["daily_cap"]'::jsonb and (o.payload ->> 'cap')::int = 2
     and o.payload ->> 'client_id' = cl[3]::text;
  if n <> 1 then raise exception 'FAIL approval e-mail: %', n; end if; c := c + 1;
  -- the customer: the number is "delayed" (the forwarding step says it is taking longer than usual)
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[3], 'role', 'authenticated')::text, true);
  r := public.client_billing();
  if r #>> '{setup,0,kind}' is distinct from 'number' or r #>> '{setup,0,status}' is distinct from 'delayed' then raise exception 'FAIL customer view %', r -> 'setup'; end if;
  begin perform public.admin_approve_number(cl[3]); raise exception 'FAIL a client approved a number';
  exception when insufficient_privilege then null; end; c := c + 1;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  -- a waiting job stays waiting: another Paddle event, "Retry", "Retry: setup" never buy it
  k := (select count(*) from net._calls);
  r := public.billing_upsert_subscription('paddle', 'sub_guard_3', 'trialing', 'FR_STARTER', null, 'ctm_3', now() + interval '7 days');
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  perform public.admin_retry_provisioning(cl[3], 'number');
  perform public.admin_retry_provisioning(cl[3], 'setup');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into j from public.provisioning_jobs where id = jb[3];
  if j.status is distinct from 'held' or j.last_error is distinct from 'needs_approval: daily_cap' then raise exception 'FAIL waiting job revived: % %', j.status, j.last_error; end if;
  if (select count(*) from net._calls) <> k then raise exception 'FAIL waiting job kicked'; end if; c := c + 1;

  -- "Approve number": queued again, kicked at once, and the claim goes through although the limit is reached
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  r := public.admin_approve_number(cl[3]);
  begin perform public.admin_approve_number(cl[1]); raise exception 'FAIL approve without a waiting job';
  exception when sqlstate 'P0001' then if sqlerrm is distinct from 'nothing_to_approve' then raise; end if; end;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select * into j from public.provisioning_jobs where id = jb[3];
  if j.status is distinct from 'pending' or j.approved_at is null or j.approved_by is distinct from ad or j.attempts is distinct from 0 then raise exception 'FAIL approve %', to_jsonb(j); end if;
  if (select count(*) from net._calls where body ->> 'job_id' = jb[3]::text) <> 2 then raise exception 'FAIL approve did not kick'; end if;
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[3] and status = 'pending';
  if (select status from public.provisioning_jobs where id = jb[3]) is distinct from 'running' then raise exception 'FAIL approved claim held'; end if; c := c + 1;
  -- a purchase that started once is not re-checked on its retry (job 1 fails at Twilio, retried later)
  update public.provisioning_jobs set status = 'pending', next_attempt_at = now() - interval '1 second' where id = jb[1];
  update public.provisioning_jobs set status = 'running', attempts = 2 where id = jb[1];
  if (select status from public.provisioning_jobs where id = jb[1]) is distinct from 'running' then raise exception 'FAIL retry re-checked'; end if; c := c + 1;
  -- purchases of yesterday do not count; 0 = no limit
  update public.provisioning_jobs set purchase_started_at = now() - interval '1 day' where id in (jb[1], jb[2], jb[3]);
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[4];
  if (select status from public.provisioning_jobs where id = jb[4]) is distinct from 'running' then raise exception 'FAIL yesterday counted'; end if;
  update private.settings set number_auto_daily_cap = 0 where id = 1;
  if cardinality(private.number_guard_reasons(cl[1], null)) <> 0 then raise exception 'FAIL cap 0'; end if;
  update private.settings set number_auto_daily_cap = 1 where id = 1;
  if private.number_guard_reasons(cl[1], null) <> array['daily_cap'] then raise exception 'FAIL cap 1 %', private.number_guard_reasons(cl[1], null); end if;
  update private.settings set number_auto_daily_cap = 50 where id = 1; c := c + 1;

  -- ---------------------------------------------------------------- 2. a failed payment before the number: wait for the owner
  r := public.billing_upsert_subscription('paddle', 'sub_guard_5', 'trialing', 'FR_STARTER', u[5], 'ctm_5', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  jb := jb || (select x.id from public.provisioning_jobs x where x.tenant_id = tn[5] and x.kind = 'number');
  perform private.request_number(cl[5], 'portal');
  perform public.billing_paddle_transaction('txn_guard_5', 'sub_guard_5', 'payment_failed', 'subscription_charge', 39900, 'USD', now(), now());
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[5];
  select * into j from public.provisioning_jobs where id = jb[5];
  if j.status is distinct from 'held' or j.last_error is distinct from 'needs_approval: payment_failed' then raise exception 'FAIL payment failure not held: % %', j.status, j.last_error; end if;
  if not exists (select 1 from private.email_outbox o where o.entity_id = cl[5] and o.payload ->> 'step' = 'number_approval'
                  and o.payload -> 'reasons' = '["payment_failed"]'::jsonb and o.payload ->> 'payment_failed_at' is not null) then
    raise exception 'FAIL payment failure e-mail'; end if; c := c + 1;
  -- both reasons at once are both listed
  update private.settings set number_auto_daily_cap = 1 where id = 1;
  if private.number_guard_reasons(cl[5], jb[5]) <> array['payment_failed', 'daily_cap'] then raise exception 'FAIL both reasons'; end if;
  update private.settings set number_auto_daily_cap = 50 where id = 1;
  -- a later successful charge clears the signal; the switch turns it off
  perform public.billing_paddle_transaction('txn_guard_5b', 'sub_guard_5', 'completed', 'subscription_charge', 39900, 'USD', now() + interval '1 minute', now());
  if cardinality(private.number_guard_reasons(cl[5], jb[5])) <> 0 then raise exception 'FAIL paid after the failure still suspicious'; end if;
  r := public.billing_upsert_subscription('paddle', 'sub_guard_6', 'trialing', 'FR_STARTER', u[6], 'ctm_6', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  perform public.billing_paddle_transaction('txn_guard_6', 'sub_guard_6', 'payment_failed', 'subscription_charge', 39900, 'USD', now(), now());
  update private.settings set number_hold_on_payment_failure = false where id = 1;
  if cardinality(private.number_guard_reasons(cl[6], null)) <> 0 then raise exception 'FAIL switch off'; end if;
  update private.settings set number_hold_on_payment_failure = true where id = 1; c := c + 1;

  -- ---------------------------------------------------------------- 3. early release of a never-paid trial number
  -- client 6: number bought, payment failed 4 days ago, no calls -> warned now, released a day later (at least a day of notice)
  update public.tenants set twilio_number = '+17135550186' where id = tn[6];
  update public.subscriptions set last_payment_failed_at = now() - interval '4 days' where client_id = cl[6];
  perform private.number_release_sync(cl[6]);
  select * into rel from public.number_releases where tenant_id = tn[6];
  if rel.status is distinct from 'scheduled' or rel.reason is distinct from 'payment_failed' or not coalesce(rel.warn_at <= now(), false) or rel.number is distinct from '+17135550186'
     or not (rel.release_at between now() + interval '23 hours' and now() + interval '25 hours') then
    raise exception 'FAIL early release %', to_jsonb(rel); end if; c := c + 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[6], 'role', 'authenticated')::text, true);
  r := public.client_billing();
  if r -> 'number_release' is distinct from 'null'::jsonb then   -- "Restart your plan to keep it" would be wrong here; the e-mail says it
    raise exception 'FAIL customer release view %', r -> 'number_release'; end if;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true); c := c + 1;
  -- any call cancels it at once
  insert into public.calls (tenant_id, call_sid) values (tn[6], 'CAguard6');
  select * into rel from public.number_releases where tenant_id = tn[6];
  if rel.status is distinct from 'canceled' or rel.cancel_reason is distinct from 'had_calls' then raise exception 'FAIL a call did not cancel: % %', rel.status, rel.cancel_reason; end if;
  perform private.number_release_sync(cl[6]);
  if (select status from public.number_releases where tenant_id = tn[6]) is distinct from 'canceled' then raise exception 'FAIL rescheduled after a call'; end if; c := c + 1;
  -- client 7: payment failed 1 day ago -> release 3 days after the failure; a successful payment cancels it
  r := public.billing_upsert_subscription('paddle', 'sub_guard_7', 'trialing', 'FR_STARTER', u[7], 'ctm_7', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  update public.tenants set twilio_number = '+17135550187' where id = tn[7];
  perform public.billing_paddle_transaction('txn_guard_7', 'sub_guard_7', 'payment_failed', 'subscription_charge', 39900, 'USD', now() - interval '1 day', now());
  perform private.number_release_sync(cl[7]);
  select * into rel from public.number_releases where tenant_id = tn[7];
  if rel.status is distinct from 'scheduled' or rel.reason is distinct from 'payment_failed'
     or not coalesce(abs(extract(epoch from rel.release_at - (now() + interval '2 days'))) <= 60, false) then raise exception 'FAIL 3 days after the failure %', to_jsonb(rel); end if;
  perform public.billing_paddle_transaction('txn_guard_7b', 'sub_guard_7', 'completed', 'subscription_charge', 39900, 'USD', now(), now());
  select * into rel from public.number_releases where tenant_id = tn[7];
  if rel.status is distinct from 'canceled' or rel.cancel_reason is distinct from 'paid' then
    perform private.number_release_sync(cl[7]);
    select * into rel from public.number_releases where tenant_id = tn[7];
    if rel.status is distinct from 'canceled' or rel.cancel_reason is distinct from 'paid' then raise exception 'FAIL a payment did not cancel: % %', rel.status, rel.cancel_reason; end if;
  end if; c := c + 1;
  -- client 8: the rule switched off -> nothing; a paid customer with a failed payment -> nothing
  r := public.billing_upsert_subscription('paddle', 'sub_guard_8', 'trialing', 'FR_STARTER', u[8], 'ctm_8', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  update public.tenants set twilio_number = '+17135550188' where id = tn[8];
  update private.settings set early_release_enabled = false where id = 1;
  perform public.billing_paddle_transaction('txn_guard_8', 'sub_guard_8', 'payment_failed', 'subscription_charge', 39900, 'USD', now() - interval '5 days', now());
  perform private.number_release_sync(cl[8]);
  if exists (select 1 from public.number_releases where tenant_id = tn[8]) then raise exception 'FAIL released with the rule off'; end if;
  update private.settings set early_release_enabled = true where id = 1;
  update public.subscriptions set first_paid_at = now() - interval '20 days' where client_id = cl[8];
  perform private.number_release_sync(cl[8]);
  if exists (select 1 from public.number_releases where tenant_id = tn[8]) then raise exception 'FAIL a paying customer released early'; end if; c := c + 1;
  -- the regular rules are unchanged: a trial that ended unpaid still gets the regular hold, not the early one
  update public.subscriptions set first_paid_at = null, last_payment_failed_at = null, status = 'trialing',
         trial_ends_at = now() - interval '1 day' where client_id = cl[8];
  perform private.number_release_sync(cl[8]);
  select * into rel from public.number_releases where tenant_id = tn[8];
  if rel.reason is distinct from 'trial_ended' then raise exception 'FAIL regular release changed: %', to_jsonb(rel); end if; c := c + 1;

  raise exception 'NUMBER_GUARDS_TESTS_PASSED (% checks)', c;
end $$;
