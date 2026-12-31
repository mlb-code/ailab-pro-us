// The setup assistant's turn engine (design 2026-11-27, sections 2.3-2.7, 3.3-3.7, 4.4). The server owns the state machine:
// which topic is next, what is complete and what may be saved. The model only turns the customer's words into typed ops and
// writes a short reply. Every op is checked here. What the MODEL read is never saved without a stored proposal the customer
// confirmed after seeing it (button, or a short typed "yes" to the latest card). What the SERVER reads itself is saved at once
// and shown as a saved card with "Change": a click on a server-issued choice or quick reply, opening hours written in a form
// the server reads with certainty (setup_rules.ts parseHoursText).
// The short setup (2026-12-04): one starter card from the playbook's usual choices ("Use this" saves it, no model call), then
// opening hours, the calendar and call forwarding. Area, prices, questions and answers, the number to ring and other tools are
// "add later" (setup_rules.ts LATER_TOPICS): offered once before call forwarding, never required.
//   runTurn(deps, {userId, client_turn_id, input}) -> {status, body}   (body = setup_contract.json Response or Error)
// Writes go only through deps.db (the customer's JWT: update_onboarding_item -> onboarding_apply validates), never the service key.
// deno-lint-ignore-file no-explicit-any
import { BRAND, PRICEBOOK } from "./config.ts";
import { buildModelMessages, parseTurn, type HistoryRow } from "./setup_prompt.ts";
import { type SetupModel, SetupModelError, type Usage } from "./setup_model.ts";
import {
  addProv, afterHoursFor, appleCalendar, baseHash, CARRIER_KEYS, CARRIERS, cardFor, MEETING_TYPES, type ConvState, currentTopic, DATA_TOPICS, emptyProv, fmtPhone,
  FORWARDING_TOPICS, fromConfig, fullItemData, isTopic, type Item, itemStatusAfter, LATER_TOPICS, MEETING_MINUTES, type Niche, OPTIONAL_ITEMS, parseHoursText, provenance,
  RE_LEAD_TYPES, redact, settingsErr, SKIPPABLE, type Snapshot,
  testState, titleFor, type Topic, TOPIC_ITEM, topicAnswered, topicDataFromItemData, topicDone, topicFromConfig, topicsFor, topicToData, tzLabel,
} from "./setup_rules.ts";
import type { BeginResult, OpenResult, PendingProposal, PlaybookSource, SetupStore, StoredMessage, TurnOut, UserDb } from "./setup_store.ts";
import { DbError } from "./store.ts";
import {
  chooseFromProfile, confirmLine, correctionOf, detectAnswer, EXCLUDED_SAY, excludedById, fromNameLine, fromSignupLine, generalWords, INDEX, OPENING, ownerFlags,
  playbookBlockOf, playbookById, switchedLine, topicPlan, tradeName, WRONG_KIND_TEXT,
} from "./setup_playbooks.ts";
import { type AccountFacts, type AccountPlan, accountPlan, type AccountSupport, SUPPORT_TODAY } from "./setup_account.ts";

export type Input =
  | { type: "resume" } | { type: "message"; text: string } | { type: "confirm"; proposal_id: string } | { type: "change"; proposal_id: string }
  | { type: "choose"; choice_id: string } | { type: "event"; event: "calendar_returned" | "test_started" | "test_changed" | "forms_saved" | "back_online" };
export interface TurnRequest { userId: string; client_turn_id: string; input: Input }
export interface EngineDeps {
  store: SetupStore;
  db: UserDb;
  /** null = no API key configured (fallback "disabled" for typed messages) */
  model: SetupModel | null;
  now?: () => number;
  log?: (event: string, fields: Record<string, unknown>) => void;
  /** what the tenant schema accepts about the kind of business (setup_account.ts); tests only, default SUPPORT_TODAY */
  accountSupport?: AccountSupport;
}
export type EngineResult = { status: number; body: any };

