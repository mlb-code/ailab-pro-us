// Setup assistant playbooks (config/setup_playbooks, copied to ./setup_playbooks/ by tools/sync_config.py; the files are
// imported with literal specifiers so the hosted function bundle carries them). One playbook per conversation: the server
// reads its question wording, hints, chips, presets and recommendations (no model tokens), and only its compact block
// (playbookBlock) reaches the model, as a second cached system block.
//   resolvePlaybook / PLAYBOOKS   base + entry merge (objects key by key, lists replaced, guardrails by id, gaps joined)
//   detectPlaybook                excluded audience first, then the longest keyword of the account's niche, else the niche default
//   chooseFromProfile / detectAnswer / correctionOf   the three moments a playbook is chosen (sign-up facts, opening answer, "I'm actually a…")
//   topicPlan / ownerFlags        what the server shows for a topic, filtered by customerText (no price, time or phone number)
//   playbookBlock                 the model's view of the playbook
// deno-lint-ignore-file no-explicit-any
import INDEX_JSON from "./setup_playbooks/index.json" with { type: "json" };
import FIELD_EMERGENCY from "./setup_playbooks/field_emergency.json" with { type: "json" };
import FIELD_SCHEDULED from "./setup_playbooks/field_scheduled.json" with { type: "json" };
import FIELD_PROJECT from "./setup_playbooks/field_project.json" with { type: "json" };
import REAL_ESTATE from "./setup_playbooks/real_estate.json" with { type: "json" };
import ADVISORY from "./setup_playbooks/advisory.json" with { type: "json" };
import APPOINTMENTS from "./setup_playbooks/appointments.json" with { type: "json" };
import INDEPENDENT from "./setup_playbooks/independent.json" with { type: "json" };
import PERSONAL from "./setup_playbooks/personal.json" with { type: "json" };
import MULTI_TEAM from "./setup_playbooks/multi_team.json" with { type: "json" };
import GENERIC from "./setup_playbooks/generic.json" with { type: "json" };
import type { Niche, Topic } from "./setup_rules.ts";

export const INDEX: any = INDEX_JSON;
const FAMILY_FILES: Record<string, any> = {
  field_emergency: FIELD_EMERGENCY, field_scheduled: FIELD_SCHEDULED, field_project: FIELD_PROJECT, real_estate: REAL_ESTATE,
  advisory: ADVISORY, appointments: APPOINTMENTS, independent: INDEPENDENT, personal: PERSONAL, multi_team: MULTI_TEAM, generic: GENERIC,
};

// ------------------------------------------------------------------ merge
const BY_ID = new Set(["guardrails"]);          // lists joined by id (a playbook entry replaces a base entry with the same id)
const JOINED = new Set(["gaps"]);               // lists joined, no duplicates
/** base + one playbook entry: objects merge key by key, lists and plain values are replaced, guardrails and gaps are joined. */
export function resolvePlaybook(base: any, entry: any): any {
  const merge = (a: any, b: any, key = ""): any => {
    if (Array.isArray(a) && Array.isArray(b)) {
      if (JOINED.has(key)) return [...new Set([...a, ...b])];
      if (BY_ID.has(key)) return [...a.filter((x) => !b.some((y) => y.id === x.id)), ...b];
      return structuredClone(b);
    }
    if (a && b && typeof a === "object" && typeof b === "object" && !Array.isArray(a) && !Array.isArray(b)) {
      const out: any = structuredClone(a);
      for (const [k, v] of Object.entries(b)) out[k] = k in a ? merge(a[k], v, k) : structuredClone(v);
      return out;
    }
    return structuredClone(b);
  };
  return merge(base, entry);
}
/** Every merged playbook, in family order (the order breaks keyword ties). */
export const PLAYBOOKS: any[] = (INDEX.families as string[]).flatMap((f) => {
  const doc = FAMILY_FILES[f];
  if (!doc) throw new Error(`setup_playbooks: family ${f} is listed in index.json but not imported`);
  return doc.playbooks.map((e: any) => ({ ...resolvePlaybook(doc.base, e), family: doc.family.id }));
});
const BY_PB = new Map<string, any>(PLAYBOOKS.map((p) => [p.id, p]));
export const playbookById = (id: string | null | undefined): any | null => (id ? BY_PB.get(id) ?? null : null);
export const excludedById = (id: string | null | undefined): any | null => (INDEX.excluded as any[]).find((x) => x.id === id) ?? null;

