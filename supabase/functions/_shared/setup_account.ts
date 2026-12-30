// What the setup assistant WRITES about the kind of business, in ONE place (2026-11-28, combined release with the general
// account type). The tenant config has three account types (business.niche home_services | real_estate | general,
// runtime/app/tenant_schema.json) and private.onboarding_patch accepts, with the checklist steps:
//   faq    : niche ("general" | "home_services"; never to or from real_estate), trade (business.trade, 60 chars),
//            location_mode (booking.location_mode), call_rules (guard.rules, ADD-ONLY for the owner; only an admin removes
//            one with public.admin_set_call_rules)
//   alerts : life_safety (emergency.life_safety: "words" | "present_danger"; there is no value that turns the 911 line off)
// The values come from the conversation's playbook (config/setup_playbooks: niche, trade_label, location_mode, call_rules,
// life_safety). The engine writes them as soon as the profession is chosen (writeAccount), before any topic can be
// skipped, because call rules cannot be taken back from the owner's session; a correction away from a profession with
// rules asks a person to remove them.
//   - a home-services account whose profession is not a trade (a salon, an agency, a studio) moves to niche "general";
//     a general account whose profession is a trade moves to "home_services"; real estate never moves;
//   - business.trade: the owner's own sign-up words are kept ("What kind of business?"); otherwise the playbook's
//     trade_label, or for the generic playbook the owner's answer to the opening question;
//   - booking.location_mode is written for general accounts only (the trade and real-estate scripts always visit);
//   - "no urgent words" is a valid answer on a general account and where the playbook makes urgent words optional.
// deno-lint-ignore-file no-explicit-any
import type { Niche } from "./setup_rules.ts";

export interface AccountSupport {
  /** business.niche value for a business that is neither a trade nor real estate */
  general_niche: string;
  /** faq step data key that sets business.niche */
  niche_key: string;
  /** faq step data key that sets business.trade */
  trade_key: string;
  /** faq step data key that sets booking.location_mode */
  location_mode_key: string;
  /** faq step data key that sets the profession call rules (guard.rules, add-only) */
  call_rules_key: string;
  /** alerts step data key that sets emergency.life_safety (when the 911 line is said) */
  life_safety_key: string;
}
/** The keys private.onboarding_patch accepts (20261201100200_us_general_account.sql). */
export const SUPPORT_GENERAL: AccountSupport = { general_niche: "general", niche_key: "niche", trade_key: "trade", location_mode_key: "location_mode",
  call_rules_key: "call_rules", life_safety_key: "life_safety" };
export const SUPPORT_TODAY: AccountSupport = SUPPORT_GENERAL;
/** The only two 911 modes. Nothing in the setup path can write anything else (and the database refuses anything else). */
export const LIFE_SAFETY_MODES = ["words", "present_danger"] as const;
export const LOCATION_MODES = ["auto", "customer_site", "business_site", "remote", "phone", "video"] as const;
export const CALL_RULE_IDS = ["fair_housing", "lending", "insurance", "tax_financial"] as const;
/** Rules only an admin turns on (public.admin_set_call_rules), never the setup chat: "legal" changes what the assistant
 *  asks and keeps (injury and treatment details). A playbook that lists one is a mistake in the playbook: accountPlan
 *  throws, and setup_playbooks_test.ts fails, instead of quietly setting up the account without the rule. */
export const ADMIN_ONLY_CALL_RULES = ["legal"] as const;

export interface AccountFacts {
  /** business.trade in the live config (the owner's sign-up words, or what an earlier write saved) */
  currentTrade?: string;
  /** the owner's answer to the opening question (the generic playbook's kind of business) */
  answer?: string;
  /** the profession was just corrected: the new one's words replace the old trade */
  replaceTrade?: boolean;
}
export interface AccountPlan {
  /** keys written with the faq step (niche, trade, location_mode, call_rules) */
  faqExtra: Record<string, unknown>;
  /** keys written with the alerts step (life_safety) */
  alertsExtra: Record<string, unknown>;
  /** the account type this conversation ends on */
  niche: Niche;
  /** the playbook's profession call rules (locked once written) */
  callRules: string[];
  /** "no urgent words" is a valid answer */
  emptyUrgency: boolean;
}
const lowerFirst = (s: string) => s.charAt(0).toLowerCase() + s.slice(1);
/** The owner's own words as a kind of business: one line, up to 60 characters cut at a word, no trailing punctuation. */
export function tradeFromAnswer(text: unknown): string {
  let t = String(text ?? "").replace(/\s+/g, " ").trim().replace(/^(?:we(?:'re| are)|i(?:'m| am)|it'?s)\s+/i, "").replace(/^(?:a|an)\s+/i, "")
    .replace(/[.!?,;:]+$/, "").trim();
  if (t.length > 60) t = t.slice(0, 61).replace(/\s+\S*$/, "").trim();
  return /\p{L}{3}/u.test(t) ? t.slice(0, 60) : "";
}
/** The plan for a conversation's playbook on an account of this niche (null playbook = today's behaviour, nothing written). */
export function accountPlan(pb: any | null, niche: Niche, support: AccountSupport = SUPPORT_TODAY, facts: AccountFacts = {}): AccountPlan {
  if (!pb) return { faqExtra: {}, alertsExtra: {}, niche, callRules: [], emptyUrgency: niche === "general" };
  const target: Niche = niche === "real_estate" ? "real_estate" : pb.niche === "general" ? "general" : pb.niche === "home_services" ? "home_services" : niche;
  const faqExtra: Record<string, unknown> = {};
  if (target !== niche) faqExtra[support.niche_key] = target === "general" ? support.general_niche : target;
  const current = String(facts.currentTrade ?? "").trim();
  if (!current || facts.replaceTrade) {
    const trade = String(pb.trade_label ?? "").trim() || tradeFromAnswer(facts.answer) ||
      (pb.id === "generic" ? "" : lowerFirst(String(pb.label ?? "")).slice(0, 60));
    if (trade && trade !== current) faqExtra[support.trade_key] = trade.slice(0, 60);
  }
  if (target === "general" && (LOCATION_MODES as readonly string[]).includes(pb.location_mode)) faqExtra[support.location_mode_key] = pb.location_mode;
  const adminOnly = (Array.isArray(pb.call_rules) ? pb.call_rules : []).filter((r: string) => (ADMIN_ONLY_CALL_RULES as readonly string[]).includes(r));
  if (adminOnly.length) throw new Error(`playbook ${pb.id}: call rule ${adminOnly.join(", ")} is set by an admin only, not by a playbook`);
  const callRules = (Array.isArray(pb.call_rules) ? pb.call_rules : []).filter((r: string) => (CALL_RULE_IDS as readonly string[]).includes(r));
  if (callRules.length) faqExtra[support.call_rules_key] = [...callRules];
  const alertsExtra: Record<string, unknown> = {};
  if ((LIFE_SAFETY_MODES as readonly string[]).includes(pb.life_safety)) alertsExtra[support.life_safety_key] = pb.life_safety;
  return { faqExtra, alertsExtra, niche: target, callRules, emptyUrgency: target === "general" || pb.topics?.emergency?.mode === "optional" };
}