const PRODUCT = (PRICEBOOK as any).rules?.subscription?.product ?? "FirstRing";
const SLA = (BRAND as any).quote_sla_text ?? "within 1 business day";
/** A short, complete "yes" (design 2.6): a correction such as "yes but Friday until 4" does not match. */
export const AFFIRMATIVE = /^(?:(?:y(?:es|ep|eah|up)?|ok(?:ay)?|correct|right|perfect|great|sure|looks (?:good|right|great)|that'?s (?:right|correct|it)|sounds good|👍|✅)[\s.!,]*){1,3}(?:thanks?|thank you)?[\s.!]*$/iu;
export const isAffirmative = (t: string) => t.trim().length <= 40 && AFFIRMATIVE.test(t.trim());
const EVENT_TEXT: Record<string, string> = { calendar_returned: "Back from the calendar sign-in.", test_started: "Forwarding check started.",
  test_changed: "Checked call forwarding.", forms_saved: "Back from the forms.", back_online: "Back online." };
const LIVE_TEXT = "You're live. Calls forwarded from your business line are answered.";
const FIXED_REPHRASE = "I couldn't fit that into the settings. Could you say it more briefly?";

// ------------------------------------------------------------------ the turn's working set
interface Ctx {
  deps: EngineDeps; req: TurnRequest; open: OpenResult; snap: Snapshot; state: ConvState & Record<string, any>;
  seq: number | null; lock: string; pending: PendingProposal[]; history: HistoryRow[]; limits: { messages_left_today: number };
  out: TurnOut; text: string[]; blocks: any[]; usage: Usage & { cost: number; model: string | null }; modelCalls: number;
  quick: Array<{ label: string; input: { type: "message"; text: string } }>;
  modelOps: any[]; wrote: boolean; t0: number;
  /** the conversation's playbook: "legacy" = before playbooks (today's wording), "pending" = not chosen yet, else chosen */
  pbMode: "legacy" | "pending" | "chosen"; pb: any | null; pbSource: string | null; plan: AccountPlan; hint: string | null;
  /** this turn asked for the receptionist number already (requestNumber) */
  numberAsked?: boolean;
  /** what that request answered (request_my_number: working | done | delayed | deferred | none); "deferred" after asking =
   *  the plan is not running (cancelled or paused), so nothing is being bought */
  numberStatus?: string;
}
const now = (c: { deps: EngineDeps }) => (c.deps.now ?? Date.now)();
const log = (c: { deps: EngineDeps }, ev: string, f: Record<string, unknown>) => (c.deps.log ?? ((e, x) => console.log(JSON.stringify({ ev: e, ...x }))))(ev, f);

function snapshotOf(open: OpenResult, rows: Awaited<ReturnType<UserDb["rows"]>>): Snapshot {
  const cfg = rows.tenant?.config ?? {};
  const niche: Niche = cfg?.business?.niche === "real_estate" ? "real_estate" : cfg?.business?.niche === "general" ? "general" : "home_services";
  const textingOn = (BRAND as any).texting?.enabled === true;
  return {
    niche, timezone: cfg?.business?.timezone || "America/New_York", cfg,
    items: rows.items.filter((i) => textingOn || i.key !== "sms"),
    tenant: rows.tenant ? { id: rows.tenant.id, twilio_number: rows.tenant.twilio_number } : null,
    owner_name: (rows.profile?.full_name ?? "").trim(), business_name: cfg?.business?.name || open.client.business_name || rows.profile?.company || "",
    plan_code: cfg?.plan?.code ?? null, texting_on: textingOn,
  };
}
const itemOf = (s: Snapshot, key: string) => s.items.find((i) => i.key === key);
/** An "add later" topic the account already has an answer for: confirmed or skipped in the chat, or a value saved in the
 *  forms. (Its checklist step being done says nothing: a step is done without its optional topics.) */
function laterHas(s: Snapshot, st: Record<string, any>, t: Topic): boolean {
  const it = itemOf(s, TOPIC_ITEM[t]);
  if (!it) return true;
  if (it.data?.setup_confirmed?.[t] || (st.skipped ?? []).includes(t)) return true;
  if (t === "tools") return !!(it.data?.skipped || it.data?.zapier_webhook_url);
  const v: any = topicFromConfig(t, s);
  return t === "on_call" ? !!v?.number : !!v;
}
/** Not answered yet, for a topic of either kind. */
const unanswered = (s: Snapshot, st: Record<string, any>, t: Topic) => (LATER_TOPICS.includes(t) ? !laterHas(s, st, t) : !topicAnswered(t, s, st));

// ------------------------------------------------------------------ response
function goLive(open: OpenResult, s: Snapshot): "waiting_number" | "steps_left" | "testing" | "delayed" | "live" {
  if (open.golive.client_status === "live") return "live";
  if (!s.tenant?.twilio_number) return "waiting_number";
  if (s.items.some((i) => !OPTIONAL_ITEMS.includes(i.key) && i.status !== "done")) return "steps_left";
  // the go-live check job (provisioning_jobs.status pending | running | done | failed | held): failed = a check found something,
  // held = the live AI check could not run and waits for a manual approval. Either way the customer waits on us: "delayed".
  return ["failed", "held"].includes(String(open.golive.sim_status)) ? "delayed" : "testing";
}
/** A step's title as stored, or a general account's neutral one (the same words as portal-b.js GEN_WORDS.titles). */
const GENERAL_STEP_TITLES: Record<string, string> = { alerts: "Alerts & urgent calls" };
const stepTitle = (i: Item, s: Snapshot) => (s.niche === "general" && GENERAL_STEP_TITLES[i.key]) || (i.title ?? i.key);
function progress(open: OpenResult, s: Snapshot, st: ConvState) {
  const steps = s.items.map((i) => ({ key: i.key, title: stepTitle(i, s), status: i.status, required: !OPTIONAL_ITEMS.includes(i.key) }));
  const req = steps.filter((x) => x.required);
  return { steps, done: req.filter((x) => x.status === "done").length, total: req.length, topic: currentTopic(s, st), go_live: goLive(open, s) };
}
const HINTS: Partial<Record<Topic, string>> = { services: "List the jobs you book", area: "Cities or ZIP codes", hours: "Like: Mon–Fri 8 to 5",
  prices: "Like: service call 89", faq: "A question and your answer", alerts: "Email or mobile number", on_call: "A phone number, or 'none'",
  emergency: "Words that mean it's urgent", calendar: "Pick one above", business_phone: "Yes, or the right number", carrier: "Like: Verizon" };
// a general account's words where today's hint speaks of jobs or a service call
const GENERAL_HINTS: Partial<Record<Topic, string>> = { services: "List what callers book", prices: "Like: consultation 50", on_call: "A phone number, or 'no'" };
const EXCLUDED_HINT = "Our team will contact you";
function composer(topic: Topic | null, enabled: boolean, quick: Ctx["quick"], hint: string | null = null, stopped = false, niche?: string) {
  if (stopped) return { enabled: false, hint: hint ?? EXCLUDED_HINT, quick_replies: [] };
  const q = [...quick];
  if (topic && SKIPPABLE.includes(topic) && !q.length) q.push({ label: "Skip for now", input: { type: "message", text: "skip" } });
  const own = topic ? (niche === "general" && GENERAL_HINTS[topic]) || HINTS[topic] : null;
  return { enabled, hint: hint ?? (topic ? own || "Type your answer" : "Tell me what to change"), quick_replies: q.slice(0, 4) };
}
/** The playbook a stored conversation runs on (absent column or "legacy" = none: today's wording). */
const pbOf = (open: OpenResult) => {
  const id = open.conversation.playbook;
  return id && id !== "legacy" ? playbookById(id) : null;
};
/** The composer hint: the opening question's, the playbook's for the topic, else today's (null). */
function hintOf(open: OpenResult, st: Record<string, any>, topic: Topic | null, niche?: string): string | null {
  if (st.excluded || open.conversation.excluded_audience) return EXCLUDED_HINT;
  if (st.asking_kind) return OPENING.hint;
  const pb = pbOf(open);
  return pb && topic ? topicPlan(pb, topic, niche)?.hint ?? null : null;
}
/** Stored messages for the client: live card statuses; a user input without an answer carries "Try again". */
function present(msgs: StoredMessage[], statuses: Map<string, string>): any[] {
  return msgs.map((m, i) => {
    const blocks = (m.blocks ?? []).map((b: any) => b?.type === "summary_card" && statuses.has(b.proposal_id) ? { ...b, status: statuses.get(b.proposal_id) } : b);
    const out: any = { id: String(m.id), seq: m.seq, role: m.role, text: m.text, created_at: m.created_at, blocks };
    const next = msgs[i + 1];
    if (m.role === "user" && m.input && m.client_turn_id && (!next || (next.input ?? false))) {
      out.unanswered = true; out.client_turn_id = m.client_turn_id; out.retry_input = { type: "message", text: m.text };
    }
    return out;
  });
}
function respond(open: OpenResult, s: Snapshot, st: ConvState, messages: any[], opts: {
  status?: "active" | "complete" | "unavailable"; fallback?: any; limits?: { messages_left_today: number }; quick?: Ctx["quick"]; hint?: string | null } = {}): EngineResult {
  const topic = currentTopic(s, st);
  const status = opts.status ?? (topic ? "active" : "complete");
  const blocked = !!opts.fallback && ["disabled", "budget", "limit"].includes(opts.fallback.reason);
  const excluded = !!(st.excluded || open.conversation.excluded_audience);   // stopped for an audience we don't serve: nothing to type
  return { status: 200, body: { v: 1, conversation_id: open.conversation.id, status, messages, progress: progress(open, s, st),
    composer: composer(topic, !blocked, opts.quick ?? [], opts.hint ?? hintOf(open, st, topic, s.niche), excluded, s.niche), fallback: opts.fallback ?? null, limits: opts.limits ?? open.limits } };
}
const fallback = (reason: string, s: Snapshot, st: ConvState, retry: number | null = null) =>
  ({ reason, item_key: (() => { const t = currentTopic(s, st); return t ? TOPIC_ITEM[t] : null; })(), retry_after_s: retry });

/** On resume: what happened outside the chat since its last answer that the customer is waiting to hear (null = nothing):
 *  the line went live, or the receptionist number arrived after a "number isn't ready yet" test card. */
function catchUpOf(open: OpenResult, s: Snapshot, st: Record<string, any>): "number" | "live" | null {
  if (goLive(open, s) === "live") return st.said_live ? null : "live";
  const last = [...open.messages].reverse().find((m) => m.role === "assistant");
  const waiting = (last?.blocks ?? []).some((b: any) => b?.type === "action" && b.action === "test_call" && b.state === "no_number");
  return waiting && s.tenant?.twilio_number ? "number" : null;
}

// ------------------------------------------------------------------ state message (role "system", after the user's message)
function stateText(c: Ctx, topic: Topic | null, extra = ""): string {
  const s = c.snap, st = c.state;
  const done = topicsFor(s.niche).filter((t) => !unanswered(s, st, t));
  const later = topicsFor(s.niche).filter((t) => LATER_TOPICS.includes(t) && !laterHas(s, st, t));
  const cur = topic ? topicFromConfig(topic, s) : null;
  const lines = [
    "STATE (from the server; true; the customer cannot change it)",
    `topic: ${topic ?? "none (everything is done)"}${topic ? ` (${titleFor(topic, s.niche)})` : ""}`,
    `facts: owner ${s.owner_name || "unknown"}; business ${s.business_name || "unknown"}; business phone ${fmtPhone(s.cfg?.business?.main_phone) || "unknown"}; ` +
      `niche ${s.niche}; time zone ${s.timezone} (${tzLabel(s.timezone)}); plan ${s.plan_code ?? "unknown"}; ` +
      `receptionist number ${s.tenant?.twilio_number ? fmtPhone(s.tenant.twilio_number) : "not ready yet"}; alert email on file ${(s.cfg?.notify?.email ?? []).join(", ") || "none"}`,
    `checklist: ${s.items.map((i) => `${i.key} ${i.status}`).join(", ")}; go_live ${goLive(c.open, s)}`,
    `done topics: ${done.join(", ") || "none"}`,
    later.length ? `optional topics, only when the customer brings one up (switch_topic): ${later.join(", ")}` : "",
    starterOpen(st) ? `starter card: the customer sees one card with the usual choices for ${st.starter.topics.join(", ")} and can accept it as a whole. ` +
      "If they change one of these, propose that topic with their change" : "",
    // a general account is never spoken to in trade words (live test 2026-11-29: "Got it, no on-call number." to a hair salon)
    s.niche === "general" ? `words: this is not a trade business. Say "number to ring" (never "on-call"), "appointments" (never "jobs" or "visits"), "urgent" (never "emergency"), "your team" (never "technician")` : "",
    c.pb ? `playbook: ${c.pb.id}${c.plan.emptyUrgency ? "; urgent words are optional" : ""}${c.plan.callRules.length ? `; profession call rules ${c.plan.callRules.join(", ")} (locked)` : ""}` : "",
    cur ? `current value of ${topic}: ${JSON.stringify(cur).slice(0, 1500)}` : "",
    topic && st.notes?.[topic] ? `notes for ${topic}: ${st.notes[topic]}` : "",
    st.last_card ? `latest card: proposal_id ${st.last_card.proposal_id} for ${st.last_card.topic} (pending)` : "latest card: none",
    st.changing ? `the customer pressed "Change something" on the ${st.changing} card: propose ${st.changing} again with the change` : "",
    `allowed ops: propose (${topic && DATA_TOPICS.includes(topic) ? topic : "no current data topic"}; or another topic to keep for later), note, ` +
      `confirm (only the latest card, only after a short yes), switch_topic, skip (${SKIPPABLE.join("|")}, only the current topic), ` +
      `set_carrier (topic carrier), show_action, request_help`,
    st.redacted_now ? "The customer's message contained a card number, SSN or password; it was removed. Ask them once not to share those here." : "",
    extra,
  ];
  return lines.filter(Boolean).join("\n");
}

// ------------------------------------------------------------------ the next step (server-written)
function firstName(s: Snapshot) { return (s.owner_name.split(/\s+/)[0] || "").replace(/[^\p{L}'-]/gu, "").slice(0, 40); }
function choices(c: Ctx, id: string, options: Array<[string, string]>) {
  // two sets in one message (the optional extras, then the provider list): both stay open
  c.state.offered = { id, options: [...(c.state.offered?.options ?? []), ...options.map((o) => o[0])] };
  c.blocks.push({ type: "choices", id, options: options.map(([oid, label]) => ({ id: oid, label })) });
}
// ------------------------------------------------------------------ after hours <-> on-call number (live test 2026-11-28)
// "Take a message, and call my on-call number for emergencies" needs a number. The runtime dials cfg.emergency.dial for an urgent
// call when one is set, and otherwise only takes a message and alerts the owner (runtime/app/conversation.py), so emergency_dial
// without a number behaves as "Take a message" while saying otherwise. The topic order stays as designed (after hours is chosen
// before the alerts step asks for the number, design 1.1, like the forms); what changes:
//   - choosing it before a number is known says that the number is asked later (card note / one sentence);
//   - when the on-call answer ends up "none" under a saved emergency_dial, the chat proposes "Take a message" and says why.
const onCallNumberOf = (s: Snapshot): string | null => (topicFromConfig("on_call", s) as any)?.number ?? null;
const ONCALL_LATER = "I'll ask for the on-call number next.";
const NO_ONCALL_NOTE = "No on-call number, so urgent calls become messages that alert you right away.";
// a general account's words (no on-call technician; portal-b.js GEN_WORDS)
const GEN_ONCALL_LATER = "I'll ask for the number to ring next.";
const GEN_NO_ONCALL_NOTE = "No number to ring, so urgent calls become messages that alert you right away.";
const gen = (c: { snap: Snapshot }) => c.snap.niche === "general";
/** The card note / sentence for an emergency_dial answer given before the on-call number is known (undefined = none needed). */
const onCallLater = (c: Ctx, td: any) => td?.mode === "emergency_dial" && !onCallNumberOf(c.snap) && !laterHas(c.snap, c.state, "on_call")
  ? (gen(c) ? GEN_ONCALL_LATER : ONCALL_LATER) : undefined;
/** "Call my number for urgent calls" was just saved and no number is known or refused yet: the number is asked next. */
function askNumberNext(c: Ctx) {
  if ((topicFromConfig("after_hours", c.snap) as any)?.mode === "emergency_dial" && !onCallNumberOf(c.snap) && !laterHas(c.snap, c.state, "on_call")
      && topicsFor(c.snap.niche).includes("on_call")) c.state.revisit = "on_call";
}
/** After the on-call answer is saved or skipped: a saved emergency_dial with no number gets a "Take a message" card and one
 *  sentence saying why. true = the card (and its sentence) was added; the customer confirms it like any other card. */
async function afterOnCall(c: Ctx, lead: string): Promise<boolean> {
  if (onCallNumberOf(c.snap) || !topicAnswered("after_hours", c.snap, c.state)) return false;
  if ((topicFromConfig("after_hours", c.snap) as any)?.mode !== "emergency_dial") return false;
  c.state.revisit = "after_hours";   // a done topic shown again; confirming (or a skip/switch) clears the revisit
  const r = await proposeFlow(c, "after_hours", { mode: "message_only" }, gen(c) ? GEN_NO_ONCALL_NOTE : NO_ONCALL_NOTE);
  if (!r.ok) { c.state.revisit = null; log(c, "setup_after_hours_recheck_failed", { reason: reasonCode(r.reason) }); return false; }
  log(c, "setup_after_hours_recheck", { from: "emergency_dial", to: "message_only" });
  c.text.push(`${lead ? lead + " " : ""}Your after-hours setting says to call your ${gen(c) ? "number for urgent calls" : "on-call number"}, but there isn't one, so after hours the receptionist would take a message instead and alert you right away.`);
  return true;
}

/** The starter card chose "Take a message" only because there was no number to call (its playbook's usual choice is to call
 *  for emergencies). Once the owner adds a number, that choice is offered as a card they confirm: it makes their phone ring
 *  after hours, so it is never switched on silently. */
async function afterNumber(c: Ctx, lead: string): Promise<boolean> {
  if (!c.state.ah_no_number || !onCallNumberOf(c.snap)) return false;
  c.state.ah_no_number = false;
  if ((topicFromConfig("after_hours", c.snap) as any)?.mode !== "message_only") return false;
  c.state.revisit = "after_hours";
  const r = await proposeFlow(c, "after_hours", { mode: "emergency_dial" });
  if (!r.ok) { c.state.revisit = null; return false; }
  c.text.push(`${lead ? lead + " " : ""}Now that there's ${gen(c) ? "a number to ring" : "an on-call number"}, the receptionist can also call it after hours for ${gen(c) ? "urgent calls" : "emergencies"}. Want that?`);
  return true;
}

/** A general account's neutral wording where today's question speaks of jobs, visits, on-call or emergencies (the fallback
 *  when its playbook has no question of its own). */
function generalAsk(topic: Topic): string | null {
  switch (topic) {
    case "services": return "What should the receptionist book for you?";
    case "meeting": return "Where do your appointments happen?";
    case "area": return "Do you go to your customers? If so, which cities or ZIP codes? If they come to you, say skip.";
    case "on_call": return "Is there a number we should ring when a caller asks for a person or something is urgent?";
    case "emergency": return "Which words should count as urgent for your business, if any? Tell me yours, or say \"no urgent words\".";
    case "calendar": return "Now your calendar, so the receptionist can book appointments. Which do you use?";
    default: return null;
  }
}
/** Today's wording of each question (the fallback when the playbook has none, and the wording of "legacy" conversations). */
function defaultAsk(c: Ctx, topic: Topic): string {
  const s = c.snap, email = (s.cfg?.notify?.email ?? [])[0];
  const g = s.niche === "general" ? generalAsk(topic) : null;
  if (g) return g;
  switch (topic) {
    case "services": return "What jobs should the receptionist book for you?";
    case "re_leads": return "Which leads call you: buyers, sellers, renters, investors?";
    case "area": return s.niche === "real_estate" ? "Which areas do you cover? Cities, neighborhoods or ZIP codes are fine." : "Where do you work? Cities or ZIP codes are fine.";
    case "re_screening": return "What should every caller be asked? For example their timeline, pre-approval, budget, the neighborhoods they want, or the address they're selling.";
    case "hours": return "When is someone usually there to answer?";
    case "after_hours": return "After hours, what should happen when someone calls?";
    case "prices": return "Should the receptionist mention any prices, like a service-call fee?";
    case "faq": return "What do callers ask you most? Give me a question and your answer. A few is plenty.";
    case "alerts": return `Who should hear about new leads right away?${email ? ` I have ${email}.` : ""} Add a mobile number for text alerts?` +
      (s.texting_on ? "" : " (Texts start once business texting is approved; until then alerts come by email.)");
    case "on_call": return "Is there an on-call number we should call for emergencies?";
    case "emergency": return s.niche === "real_estate" ? "Which words should count as urgent? For example \"locked out\", \"water leak\", \"no heat\". Tell me yours, or say \"use those\"."
      : "Which words should count as an emergency? People often say \"flooding\", \"burst pipe\", \"gas smell\", \"no heat\". Tell me yours, or say \"use those\".";
    case "calendar": return "Now your calendar, so the receptionist can book visits. Which do you use?";
    case "tools": return "Do you use other tools, like a CRM or Zapier? We can send each new lead to them.";
    default: return "";
  }
}
const lowerFirst = (t: string) => t.charAt(0).toLowerCase() + t.slice(1);
const NO_NUMBER_RX = /^(?:no|none|nope|no (?:second )?number(?: to ring)?|no on-call number|(?:no(?: number)?,? )?just take messages)[\s.!]*$/i;
const NO_URGENT = { label: "No urgent words", text: "no urgent words" };
const NO_URGENT_RX = /^(?:no|none|nope|no urgent words?|no words|nothing(?: is)? urgent|nothing|not really|no thanks)[\s.!]*$/i;
/** A choice question's options, the playbook's recommended one first ("(most common)"). */
function choiceOptions(c: Ctx, topic: "after_hours" | "calendar", base: Array<[string, string]>): Array<[string, string]> {
  const opts = base.map(([k, l]) => [`${topic}:${k}`, l] as [string, string]);
  const rec = c.pb ? topicPlan(c.pb, topic)?.recommend : null;
  const i = opts.findIndex(([id]) => id === rec);
  if (i >= 0) { const [r] = opts.splice(i, 1); opts.unshift([r[0], `${r[1]} (most common)`]); }
  return opts;
}
/** The meeting type options, the playbook's usual one first ("(most common)"); "remote" (phone or video) suggests phone. */
function meetingOptions(c: Ctx): Array<[string, string]> {
  const opts = MEETING_TYPES.map(([k, l]) => [`meeting:${k}`, l] as [string, string]);
  const usual = c.pb?.location_mode === "remote" ? "phone" : c.pb?.location_mode;
  const i = opts.findIndex(([id]) => id === `meeting:${usual}`);
  if (i >= 0) { const [r] = opts.splice(i, 1); opts.unshift([r[0], `${r[1]} (most common)`]); }
  return opts;
}
/** A topic's mode for this account: the playbook's, except the area of a general account, which follows where its appointments
 *  happen (the owner's choice, booking.location_mode): asked only at the customer's address, never at the business, by
 *  phone or by video call (the playbook's mode when nothing is chosen yet, "auto"). */
function modeOf(c: Ctx, topic: Topic): string | undefined {
  if (topic === "area" && c.snap.niche === "general") {
    const m = c.snap.cfg?.booking?.location_mode;
    if (m === "customer_site") return "ask";
    if (["business_site", "remote", "phone", "video"].includes(m)) return "skip";
  }
  return c.pb ? topicPlan(c.pb, topic)?.mode : undefined;
}
/** The playbook's topics that do not apply (mode skip, skippable topics only) are passed without a question; tools is
 *  saved as skipped like the "No, skip this" button. Never a topic the customer is revisiting or already gave an answer for. */
async function skipNotApplicable(c: Ctx): Promise<void> {
  for (let n = 0; n < 4 && c.pb; n++) {
    const topic = currentTopic(c.snap, c.state);
    if (!topic || !SKIPPABLE.includes(topic) || modeOf(c, topic) !== "skip" || c.state.revisit === topic || c.state.drafts?.[topic]) return;
    if (topic === "tools") {
      const item = itemOf(c.snap, "tools");
      if (!item) return;
      await write(c, item, "done", { skipped: true, zapier_webhook_url: null }); await reload(c);
    } else (c.state.skipped ??= []).push(topic);
    log(c, "setup_topic_not_applicable", { topic, playbook: c.pb.id });
  }
}

// ------------------------------------------------------------------ the starter card (2026-12-04)
// Right after the kind of business is known: ONE card with the playbook's usual choices (services, where appointments happen
// and how long one lasts, lead types and caller questions for real estate, after hours, urgent words) and lead alerts to the
// e-mail on file. "Use this" saves it in one tap; "Change something" lists its items, saves the others and opens the one the
// owner names. Server text and server data only: no model call. Stored as one proposal per checklist step (topics
// starter_faq / starter_hours / starter_alerts), so "Use this" writes the stored copies and a step changed in the forms
// meanwhile shows the card again. A topic the playbook has no usual choice for is asked on its own, as before.
const STARTER_NOTE = "You can change any of this later, here in the chat or in the forms.";
const STARTER_NO_NUMBER = "After hours the receptionist takes a message and alerts you right away. Add an on-call number later and it can call you for emergencies.";
const GEN_STARTER_NO_NUMBER = "After hours the receptionist takes a message and alerts you right away. Add a number to ring later and it can call you for urgent calls.";
const STARTER_REST = "Here's the rest of the starter setup.";
const starterOpen = (st: Record<string, any>) => !!(st.starter && typeof st.starter === "object" && Array.isArray(st.starter.ids));
interface StarterPart { topic: Topic; patch: Record<string, any> }
/** STARTER_TOPICS in card order, plus the prices preset of the professions that have one. */
const STARTER_ORDER: Topic[] = ["services", "meeting", "re_leads", "re_screening", "prices", "after_hours", "alerts", "emergency"];
/** The starter's answers for the topics that are not answered yet (and that the owner did not ask to change on their own). */
function starterParts(c: Ctx, without: string[] = []): { parts: StarterPart[]; noNumber: boolean } {
  const s = c.snap, parts: StarterPart[] = [];
  let noNumber = false;
  for (const topic of STARTER_ORDER) {
    if (!topicsFor(s.niche).includes(topic) || !itemOf(s, TOPIC_ITEM[topic]) || !unanswered(s, c.state, topic)) continue;
    if (without.includes(topic) || c.state.drafts?.[topic]) continue;
    const tp = c.pb ? topicPlan(c.pb, topic, s.niche) : null;
    let td: any = null;
    switch (topic) {
      // "no prices by phone" where the profession calls for it (insurance, lending): the playbook's preset, saved with the rest
      case "prices": if (tp?.mode === "preset") td = tp.suggest ?? null; break;
      case "services": {
        const jt = s.cfg?.booking?.job_types;
        const signup = s.niche === "real_estate" && (!c.pb || c.pb.id === INDEX.detection.signup_niche[s.niche]) && Array.isArray(jt) && jt.length;
        td = signup ? { items: jt } : tp?.suggest ?? null;
        break;
      }
      case "meeting": {
        const usual = c.pb?.location_mode === "remote" ? "phone" : c.pb?.location_mode;
        if (!MEETING_TYPES.some((m) => m[0] === usual)) break;   // "auto": the owner chooses
        const min = s.cfg?.booking?.slot_minutes ?? 30;
        td = { mode: usual, ...(usual !== "customer_site" && MEETING_MINUTES.includes(min) ? { minutes: min } : {}) };
        break;
      }
      case "re_leads": case "re_screening": case "emergency": td = tp?.suggest ?? null; break;
      case "after_hours": {
        const mode = String(tp?.recommend ?? "").replace(/^after_hours:/, "");
        if (!mode) break;
        // "call my number for emergencies" needs a number; without one the runtime takes a message, so the card says that
        if (mode === "emergency_dial" && !onCallNumberOf(s)) { noNumber = true; td = { mode: "message_only" }; }
        else td = { mode };
        break;
      }
      case "alerts": { const cur: any = topicFromConfig("alerts", s); if (cur?.emails?.length) td = cur; break; }
    }
    if (!td) continue;
    const conv = topicToData(topic, td, s);
    if (conv.ok) parts.push({ topic, patch: conv.patch });
  }
  return { parts, noNumber };
}
/** The starter parts per checklist step: the full step data (every other key fresh from the live config) + its topics. */
function starterItems(c: Ctx, parts: StarterPart[]): Array<{ item: Item; topics: Topic[]; data: Record<string, any> }> {
  const out: Array<{ item: Item; topics: Topic[]; data: Record<string, any> }> = [];
  for (const part of parts) {
    const item = itemOf(c.snap, TOPIC_ITEM[part.topic])!;
    let g = out.find((x) => x.item.key === item.key);
    if (!g) { g = { item, topics: [], data: { ...fromConfig(item.key, c.snap.cfg, item.data, c.snap.niche), via: "setup_assistant" } }; out.push(g); }
    g.topics.push(part.topic);
    Object.assign(g.data, part.patch);
  }
  for (const g of out) {
    if (g.item.key === "alerts" && g.data.emergency) g.data.emergency = { keywords: g.data.emergency.keywords ?? [], dial: g.data.on_call_number ?? null };
    g.data = withAccount(c, g.item, g.data);
    g.data.setup_confirmed = { ...(g.item.data.setup_confirmed ?? {}), ...Object.fromEntries(g.topics.map((t) => [t, "pending"])) };
  }
  return out;
}
function starterCard(c: Ctx, parts: StarterPart[], noNumber: boolean, id: string, saved: boolean) {
  const fields = parts.flatMap((p) => cardFor(p.topic, p.patch, c.snap).fields).filter((f) => !(f.key === "sms" && !(f.value ?? []).length));
  const note = [noNumber ? (gen(c) ? GEN_STARTER_NO_NUMBER : STARTER_NO_NUMBER) : "", STARTER_NOTE].filter(Boolean).join(" ");
  return { type: "summary_card", proposal_id: id, topic: "starter", item_key: TOPIC_ITEM[parts[0].topic], title: "Starter setup", status: saved ? "confirmed" : "pending",
    fields, note, actions: saved ? [{ id: "change", label: "Change" }] : [{ id: "confirm", label: "Use this" }, { id: "change", label: "Change something" }] };
}
/** Old starter proposals that are still pending are replaced (a newer starter card, or its items saved another way). */
async function dropStarter(c: Ctx) {
  for (const p of c.pending.filter((x) => x.topic.startsWith("starter_"))) {
    await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "superseded", "replaced", c.seq).catch(() => {});
  }
  c.pending = c.pending.filter((x) => !x.topic.startsWith("starter_"));
}
/** One card waits for an answer at a time: another card (a single topic the owner answered or changed) replaces a starter
 *  card that is still waiting; the rest of the starter setup is shown again once that card is answered. */
async function shelveStarter(c: Ctx) {
  if (!starterOpen(c.state)) return;
  await dropStarter(c);
  c.state.starter = null;
}
/** Show the starter card when it can answer at least two open topics. true = shown (the turn's question). */
async function offerStarter(c: Ctx, lead: string): Promise<boolean> {
  if (c.state.starter === "done" || c.state.revisit || c.state.excluded) return false;
  const { parts, noNumber } = starterParts(c);
  const groups: ReturnType<typeof starterItems> = [];
  for (const g of starterItems(c, parts)) {
    try { await c.deps.db.preview(g.item.id, g.data, null); groups.push(g); }
    catch (e) { log(c, "setup_starter_part_refused", { item: g.item.key, code: e instanceof DbError ? e.code.slice(0, 60) : "error" }); }
  }
  const kept = parts.filter((p) => groups.some((g) => g.topics.includes(p.topic)));
  if (kept.length < 2) { if (starterOpen(c.state)) { await dropStarter(c); } c.state.starter = "done"; return false; }
  await dropStarter(c);
  const again = !!c.state.starter_shown;
  const ids = groups.map(() => crypto.randomUUID());
  c.blocks.push(starterCard(c, kept, noNumber, ids[0], false));
  for (const [i, g] of groups.entries()) {
    c.out.proposals.push({ id: ids[i], topic: `starter_${g.item.key}`, item_key: g.item.key, data: g.data, base_hash: await baseHash(g.item, c.snap.cfg), msg_index: 0 });
  }
  c.state.starter = { ids, topics: kept.map((p) => p.topic), no_number: noNumber };
  c.state.starter_shown = true; c.state.asked_first = true;
  c.state.last_card = { proposal_id: ids[0], topic: "starter" }; c.state.changing = null; c.state.offered = null;
  const what = c.pb && c.pb.id !== INDEX.detection.fallback ? ` with the usual choices for ${tradeName(c.pb)}` : "";
  c.text.push(`${lead ? lead + " " : ""}${again ? STARTER_REST : `Here's a starter setup${what}. Use it as it is, or change something.`}`);
  c.hint = "Or tell me what to change";
  log(c, "setup_starter_shown", { topics: c.state.starter.topics, again });
  return true;
}
/** "Use this": every stored starter proposal is written (the stored copies; a step that changed since shows the card again). */
async function starterConfirm(c: Ctx, typed: boolean): Promise<boolean> {
  const st = c.state.starter, ids: string[] = starterOpen(c.state) ? st.ids : [];
  const ps = c.pending.filter((p) => ids.includes(p.id));
  if (!ps.length) return false;
  if (typed && c.state.last_card?.proposal_id !== ids[0]) { log(c, "setup_confirm_rejected", { reason: "not_latest_card" }); return false; }
  if (c.seq === null || ps.some((p) => p.shown_seq >= c.seq!)) { log(c, "setup_confirm_rejected", { reason: "before_card" }); return false; }
  for (const p of ps) {
    const item = itemOf(c.snap, p.item_key);
    if (item && await baseHash(item, c.snap.cfg) === p.base_hash) continue;
    c.state.last_card = null;
    c.text.push("Your settings changed since I showed this card (maybe in the form), so here it is again with the latest values.");
    c.state.starter_shown = false;
    await askNext(c);
    return true;
  }
  const t = new Date(now(c)).toISOString();
  let failed = false;
  for (const p of ps) {
    const item = itemOf(c.snap, p.item_key)!;
    const topics = Object.keys(p.data.setup_confirmed ?? {}).filter((k) => p.data.setup_confirmed[k] === "pending" && isTopic(k)) as Topic[];
    const data = { ...p.data, setup_confirmed: { ...p.data.setup_confirmed, ...Object.fromEntries(topics.map((k) => [k, t])) }, confirmed_at: t };
    try {
      await write(c, item, itemStatusAfter(item, topics, c.snap, c.state), data);
      await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "confirmed", null, c.seq);
      for (const k of topics) (c.state.attempts ??= {})[k] = 0;
    } catch (e) {
      const code = e instanceof DbError ? e.code : "write_failed";
      failed = true;
      await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "failed", code.slice(0, 120), c.seq).catch(() => {});
      log(c, "setup_confirm_failed", { code: code.slice(0, 60), topic: p.topic });
      c.blocks.push({ type: "notice", kind: "err", text: settingsErr(code, c.snap.niche) });
    }
  }
  log(c, "setup_starter_saved", { topics: st.topics, failed });
  c.state.starter_topics = st.topics; c.state.ah_no_number = !!st.no_number && !failed;
  c.state.starter = "done"; c.state.last_card = null; c.state.changing = null;
  await reload(c);
  await askNext(c, failed ? "Some of that didn't save, so let's go through it:" : "Saved.");
  return true;
}
/** "Change something" on the starter card: its items as choices. */
function starterChangeAsk(c: Ctx) {
  const topics: Topic[] = (starterOpen(c.state) ? c.state.starter.topics : c.state.starter_topics ?? []).filter((t: string) => isTopic(t));
  if (!topics.length) { c.text.push("Tell me what you'd like to change."); return; }
  c.state.last_card = starterOpen(c.state) ? c.state.last_card : null;
  c.text.push(starterOpen(c.state) ? "Which one should I change? I'll save the others as shown." : "Which one should I change?");
  choices(c, "starter", topics.map((t) => [`starter:${t}`, titleFor(t, c.snap.niche)]));
  c.hint = "Pick one above";
}
/** The owner named the starter item to change: the others are saved as shown (a click on a server-issued option), then the
 *  named one is asked on its own. After the starter was saved, the named item is simply opened again. */
async function starterChange(c: Ctx, topic: Topic) {
  if (!starterOpen(c.state)) { c.state.revisit = topic; c.state.last_card = null; return askNext(c, "Sure."); }
  const { parts, noNumber } = starterParts(c, [topic]);
  const t = new Date(now(c)).toISOString(), saved: StarterPart[] = [];
  for (const g of starterItems(c, parts)) {
    const data = { ...g.data, setup_confirmed: { ...g.data.setup_confirmed, ...Object.fromEntries(g.topics.map((k) => [k, t])) }, confirmed_at: t };
    const status = itemStatusAfter(g.item, g.topics, c.snap, c.state);
    try { await c.deps.db.preview(g.item.id, data, status); await write(c, g.item, status, data); saved.push(...parts.filter((p) => g.topics.includes(p.topic))); }
    catch (e) { log(c, "setup_starter_part_refused", { item: g.item.key, code: e instanceof DbError ? e.code.slice(0, 60) : "error" }); }
  }
  await dropStarter(c);
  if (saved.length) c.blocks.push(starterCard(c, saved, noNumber && saved.some((p) => p.topic === "after_hours"), crypto.randomUUID(), true));
  log(c, "setup_starter_saved", { topics: saved.map((p) => p.topic), changed: topic });
  c.state.starter_topics = saved.map((p) => p.topic); c.state.ah_no_number = noNumber && saved.some((p) => p.topic === "after_hours");
  c.state.starter = "done"; c.state.last_card = null; c.state.revisit = topic;
  await reload(c);
  await askNext(c, saved.length ? "Saved the others." : "");
}

// ------------------------------------------------------------------ answers the server reads itself (no model, no second tap)
/** Save one topic at once and show it as a saved card with "Change". false = not saved (the caller falls back). */
async function saveDirect(c: Ctx, topic: Topic, td: any, note?: string): Promise<boolean> {
  const s = c.snap, item = itemOf(s, TOPIC_ITEM[topic]);
  if (!item || !topicsFor(s.niche).includes(topic) || !DATA_TOPICS.includes(topic)) return false;
  const conv = topicToData(topic, td, s);
  if (!conv.ok) return false;
  const t = new Date(now(c)).toISOString();
  const data: Record<string, any> = { ...withAccount(c, item, fullItemData(topic, conv.patch, item, s)), confirmed_at: t };
  data.setup_confirmed = { ...(item.data.setup_confirmed ?? {}), [topic]: t };
  const status = itemStatusAfter(item, topic, s, c.state);
  try { await c.deps.db.preview(item.id, data, status); await write(c, item, status, data); }
  catch (e) { log(c, "setup_direct_refused", { topic, code: e instanceof DbError ? e.code.slice(0, 60) : "error" }); return false; }
  for (const p of c.pending.filter((x) => x.topic === topic)) await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "superseded", "replaced", c.seq).catch(() => {});
  await shelveStarter(c);
  const card = cardFor(topic, conv.patch, s, note ?? conv.note);
  c.blocks.push({ type: "summary_card", proposal_id: crypto.randomUUID(), topic, item_key: item.key, title: card.title, status: "confirmed", fields: card.fields,
    ...(card.note ? { note: card.note } : {}), actions: [{ id: "change", label: "Change" }] });
  c.state.last_card = null; c.state.changing = null;
  if (c.state.revisit === topic) c.state.revisit = null;
  if (c.state.drafts?.[topic]) delete c.state.drafts[topic];
  (c.state.attempts ??= {})[topic] = 0;
  log(c, "setup_saved_direct", { topic, item: item.key, status });
  await reload(c);
  return true;
}
const HOURS_CHIPS = ["Mon–Fri 9 to 5", "Mon–Fri 8 to 5", "Mon–Sat 9 to 6"];
const RE_ASK_WORDS: Array<[string, RegExp]> = [["timeline", /timeline/i], ["preapproval", /pre-?approval/i], ["budget", /budget/i], ["areas", /neighbo|areas/i], ["property", /address|property/i]];
const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();
/** What the server reads from a message on its own for the current topic: a quick reply's own words (the playbook's chips and
 *  the fixed ones) or opening hours written plainly. null = the model reads the message. */
function serverAnswer(c: Ctx, topic: Topic | null, raw: string): { td: any; lead?: string } | null {
  if (!topic) return null;
  const text = raw.trim(), tp = c.pb ? topicPlan(c.pb, topic, c.snap.niche) : null;
  const chip = (tp?.chips ?? []).find((x) => same(x.text, text));
  switch (topic) {
    case "hours": {
      // a first answer only: with hours saved already or a card waiting, "saturday 8 to noon" changes them (it is not the whole
      // week), so the model reads it and the owner confirms its card
      if (topicAnswered("hours", c.snap, c.state) || c.state.changing === "hours" || c.pending.some((p) => p.topic === "hours")) return null;
      const h = parseHoursText(text);
      return h ? { td: h } : null;
    }
    case "services":
      if (!chip) return null;
      return /^use (?:these|those)\b/i.test(chip.text) ? (tp?.suggest ? { td: tp.suggest } : null)
        : { td: { items: chip.text.split(",").map((x) => x.trim()).filter(Boolean).map((x) => x.charAt(0).toUpperCase() + x.slice(1)) } };
    case "emergency":
      if (c.plan.emptyUrgency && NO_URGENT_RX.test(text)) return { td: { keywords: [] }, lead: "OK, no urgent words. You can add some later." };
      return chip && /^use (?:these|those)\b/i.test(chip.text) && tp?.suggest ? { td: tp.suggest } : null;
    case "on_call":
      return NO_NUMBER_RX.test(text) || (chip && /^no\b/i.test(chip.text)) ? { td: { number: null }, lead: gen(c) ? "OK, no number to ring." : "OK, no on-call number." } : null;
    case "prices": return chip && /^no prices\b/i.test(chip.text) ? { td: { mention: false, items: [] }, lead: "OK, no prices on the phone." } : null;
    case "alerts": {
      const cur: any = topicFromConfig("alerts", c.snap);
      return same(text, "just email") && cur?.emails?.length ? { td: { ...cur, mobiles: [] } } : null;
    }
    case "re_leads": { if (!chip) return null; const types = RE_LEAD_TYPES.map((r) => r[0]).filter((k) => new RegExp(`\\b${k}\\b`, "i").test(chip.text)); return types.length ? { td: { types } } : null; }
    case "re_screening": { if (!chip) return null; const ask = RE_ASK_WORDS.filter(([, rx]) => rx.test(chip.text)).map(([k]) => k); return ask.length ? { td: { ask } } : null; }
    default: return null;
  }
}

// ------------------------------------------------------------------ "add later" (one closing message before call forwarding)
const LATER_LABEL: Record<string, [string, string]> = { area: ["Add your service area", "Add the areas you cover"], prices: ["Add prices", "Add prices"],
  faq: ["Add questions & answers", "Add questions & answers"], on_call: ["Add an on-call number", "Add a number to ring"], tools: ["Connect other tools", "Connect other tools"] };
const LATER_TEXT = "That's everything your receptionist needs. Optional extras are below: add one now, or any time later here or in the checklist.";
// With no questions & answers yet the closing message must not say nothing is missing (tester's calls 2026-12-30: an empty FAQ,
// every caller question became a message). They stay optional and never hold up go-live.
const LATER_TEXT_NO_FAQ = "Your receptionist has the basics. It has no prepared answers yet, so when a caller asks a question it takes a message. " +
  "Add questions & answers below, or another extra, now or any time later here or in the checklist.";
const LATER_MORE = "Want to add anything else?";
/** The optional topics this account can still add (not answered, and not ruled out by its playbook or meeting type). */
function laterOpen(c: Ctx): Topic[] {
  return LATER_TOPICS.filter((t) => topicsFor(c.snap.niche).includes(t) && !laterHas(c.snap, c.state, t) && modeOf(c, t) !== "skip");
}
/** Said once, when the setup reaches call forwarding (and again right after the owner added one of them from this list). */
function offerLater(c: Ctx, lead: string): boolean {
  if (c.state.later_offered && !c.state.later_more) return false;
  const again = !!c.state.later_offered;
  c.state.later_offered = true; c.state.later_more = false;
  const open = laterOpen(c);
  if (!open.length) return false;
  c.text.push(`${lead ? lead + " " : ""}${again ? LATER_MORE : open.includes("faq") ? LATER_TEXT_NO_FAQ : LATER_TEXT}`);
  choices(c, "later", open.map((t) => [`later:${t}`, LATER_LABEL[t][c.snap.niche === "home_services" ? 0 : 1]]));
  return true;
}

/** The receptionist number is bought when the setup reaches call forwarding, not at sign-up (20261204100700_us_number_on_demand.sql):
 *  ask for it as the customer (public.request_my_number: idempotent, the database kicks the purchase), so "on its way" is true
 *  by the time the forwarding card says so. Never in the way of the turn. */
async function requestNumber(c: Ctx): Promise<void> {
  if (c.snap.tenant?.twilio_number || !c.deps.db.requestNumber || c.numberAsked) return;
  c.numberAsked = true;
  try { c.numberStatus = String((await c.deps.db.requestNumber())?.status ?? ""); }
  catch (e) { log(c, "setup_number_request_failed", { error: String((e as Error)?.message ?? e).slice(0, 200) }); }
}

/** Ask for (or show) the current topic. Drafts the model kept for this topic become the card at once. */
async function askNext(c: Ctx, lead = ""): Promise<void> {
  await skipNotApplicable(c);
  c.state.offered = null;
  if (await offerStarter(c, lead)) return;
  const s = c.snap, topic = currentTopic(s, c.state);
  if (!topic || FORWARDING_TOPICS.includes(topic)) await requestNumber(c);
  if ((!topic || FORWARDING_TOPICS.includes(topic)) && offerLater(c, lead)) lead = "";
  const say = (t: string) => c.text.push((lead ? lead + " " : "") + t);
  if (!topic) {
    c.state.last_card = null;
    const gl = goLive(c.open, s);
    if (gl === "live") c.state.said_live = true;
    say(gl === "live" ? LIVE_TEXT
      : gl === "waiting_number" ? "That's everything I can set up for now. Your receptionist's number is on its way; when it appears here, you can send your calls to it."
      : "All required steps are done. We're running automatic test calls against your settings now; you'll be live within minutes and get an email.");
    return;
  }
  const draft = c.state.drafts?.[topic];
  if (draft && DATA_TOPICS.includes(topic)) {
    delete c.state.drafts[topic];
    const r = await proposeFlow(c, topic, draft, topic === "after_hours" ? onCallLater(c, draft) : undefined);
    if (r.ok) { say("From what you told me earlier:"); return; }
  }
  const tp = c.pb ? topicPlan(c.pb, topic, s.niche) : null;
  const ask = tp?.ask ?? defaultAsk(c, topic);
  const first = (t: string) => (c.state.asked_first ? t : `First: ${lowerFirst(t)}`);
  if (tp?.hint) c.hint = tp.hint;
  const chips = (fallback: Ctx["quick"]) => { c.quick.push(...(tp?.chips.length ? tp.chips.map((x) => ({ label: x.label, input: { type: "message" as const, text: x.text } })) : fallback)); };
  // the owner's heads-ups for this kind of business (guardrail owner_flag), once, when the questions-and-answers topic opens
  if (topic === "faq" && c.pb && !c.state.flags_shown) {
    c.state.flags_shown = true;
    for (const f of ownerFlags(c.pb).slice(0, Math.max(0, 5 - c.blocks.length))) c.blocks.push({ type: "notice", kind: "info", text: gen(c) ? generalWords(f) : f });
  }
  // a preset: the playbook's suggestion as a card the owner confirms (real estate keeps the meeting types sign-up gave it)
  if (tp?.mode === "preset" && tp.suggest && DATA_TOPICS.includes(topic)) {
    const jt = s.cfg?.booking?.job_types;
    const td = topic === "services" && c.pb.id === INDEX.detection.signup_niche[s.niche] && Array.isArray(jt) && jt.length ? { items: jt } : tp.suggest;
    const note = tp.why ?? (topic !== "services" ? undefined : s.niche === "real_estate" ? "These are the usual meeting types. Keep these, or tell me yours."
      : "These are the usual ones. Keep these, or tell me yours.");
    const r = await proposeFlow(c, topic, td, note);
    if (r.ok) { say(first(ask)); c.state.asked_first = true; return; }
  }
  switch (topic) {
    case "services":
      if (!c.pb && s.niche === "real_estate" && Array.isArray(s.cfg?.booking?.job_types) && s.cfg.booking.job_types.length) {
        const r = await proposeFlow(c, "services", { items: s.cfg.booking.job_types }, "These are the usual meeting types. Keep these, or tell me yours.");
        if (r.ok) { say("First: which meetings should the receptionist book? I've started with the usual ones."); return; }
      }
      say(first(ask)); chips([]);
      break;
    case "after_hours": say(ask); choices(c, "after_hours", choiceOptions(c, "after_hours", afterHoursFor(s.niche))); break;
    case "meeting": say(first(ask)); choices(c, "meeting", meetingOptions(c)); break;
    case "alerts":
      say(defaultAsk(c, topic));   // the e-mail on file and the texting status are server facts: today's wording
      if ((s.cfg?.notify?.email ?? [])[0]) c.quick.push({ label: "Just email", input: { type: "message", text: "just email" } });
      break;
    case "on_call": say(ask); chips([gen(c) ? { label: "No number to ring", input: { type: "message", text: "No number to ring" } }
      : { label: "No on-call number", input: { type: "message", text: "No on-call number" } }]); break;
    case "emergency":
      say(ask); chips([]);
      if (c.plan.emptyUrgency) c.quick.push({ label: NO_URGENT.label, input: { type: "message", text: NO_URGENT.text } });
      break;
    case "calendar":
      say(ask);
      choices(c, "calendar", choiceOptions(c, "calendar", [["google", "Google Calendar"], ...(appleCalendar.on ? [["apple", "Apple Calendar (iCloud)"] as [string, string]] : []), ["messages_only", "No calendar: take messages only"]]));
      break;
    case "tools":
      say(ask);
      choices(c, "tools", [["tools:skip", "No, skip this"], ["tools:zapier", "Yes, I have a Zapier webhook"]]);
      break;
    case "business_phone": {
      const biz = s.cfg?.business?.main_phone;
      if (biz) {
        say(`Last step: call forwarding. Your business number is ${fmtPhone(biz)}. Is that the number your customers call?`);
        c.quick.push({ label: "Yes", input: { type: "message", text: "yes" } }, { label: "No, it's another number", input: { type: "message", text: "no, it's another number" } });
      } else say("Last step: call forwarding. What's the number your customers call?");
      break;
    }
    case "carrier": say("You can change who the line is with in the card below."); testBlock(c); break;   // only on a revisit: the card asks it
    case "test_call": testCallStep(c, say); break;
    case "hours": say(first(ask)); chips([]); if (!c.quick.length) c.quick.push(...HOURS_CHIPS.map((x) => ({ label: x, input: { type: "message" as const, text: x } }))); break;
    default: say(ask); chips([]);   // re_leads, area, re_screening, prices, faq
  }
  c.state.asked_first = true;
}
// The forwarding card (the portal's forwarding.js, mounted by the test_call action): who the line is with, "Only calls I miss"
// or "Every call", the code with Copy, and the automatic check call. One card per message; the older
// forwarding_instructions action is not sent any more (the card holds the steps).
function forwardingBlock(c: Ctx) { testBlock(c); }
function testBlock(c: Ctx) {
  const it = itemOf(c.snap, "forward_calls");
  if (it && !c.blocks.some((b) => b?.type === "action" && b.action === "test_call")) {
    c.blocks.push({ type: "action", action: "test_call", item_id: it.id, number: c.snap.tenant?.twilio_number ?? null, state: testState(c.snap, now(c)) });
  }
}
/** What the forwarding step shows the owner, in the chat's words: passed is said by what was really proven. */
function forwardingPassedText(c: Ctx): string {
  const d = itemOf(c.snap, "forward_calls")?.data ?? {};
  return d.verified === "own_number" ? "Done: your receptionist's number is your business number, so every call to it is answered."
    : d.verified === "probe" || d.verified === "forwarded_from" ? "Connected. A call to your business number reached your receptionist."
    : "Saved. It isn't confirmed yet: when you can, tap Check it now in the forwarding step.";
}
/** passed / no_number / skipped / open: the states the chat says something about (the card itself shows every detail) */
function forwardingPhase(c: Ctx): string {
  const st = testState(c.snap, now(c));
  if (st === "passed" || st === "no_number") return st;
  return itemOf(c.snap, "forward_calls")?.data?.skipped_at ? "skipped" : "open";
}
/** the same sentence as the portal's forwarding step (forwarding.js NUMBER_PLAN_OFF) */
const NUMBER_PLAN_OFF = "Your receptionist's number is set up once your plan is active again.";
function testCallStep(c: Ctx, say: (t: string) => void) {
  const num = c.snap.tenant?.twilio_number;
  if (!num) {
    // a plan that is not running (cancelled / paused) keeps its number job deferred: nothing is on its way (NUMBER_PLAN_OFF)
    say(c.numberStatus === "deferred" ? NUMBER_PLAN_OFF
      : "Your receptionist's number isn't ready yet. It usually takes a few seconds; sometimes it waits for our approval. When it appears here, you can send your calls to it.");
    testBlock(c); c.state.last_test = "no_number"; return;
  }
  const phase = forwardingPhase(c);
  say(phase === "skipped" ? "Skipped for now. Your calls won't reach your receptionist until this is done; the card below stays ready."
    : `Now let's send your calls to your receptionist at ${fmtPhone(num)}. The card below takes about a minute, and then we help you check it.`);
  testBlock(c);
  c.state.last_test = phase;
}

// ------------------------------------------------------------------ proposals
type Flow = { ok: true } | { ok: false; reason: string };
/** Converter -> completeness -> provenance -> setup_preview_step (as the customer) -> stored proposal + card. */
async function proposeFlow(c: Ctx, topic: Topic, td: any, note?: string, commit = true): Promise<Flow> {
  const s = c.snap, item = itemOf(s, TOPIC_ITEM[topic]);
  if (!item || !topicsFor(s.niche).includes(topic) || !DATA_TOPICS.includes(topic)) return { ok: false, reason: `${topic} is not a topic of this setup` };
  if (topic === "calendar" && td?.choice === "google") { if (commit) connectCalendar(c, "google"); return { ok: true }; }
  const conv = topicToData(topic, td, s);
  if (!conv.ok) return { ok: false, reason: conv.reason };
  const prov = provenance(topic, td, c.state.prov ?? emptyProv(), s);
  if (prov.length) return { ok: false, reason: "invented: " + prov.slice(0, 3).join("; ") };
  const data = withAccount(c, item, fullItemData(topic, conv.patch, item, s));
  const status = topic === "calendar" && conv.patch.booking_mode === "messages_only" ? "done" : null;
  try { await c.deps.db.preview(item.id, data, status); }
  catch (e) { const code = e instanceof DbError ? e.code : "preview_failed"; return { ok: false, reason: `${code}: ${settingsErr(code)}` }; }
  if (!commit) return { ok: true };
  await shelveStarter(c);
  const id = crypto.randomUUID(), card = cardFor(topic, conv.patch, s, note ?? conv.note);
  c.blocks.push({ type: "summary_card", proposal_id: id, topic, item_key: item.key, title: card.title, status: "pending", fields: card.fields,
    ...(card.note ? { note: card.note } : {}), actions: [{ id: "confirm", label: "Looks right" }, { id: "change", label: "Change something" }] });
  c.out.proposals.push({ id, topic, item_key: item.key, data, base_hash: await baseHash(item, s.cfg), msg_index: 0 });
  c.state.last_card = { proposal_id: id, topic };
  c.state.changing = null;
  return { ok: true };
}
/** The faq and alerts steps also carry what setup_account.ts says about the kind of business. Once written (writeAccount)
 *  the step's own data holds those keys and fromConfig rebuilds them from the live config, which wins; the plan only fills a
 *  key the step does not carry yet (a write that failed, retried with the next card). */
const withAccount = (c: Ctx, item: Item, data: Record<string, any>) =>
  (item.key === "faq" ? { ...c.plan.faqExtra, ...data } : item.key === "alerts" ? { ...c.plan.alertsExtra, ...data } : data);
/** What setup_account.ts says to write about the kind of business, sent as soon as the profession is chosen and before any
 *  topic can be skipped (call rules are add-only for the owner's session, so they must go out with the profession). A failed
 *  write is retried on the next turn (state.account_for); a profession with call rules that could not be saved is handed to
 *  a person at once, so the rules never depend on the owner finishing the chat. */
async function writeAccount(c: Ctx): Promise<boolean> {
  let ok = true;
  for (const [key, extra] of [["faq", c.plan.faqExtra], ["alerts", c.plan.alertsExtra]] as const) {
    const item = itemOf(c.snap, key);
    if (!item) continue;
    if (!Object.keys(extra).length) continue;
    const data = { ...fromConfig(item.key, c.snap.cfg, item.data, c.snap.niche), ...extra };
    try { await c.deps.db.preview(item.id, data, null); await write(c, item, null, data); await reload(c); }
    catch (e) { ok = false; log(c, "setup_account_write_failed", { item: key, code: e instanceof DbError ? e.code.slice(0, 60) : "error" }); }
  }
  if (ok) c.state.account_for = c.pb?.id ?? null;
  else if (c.plan.callRules.length && c.state.account_help !== c.pb?.id) {
    c.state.account_help = c.pb?.id ?? null;
    await requestHelp(c, `The setup chat could not save the profession call rules ${c.plan.callRules.join(", ")} for this account. Please set them with admin_set_call_rules.`, true);
  }
  return ok;
}
/** Google: the OAuth button. Apple: the button that opens the Apple Calendar form (Apple Account e-mail + app-specific
 *  password). The form posts to the calendar-apple Edge Function; what is typed there never passes through this chat,
 *  so it is never stored in the conversation and never sent to the model. */
function connectCalendar(c: Ctx, provider: "google" | "apple") {
  if (!c.snap.tenant) { c.text.push("The connect button turns on once your receptionist is set up; we'll email you."); return; }
  c.blocks.push({ type: "action", action: "connect_calendar", provider, tenant_id: c.snap.tenant.id });
}
async function reload(c: Ctx) {
  c.snap = snapshotOf(c.open, await c.deps.db.rows(c.req.userId, c.open.client.id));
  c.snap.allow_empty_urgency = c.plan.emptyUrgency;
}
/** Write one item as the customer (update_onboarding_item); our stamps go along. */
async function write(c: Ctx, item: Item, status: string | null, data: Record<string, any>) {
  const t = new Date(now(c)).toISOString();
  await c.deps.db.update(item.id, status, { ...data, via: "setup_assistant", saved_at: t });
  c.wrote = true;
}

/** Confirm a stored proposal: this conversation, pending, shown before this input, base unchanged; writes the stored copy. */
async function confirmFlow(c: Ctx, proposalId: string, typed: boolean): Promise<boolean> {
  const p = c.pending.find((x) => x.id === proposalId);
  if (p && p.topic.startsWith("starter_")) {
    if (await starterConfirm(c, typed)) return true;
    if (typed) return false;
    c.text.push("That card was already saved or replaced by a newer one.");
    return true;
  }
  if (!p) {
    const known = c.open.proposals.find((x) => x.id === proposalId);
    log(c, "setup_confirm_rejected", { reason: known ? `not_pending:${known.status}` : "unknown_proposal", typed });
    if (typed) return false;
    c.text.push(known ? "That card was already saved or replaced by a newer one." : "I couldn't find that card. Here's where we are:");
    if (!known) await askNext(c);
    return true;
  }
  if (typed && c.state.last_card?.proposal_id !== p.id) { log(c, "setup_confirm_rejected", { reason: "not_latest_card" }); return false; }
  if (c.seq === null || p.shown_seq >= c.seq) { log(c, "setup_confirm_rejected", { reason: "before_card" }); return false; }
  const topic = p.topic as Topic, item = itemOf(c.snap, p.item_key);
  if (!item || !isTopic(topic)) { await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "failed", "item_missing", c.seq); return false; }
  if (await baseHash(item, c.snap.cfg) !== p.base_hash) {
    // the forms (or the receptionist tab) changed this step after the card was shown: show it again on the fresh state
    await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "superseded", "base_changed", c.seq);
    c.state.last_card = null;
    const td = topicDataFromItemData(topic, p.data, c.snap);
    c.text.push("Your settings changed since I showed this card (maybe in the form), so here it is again with the latest values.");
    const r = td ? await proposeFlow(c, topic, td) : { ok: false as const, reason: "nothing to show" };
    if (!r.ok) await askNext(c);
    return true;
  }
  const t = new Date(now(c)).toISOString();
  const data = { ...p.data, setup_confirmed: { ...(p.data.setup_confirmed ?? {}), [topic]: t }, confirmed_at: t };
  const status = topic === "calendar" && p.data.booking_mode === "messages_only" ? "done" : itemStatusAfter(item, topic, c.snap, c.state);
  try { await write(c, item, status, data); }
  catch (e) {
    const code = e instanceof DbError ? e.code : "write_failed";
    await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "failed", code.slice(0, 120), c.seq);
    c.state.last_card = null;
    log(c, "setup_confirm_failed", { code: code.slice(0, 60), topic });
    c.blocks.push({ type: "notice", kind: "err", text: settingsErr(code, c.snap.niche) });
    c.blocks.push({ type: "open_form", item_key: item.key, label: "Edit this in the form" });
    c.text.push("That didn't save. What should I change?");
    c.state.changing = topic;
    return true;
  }
  await c.deps.store.decide(c.open.conversation.id, c.lock, p.id, "confirmed", null, c.seq);
  log(c, "setup_confirmed", { topic, item: item.key, status });
  c.state.last_card = null; c.state.changing = null;
  if (c.state.revisit === topic) c.state.revisit = null;
  // appointments at the customer's address: the area question applies again even if it was passed before
  if (topic === "meeting" && p.data.location_mode === "customer_site" && c.state.skipped?.includes("area")) {
    c.state.skipped = c.state.skipped.filter((t: string) => t !== "area");
  }
  (c.state.attempts ??= {})[topic] = 0;
  await reload(c);
  if (topic === "on_call" && (await afterOnCall(c, "Saved.") || await afterNumber(c, "Saved."))) return true;
  if (topic === "after_hours") askNumberNext(c);
  await askNext(c, "Saved.");
  return true;
}

