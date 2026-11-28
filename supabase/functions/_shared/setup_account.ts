// What the setup assistant may WRITE about the kind of business, in ONE place (2026-11-28).
// Today the tenant config has two account types (business.niche home_services | real_estate, runtime/app/tenant_schema.json)
// and the setup steps cannot write business.trade, profession call rules or where appointments happen (private.onboarding_patch
// has no key for them). A third, "general" account type is being built on branch feat/general-account-type and its field
// names are not final. So, until it lands (SUPPORT_TODAY):
//   - every account stays on its sign-up niche and the assistant writes nothing extra (faqExtra = {});
//   - a playbook that needs the general account type (gap general_niche on a home-services account) runs "messages only":
//     the calendar step is preset to "No calendar: take messages only" and "Book the next open slot" is not offered after
//     hours, because the receptionist would otherwise ask a salon's caller for a home address; the customer is told so in one
//     plain sentence (MESSAGES_ONLY_NOTICE);
//   - "no urgent words" is a valid answer where the playbook makes urgent words optional: tenant_schema Emergency.keywords has
//     no minItems and onboarding_patch accepts [] (the forms still ask for one word: portal-b.js collect()).
// When the general account type is merged, set SUPPORT_TODAY = SUPPORT_GENERAL (the names that branch finished with on
// 2026-11-28: faq step keys niche / trade / call_rules, business.niche "general", guard.rules values below) and follow the
// list in the comment at the end of this file. location_mode is not written: the playbooks do not say where appointments
// happen, and the general account's default "auto" asks for an address only when a service area is set.
// deno-lint-ignore-file no-explicit-any
import type { Niche } from "./setup_rules.ts";

export interface AccountSupport {
  /** business.niche value for a business that is neither a trade nor real estate; null = not accepted yet */
  general_niche: string | null;
  /** faq step data key that sets business.niche (null = the niche cannot be changed from setup) */
  niche_key: string | null;
  /** faq step data key that sets business.trade (null = not writable from setup) */
  trade_key: string | null;
  /** faq step data key that sets the profession call rules (guard.rules in the draft); null = not writable */
  call_rules_key: string | null;
  /** an empty urgent-word list is accepted by the tenant schema and onboarding_patch */
  empty_urgency: boolean;
}
export const SUPPORT_TODAY: AccountSupport = { general_niche: null, niche_key: null, trade_key: null, call_rules_key: null, empty_urgency: true };
/** What feat/general-account-type accepts (final names, 2026-11-28); used by the tests until that branch is merged. */
export const SUPPORT_GENERAL: AccountSupport = { general_niche: "general", niche_key: "niche", trade_key: "trade", call_rules_key: "call_rules", empty_urgency: true };
/** Profession call rules per playbook (guard.rules values: fair_housing, lending, insurance, tax_financial); written only when call_rules_key is set. */
export const CALL_RULES: Record<string, string[]> = {
  insurance_agent: ["insurance"], mortgage_broker: ["lending"], accountant_bookkeeper: ["tax_financial"], property_manager: ["fair_housing"],
};
export const MESSAGES_ONLY_NOTICE = "One thing to know: our receptionist is built for home-service trades today, so for a business like yours it will take messages instead of booking appointments.";
export const MESSAGES_ONLY_CARD_NOTE = "For a business like yours the receptionist takes messages for now. Booking comes once it supports your kind of business.";

export interface AccountPlan {
  /** the receptionist may book (calendar step offered, "Book the next open slot" offered) */
  booking: boolean;
  /** the one sentence the customer hears when booking is not offered (null = nothing to say) */
  notice: string | null;
  /** extra keys written with the faq step (business.trade, niche, call rules); {} today */
  faqExtra: Record<string, unknown>;
  /** "no urgent words" is a valid answer for this playbook */
  emptyUrgency: boolean;
}
/** The plan for a conversation's playbook on an account of this niche (null playbook = today's behaviour, nothing changes). */
export function accountPlan(pb: any | null, niche: Niche, support: AccountSupport = SUPPORT_TODAY): AccountPlan {
  if (!pb) return { booking: true, notice: null, faqExtra: {}, emptyUrgency: false };
  const gaps: string[] = Array.isArray(pb.gaps) ? pb.gaps : [];
  const needsGeneral = niche === "home_services" && gaps.includes("general_niche");
  const general = needsGeneral && !!support.general_niche && !!support.niche_key;
  const booking = !needsGeneral || general;
  const faqExtra: Record<string, unknown> = {};
  if (general) faqExtra[support.niche_key!] = support.general_niche;
  if (support.trade_key && typeof pb.trade_label === "string" && pb.trade_label.trim()) faqExtra[support.trade_key] = pb.trade_label.trim().slice(0, 60);
  if (support.call_rules_key && CALL_RULES[pb.id]) faqExtra[support.call_rules_key] = [...CALL_RULES[pb.id]];
  return { booking, notice: booking ? null : MESSAGES_ONLY_NOTICE, faqExtra,
    emptyUrgency: support.empty_urgency && pb.topics?.emergency?.mode === "optional" };
}

/* When feat/general-account-type is merged (its private.onboarding_patch accepts the faq keys trade, niche, location_mode, call_rules):
 *   1. here: SUPPORT_TODAY = SUPPORT_GENERAL;
 *   2. setup_rules.ts: ITEM_PATHS.faq += "business.trade", "business.niche", "guard.rules" (base_hash sees a form edit of them)
 *      and fromConfig("faq") rebuilds trade / niche / call_rules from the config (the full-item write rule);
 *      Niche += "general" and ORDER.general (the home-services topics) once a general tenant exists at sign-up;
 *   3. engine snapshotOf: business.niche "general" read as its own niche instead of home_services;
 *   4. config/setup_playbooks: playbooks of the general account get niche "general" (schema enum) and lose the gap
 *      general_niche; then accountPlan() books for them and stops saying MESSAGES_ONLY_NOTICE.
 *   5. portal-b.js collect(): allow an empty urgent-word list (gap emergency_optional), so a form save agrees with the chat;
 *   6. config/setup_playbooks/index.json: gap rule_packs names guard.rule_pack, the runtime field is guard.rules; gap location_mode
 *      marks booking.location_mode "missing", and setup_playbooks_test.ts fails on purpose once the field exists (move the gap).
 */
