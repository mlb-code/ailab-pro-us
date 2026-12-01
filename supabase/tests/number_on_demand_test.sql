-- The number on demand (20261204100700_us_number_on_demand.sql): no purchasable number job at sign-up, one request by the
-- customer (portal forwarding step / setup assistant) makes it pending and kicks it once, guards unchanged, the kill switch.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with NUMBER_ON_DEMAND_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/number_on_demand_run.ts (pg_net / Vault stand-ins).
do $$
declare
  u uuid[] := array[gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(),
                    gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid()];
  ad uuid := gen_random_uuid(); nobody uuid := gen_random_uuid();
  cl uuid[] := '{}'; tn uuid[] := '{}'; jb uuid[] := '{}';
  r jsonb; r2 jsonb; j public.provisioning_jobs; n int; c int := 0; i int; k int; e text;
begin
  insert into vault.decrypted_secrets (name, decrypted_secret)
  values ('ailab_us_project_url', 'https://ref.supabase.co'), ('ailab_us_service_role_key', 'sb_secret_test')
  on conflict (name) do update set decrypted_secret = excluded.decrypted_secret;
  insert into auth.users (id, email) values (ad, 'demand-admin@example.com'), (nobody, 'demand-nobody@example.com');
  update public.profiles set is_admin = true where id = ad;
  for i in 1..9 loop
    insert into auth.users (id, email) values (u[i], 'demand-' || i || '@example.com');
    update public.profiles set company = 'Demand ' || i, phone = '(713) 555-02' || lpad((10 + i)::text, 2, '0') where id = u[i];
  end loop;
  update private.settings set number_auto_daily_cap = 50, number_hold_on_payment_failure = true where id = 1;
  -- the shipped default: on
  if (select column_default from information_schema.columns where table_schema = 'private' and table_name = 'settings'
       and column_name = 'number_on_demand') is distinct from 'true' or not (select number_on_demand from private.settings where id = 1) then
    raise exception 'FAIL default'; end if; c := c + 1;
  delete from net._calls;

  -- ---------------------------------------------------------------- 1. sign-up: a deferred job, nothing kicked, nothing claimable
  for i in 1..3 loop
    r := public.billing_upsert_subscription('paddle', 'sub_dem_' || i, 'trialing', 'FR_STARTER', u[i], 'ctm_d' || i, now() + interval '7 days');
    cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
    jb := jb || (select x.id from public.provisioning_jobs x where x.tenant_id = tn[i] and x.kind = 'number');
  end loop;
  if (select count(*) from public.provisioning_jobs where id = any(jb) and status = 'deferred') <> 3 then
    raise exception 'FAIL sign-up job status %', (select jsonb_agg(status) from public.provisioning_jobs where id = any(jb)); end if;
  if (select count(*) from net._calls) <> 0 then raise exception 'FAIL a sign-up kicked the runtime'; end if; c := c + 1;
  -- the runtime's claim (tick or kick) of a deferred job starts nothing
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[1];
  select * into j from public.provisioning_jobs where id = jb[1];
  if j.status is distinct from 'deferred' or j.attempts <> 0 or j.purchase_started_at is not null then
    raise exception 'FAIL a deferred job was claimed %', to_jsonb(j); end if; c := c + 1;
  -- more Paddle events (trial -> active): still deferred, no kick, no admin e-mail
  r := public.billing_upsert_subscription('paddle', 'sub_dem_1', 'active', 'FR_STARTER', null, 'ctm_d1', null, now(), now() + interval '1 month');
  if (select status from public.provisioning_jobs where id = jb[1]) is distinct from 'deferred' or (select count(*) from net._calls) <> 0 then
    raise exception 'FAIL a later event bought it'; end if;
  if exists (select 1 from private.email_outbox o where o.template = 'admin_provisioning_alert' and o.entity_id = any(cl)) then
    raise exception 'FAIL admin e-mail for a deferred number'; end if; c := c + 1;
  -- the customer's view: deferred (not "taking longer than usual")
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[1], 'role', 'authenticated')::text, true);
  r := public.client_billing();
  if r #>> '{setup,0,kind}' is distinct from 'number' or r #>> '{setup,0,status}' is distinct from 'deferred' or r ->> 'number' is not null then
    raise exception 'FAIL customer view %', r -> 'setup'; end if; c := c + 1;

  -- ---------------------------------------------------------------- 2. who may request
  perform set_config('role', 'anon', true); perform set_config('request.jwt.claims', json_build_object('role', 'anon')::text, true);
  begin perform public.request_my_number(); raise exception 'FAIL anon requested';
  exception when insufficient_privilege then null; end;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('role', 'authenticated')::text, true);   -- no user in the token
  begin perform public.request_my_number(); raise exception 'FAIL requested without a user';
  exception when insufficient_privilege then null; end;
  perform set_config('request.jwt.claims', json_build_object('sub', nobody, 'role', 'authenticated')::text, true);
  r := public.request_my_number();   -- no plan: nothing to request
  if r ->> 'status' is distinct from 'none' or (r ->> 'requested')::boolean then raise exception 'FAIL no plan %', r; end if;
  begin perform public.request_my_number('admin'); raise exception 'FAIL bad source accepted';
  exception when sqlstate 'P0001' then if sqlerrm is distinct from 'bad_source' then raise; end if; end;
  -- customer 2 asks: only their own number moves
  perform set_config('request.jwt.claims', json_build_object('sub', u[2], 'role', 'authenticated')::text, true);
  r := public.request_my_number('setup_chat');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if r ->> 'status' is distinct from 'working' or (r ->> 'requested')::boolean is not true then raise exception 'FAIL request answer %', r; end if;
  if (select status from public.provisioning_jobs where id = jb[2]) is distinct from 'pending'
     or (select status from public.provisioning_jobs where id = jb[1]) is distinct from 'deferred'
     or (select status from public.provisioning_jobs where id = jb[3]) is distinct from 'deferred' then
    raise exception 'FAIL request moved another account''s job'; end if;
  if (select result ->> 'requested_via' from public.provisioning_jobs where id = jb[2]) is distinct from 'setup_chat' then raise exception 'FAIL via'; end if;
  c := c + 1;

  -- ---------------------------------------------------------------- 3. one request = one kick, however often it is asked
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[1], 'role', 'authenticated')::text, true);
  r := public.request_my_number();                 -- the forwarding step opens
  r2 := public.request_my_number();                -- a second tab
  perform public.request_my_number('setup_chat');  -- and the chat, at the same time
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if (r ->> 'requested')::boolean is not true or (r2 ->> 'requested')::boolean or r2 ->> 'status' is distinct from 'working' then
    raise exception 'FAIL repeated request answers % %', r, r2; end if;
  select count(*) into n from net._calls where body ->> 'job_id' = jb[1]::text;
  if n <> 1 then raise exception 'FAIL kicks for one request: %', n; end if;
  if (select count(*) from public.events where entity_id = tn[1] and type = 'number_requested') <> 1 then raise exception 'FAIL request events'; end if;
  c := c + 1;
  -- the runtime claims it once (purchase started); a second claim of the same attempt finds nothing to take
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[1] and status = 'pending' and attempts = 0;
  get diagnostics k = row_count;
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[1] and status = 'pending' and attempts = 0;
  get diagnostics n = row_count;
  if k <> 1 or n <> 0 or (select purchase_started_at from public.provisioning_jobs where id = jb[1]) is null then
    raise exception 'FAIL claims % %', k, n; end if;
  -- asking while it runs / after it is done changes nothing
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[1], 'role', 'authenticated')::text, true);
  r := public.request_my_number();
  if r ->> 'status' is distinct from 'working' or (r ->> 'requested')::boolean then raise exception 'FAIL request while running %', r; end if;
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.tenants set twilio_number = '+17135550291' where id = tn[1];
  update public.provisioning_jobs set status = 'done', result = result || '{"number": "+17135550291"}' where id = jb[1];
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[1], 'role', 'authenticated')::text, true);
  r := public.request_my_number();
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if r ->> 'status' is distinct from 'done' or (select count(*) from net._calls where body ->> 'job_id' = jb[1]::text) <> 1 then
    raise exception 'FAIL request after the number %', r; end if; c := c + 1;

  -- ---------------------------------------------------------------- 4. the guards hold after a request
  -- daily limit: with 1 purchase today and a limit of 1, customer 3's requested number waits for the owner
  update private.settings set number_auto_daily_cap = 1 where id = 1;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[3], 'role', 'authenticated')::text, true);
  perform public.request_my_number();
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[3] and status = 'pending';
  select * into j from public.provisioning_jobs where id = jb[3];
  if j.status is distinct from 'held' or j.last_error is distinct from 'needs_approval: daily_cap' then raise exception 'FAIL daily limit after a request: % %', j.status, j.last_error; end if;
  if not exists (select 1 from private.email_outbox o where o.entity_id = cl[3] and o.payload ->> 'step' = 'number_approval') then
    raise exception 'FAIL no approval e-mail'; end if;
  -- asking again does not revive it; the owner's "Approve number" buys it
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[3], 'role', 'authenticated')::text, true);
  r := public.request_my_number();
  if r ->> 'status' is distinct from 'delayed' or (r ->> 'requested')::boolean then raise exception 'FAIL request revived a held job %', r; end if;
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  perform public.admin_approve_number(cl[3]);
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[3] and status = 'pending';
  if (select status from public.provisioning_jobs where id = jb[3]) is distinct from 'running' then raise exception 'FAIL approve after request'; end if;
  update private.settings set number_auto_daily_cap = 50 where id = 1; c := c + 1;
  -- a failed payment: requested, then held for the owner
  r := public.billing_upsert_subscription('paddle', 'sub_dem_4', 'trialing', 'FR_STARTER', u[4], 'ctm_d4', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  jb := jb || (select x.id from public.provisioning_jobs x where x.tenant_id = tn[4] and x.kind = 'number');
  perform public.billing_paddle_transaction('txn_dem_4', 'sub_dem_4', 'payment_failed', 'subscription_charge', 39900, 'USD', now(), now());
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[4], 'role', 'authenticated')::text, true);
  r := public.request_my_number();
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = jb[4] and status = 'pending';
  select * into j from public.provisioning_jobs where id = jb[4];
  if r ->> 'status' is distinct from 'working' or j.status is distinct from 'held' or j.last_error is distinct from 'needs_approval: payment_failed' then
    raise exception 'FAIL payment hold after a request: % %', j.status, j.last_error; end if; c := c + 1;

  -- ---------------------------------------------------------------- 5. the kill switch: off = bought at sign-up, as before
  update private.settings set number_on_demand = false where id = 1;
  k := (select count(*) from net._calls);
  r := public.billing_upsert_subscription('paddle', 'sub_dem_5', 'trialing', 'FR_STARTER', u[5], 'ctm_d5', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  jb := jb || (select x.id from public.provisioning_jobs x where x.tenant_id = tn[5] and x.kind = 'number');
  if (select status from public.provisioning_jobs where id = jb[5]) is distinct from 'pending'
     or (select count(*) from net._calls where body ->> 'job_id' = jb[5]::text) <> 1 then raise exception 'FAIL switch off: not bought at sign-up'; end if;
  -- flipping the switch does not buy the numbers already waiting for their customer (no mass purchase), even on a new event
  r := public.billing_upsert_subscription('paddle', 'sub_dem_2', 'trialing', 'FR_STARTER', null, 'ctm_d2', now() + interval '7 days');
  update public.provisioning_jobs set status = 'deferred' where id = jb[2];   -- (customer 2 had asked; put it back for this check)
  r := public.billing_upsert_subscription('paddle', 'sub_dem_2', 'active', 'FR_STARTER', null, 'ctm_d2', null, now(), now() + interval '1 month');
  if (select status from public.provisioning_jobs where id = jb[2]) is distinct from 'deferred' then raise exception 'FAIL switch flip bought a waiting number'; end if;
  update private.settings set number_on_demand = true where id = 1;
  -- switched on again: the pending job of customer 5 is not downgraded by a later event
  r := public.billing_upsert_subscription('paddle', 'sub_dem_5', 'active', 'FR_STARTER', null, 'ctm_d5', null, now(), now() + interval '1 month');
  if (select status from public.provisioning_jobs where id = jb[5]) is distinct from 'pending' then raise exception 'FAIL pending downgraded'; end if;
  c := c + 1;

  -- ---------------------------------------------------------------- 6. the admin: "Retry" buys a deferred number now; duplicates
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  perform public.admin_retry_provisioning(cl[2], 'number');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if (select status from public.provisioning_jobs where id = jb[2]) is distinct from 'pending'
     or (select count(*) from net._calls where body ->> 'job_id' = jb[2]::text) <> 2 then raise exception 'FAIL admin retry of a deferred number'; end if;
  -- a second free trial for the same business phone is still held at sign-up (the owner decides), and a request does not buy it
  update public.profiles set phone = '(713) 555-0211' where id = u[6];   -- = customer 1's business phone
  r := public.billing_upsert_subscription('paddle', 'sub_dem_6', 'trialing', 'FR_STARTER', u[6], 'ctm_d6', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  jb := jb || (select x.id from public.provisioning_jobs x where x.tenant_id = tn[6] and x.kind = 'number');
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[6], 'role', 'authenticated')::text, true);
  r2 := public.request_my_number();
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if (r ->> 'trial_duplicate')::boolean is not true or (select status from public.provisioning_jobs where id = jb[6]) is distinct from 'held'
     or r2 ->> 'status' is distinct from 'delayed' then raise exception 'FAIL duplicate trial % %', r, r2; end if; c := c + 1;

  -- ---------------------------------------------------------------- 7. no number: cancellation, trial end, release sync
  r := public.billing_upsert_subscription('paddle', 'sub_dem_7', 'trialing', 'FR_STARTER', u[7], 'ctm_d7', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  jb := jb || (select x.id from public.provisioning_jobs x where x.tenant_id = tn[7] and x.kind = 'number');
  update public.subscriptions set trial_ends_at = now() - interval '40 days', status = 'trialing' where client_id = cl[7];
  perform private.number_release_sync(cl[7]);
  perform private.billing_sync();
  r := public.billing_upsert_subscription('paddle', 'sub_dem_7', 'canceled', 'FR_STARTER', null, 'ctm_d7', null, null, null, null, null, null, now());
  perform private.number_release_sync(cl[7]);
  if exists (select 1 from public.number_releases where client_id = cl[7]) then raise exception 'FAIL a release for a number that does not exist'; end if;
  if exists (select 1 from private.email_outbox o where o.entity_id = cl[7] and o.template in ('admin_provisioning_alert', 'number_release_warning'))
     or exists (select 1 from public.events where entity_id in (cl[7], tn[7]) and type like '%error%') then
    raise exception 'FAIL an error for a client without a number'; end if;
  -- a cancelled plan cannot ask for a number
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', u[7], 'role', 'authenticated')::text, true);
  r := public.request_my_number();
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if r ->> 'status' is distinct from 'deferred' or (select status from public.provisioning_jobs where id = jb[7]) is distinct from 'deferred'
     or exists (select 1 from net._calls where body ->> 'job_id' = jb[7]::text) then raise exception 'FAIL a cancelled plan bought a number %', r; end if;
  c := c + 1;

  -- ---------------------------------------------------------------- 8. a number before: bought at once (restart / forwarding done)
  -- customer 8: had a number, released after the plan ended; the restart buys a new one right away (forwarding was set up before)
  r := public.billing_upsert_subscription('paddle', 'sub_dem_8', 'trialing', 'FR_STARTER', u[8], 'ctm_d8', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  update public.tenants set twilio_number = '+17135550298' where id = tn[8];
  delete from public.provisioning_jobs where tenant_id = tn[8] and kind = 'number';
  insert into public.number_releases (tenant_id, client_id, number, reason, status, service_ended_at, warn_at, release_at)
  values (tn[8], cl[8], '+17135550298', 'canceled', 'scheduled', now() - interval '31 days', now() - interval '8 days', now() - interval '1 day');
  update public.number_releases set status = 'released', released_at = now() where tenant_id = tn[8];
  if (select twilio_number from public.tenants where id = tn[8]) is not null then raise exception 'FAIL release setup'; end if;
  r := public.billing_upsert_subscription('paddle', 'sub_dem_8', 'active', 'FR_STARTER', null, 'ctm_d8', null, now(), now() + interval '1 month');
  if (select status from public.provisioning_jobs where tenant_id = tn[8] and kind = 'number') is distinct from 'pending' then
    raise exception 'FAIL a restart after a release waits for a request'; end if;
  -- customer 9: forwarding already done (e.g. "Retry: setup" after the job was removed): bought at once
  r := public.billing_upsert_subscription('paddle', 'sub_dem_9', 'trialing', 'FR_STARTER', u[9], 'ctm_d9', now() + interval '7 days');
  cl := cl || (r ->> 'client_id')::uuid; tn := tn || (r ->> 'tenant_id')::uuid;
  delete from public.provisioning_jobs where tenant_id = tn[9] and kind = 'number';
  update public.onboarding_items set status = 'done' where client_id = cl[9] and key = 'forward_calls';
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  perform public.admin_retry_provisioning(cl[9], 'setup');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  if (select status from public.provisioning_jobs where tenant_id = tn[9] and kind = 'number') is distinct from 'pending' then
    raise exception 'FAIL forwarding done but the number waits'; end if;
  c := c + 1;

  raise exception 'NUMBER_ON_DEMAND_TESTS_PASSED (% checks)', c;
end $$;
