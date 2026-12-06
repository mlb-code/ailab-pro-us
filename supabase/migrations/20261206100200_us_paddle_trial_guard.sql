-- Paddle: a new subscription that did not come through an eligible checkout is NOT provisioned (security review 2026-12-06).
-- The browser chooses the Paddle price; the webhook (supabase/functions/_shared/paddle_billing.ts) now refuses to create a
-- subscription row (so no client card, tenant, phone number or service) for a subscription we have not stored yet when:
--   * its price is a legacy price (older prices, e.g. the 14-day trial: never sold again; renewals and updates of
--     subscriptions already stored on them keep working),
--   * it is trialing but its checkout ref was not a trial checkout (one free trial per business is decided at checkout),
--   * its plan or its kind (trial / paid price) differs from the checkout ref, or
--   * its checkout ref was already used by another subscription.
-- Nothing is cancelled automatically. The admin is told through the e-mail outbox (template admin_paddle_blocked, once per
-- subscription and reason) and an admin-only event 'paddle_blocked'; the Paddle subscription is reviewed by hand.
--   public.billing_paddle_blocked(subscription, ref, reason, detail)    service role only (the paddle-webhook function)
-- email_templates is wrapped (+ admin_paddle_blocked). email_context needs no change: a template outside its client lists
-- gets the person's profile from the outbox row's user (no client card exists for a subscription that was not set up).
-- Roll back: drop the RPC, restore email_templates from email_templates_before_paddle_guard.
set check_function_bodies = off;

do $$
begin
  if to_regprocedure('private.email_templates_before_paddle_guard()') is null then
    alter function private.email_templates() rename to email_templates_before_paddle_guard;
  end if;
end $$;
create or replace function private.email_templates() returns text[]
language sql immutable set search_path = '' as $$
  select private.email_templates_before_paddle_guard() || array['admin_paddle_blocked']
$$;


create or replace function public.billing_paddle_blocked(p_subscription_id text, p_ref text, p_reason text, p_detail text)
returns boolean
language plpgsql security definer set search_path = '' as $$
declare c public.billing_checkouts; v_reason text := left(coalesce(p_reason, ''), 60);
begin
  perform private.require_service();
  if p_subscription_id is null or p_subscription_id !~ '^sub_[A-Za-z0-9]{6,60}$' then raise exception 'bad_subscription_id' using errcode = 'P0001'; end if;
  if v_reason !~ '^[a-z_]{3,60}$' then raise exception 'bad_reason' using errcode = 'P0001'; end if;
  if p_ref is not null then select * into c from public.billing_checkouts x where x.ref = p_ref; end if;
  perform private.log_event('billing', null, c.user_id, 'paddle_blocked',
    jsonb_build_object('reason', v_reason, 'subscription', p_subscription_id, 'checkout_plan', c.plan_code, 'checkout_trial', c.trial,
                       'detail', left(coalesce(p_detail, ''), 300)), false);
  perform private.enqueue_email_safe('admin_paddle_blocked', 'admin_paddle_blocked:' || p_subscription_id || ':' || v_reason,
    'client', null, c.user_id, jsonb_build_object('reason', v_reason, 'subscription', p_subscription_id,
      'checkout_plan', c.plan_code, 'checkout_trial', c.trial, 'detail', left(coalesce(p_detail, ''), 300)));
  return true;
end $$;

revoke all on function private.email_templates(), private.email_templates_before_paddle_guard() from public, anon, authenticated;
grant execute on function private.email_templates(), private.email_templates_before_paddle_guard() to service_role;
revoke all on function public.billing_paddle_blocked(text, text, text, text) from public, anon, authenticated;
grant execute on function public.billing_paddle_blocked(text, text, text, text) to service_role;