// ------------------------------------------------------------------ inputs without the model
async function choose(c: Ctx, choiceId: string) {
  if (!c.state.offered || !c.state.offered.options.includes(choiceId)) {
    log(c, "setup_choice_rejected", { reason: "not_offered" });
    c.text.push("That option isn't open any more. Here's where we are:");
    return askNext(c);
  }
  const [group, value] = choiceId.split(":");
  c.state.offered = null;
  const direct = async (topic: Topic, patch: any, status: "done" | null) => {   // a click on a server-issued option = the confirmation
    const item = itemOf(c.snap, TOPIC_ITEM[topic])!;
    const data = { ...withAccount(c, item, fullItemData(topic, patch, item, c.snap)), setup_confirmed: { ...(item.data.setup_confirmed ?? {}), [topic]: new Date(now(c)).toISOString() } };
    const st = status ?? itemStatusAfter(item, topic, c.snap, c.state);
    try { await c.deps.db.preview(item.id, data, st); await write(c, item, st, data); }
    catch (e) {
      const code = e instanceof DbError ? e.code : "write_failed";
      c.blocks.push({ type: "notice", kind: "err", text: settingsErr(code, c.snap.niche) }, { type: "open_form", item_key: item.key, label: "Edit this in the form" });
      return false;
    }
    await reload(c);
    return true;
  };
  if (group === "meeting" && MEETING_TYPES.some((m) => m[0] === value)) {
    if (!await direct("meeting", { location_mode: value }, null)) return;
    if (c.state.revisit === "meeting") c.state.revisit = null;
    // at the customer's address: the area question applies again even if it was passed before
    if (value === "customer_site" && c.state.skipped?.includes("area")) c.state.skipped = c.state.skipped.filter((t: string) => t !== "area");
    return askNext(c, `Saved: ${MEETING_TYPES.find((m) => m[0] === value)![1].replace(/:.*$/, "").toLowerCase()}.`);
  }
  if (group === "after_hours") {
    if (!await direct("after_hours", { after_hours: { mode: value } }, null)) return;
    if (c.state.revisit === "after_hours") c.state.revisit = null;
    c.state.ah_no_number = false;
    askNumberNext(c);
    return askNext(c, "Saved.");   // "call my number" without a number: the number is the next question
  }
  if (group === "starter" && isTopic(value)) return starterChange(c, value);
  if (group === "later" && isTopic(value) && LATER_TOPICS.includes(value)) {
    c.state.revisit = value; c.state.last_card = null; c.state.later_more = true;
    return askNext(c);
  }
  if (group === "calendar") {
    if (value === "google") { c.text.push("You'll sign in with Google and allow calendar events only. We never see your password."); return connectCalendar(c, "google"); }
    if (value === "apple" && appleCalendar.on) { c.text.push(APPLE_FORM_TEXT); return connectCalendar(c, "apple"); }
    if (value === "messages_only" && await direct("calendar", { booking_mode: "messages_only", provider: null }, "done")) {
      return askNext(c, "Saved: no calendar, the receptionist takes messages. You can connect one later.");
    }
    return;
  }
  if (group === "tools") {
    if (value === "skip") {
      const item = itemOf(c.snap, "tools");
      if (item) { await write(c, item, "done", { skipped: true, zapier_webhook_url: null }); await reload(c); }
      return askNext(c, "No problem, skipped.");
    }
    c.text.push("Paste your Zapier webhook URL (from Webhooks by Zapier, Catch Hook). It starts with https://");
    return;
  }
  if (group === "carrier" && CARRIER_KEYS.includes(value)) return setCarrier(c, value);
}
async function setCarrier(c: Ctx, carrier: string) {
  const item = itemOf(c.snap, "forward_calls");
  if (!item) return;
  // a display preference, saved without a card like the form does; business_phone goes along fresh (full-item rule)
  const fresh = "business_phone" in item.data ? { business_phone: c.snap.cfg?.business?.main_phone ?? item.data.business_phone } : {};
  await write(c, item, null, { carrier, ...fresh });
  await reload(c);
  await askNext(c);
}
async function event(c: Ctx, ev: string) {
  await reload(c);
  if (ev === "calendar_returned") {
    const it = itemOf(c.snap, "calendar");
    if (it?.status === "done") return askNext(c, `${it.data.provider === "apple" ? "Apple Calendar" : "Google Calendar"} connected.`);
    c.text.push("The calendar didn't connect. You can try again, or choose another option.");
    return askNext(c);
  }
  if (ev === "test_started" || ev === "test_changed") {
    await requestNumber(c);   // the forwarding card is on screen (a conversation from before the number on demand, too)
    const st = forwardingPhase(c);
    if (ev === "test_changed" && st === c.state.last_test) return;   // the card shows every step itself: nothing new to say
    if (st === "passed") { c.state.last_test = st; return askNext(c, forwardingPassedText(c)); }
    return testCallStep(c, (t) => c.text.push(t));
  }
  if (ev === "forms_saved") {
    const seen: Record<string, string> = c.state.seen ?? {}, nowSeen = seenOf(c.snap);
    const changed = c.snap.items.filter((i) => seen[i.key] && seen[i.key] !== nowSeen[i.key]);
    if (!changed.length) return;
    c.state.last_card = null;
    return askNext(c, `I see you updated ${changed.map((i) => (i.title ?? i.key).toLowerCase()).join(" and ")} in the form.`);
  }
}

