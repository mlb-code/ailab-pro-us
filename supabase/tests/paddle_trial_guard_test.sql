-- Paddle: a new subscription that did not match its checkout is not provisioned and the admin is told
-- (20261206100200_us_paddle_trial_guard.sql): billing_paddle_blocked logs an admin-only event and queues ONE admin e-mail per
-- subscription and reason, whose context needs no client; service role only; the template list keeps every earlier template.
-- One DO block; ALWAYS ends with an error so it rolls back. Success = message starts with PADDLE_TRIAL_GUARD_TESTS_PASSED.
-- Offline: deno run -A --node-modules-dir=none supabase/tests/offline/paddle_trial_guard_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); r jsonb; v_ref text; n int; c int := 0; oid bigint; ctx jsonb;
  consent constant text := 'I agree to the Terms of Service and the Privacy Policy.';
  svc constant text := 'service_role';
  sid constant text := 'sub_01guardguardguardguardguard';
begin
  insert into auth.users (id, email) values (ua, 'pg-a@example.com');
  update public.profiles set company = 'Guard HVAC' where id = ua;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  r := public.billing_checkout_start('FR_PRO', '7135550170', '2.0', consent, false);
  v_ref := r ->> 'ref';
  -- a signed-in client cannot raise the alert
  begin perform public.billing_paddle_blocked(sid, v_ref, 'trial_without_trial_checkout', 'x'); raise exception 'FAIL a client called billing_paddle_blocked';
  exception when insufficient_privilege then null; end; c := c + 1;

  perform set_config('role', 'service_role', true); perform set_config('request.jwt.claims', json_build_object('role', svc)::text, true);
  begin perform public.billing_paddle_blocked('not-a-sub', v_ref, 'trial_without_trial_checkout', 'x'); raise exception 'FAIL bad id accepted';
  exception when sqlstate 'P0001' then if sqlerrm <> 'bad_subscription_id' then raise; end if; end; c := c + 1;
  begin perform public.billing_paddle_blocked(sid, v_ref, 'Drop table', 'x'); raise exception 'FAIL bad reason accepted';
  exception when sqlstate 'P0001' then if sqlerrm <> 'bad_reason' then raise; end if; end; c := c + 1;
  perform public.billing_paddle_blocked(sid, v_ref, 'trial_without_trial_checkout', 'subscription.created price pri_x (FR_PRO trial)');
  perform public.billing_paddle_blocked(sid, v_ref, 'trial_without_trial_checkout', 'subscription.updated again');
  perform public.billing_paddle_blocked(sid, null, 'legacy_price', 'no ref');
  perform set_config('role', 'postgres', true); perform set_config('request.jwt.claims', '', true);

  select count(*) into n from private.email_outbox o where o.template = 'admin_paddle_blocked' and o.payload ->> 'subscription' = sid;
  if n <> 2 then raise exception 'FAIL one admin mail per subscription and reason (got %)', n; end if; c := c + 1;
  select o.id into oid from private.email_outbox o where o.template = 'admin_paddle_blocked' and o.payload ->> 'reason' = 'trial_without_trial_checkout';
  if (select o.payload ->> 'checkout_plan' from private.email_outbox o where o.id = oid) <> 'FR_PRO'
     or (select (o.payload ->> 'checkout_trial')::boolean from private.email_outbox o where o.id = oid) is distinct from false
     or (select o.user_id from private.email_outbox o where o.id = oid) <> ua then
    raise exception 'FAIL mail payload'; end if; c := c + 1;
  ctx := private.email_context(oid);
  if ctx ? 'skip' or ctx #>> '{profile,email}' <> 'pg-a@example.com' then raise exception 'FAIL context without a client %', ctx; end if; c := c + 1;
  select count(*) into n from public.events e where e.type = 'paddle_blocked' and not e.client_visible and e.payload ->> 'subscription' = sid;
  if n <> 3 then raise exception 'FAIL admin events (got %)', n; end if; c := c + 1;
  -- nothing was provisioned by the alert itself
  if exists (select 1 from public.subscriptions s where s.provider_subscription_id = sid) or exists (select 1 from public.clients cl where cl.user_id = ua) then
    raise exception 'FAIL the alert created a subscription or a client'; end if; c := c + 1;
  -- the template list keeps the earlier templates
  if not ('admin_paddle_blocked' = any (private.email_templates()) and 'trial_welcome' = any (private.email_templates())
          and 'forwarding_reminder' = any (private.email_templates()) and 'admin_provisioning_alert' = any (private.email_templates())) then
    raise exception 'FAIL template list %', private.email_templates(); end if; c := c + 1;
  -- the forwarding mails still get their own context (the wrapper chain is intact)
  if (select prosrc from pg_catalog.pg_proc where proname = 'email_context' and pronamespace = 'private'::regnamespace)
       not like '%return private.email_context_before_forwarding(p_id);%' then raise exception 'FAIL email_context chain'; end if; c := c + 1;

  raise exception 'PADDLE_TRIAL_GUARD_TESTS_PASSED (% checks)', c;
end $$;