// ------------------------------------------------------------------ detection
const rx = (kw: string) => {
  const esc = kw.replace(/\*$/, "").replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+");
  return new RegExp(`(^|[^a-z0-9])${esc}${kw.endsWith("*") ? "[a-z]*" : ""}(?![a-z0-9])`);
};
const hits = (text: string, kws: string[]) => kws.filter((k) => rx(k).test(text.toLowerCase()));
const excludedHit = (text: string): string | null => (INDEX.excluded as any[]).find((ex) => hits(text, ex.keywords).length)?.id ?? null;
/** The playbooks an account can run on: a real-estate account stays on the real-estate ones (the database never moves it);
 *  a home-services or general account picks among the home-services and general ones (the setup chat moves it between the two
 *  account types with the profession: setup_account.ts). */
export const poolOf = (niche: Niche): string[] => (niche === "real_estate" ? ["real_estate"] : ["home_services", "general"]);
/** The playbook of the account's pool with the longest matching keyword (ties: family order), or null. */
function keywordHit(text: string, niche: Niche): string | null {
  let best: { id: string; len: number } | null = null;
  const pool = poolOf(niche);
  for (const p of PLAYBOOKS.filter((x) => pool.includes(x.niche))) {
    for (const k of hits(text, p.detect.keywords)) if (!best || k.length > best.len) best = { id: p.id, len: k.length };
  }
  return best?.id ?? null;
}
/** excluded audience first; then the longest keyword among playbooks of the account's niche; else the niche default; else null
 *  (= ask the opening question; an unmatched answer falls back to index.detection.fallback). */
export function detectPlaybook(text: string, niche: Niche): { kind: "excluded" | "playbook" | "none"; id: string | null } {
  const ex = excludedHit(text);
  if (ex) return { kind: "excluded", id: ex };
  const hit = keywordHit(text, niche);
  if (hit) return { kind: "playbook", id: hit };
  const dflt = INDEX.detection.signup_niche[niche];
  return dflt ? { kind: "playbook", id: dflt } : { kind: "none", id: null };
}
/** The playbook an unmatched answer gets: the niche default (real estate), else the generic fallback. */
export const fallbackFor = (niche: Niche): string => INDEX.detection.signup_niche[niche] || INDEX.detection.fallback;

export type Choice = { kind: "excluded"; id: string }
  | { kind: "playbook"; id: string; source: "signup_niche" | "business_name" | "fallback"; from?: "name" | "trade" } | { kind: "ask" };
/** From what sign-up already told us (business name, business.trade, niche). An excluded word in the NAME stops the setup only
 *  when no playbook keyword matches too: "Smile Bright Dental" stops, "Drain Doctor" is asked the opening question, and that
 *  answer is checked for excluded audiences first again. A general account whose sign-up "What kind of business?" answer
 *  matches no playbook gets the generic one at once (the owner already told us; we don't ask again). */
export function chooseFromProfile(name: string, trade: string, niche: Niche): Choice {
  const t = String(trade ?? "").trim();
  const text = [name, t].filter((x) => String(x ?? "").trim()).join(" · ");
  const ex = excludedHit(text), hit = keywordHit(text, niche);
  if (ex && !hit) return { kind: "excluded", id: ex };
  if (ex) return { kind: "ask" };
  if (hit) return { kind: "playbook", id: hit, source: "business_name", from: t && keywordHit(t, niche) === hit ? "trade" : "name" };
  const dflt = INDEX.detection.signup_niche[niche];
  if (dflt) return { kind: "playbook", id: dflt, source: "signup_niche" };
  if (niche === "general" && /\p{L}{3}/u.test(t)) return { kind: "playbook", id: INDEX.detection.fallback, source: "fallback", from: "trade" };
  return { kind: "ask" };
}
/** The owner's answer to the opening question: excluded first, then keywords, else the fallback. Never a model call. */
export function detectAnswer(text: string, niche: Niche): { kind: "excluded" | "playbook"; id: string; matched: boolean } {
  const ex = excludedHit(text);
  if (ex) return { kind: "excluded", id: ex, matched: true };
  const hit = keywordHit(text, niche);
  return { kind: "playbook", id: hit ?? fallbackFor(niche), matched: !!hit };
}