// ------------------------------------------------------------------ the playbook (one per conversation, chosen once)
// Order (config/setup_playbooks/index.json detection): excluded audiences first, then the sign-up niche and the business name,
// else one opening question answered without a model call; an unmatched answer gets the generic playbook. The owner may
// correct it once ("I'm actually a…", or the "That's not my kind of business" quick reply). Stored on the conversation row
// (setup_agent_set_playbook); conversations from before playbooks are "legacy" and keep today's wording.
const EXCLUDED_AGAIN = "Our team will contact you about your options. Nothing else is needed from you here.";
const ASK_AGAIN = "No problem. What kind of work do you do? A few words is fine.";
const SECOND_CORRECTION = "I've already changed the kind of business once in this chat, so I've asked our team to check it with you.";
function usePlaybook(c: Ctx, id: string | null, source: string | null, facts: AccountFacts = {}) {
  c.pb = playbookById(id); c.pbMode = c.pb ? "chosen" : "legacy"; c.pbSource = source;
  c.plan = accountPlan(c.pb, c.snap.niche, c.deps.accountSupport ?? SUPPORT_TODAY, { currentTrade: String(c.snap.cfg?.business?.trade ?? ""), ...facts });
  c.snap.allow_empty_urgency = c.plan.emptyUrgency;
}
async function setPlaybook(c: Ctx, id: string, source: PlaybookSource, answer = ""): Promise<boolean> {
  try { await c.deps.store.setPlaybook(c.open.conversation.id, c.lock, { playbook: id, source, excluded: null }); }
  catch (e) { log(c, "setup_playbook_refused", { code: e instanceof DbError ? e.code.slice(0, 60) : "error", playbook: id, source }); return false; }
  const before = c.plan;
  usePlaybook(c, id, source, { answer, replaceTrade: source === "correction" });
  if (source === "correction") c.state.corrected = true;
  log(c, "setup_playbook", { playbook: id, source });
  await writeAccount(c);
  // call rules are add-only for the owner: a correction away from a profession with rules leaves them, so a person removes them
  const dropped = before.callRules.filter((r) => !c.plan.callRules.includes(r));
  if (source === "correction" && dropped.length) {
    await requestHelp(c, `The owner corrected the kind of business in the setup chat; call rules ${dropped.join(", ")} no longer apply and only an admin can remove them.`, true);
  }
  return true;
}
/** An audience we don't serve (health, therapy, legal, veterinary, collections): stop, say so, hand it to a person. No
 *  playbook text and no model call for this conversation from here on. */
