-- The receptionist-number kick (20261204100400_us_provisioning_kick.sql). One DO block; ALWAYS ends with an error so it rolls back.
-- Success = message starts with PROVISIONING_KICK_TESTS_PASSED. Offline: deno run -A --node-modules-dir=none supabase/tests/offline/provisioning_kick_run.ts
-- (the runner adds tiny pg_net / Vault stand-ins: net._calls records every request).
do $$
declare
  ua uuid := gen_random_uuid(); ub uuid := gen_random_uuid(); uc uuid := gen_random_uuid(); ud uuid := gen_random_uuid();
  ad uuid := gen_random_uuid();
  r jsonb; ca uuid; ta uuid; j public.provisioning_jobs; n int; c int := 0; k record;
begin
  insert into vault.decrypted_secrets (name, decrypted_secret)
  values ('ailab_us_project_url', 'https://ref.supabase.co/'), ('ailab_us_service_role_key', 'sb_secret_test')
  on conflict (name) do update set decrypted_secret = excluded.decrypted_secret;
  insert into auth.users (id, email) values (ua, 'kick-a@example.com'), (ub, 'kick-b@example.com'), (uc, 'kick-c@example.com'),
    (ud, 'kick-d@example.com'), (ad, 'kick-admin@example.com');
  update public.profiles set company = 'Kick HVAC', phone = '(713) 555-0170' where id = ua;
  update public.profiles set company = 'Kick Two', phone = '(312) 555-0171' where id = ub;
  update public.profiles set company = 'Kick Copy', phone = '713-555-0170' where id = uc;   -- same business phone as A
  update public.profiles set company = 'Kick Four', phone = '(415) 555-0172' where id = ud;
  update public.profiles set is_admin = true where id = ad;
  delete from net._calls;

  -- ---------------------------------------------------------------- sign-up (Paddle webhook) + the request: one kick, the job id only
  r := public.billing_upsert_subscription('paddle', 'sub_kick_a', 'trialing', 'FR_STARTER', ua, 'ctm_a', now() + interval '14 days');
  ca := (r ->> 'client_id')::uuid; ta := (r ->> 'tenant_id')::uuid;
  -- the number is bought when the customer opens call forwarding (20261204100700_us_number_on_demand.sql): the request
  perform private.request_number(ca, 'portal');
  select * into j from public.provisioning_jobs where tenant_id = ta and kind = 'number';
  if j.status is distinct from 'pending' then raise exception 'FAIL number job %', j.status; end if;
  select count(*) into n from net._calls; if n <> 1 then raise exception 'FAIL kicks after sign-up: %', n; end if;
  select * into k from net._calls order by id desc limit 1;
  if k.url is distinct from 'https://ref.supabase.co/functions/v1/events-dispatch' or k.body is distinct from jsonb_build_object('task', 'provision', 'job_id', j.id)
     or k.headers ->> 'Authorization' is distinct from 'Bearer sb_secret_test' then
    raise exception 'FAIL kick request %', to_jsonb(k); end if; c := c + 1;
  -- Paddle sends more events for the same subscription: the job is pending already, no second kick
  r := public.billing_upsert_subscription('paddle', 'sub_kick_a', 'active', 'FR_STARTER', null, 'ctm_a', null, now(), now() + interval '1 month');
  select count(*) into n from net._calls; if n <> 1 then raise exception 'FAIL a second event kicked again: %', n; end if; c := c + 1;

  -- ---------------------------------------------------------------- what the runtime writes never kicks
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = j.id;                       -- its claim
  update public.provisioning_jobs set status = 'pending', next_attempt_at = now() + interval '5 minutes',
                                      last_error = 'twilio 500' where id = j.id;                                -- its own retry
  select count(*) into n from net._calls; if n <> 1 then raise exception 'FAIL kicked during the runtime backoff: %', n; end if; c := c + 1;
  update public.provisioning_jobs set status = 'failed', attempts = 3 where id = j.id;
  select count(*) into n from net._calls; if n <> 1 then raise exception 'FAIL kicked on failed: %', n; end if; c := c + 1;

  -- ---------------------------------------------------------------- "Retry" in the admin: due again -> one kick
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  perform public.admin_retry_provisioning(ca, 'number');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select count(*) into n from net._calls where body ->> 'job_id' = j.id::text;
  if n <> 2 then raise exception 'FAIL admin retry kick: %', n; end if; c := c + 1;
  update public.provisioning_jobs set status = 'running', attempts = 1 where id = j.id;
  update public.tenants set twilio_number = '+17135550199' where id = ta;
  update public.provisioning_jobs set status = 'done' where id = j.id;
  -- the go-live check job is not kicked (only the number)
  insert into public.provisioning_jobs (tenant_id, client_id, kind, status) values (ta, ca, 'golive_sim', 'pending')
  on conflict (tenant_id, kind) do update set status = 'pending';
  select count(*) into n from net._calls; if n <> 2 then raise exception 'FAIL done / golive_sim kicked: %', n; end if; c := c + 1;

  -- ---------------------------------------------------------------- a duplicate trial: held (Meir decides), no kick
  r := public.billing_upsert_subscription('paddle', 'sub_kick_c', 'trialing', 'FR_STARTER', uc, 'ctm_c', now() + interval '14 days');
  if (r ->> 'trial_duplicate')::boolean is not true then raise exception 'FAIL duplicate trial not flagged %', r; end if;
  if (select status from public.provisioning_jobs where tenant_id = (r ->> 'tenant_id')::uuid and kind = 'number') is distinct from 'held' then
    raise exception 'FAIL duplicate trial job not held'; end if;
  select count(*) into n from net._calls; if n <> 2 then raise exception 'FAIL a held job kicked: %', n; end if; c := c + 1;
  -- Meir lets it run (admin "Run setup again"): held -> pending -> one kick
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ad, 'role', 'authenticated')::text, true);
  perform public.admin_retry_provisioning((r ->> 'client_id')::uuid, 'setup');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);
  select count(*) into n from net._calls; if n <> 3 then raise exception 'FAIL no kick after releasing a held job: %', n; end if; c := c + 1;

  -- ---------------------------------------------------------------- the kick is never in the way of a sign-up
  -- pg_net failing: the subscription, the tenant and the pending job are still written (the cron tick buys the number)
  create or replace function net.http_post(url text, body jsonb default '{}'::jsonb, params jsonb default '{}'::jsonb,
    headers jsonb default '{}'::jsonb, timeout_milliseconds int default 5000) returns bigint language plpgsql as $f$
  begin raise exception 'pg_net down'; end $f$;
  r := public.billing_upsert_subscription('paddle', 'sub_kick_d', 'trialing', 'FR_STARTER', ud, 'ctm_d', now() + interval '14 days');
  perform private.request_number((r ->> 'client_id')::uuid, 'portal');
  if r ->> 'tenant_id' is null or (select status from public.provisioning_jobs where tenant_id = (r ->> 'tenant_id')::uuid and kind = 'number') is distinct from 'pending' then
    raise exception 'FAIL sign-up with pg_net down %', r; end if; c := c + 1;
  -- no Vault secrets (a fresh project): the sign-up works, nothing is sent
  delete from vault.decrypted_secrets;
  create or replace function net.http_post(url text, body jsonb default '{}'::jsonb, params jsonb default '{}'::jsonb,
    headers jsonb default '{}'::jsonb, timeout_milliseconds int default 5000) returns bigint language sql as $f$
    insert into net._calls (url, body, headers, timeout_ms) values (url, body, headers, timeout_milliseconds) returning id $f$;
  r := public.billing_upsert_subscription('paddle', 'sub_kick_b', 'trialing', 'FR_STARTER', ub, 'ctm_b', now() + interval '14 days');
  perform private.request_number((r ->> 'client_id')::uuid, 'portal');
  if (select status from public.provisioning_jobs where tenant_id = (r ->> 'tenant_id')::uuid and kind = 'number') is distinct from 'pending' then
    raise exception 'FAIL sign-up without Vault'; end if;
  select count(*) into n from net._calls; if n <> 3 then raise exception 'FAIL kicked without Vault secrets: %', n; end if; c := c + 1;

  raise exception 'PROVISIONING_KICK_TESTS_PASSED (% checks)', c;
end $$;
