// Sample render contexts for every A8 template: used by the tests and by the preview script. The quote rows come
// from the real A6 engine (replayed Claude output of fixtures/hvac_basic.json + the price book), not typed by hand.
import { replayModel } from "../claude.ts";
import { BRAND } from "../config.ts";
import { acceptQuote, draftQuote, sendQuote } from "../quote_engine.ts";
import { MemoryStore, type QuoteRow } from "../store.ts";
import { seed } from "../test_util.ts";
import { type EmailCtx, T_ACCEPTED, T_ADMIN_ACCEPTED } from "./templates.ts";

export interface Sample { ctx: EmailCtx; payload?: Record<string, unknown> }

export async function sampleQuote(opts: { payLink?: boolean; accepted?: boolean } = {}): Promise<QuoteRow> {
  const store = new MemoryStore();
  const { qid } = seed(store, "hvac_basic");
  const d = await draftQuote(qid, { store, model: replayModel(), replayKey: "hvac_basic" });
  const s = await sendQuote({ quote_id: d.id, pay_method: "paypal_link", pay_link: opts.payLink ? "https://www.paypal.com/invoice/p/#SAMPLE" : null }, store);
  if (opts.accepted) {
    await acceptQuote({ token: s.public_token, name: "Dani Levin", agree: true, agreement_version: s.agreement_version ?? BRAND.agreement_version,
      ip: "203.0.113.5", ua: "test" }, store);
  }
  return (await store.quoteById(s.id))!;
}