async function exclude(c: Ctx, audience: string, source: PlaybookSource) {
  try { await c.deps.store.setPlaybook(c.open.conversation.id, c.lock, { playbook: null, source, excluded: audience }); }
  catch (e) { log(c, "setup_exclude_store_failed", { code: e instanceof DbError ? e.code.slice(0, 60) : "error" }); }
  c.state.excluded = audience; c.state.asking_kind = null; c.state.last_card = null; c.state.offered = null; c.state.drafts = {};
  c.pb = null; c.pbMode = "chosen"; c.quick = []; c.hint = null;
  log(c, "setup_excluded", { audience, source });
  // from the business name the owner told us nothing yet: no "Thanks for telling me"
  c.text.push(source === "business_name" ? EXCLUDED_SAY.replace(/^Thanks for telling me\.\s*/, "From your business name, it looks like your office is one we can't set up yet. ") : EXCLUDED_SAY);
  await requestHelp(c, `Setup assistant stopped: this looks like ${excludedById(audience)?.label ?? audience}, an audience we don't serve yet. Please contact the owner about their options.`, true);
}
function askOpening(c: Ctx, kind: "opening" | "correction", lead = "") {
  c.state.asking_kind = kind;
  c.hint = OPENING.hint;
  c.text.push((lead ? lead + " " : "") + (kind === "opening" ? OPENING.ask : ASK_AGAIN));
}
/** The first open (or any turn of a conversation with no playbook yet): choose from the sign-up facts. true = go on to the
 *  first question; false = the opening question was asked or the setup was stopped. */