/** The quick reply shown with a guessed playbook: it sends this text, which asks the opening question again. */
export const WRONG_KIND_TEXT = "That's not my kind of business";
const WRONG_KIND = /\b(?:wrong|not (?:my|our|the right))\s+(?:kind|type|sort)\s+of\s+(?:business|work)\b/i;
const NOT_A = /\bnot\s+(?:a|an)\s+[^,.;!?]*/gi;
const CLAIM = /\b(?:i'?m|i am|we'?re|we are)\s+(?:actually|really)\b|\b(?:i'?m|i am|we'?re|we are)\s+not\s+(?:a|an)\b|\bactually,?\s+(?:i|we)\s+(?:run|own|have)\s+(?:a|an)\b/i;
/** "I'm actually a…": null = not a correction (the model reads the message as usual); excluded / another playbook = switch;
 *  ask = "wrong kind of business" with nothing recognisable: ask the opening question again. A claim ("we're actually…") only
 *  counts when it names another kind of business, so "we're actually open until 6" is an ordinary answer. */
export function correctionOf(text: string, niche: Niche, currentId: string): { kind: "excluded" | "playbook"; id: string } | { kind: "ask" } | null {
  const t = String(text ?? "");
  const explicit = WRONG_KIND.test(t), claim = CLAIM.test(t);
  if (!explicit && !claim) return null;
  const said = t.replace(NOT_A, " ");   // "I'm a salon, not a plumber": the business they are NOT is not matched
  const ex = excludedHit(said);
  if (ex) return { kind: "excluded", id: ex };
  const hit = keywordHit(said, niche);   // the best match overall: when that is the current playbook, nothing changes
  if (hit && hit !== currentId) return { kind: "playbook", id: hit };
  return explicit ? { kind: "ask" } : null;
}

// ------------------------------------------------------------------ what reaches the customer
/** A playbook never carries a price, a time or a phone number: any playbook text the server would show that holds a digit
 *  (other than the 911 the product itself tells callers to use) or a dollar sign is not used; today's wording is shown instead. */
export function customerText(s: unknown): string | null {
  if (typeof s !== "string" || !s.trim()) return null;
  if (/\$/.test(s) || /\d/.test(s.replace(/\b911\b/g, ""))) return null;
  return s.trim();
}
export interface TopicPlan {
  mode: "ask" | "optional" | "preset" | "skip";
  ask: string | null; hint: string | null; why: string | null;
  chips: Array<{ label: string; text: string }>;
  suggest: any | null; recommend: string | null;
}
/** A general account (a salon, a bookkeeper) is never spoken to in trade words, whatever playbook it runs on: the playbooks
 *  the home-services accounts share with it say "on-call number" (live test 2026-11-29: the owner pressed "No, just take
 *  messages", saw their own bubble say "no on-call number" and was answered "Got it, no on-call number."). */
const GENERAL_WORDS: Array<[RegExp, string]> = [
  [/\ban on-call number\b/g, "a number to ring"], [/\bAn on-call number\b/g, "A number to ring"],
  [/\bon-call number\b/g, "number to ring"], [/\bOn-call number\b/g, "Number to ring"],
  [/\ban on-call (person|manager|technician)\b/g, "a person"], [/\b(?:the|your) on-call (?:person|manager|technician)\b/g, "the person you chose"],
  [/\bon-call\b/gi, "on duty"],
];
export const generalWords = (t: string): string => GENERAL_WORDS.reduce((x, [rx, to]) => x.replace(rx, to), t);
/** The playbook's plan for one topic, every customer-facing string filtered (null = this topic has no playbook entry).
 *  `niche` "general": its strings in the general account's words (generalWords). */
export function topicPlan(p: any, topic: Topic, niche?: string): TopicPlan | null {
  const t = p?.topics?.[topic];
  if (!t) return null;
  const w = (x: string | null) => (x && niche === "general" ? generalWords(x) : x);
  const chips = (Array.isArray(t.chips) ? t.chips : []).filter((x: any) => customerText(x?.label) && customerText(x?.text))
    .map((x: any) => ({ label: w(x.label.trim())!, text: w(x.text.trim())! }));
  return { mode: t.mode ?? "ask", ask: w(customerText(t.ask)), hint: w(customerText(t.hint)), why: w(customerText(t.why)), chips,
    suggest: t.suggest ?? null, recommend: typeof t.recommend === "string" ? t.recommend : null };
}
/** Heads-up notices for the owner (guardrail owner_flag), shown once when the questions-and-answers topic opens. */
export const ownerFlags = (p: any): string[] =>
  (p?.guardrails ?? []).map((g: any) => customerText(g.owner_flag)).filter((x: string | null): x is string => !!x && x.length <= 600).slice(0, 5);