export async function samples(): Promise<Record<string, Sample>> {
  const profile = { full_name: "Dani Levin", company: "Cool Breeze HVAC", email: "dani@example.com", phone: "+17135550100", city: "Houston", state: "TX" };
  const sent = await sampleQuote();
  const draft: QuoteRow = { ...sent, status: "draft", sent_at: null, valid_until: null };
  const accepted = await sampleQuote({ payLink: true, accepted: true });
  const client = { id: "6f1c2a0e-1b7d-4d55-9a51-3c2b9a0e7d11", status: "onboarding", products: ["RCP"], monthly_cents: sent.monthly_cents,
    business_name: "Cool Breeze HVAC", go_live_at: null, next_bill_on: null };
  const planClient = { ...client, billing_mode: "subscription", monthly_cents: null };
  const left = ["Connect your calendar", "Text messaging registration", "Forward your missed calls"];
  const onboarding = { total: 8, done: 5, left: 3, left_titles: left };
  // a deposit paid through PayPal checkout (pay_record_capture), amounts from the replayed quote
  const paid = { id: "9b2f6c1e-3d4a-4b5c-8d6e-7f8091a2b3c4", kind: "deposit", amount_cents: accepted.deposit_cents ?? 0, method: "paypal_checkout",
    status: "paid", provider: "paypal", provider_capture_id: "3C679366HH908993F", paid_at: "2026-10-12T15:00:00Z" };
  const ppAmount = `${((accepted.deposit_cents ?? 0) / 100).toFixed(2)} USD`;
  return {
    lead_capture: { ctx: { to: "dani@example.com", lead: { niche: "home_services", source_page: "/home-services/" } } },
    q_received: { ctx: { to: profile.email, profile, questionnaire: { id: sent.questionnaire_id!, offer: "RCP", niche: "home_services", status: "submitted" } } },
    web_deposit_ack: { ctx: { to: profile.email, profile, questionnaire: { id: sent.questionnaire_id!, offer: "WEB", niche: "home_services", status: "submitted" } } },
    web_deposit_link_requested: { ctx: { to: "owner@example.com", profile, questionnaire: { id: sent.questionnaire_id!, offer: "WEB", niche: "home_services",
      status: "submitted", summary: [{ q: "Do you have a domain?", a: "Yes, coolbreezehvac.example" }, { q: "Pages", a: "Home, Services, About, Reviews, Contact" }, { q: "Spanish", a: "" }] } } },
    request_cancelled: { ctx: { to: profile.email, profile, request: { id: "r2", title: "Change the greeting", status: "cancelled", admin_reply: null } } },
    admin_request_cancelled: { ctx: { to: "owner@example.com", profile, request: { id: "r2", title: "Change the greeting", status: "cancelled", admin_reply: null } } },
    admin_new_quote: { ctx: { to: "owner@example.com", profile, quote: draft, offer: "RCP", niche: "home_services",
      review: { risk_flags: ["Asks for after-hours emergency dispatch: confirm on-call number"], manual_reasons: [], questions: [] } } },
    quote_sent: { ctx: { to: profile.email, profile, quote: sent, offer: "RCP" } },
    quote_reminder: { ctx: { to: profile.email, profile, quote: sent } },
    quote_expiring: { ctx: { to: profile.email, profile, quote: sent } },
    [T_ACCEPTED]: { ctx: { to: profile.email, profile, quote: accepted } },
    [T_ADMIN_ACCEPTED]: { ctx: { to: "owner@example.com", profile, quote: accepted } },
    deposit_received: { ctx: { to: profile.email, profile, client, onboarding: { total: 8, done: 0, left: 8, left_titles: ["Business hours & time zone", "Services & FAQ", "Who gets lead alerts", "Connect your calendar", "Forward your missed calls"] } } },
    onboarding_nudge: { ctx: { to: profile.email, profile, client, onboarding: { ...onboarding, left: 2, left_titles: left.slice(0, 2) } } },
    need_help: { ctx: { to: "owner@example.com", profile, client, item: { id: "a1", key: "calendar", title: "Connect your calendar", status: "need_help",
      message: "We use Jobber for scheduling, not Google Calendar. Which one should I connect?" } } },
    ready_to_test: { ctx: { to: profile.email, profile, client: { ...client, status: "testing" }, tenant_number: "+17135550142" } },
    final_payment_due: { ctx: { to: profile.email, profile, client: { ...client, status: "testing" },
      final_cents: (sent.setup_cents ?? 0) - (sent.deposit_cents ?? 0) } },
    went_live: { ctx: { to: profile.email, profile, client: { ...client, status: "live" }, tenant_number: "+17135550142" } },
    request_update: { ctx: { to: profile.email, profile, client: { ...client, status: "live" },
      request: { id: "r1", title: "Add a question about filter size", status: "waiting_on_you", admin_reply: "Happy to. Which filter sizes do you stock? Reply with the list and we'll add it." } } },
    monthly_invoice: { ctx: { to: profile.email, profile, client: { ...client, status: "live" } }, payload: { month: "2026-11" } },
    payment_receipt: { ctx: { to: profile.email, profile, client, payment: paid, pay_method: "paypal_checkout" }, payload: { funding: "Visa ending in 4242" } },
    admin_payment_received: { ctx: { to: "owner@example.com", profile, client, quote: { ...accepted, pay_method: "paypal_checkout", pay_link: null },
      payment: { ...paid, payer_email: "dani.payer@example.com" }, pay_method: "paypal_checkout" }, payload: { source: "capture" } },
    admin_paypal_alert: { ctx: { to: "owner@example.com", profile, client, payment: paid }, payload: { kind: "dispute", ref: "PP-D-27803",
      reason: "MERCHANDISE_OR_SERVICE_NOT_RECEIVED", paypal_amount: ppAmount, capture_id: paid.provider_capture_id, response_due: "2026-10-22T23:59:59Z" } },
    trial_ending: { ctx: { to: profile.email, profile, client: planClient, subscription: { plan_code: "FR_PRO", status: "trialing", trial_ends_at: "2026-12-09T15:00:00Z" } } },
    subscription_message_mode: { ctx: { to: profile.email, profile, client: { ...planClient, status: "paused" }, tenant_number: "+17135550142",
      subscription: { plan_code: "FR_STARTER", status: "canceled", service: "message_only", service_reason: "canceled", reason: "canceled" } } },
    subscription_restored: { ctx: { to: profile.email, profile, client: { ...planClient, status: "live" }, tenant_number: "+17135550142",
      subscription: { plan_code: "FR_STARTER", status: "active", service: "full" } } },
    admin_provisioning_alert: { ctx: { to: "owner@example.com", profile, client: planClient, subscription: { plan_code: "FR_STARTER", status: "trialing" } },
      payload: { step: "duplicate_trial", error: "This business phone already had a free trial" } },
    admin_paddle_blocked: { ctx: { profile }, payload: { reason: "trial_without_trial_checkout", subscription: "sub_01hv8x29kz0t586xy6zn1a62ny",
      checkout_plan: "FR_PRO", checkout_trial: false, detail: "subscription.created price pri_x (FR_PRO trial); checkout FR_PRO paid" } },
    admin_billing_request: { ctx: { to: "owner@example.com", profile, client: planClient, subscription: { plan_code: "FR_STARTER", status: "active" } },
      payload: { what: "plan_change", to: "FR_PRO", start_now: false } },
    trial_welcome: { ctx: { to: profile.email, profile, client: planClient, subscription: { id: "0d9e8f7a-6b5c-4d3e-8f1a-2b3c4d5e6f70", plan_code: "FR_PRO",
      status: "trialing", provider: "paddle", trial_ends_at: "2026-12-10T15:00:00Z", current_period_end: null } } },
    plan_welcome: { ctx: { to: profile.email, profile, client: planClient, subscription: { id: "0d9e8f7a-6b5c-4d3e-8f1a-2b3c4d5e6f71", plan_code: "FR_PRO",
      status: "active", provider: "paddle", current_period_start: "2026-11-26T15:00:00Z", current_period_end: "2026-12-26T15:00:00Z" } } },
    admin_new_subscription: { ctx: { to: "owner@example.com", profile, client: planClient, subscription: { id: "0d9e8f7a-6b5c-4d3e-8f1a-2b3c4d5e6f70",
      plan_code: "FR_PRO", status: "trialing", provider: "paddle", trial_ends_at: "2026-12-10T15:00:00Z", business_phone: "+17135550100",
      trial_duplicate: false, returning: false } } },
    admin_subscription_canceled: { ctx: { to: "owner@example.com", profile, client: planClient, subscription: { id: "0d9e8f7a-6b5c-4d3e-8f1a-2b3c4d5e6f70",
      plan_code: "FR_PRO", status: "trialing", provider: "paddle", trial_ends_at: "2026-12-10T15:00:00Z", cancel_at_period_end: true,
      business_phone: "+17135550100" } }, payload: { kind: "scheduled", from: "trialing" } },
    subscription_canceled: { ctx: { to: profile.email, profile, client: { ...planClient, status: "live" }, tenant_number: "+17135550142",
      subscription: { id: "0d9e8f7a-6b5c-4d3e-8f1a-2b3c4d5e6f71", plan_code: "FR_PRO", status: "active", provider: "paddle",
        current_period_end: "2026-12-26T15:00:00Z", cancel_at_period_end: true, refunded: false, refund_cents: null,
        number_kept_until: "2027-01-25T15:00:00Z" } }, payload: { kind: "scheduled", from: "active" } },
    plan_yearly_reminder: { ctx: { to: profile.email, profile, client: { ...planClient, status: "live" }, subscription: {
      id: "0d9e8f7a-6b5c-4d3e-8f1a-2b3c4d5e6f71", plan_code: "FR_PRO", status: "active", provider: "paddle",
      current_period_end: "2027-12-10T15:00:00Z", cancel_at_period_end: false } }, payload: { year: 1 } },
    forwarding_steps: { ctx: { to: profile.email, profile, client: planClient, tenant_number: "+17135550142",
      forwarding: { carrier: "verizon", mode: "missed", business_phone: "+17135550100", state: "not_connected" } } },
    forwarding_reminder: { ctx: { to: profile.email, profile, client: planClient, tenant_number: "+17135550142",
      forwarding: { carrier: "tmobile", mode: "missed", business_phone: "+17135550100", state: "not_connected" } } },
    forwarding_quiet: { ctx: { to: profile.email, profile, client: { ...planClient, status: "live" }, tenant_number: "+17135550142",
      forwarding: { carrier: "verizon", mode: "missed", business_phone: "+17135550100", state: "connected", reason: "quiet", since: "2026-12-01T17:00:00Z" } } },
    admin_upwork_requested:{ ctx: { to: "owner@example.com", profile, quote: { ...accepted, pay_method: "upwork", pay_link: null } } },
  };
}