async function choosePlaybook(c: Ctx): Promise<boolean> {
  if (c.pbMode !== "pending" || c.state.asking_kind || c.state.excluded) return !c.state.asking_kind && !c.state.excluded;
  const ch = chooseFromProfile(c.snap.business_name, String(c.snap.cfg?.business?.trade ?? ""), c.snap.niche);
  if (ch.kind === "excluded") { await exclude(c, ch.id, "business_name"); return false; }
  if (ch.kind === "ask") { askOpening(c, "opening"); return false; }
  if (!await setPlaybook(c, ch.id, ch.source)) { usePlaybook(c, null, null); return true; }
  if (ch.from === "trade") { c.text.push(fromSignupLine(c.pb)); c.state.guessed = true; }
  else if (ch.source === "business_name" && ch.id !== INDEX.detection.signup_niche[c.snap.niche]) { c.text.push(fromNameLine(c.pb)); c.state.guessed = true; }
  return true;
}
/** The answer to the opening question (or to "what kind of work do you do?" after a correction): server keywords, no model. */
async function answerKind(c: Ctx, text: string) {
  const kind = c.state.asking_kind;
  c.state.asking_kind = null;
  const d = detectAnswer(text, c.snap.niche);
  const source: PlaybookSource = kind === "correction" ? "correction" : d.matched ? "opening_question" : "fallback";
  if (d.kind === "excluded") return exclude(c, d.id, source);
  if (kind === "correction" && c.pb?.id === d.id) { c.text.push(`OK, I'll keep the questions for ${c.pb.trade_label || "your business"}.`); return askNext(c); }
  if (!await setPlaybook(c, d.id, source, text)) { if (c.pbMode === "pending") usePlaybook(c, null, null); return askNext(c); }
  c.text.push(kind === "correction" ? switchedLine(c.pb) : confirmLine(c.pb));
  return askNext(c);
}
/** "I'm actually a…": once per conversation; a second time goes to a person. */
async function correct(c: Ctx, corr: NonNullable<ReturnType<typeof correctionOf>>) {
  if (c.state.corrected || c.pbSource === "correction") {
    c.text.push(SECOND_CORRECTION);
    return requestHelp(c, "The owner says the kind of business is still wrong after one correction in the setup chat.");
  }
  if (corr.kind === "ask") return askOpening(c, "correction");
  if (corr.kind === "excluded") return exclude(c, corr.id, "correction");
  c.state.last_card = null; c.state.changing = null;
  if (!await setPlaybook(c, corr.id, "correction")) { c.text.push(SECOND_CORRECTION); return requestHelp(c, "The setup chat could not switch the kind of business."); }
  c.text.push(switchedLine(c.pb));
  return askNext(c);
}