const lowerFirst = (s: string) => s.charAt(0).toLowerCase() + s.slice(1);
const nameOf = (p: any) => (p.trade_label ? String(p.trade_label) : lowerFirst(String(p.label)));
export const OPENING = INDEX.detection.opening_question as { ask: string; hint: string; confirm: string; from_name: string };
export const EXCLUDED_SAY: string = INDEX.detection.on_excluded.say;
const GENERIC_CONFIRM = "Thanks. I don't have a ready-made setup for that kind of business, so I'll ask the general questions and follow your words.";
/** The kind of business in a sentence ("plumbing", "hair and beauty"). */
export const tradeName = (p: any): string => nameOf(p);
/** After the opening answer (or a correction): what the assistant says before the first question. */
export function confirmLine(p: any): string {
  if (p.id === INDEX.detection.fallback) return GENERIC_CONFIRM;
  return p.trade_label ? OPENING.confirm.replace("{label}", nameOf(p))
    : `Got it. I'll set this up for ${nameOf(p)}; tell me if anything doesn't fit.`;
}
/** A playbook guessed from the business name: said once, with a quick reply to correct it. */
export const fromNameLine = (p: any): string => OPENING.from_name.replace("{label}", nameOf(p));
/** A playbook chosen from the owner's own sign-up answer to "What kind of business?". */
export const fromSignupLine = (p: any): string =>
  p.id === INDEX.detection.fallback ? "Thanks for telling us what kind of business you run at sign-up. I'll ask the general questions and follow your words."
    : `From what you told us at sign-up, I'll set this up for ${nameOf(p)}; tell me if that's off.`;
export const switchedLine = (p: any): string =>
  p.id === INDEX.detection.fallback ? "Thanks for telling me. I'll ask the general questions from here and follow your words."
    : `Thanks for telling me. I'll use the questions for ${nameOf(p)} from here; what you already saved stays.`;

// ------------------------------------------------------------------ the model's view
const IN_SYSTEM_PROMPT = new Set(["no_sensitive_numbers", "owner_words_only"]);   // already said by SETUP_SYSTEM (NEVER, TRUTHFULNESS)
/** The only playbook text the MODEL sees (one playbook per conversation, as a second cached system block). Questions, chips,
 *  presets, recommendations and the owner heads-ups (owner_flag, shown by the server as notices) cost no model tokens. */
export function playbookBlock(p: any): string {
  const t = p.topics, line = (label: string, v: string[] | undefined) => (v && v.length ? `${label}: ${v.join(" | ")}` : "");
  const rules = (layer: string) => p.guardrails.filter((g: any) => g.layer === layer);
  return [
    `PLAYBOOK: ${p.label}`,
    p.brief,
    line("Callers often ask (offer two or three at a time; save only what the owner answers, in the owner's words)", t.faq?.caller_questions),
    line("Also ask during questions and answers, one at a time", p.extra_questions.map((x: any) => x.ask)),
    line("Price lines owners here often share (names only; never suggest an amount)", t.prices?.price_names),
    line("Your rules for this business", rules("setup").filter((g: any) => !IN_SYSTEM_PROMPT.has(g.id)).map((g: any) => g.rule)),
    p.call_rules?.length ? `Profession call rules (${p.call_rules.join(", ")}) are saved with this kind of business and are locked: never offer to remove or ` +
      "change them; if the owner asks, say our team handles that and use request_help." : "",
  ].filter(Boolean).join("\n");
}
const BLOCKS = new Map<string, string>();
/** Built once per playbook: the same bytes on every call, so the second system block's cache holds. */
export const playbookBlockOf = (p: any): string => {
  if (!BLOCKS.has(p.id)) BLOCKS.set(p.id, playbookBlock(p));
  return BLOCKS.get(p.id)!;
};