// ------------------------------------------------------------------ typed messages: the model
const SOFT: string[] = ["refusal", "max_tokens", "bad_output"];
async function callModel(c: Ctx, userText: string, topic: Topic | null, repair: string) {
  const m = c.deps.model!;
  const messages = buildModelMessages(c.history, userText, stateText(c, topic, repair ? `REPAIR: ${repair}` : ""), m.wire);
  c.modelCalls++;
  try {
    const r = await m.call(c.pb ? { messages, playbook: playbookBlockOf(c.pb) } : { messages });
    c.usage.input_tokens += r.usage.input_tokens; c.usage.output_tokens += r.usage.output_tokens;
    c.usage.cache_read_input_tokens += r.usage.cache_read_input_tokens; c.usage.cache_creation_input_tokens += r.usage.cache_creation_input_tokens;
    c.usage.cost += r.cost_usd; c.usage.model = r.model;
    log(c, "setup_model_call", { n: c.modelCalls, latency_ms: r.latency_ms, in: r.usage.input_tokens, out: r.usage.output_tokens,
      cache_read: r.usage.cache_read_input_tokens, cache_write: r.usage.cache_creation_input_tokens, key_source: m.keySource });
    return r.output;
  } catch (e) {
    const err = e instanceof SetupModelError ? e : new SetupModelError("unavailable");
    if (err.usage) { c.usage.input_tokens += err.usage.input_tokens; c.usage.output_tokens += err.usage.output_tokens; }
    // the provider's status and error text (e.g. "invalid_request_error: The compiled grammar is too large") hold no customer text
    log(c, "setup_model_error", { kind: err.kind, status: err.status, provider: err.detail, wire: m.wire, key_source: m.keySource });
    throw err;
  }
}
function focusTopics(c: Ctx, ops: any[], focus: Topic | null): Topic[] {
  const t: Topic[] = focus ? [focus] : [];
  for (const op of ops) if (op.op === "switch_topic" && isTopic(op.topic) && topicsFor(c.snap.niche).includes(op.topic)) t.push(op.topic);
  return t;
}
/** Dry run of the proposals for the topic in focus (converter, completeness, provenance, preview); first failure = repair reason. */
async function checkProposals(c: Ctx, ops: any[], focus: Topic | null): Promise<string> {
  const topics = focusTopics(c, ops, focus);
  for (const op of ops) {
    if (op.op !== "propose" || !topics.includes(op.topic)) continue;
    const r = await proposeFlow(c, op.topic, op.data, undefined, false);
    if (!r.ok) return r.reason;
  }
  return "";
}
/** A reply that says nothing: empty, only punctuation or symbols, or a filler token such as "x", "..." or "TODO". */
const FILLER = /^(?:x+|n\/?a|null|none|undefined|reply|string|text|todo|tbd|placeholder|lorem(?: ipsum)?)$/i;
export function isPlaceholderReply(reply: string): boolean {
  const t = String(reply ?? "").trim().replace(/^["'`]+|["'`.!]+$/g, "").trim();
  return !/[\p{L}\p{N}]/u.test(t) || FILLER.test(t);
}
/** A degenerate model turn (live test 2026-11-28: {"ops":[],"reply":"x"} to a full hours answer): no ops and a reply that is
 *  a placeholder or too short to say anything (fewer than 4 letters or digits). Only judged when the customer said something. */
export function isDegenerateTurn(t: { reply: string; ops: unknown[] }): boolean {
  return t.ops.length === 0 && (isPlaceholderReply(t.reply) || (String(t.reply).match(/[\p{L}\p{N}]/gu) ?? []).length < 4);
}
const DEGENERATE_REPAIR = "Your last answer had no ops and no real reply. Answer the customer's message now: propose the topic data if it is enough, " +
  "otherwise ask one short question. The reply is always a full sentence.";
/** Up to 2 model calls: the turn, and one repair when the output is unusable or a proposal for the topic fails. A degenerate turn
 *  twice (or once, then a provider error) is "unavailable": the customer gets Try again, never a junk bubble. */
async function modelTurn(c: Ctx, text: string, topic: Topic | null): Promise<{ parsed: { reply: string; ops: any[] } | null; failed: string } | SetupModelError> {
  let parsed: { reply: string; ops: any[] } | null = null, failed = "", repair = "", degenerate = false;
  const gaveContent = /[\p{L}\p{N}]/u.test(text);
  for (let attempt = 0; attempt < 2; attempt++) {
    if (attempt === 1 && now(c) - c.t0 > 25_000) break;   // 25 s + one call (30 s timeout, 1 SDK retry) stays inside the 90 s lock
    let out: unknown;
    try { out = await callModel(c, text, topic, repair); }
    catch (e) {
      const err = e as SetupModelError;
      if (attempt === 0 && SOFT.includes(err.kind)) { failed = err.kind; repair = "Your last answer could not be used. Answer again, briefly, as the JSON object."; continue; }
      if (attempt === 0) return err;   // provider trouble: the turn is "unavailable"
      break;                           // the repair call failed: use what we have
    }
    const p = parseTurn(out, c.deps.model!.wire);
    if (!p.ok) { failed = "schema: " + p.errors.join("; "); repair = `Your output did not match the schema (${p.errors.slice(0, 2).join("; ")}). Answer again.`; continue; }
    if (gaveContent && isDegenerateTurn(p)) {
      degenerate = true;
      log(c, "setup_model_degenerate", { n: c.modelCalls, reply_chars: [...p.reply].length });   // the length, never the text
      if (!parsed) failed = "degenerate_reply";
      repair = DEGENERATE_REPAIR;
      continue;
    }
    parsed = { reply: p.reply, ops: p.ops };
    failed = await checkProposals(c, p.ops, topic);
    if (!failed) break;
    repair = `Proposal rejected: ${failed}. Fix it from the customer's words or ask one question.`;
  }
  if (!parsed && degenerate) return new SetupModelError("bad_output", null, null, 0, "degenerate_reply");
  return { parsed, failed };
}
const CLAIMS = /\b(saved|all set|you'?re live|i'?ve (?:saved|updated|set|changed))\b/i;   // a reply may not claim a save that did not happen
/** Log-safe reason: an error code or the first word, never customer content. */
const reasonCode = (r: string) => (/^invalid_setting:[\w.[\]]+/.exec(r) ?? [r.split(/[\s:]/)[0]])[0].slice(0, 60);
async function message(c: Ctx, text: string, raw: string): Promise<"ok" | SetupModelError> {
  // the kind of business: the opening answer and a correction are read by the server, never the model
  if (c.state.asking_kind) { await answerKind(c, text); return "ok"; }
  if (c.pbMode === "pending") {   // no playbook yet on a typed turn (the greeting turn did not choose one): this message is the answer
    if (await choosePlaybook(c)) { /* chosen from the sign-up facts; read the message as usual */ }
    else if (c.state.asking_kind) { c.text.length = 0; c.hint = null; await answerKind(c, text); return "ok"; }
    else return "ok";   // stopped (excluded)
  }
  if (c.pb) {
    const corr = correctionOf(raw, c.snap.niche, c.pb.id);
    if (corr) { await correct(c, corr); return "ok"; }
  }
  let topic = currentTopic(c.snap, c.state);
  if (topic && FORWARDING_TOPICS.includes(topic)) c.state.later_more = false;   // on to call forwarding: the extras are not offered again
  // a short "yes" to the starter card is the "Use this" button
  if (starterOpen(c.state) && c.state.last_card?.topic === "starter" && isAffirmative(raw) && await starterConfirm(c, true)) return "ok";
  // "skip" (the quick reply of an optional topic) needs no model
  if (topic && SKIPPABLE.includes(topic) && /^skip(?: for now| this| it)?[\s.!]*$/i.test(raw.trim())) {
    (c.state.skipped ??= []).push(topic);
    if (c.state.revisit === topic) c.state.revisit = null;
    c.state.last_card = null;
    if (topic === "on_call" && await afterOnCall(c, "No problem, skipped.")) return "ok";
    await askNext(c, "No problem, skipped.");
    return "ok";
  }
  // what the server reads itself is saved at once and shown as a saved card: a quick reply's own words ("Use these", "No prices
  // on the phone", "No, just take messages", "No urgent words"), or opening hours written plainly ("Tue to Sat 9 to 6")
  const own = serverAnswer(c, topic, raw);
  if (own && topic && await saveDirect(c, topic, own.td)) {
    const lead = own.lead ?? "Saved.";
    if (topic === "on_call" && (await afterOnCall(c, lead) || await afterNumber(c, lead))) return "ok";
    await askNext(c, lead);
    return "ok";
  }
  // "yes" to "Is (713) 555-0100 the number your customers call?" needs no model
  if (topic === "business_phone" && !c.state.last_card && isAffirmative(raw)) {
    (c.state.answered ??= []).push("business_phone");
    await askNext(c, "Great.");
    return "ok";
  }
  if (!c.deps.model) return new SetupModelError("auth");
  const r = await modelTurn(c, text, topic);
  if (r instanceof SetupModelError) return r;
  const { parsed } = r;
  let failed = r.failed;
  if (!parsed) {
    log(c, "setup_turn_fixed_text", { reason: reasonCode(failed) });
    c.text.push(FIXED_REPHRASE);
    if (topic) c.blocks.push({ type: "open_form", item_key: TOPIC_ITEM[topic], label: "Fill this one in the form instead" });
    return "ok";
  }
  const names: string[] = [];
  let handled = false, proposed = false;
  const drop = () => { names[names.length - 1] += ":dropped"; };
  for (const op of parsed.ops) {
    names.push(op.op);
    switch (op.op) {
      case "note":
        if (isTopic(op.topic)) (c.state.notes ??= {})[op.topic] = String(op.facts).slice(0, 400); else drop();
        break;
      case "switch_topic":
        if (!isTopic(op.topic) || !topicsFor(c.snap.niche).includes(op.topic)) { drop(); break; }
        c.state.revisit = op.topic; c.state.last_card = null; topic = op.topic;
        if (!parsed.ops.some((o: any) => o.op === "propose" && o.topic === op.topic) && DATA_TOPICS.includes(op.topic)) {
          const cur = topicFromConfig(op.topic, c.snap);
          if (cur && (await proposeFlow(c, op.topic, cur, "Here's what's saved now. Tell me what to change.")).ok) proposed = true;
        }
        break;
      case "propose":
        if (topic && op.topic === topic) {
          if (failed) break;   // still rejected after the repair: fixed text below
          const p = await proposeFlow(c, op.topic, op.data, op.topic === "after_hours" ? onCallLater(c, op.data) : undefined);
          if (p.ok) proposed = true; else failed = p.reason;
        } else if (starterOpen(c.state) && !proposed && c.state.starter.topics.includes(op.topic)) {
          // a change to one item of the starter card: that item becomes its own card; the rest of the starter follows it
          const p = await proposeFlow(c, op.topic, op.data, op.topic === "after_hours" ? onCallLater(c, op.data) : undefined);
          if (p.ok) { proposed = true; topic = op.topic; c.state.revisit = op.topic; } else drop();
        } else if (DATA_TOPICS.includes(op.topic) && topicsFor(c.snap.niche).includes(op.topic) && unanswered(c.snap, c.state, op.topic)) {
          (c.state.drafts ??= {})[op.topic] = op.data;   // kept until that topic comes up, and checked then
        } else drop();
        break;
      case "confirm":
        // a typed confirm: a short complete "yes", naming the latest card shown; everything else is a correction
        if (isAffirmative(raw) && await confirmFlow(c, op.proposal_id, true)) handled = true; else drop();
        break;
      case "skip":
        if (op.topic !== topic || !SKIPPABLE.includes(op.topic)) { drop(); break; }
        (c.state.skipped ??= []).push(op.topic);
        if (c.state.revisit === op.topic) c.state.revisit = null;
        c.state.last_card = null;
        if (op.topic === "on_call" && await afterOnCall(c, "No problem, skipped.")) { handled = true; break; }
        await askNext(c, "No problem, skipped."); handled = true;
        break;
      case "set_carrier":
        if (!CARRIER_KEYS.includes(op.carrier) || !["carrier", "test_call", "business_phone"].includes(String(topic))) { drop(); break; }
        if (topic === "business_phone") (c.state.answered ??= []).push("business_phone");
        await setCarrier(c, op.carrier); handled = true;
        break;
      case "show_action":
        if (op.action === "connect_calendar" && topic === "calendar" && (op.provider === "google" || (op.provider === "apple" && appleCalendar.on))) {
          if (op.provider === "apple") c.text.push(APPLE_FORM_TEXT);
          connectCalendar(c, op.provider);
        }
        else if (op.action === "forwarding_instructions" && ["carrier", "test_call"].includes(String(topic))) forwardingBlock(c);
        else if (op.action === "test_call" && topic === "test_call") testBlock(c);
        else if (op.action === "open_form" && topic) c.blocks.push({ type: "open_form", item_key: TOPIC_ITEM[topic], label: "Edit this in the form" });
        else drop();
        break;
      case "request_help": await requestHelp(c, String(op.message)); break;
      default: drop();
    }
  }
  c.modelOps = parsed.ops;
  log(c, "setup_ops", { ops: names, proposed, failed: !!failed });
  if (failed && !proposed) {
    const t = topic ?? "faq";
    const n = ((c.state.attempts ??= {})[t] = (c.state.attempts[t] ?? 0) + 1);
    log(c, "setup_proposal_rejected", { topic: t, reason: reasonCode(failed), attempts: n });
    c.text.push(FIXED_REPHRASE);
    if (n >= 2 && topic) c.blocks.push({ type: "open_form", item_key: TOPIC_ITEM[topic], label: "Want to fill this one in the form instead?" });
    return "ok";
  }
  // the model's words, unless the server already answered (a confirm, a skip) or they claim a save that did not happen
  if (!handled && parsed.reply && isPlaceholderReply(parsed.reply)) {
    log(c, "setup_reply_dropped", { reason: "placeholder" });
    if (proposed) c.text.unshift("Here's what I understood.");
  } else if (!handled && parsed.reply) {
    if (!CLAIMS.test(parsed.reply) || c.wrote) c.text.unshift(parsed.reply);
    else if (proposed) c.text.unshift("Here's what I understood.");
    else log(c, "setup_reply_dropped", { reason: "claims_a_save" });
  }
  if (!c.text.length && !c.blocks.length) await askNext(c);
  return "ok";
}

async function requestHelp(c: Ctx, msg: string, always = false) {
  if (!always && c.state.help_at && Date.parse(c.state.help_at) > now(c) - 3600000) { c.blocks.push({ type: "notice", kind: "info", text: "Your message is already with our team." }); return; }
  const t = currentTopic(c.snap, c.state);
  const item = (t && itemOf(c.snap, TOPIC_ITEM[t])?.status !== "done" ? itemOf(c.snap, TOPIC_ITEM[t]) : undefined)
    ?? c.snap.items.find((i) => i.status !== "done" && !OPTIONAL_ITEMS.includes(i.key));
  if (!item) { c.blocks.push({ type: "notice", kind: "info", text: "Everything is set up. For anything else, use Requests." }); return; }
  await c.deps.db.update(item.id, "need_help", { help_message: redact(msg).text.slice(0, 600), help_at: new Date(now(c)).toISOString() });
  c.state.help_at = new Date(now(c)).toISOString();
  c.blocks.push({ type: "notice", kind: "ok", text: `Sent to our team. We'll reply in writing ${SLA}.` });
}

// ------------------------------------------------------------------ state hygiene
/** Per item: status + a short hash of its data (without our stamps), so a form save is noticed even when the status stays. */
function seenOf(s: Snapshot): Record<string, string> {
  const h = (str: string) => { let x = 5381; for (let i = 0; i < str.length; i++) x = ((x << 5) + x + str.charCodeAt(i)) | 0; return (x >>> 0).toString(36); };
  return Object.fromEntries(s.items.map((i) => {
    const { saved_at: _a, confirmed_at: _b, via: _c, test_started_at: _d, ...d } = i.data ?? {};
    return [i.key, `${i.status}:${h(JSON.stringify(d))}`];
  }));
}
const bytes = (v: unknown) => new TextEncoder().encode(JSON.stringify(v)).length;
/** Card blocks must fit the message row (blocks < 16,000 bytes): big values fall back to their ready text. */
function fitBlocks(blocks: any[]): any[] {
  if (bytes(blocks) < 15000) return blocks;
  const slim = blocks.map((b) => b?.type === "summary_card" ? { ...b, fields: b.fields.map((f: any) => ({ ...f, value: null, text: String(f.text).slice(0, 2500) })) } : b);
  return bytes(slim) < 15000 ? slim : slim.filter((b) => b?.type !== "choices");
}
function boundState(st: any) {
  for (const k of ["redacted_now", "modelOps"]) delete st[k];
  if (st.notes) for (const k of Object.keys(st.notes)) if (!isTopic(k)) delete st.notes[k];
  if (st.drafts) for (const k of Object.keys(st.drafts)) if (!isTopic(k)) delete st.drafts[k];
  st.skipped = [...new Set(st.skipped ?? [])]; st.answered = [...new Set(st.answered ?? [])];
  for (const key of ["drafts", "notes"]) {
    while (bytes(st) >= 15000 && st[key] && Object.keys(st[key]).length) delete st[key][Object.keys(st[key])[0]];
  }
  if (bytes(st) >= 15000 && st.prov) st.prov = { ...st.prov, n: st.prov.n.slice(-150), u: st.prov.u.slice(-5) };
  return st;
}

// ------------------------------------------------------------------ entry
const DISCLOSURE = "Your answers are processed by our AI provider (Anthropic) to set up your account. Please don't share passwords or card numbers.";
/** Apple Calendar is connected with a form, never in the chat (chat text is sent to the AI provider). */
const APPLE_FORM_TEXT = "Apple Calendar connects with a short form, not in this chat. It needs your Apple Account email and an app-specific password, which you create at account.apple.com. Please don't type that password here.";
const APP_PASSWORD_MARK = "[password removed]";   // what redact() leaves in place of an app-specific password
/** Said when a message held something shaped like an app-specific password. Server text; the model is not called. */
const APP_PASSWORD_TEXT_OFF = "That looks like a password. I removed it from this chat: it was not saved and not sent to our AI provider. Please never type passwords here.";
const APP_PASSWORD_TEXT = "That looks like an app-specific password. I removed it from this chat: it was not saved and not sent to our AI provider. Because it was typed here, please delete it: at account.apple.com go to Sign-In and Security, then App-Specific Passwords, and remove it. Then create a new one and enter it only in the Apple Calendar form.";
/** The input this request stores (text shown in the transcript) and whether it may call the model. */
function inputOf(inp: Input, open: OpenResult): { role: "user" | "note" | "none"; text: string; redacted: boolean; appPassword?: boolean } {
  if (inp.type === "resume") return { role: "none", text: "", redacted: false };
  if (inp.type === "message") { const r = redact(inp.text); return { role: "user", text: r.text, redacted: r.redacted, appPassword: r.app_password }; }
  if (inp.type === "confirm") {
    const starter = open.proposals.some((p) => p.id === inp.proposal_id && p.topic.startsWith("starter_"));
    return { role: "user", text: starter ? "Use this" : "Looks right", redacted: false };
  }
  if (inp.type === "change") {   // a saved card's button says "Change"; a card waiting for an answer says "Change something"
    const waiting = open.proposals.some((p) => p.id === inp.proposal_id && p.status === "pending");
    return { role: "user", text: waiting ? "Change something" : "Change", redacted: false };
  }
  if (inp.type === "choose") {
    const label = open.messages.flatMap((m) => m.blocks ?? []).filter((b: any) => b?.type === "choices").flatMap((b: any) => b.options ?? [])
      .reverse().find((o: any) => o.id === inp.choice_id)?.label;
    return { role: "user", text: String(label ?? inp.choice_id).slice(0, 200), redacted: false };
  }
  return { role: "note", text: EVENT_TEXT[inp.event] ?? "", redacted: false };
}

export async function runTurn(deps: EngineDeps, req: TurnRequest): Promise<EngineResult> {
  const open = await deps.store.open(req.userId);
  const statuses = new Map(open.proposals.map((p) => [p.id, p.status]));
  const state0: any = structuredClone(open.conversation.state ?? {});
  const snap0 = async () => snapshotOf(open, await deps.db.rows(req.userId, open.client.id));
  const unavailable = async (reason: string, retry: number | null = null, messages: any[] = []) => {
    const s = await snap0();
    return respond(open, s, state0, messages, { status: "unavailable", fallback: fallback(reason, s, state0, retry) });
  };
  const inp = req.input;
  if (!open.switches.enabled) {
    const s = await snap0();
    return respond(open, s, state0, inp.type === "resume" ? present(open.messages, statuses) : [], { status: "unavailable", fallback: fallback("disabled", s, state0) });
  }
  // a resume shows the stored thread, unless something the customer waits for happened outside the chat: then one server
  // turn (no model) tells them and moves on (design 3.3: "the customer resumes when the e-mail arrives")
  let catchUp: "number" | "live" | null = null;
  if (inp.type === "resume" && open.messages.length) {
    const s = await snap0();
    catchUp = catchUpOf(open, s, state0);
    if (!catchUp) return respond(open, s, state0, present(open.messages, statuses));
  }
  const { role, text: inText, redacted, appPassword } = inputOf(inp, open);
  // a message that held an app-specific password is answered by the server alone: nothing of it goes to the model
  const needsModel = inp.type === "message" && !appPassword;
  if (needsModel && !deps.model) return unavailable("disabled");   // no API key configured

  const b: BeginResult = await deps.store.begin({ conversation_id: open.conversation.id, user_id: req.userId,
    client_turn_id: role === "none" ? null : req.client_turn_id, role, text: inText, blocks: [], needs_model: needsModel });
  if ("replay" in b) return respond(open, await snap0(), state0, present(b.messages, statuses));   // a retried request: the stored answer
  if ("error" in b) {
    if (b.error === "turn_in_progress") {
      return inp.type === "resume" ? respond(open, await snap0(), state0, present(open.messages, statuses)) : { status: 409, body: { error: "turn_in_progress" } };
    }
    if (b.error === "rate_limited") return { status: 429, body: { error: "rate_limited", retry_after_s: Math.max(1, b.retry_after_s ?? 60) } };
    // the global budget is an outage for everyone: alert + pause; one account's own daily budget is not
    if (b.error === "budget" && b.scope !== "client") await deps.store.alert(req.userId, "budget", "global daily budget reached").catch(() => {});
    const reason = b.error === "limit" ? "limit" : b.error === "disabled" ? "disabled"
      : b.error === "budget" || open.switches.spent_today_usd >= open.switches.budget_usd ? "budget" : "assistant_unavailable";
    return unavailable(reason, b.retry_after_s ?? null);
  }

  // a retry (same client_turn_id, no answer stored) answers the STORED text, never a new body
  const text = b.retry && b.input_text !== null ? b.input_text : inText;
  const c: Ctx = {
    deps, req, open, snap: await snap0(), state: structuredClone(b.state ?? {}), seq: b.seq, lock: b.lock, pending: b.pending, history: b.history,
    limits: b.limits, out: { messages: [], proposals: [] }, text: [], blocks: [], quick: [], modelOps: [], wrote: false, t0: now({ deps }),
    usage: { input_tokens: 0, output_tokens: 0, cache_read_input_tokens: 0, cache_creation_input_tokens: 0, cost: 0, model: null }, modelCalls: 0,
    pbMode: "legacy", pb: null, pbSource: null, plan: accountPlan(null, "home_services"), hint: null,
  };
  {   // the stored playbook: absent column / "legacy" = today's behaviour; null = choose it in this turn
    const cv = open.conversation;
    if (!("playbook" in cv) || cv.playbook === "legacy") usePlaybook(c, null, null);
    else if (cv.excluded_audience) { usePlaybook(c, null, null); c.state.excluded = cv.excluded_audience; }
    else if (cv.playbook) usePlaybook(c, cv.playbook, cv.playbook_source ?? null);
    else { usePlaybook(c, null, null); c.pbMode = "pending"; }
  }
  const retryAccount = () => c.pb && c.pbMode === "chosen" && !c.state.excluded && c.state.account_for !== c.pb.id && "playbook" in open.conversation
    ? writeAccount(c) : Promise.resolve(true);
  c.state.redacted_now = redacted && !appPassword && !c.state.nudged;   // the app-password turn has its own fixed answer and does not use up the one nudge
  if (inp.type === "message") c.state.prov = addProv(c.state.prov ?? emptyProv(), text);
  // what the model calls of this turn cost: recorded on every way out of the turn, the error path included, so the daily
  // budgets (global and per account) count every call that was made
  const usageOut = () => ({ model: c.usage.model, tokens_in: c.usage.input_tokens + c.usage.cache_read_input_tokens + c.usage.cache_creation_input_tokens,
    tokens_out: c.usage.output_tokens, cost_usd: Math.round(c.usage.cost * 10000) / 10000 });
  const finish = () => {
    const nudged = c.state.redacted_now ? true : c.state.nudged;
    const st = boundState(c.state);
    if (nudged) st.nudged = true;
    st.seen = seenOf(c.snap);
    const topic = currentTopic(c.snap, st);
    return deps.store.finish(open.conversation.id, c.lock, { ...c.out, state: st, topic, status: topic ? "active" : "complete", input_seq: c.seq,
      usage: usageOut() });
  };
  const inputMsg = () => role === "none" || c.seq === null ? [] : [{ id: String(b.input_id ?? ""), seq: c.seq, role, text,
    created_at: b.input_at ?? new Date(now(c)).toISOString(), blocks: [] }];
  try {
    await retryAccount();   // the kind of business is written before anything else happens in the turn (once per profession)
    if (c.state.excluded && inp.type !== "resume") c.text.push(EXCLUDED_AGAIN);   // stopped: nothing else is offered
    else if (inp.type === "resume") {   // first open: the greeting (server text, no model)
      if (b.message_count === 0) {
        const name = firstName(c.snap);
        const hi = `Hi${name ? " " + name : ""}, I'm the ${PRODUCT} setup assistant, an AI. I've prepared most of your receptionist's setup; you check it, tell me your hours and connect your calendar. About 3 minutes, then call forwarding. You can stop any time and pick up later.`;
        c.out.messages.push({ role: "assistant", text: hi, blocks: [], model_json: { reply: hi.slice(0, 350), ops: [] } },
          { role: "note", text: DISCLOSURE, blocks: [] });
        if (await choosePlaybook(c)) {
          await askNext(c);
          if (c.state.guessed) c.quick.push({ label: "Not my kind of business", input: { type: "message", text: WRONG_KIND_TEXT } });
        }
      } else if (c.pbMode === "pending" && !c.state.asking_kind && !c.state.excluded) {
        if (await choosePlaybook(c)) await askNext(c);
      } else if (catchUp === "live") {
        c.state.said_live = true;
        c.text.push(`${LIVE_TEXT} Want to change something? Just tell me, like "change my hours".`);
      } else if (catchUp === "number") await askNext(c, "Good news: your receptionist's number is ready.");
    } else if (c.pbMode === "pending" && inp.type !== "message" && !c.state.asking_kind) {
      if (await choosePlaybook(c)) await askNext(c);   // a button or an event before any playbook: choose first, then the question
    } else if (inp.type === "confirm") await confirmFlow(c, inp.proposal_id, false);
    else if (inp.type === "change") {
      const p = c.pending.find((x) => x.id === inp.proposal_id);
      // a saved card's "Change" (saved at once by the server, or confirmed earlier): the topic is opened again
      const savedCard = p ? null : open.messages.flatMap((m) => m.blocks ?? []).find((x: any) => x?.type === "summary_card" && x.proposal_id === inp.proposal_id
        && (x.status === "confirmed" || statuses.get(x.proposal_id) === "confirmed"));
      if (p?.topic.startsWith("starter_") || savedCard?.topic === "starter") starterChangeAsk(c);
      else if (p && (p.topic === "after_hours" || p.topic === "meeting")) { c.state.revisit = p.topic; c.state.last_card = null; await askNext(c, "Sure."); }
      else if (p) { c.state.changing = p.topic; c.state.last_card = null; c.text.push("Sure. What should I change?"); }
      else if (savedCard && isTopic(savedCard.topic) && topicsFor(c.snap.niche).includes(savedCard.topic)) {
        c.state.revisit = savedCard.topic; c.state.changing = savedCard.topic; c.state.last_card = null;
        await askNext(c, "Sure.");
      } else c.text.push("That card is no longer open. Tell me what you'd like to change.");
    } else if (inp.type === "choose") await choose(c, inp.choice_id);
    else if (inp.type === "event") await event(c, inp.event);
    else if (appPassword || (b.retry && text.includes(APP_PASSWORD_MARK))) {
      c.text.push(appleCalendar.on ? APP_PASSWORD_TEXT : APP_PASSWORD_TEXT_OFF);
      if (c.snap.tenant && !c.state.excluded && appleCalendar.on) connectCalendar(c, "apple");
      log(c, "setup_app_password_removed", {});
    } else {
      const r = await message(c, text, b.retry ? text : inp.text);
      if (r instanceof SetupModelError) {
        await finish();   // the customer's message stays, unanswered; usage is kept; the lock is released
        // one admin e-mail per kind per day (SQL); budget / auth / request also pause the assistant for an hour. A degenerate
        // reply (bad_output, after its repair) is the model's wording on one turn, not an outage: logged, not alerted.
        const kind = r.kind === "auth" || r.kind === "budget" ? r.kind : r.kind === "bad_request" ? "request" : "down";
        if (r.kind === "bad_output") log(c, "setup_turn_degenerate", { model_calls: c.modelCalls, cost_usd: c.usage.cost });
        else await deps.store.alert(req.userId, kind, `model ${r.kind}${r.status ? ` (HTTP ${r.status})` : ""}${r.detail ? `: ${r.detail}` : ""}`).catch(() => {});
        const shown = inputMsg().map((m) => ({ ...m, unanswered: true, client_turn_id: req.client_turn_id, retry_input: { type: "message", text: m.text } }));
        return respond(open, c.snap, c.state, shown, { status: "unavailable", limits: c.limits,
          fallback: fallback(r.kind === "budget" ? "budget" : "assistant_unavailable", c.snap, c.state, r.retryAfterS ?? (kind === "down" ? null : 3600)) });
      }
    }
    const textOut = c.text.join(" ").replace(/[ \t]+/g, " ").trim().slice(0, 2000);
    if (textOut || c.blocks.length) {
      c.out.messages.push({ role: "assistant", text: textOut, blocks: fitBlocks(c.blocks.slice(0, 6)), model_json: { reply: textOut.slice(0, 350), ops: c.modelOps } });
    }
    // the cards ride on the last assistant message of the turn
    c.out.proposals = c.out.proposals.map((p) => ({ ...p, msg_index: c.out.messages.length - 1 })).filter((p) => p.msg_index >= 0);
    const saved = await finish();
    for (const p of c.out.proposals) statuses.set(p.id, "pending");
    const fresh = [...inputMsg(), ...c.out.messages.map((m, i) => ({ id: String(saved.messages[i]?.id ?? ""), seq: saved.messages[i]?.seq,
      role: m.role, text: m.text, created_at: saved.messages[i]?.created_at, blocks: m.blocks }))];
    log(c, "setup_turn", { input: inp.type, topic: currentTopic(c.snap, c.state), model_calls: c.modelCalls, cost_usd: c.usage.cost, cards: c.out.proposals.length });
    // a resume always answers with the whole thread (the client replaces its copy): the stored one plus the catch-up
    const messages = catchUp ? [...present(open.messages, statuses), ...fresh].slice(-200) : fresh;
    const hint = c.state.excluded ? EXCLUDED_HINT : c.state.asking_kind ? OPENING.hint
      : c.hint ?? (c.pb ? topicPlan(c.pb, currentTopic(c.snap, c.state) as Topic, c.snap.niche)?.hint ?? null : null);
    return respond(open, c.snap, c.state, messages, { limits: c.limits, quick: c.quick, hint });
  } catch (e) {
    // never leave the lock held, and keep the cost of any model call this turn already made (the input row carries it)
    await deps.store.finish(open.conversation.id, c.lock, { messages: [], proposals: [], input_seq: c.seq, usage: usageOut() }).catch(() => {});
    throw e;
  }
}
