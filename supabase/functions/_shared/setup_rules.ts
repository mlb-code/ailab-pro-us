// Setup assistant rules (design 2026-11-27, sections 2.5, 3.3-3.6): pure functions, no I/O.
//   topics          order per niche, which checklist item each topic writes, what "done" means
//   converters      topic data (what the model proposes) -> item data keys, the same keys and shapes the forms save
//   fromConfig      the other keys of an item rebuilt from the live tenant config (full-item writes, section 2.5)
//   completeness    the forms' rules (portal-b.js collect()), with the reason the customer is told
//   provenance      every number, time, phone, e-mail and link must come from the customer, the config or a product default
//   cards           summary_card fields with a ready text for any client
//   misc            toE164, price lines, area text, redaction, settingsErr wording (ports of portal-b.js / onboarding-config.js)
// deno-lint-ignore-file no-explicit-any
import { canonical } from "./quote_engine.ts";
import { BRAND } from "./config.ts";
import carriersJson from "./carriers.json" with { type: "json" };

/** Apple Calendar kill switch (brand.json apple_calendar.enabled; absent or anything but true = off). Off: the assistant
 *  offers Google Calendar or messages only, never shows the Apple form, and its prompt does not name Apple. `on` is a
 *  field so the offline tests can run both states. */
export const appleCalendar = { on: (BRAND as any).apple_calendar?.enabled === true };

export type Json = any;
/** business.niche: the two older account types and the general one (any other business; same checklist as home services). */
export type Niche = "home_services" | "real_estate" | "general";
export type ItemKey = "hours" | "faq" | "alerts" | "calendar" | "tools" | "forward_calls";
export interface Item { id: string; key: string; status: "todo" | "done" | "need_help"; title?: string; sort?: number; data: Record<string, Json> }
/** What the server knows on every turn, read with the customer's own JWT (items, tenant) plus the sign-up facts. */
export interface Snapshot {
  niche: Niche;
  timezone: string;
  cfg: Record<string, Json>;
  items: Item[];
  tenant: { id: string; twilio_number: string | null } | null;
  owner_name: string;
  business_name: string;
  plan_code: string | null;
  texting_on: boolean;
  /** the conversation's playbook makes urgent words optional and the tenant schema accepts an empty list (setup_account.ts) */
  allow_empty_urgency?: boolean;
}

export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
const DAY_LABEL: Record<string, string> = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
export const AFTER_HOURS: Array<[string, string]> = [["book_next_day", "Book the next open slot"], ["message_only", "Take a message"],
  ["emergency_dial", "Take a message, and call my on-call number for emergencies"]];
export const RE_LEAD_TYPES: Array<[string, string]> = [["buyers", "Buyers"], ["sellers", "Sellers"], ["renters", "Renters"], ["investors", "Investors"]];
export const RE_QUALIFY: Array<[string, string]> = [["timeline", "When they plan to buy, sell or move"], ["preapproval", "Mortgage pre-approval status"],
  ["budget", "Budget or price range"], ["areas", "Neighborhoods they want"], ["property", "Address of the property to sell"]];
// The phone companies of the call-forwarding step: keys and labels of config/carriers.json (the steps themselves are built by
// forwarding_steps.mjs for the portal's forwarding card and the e-mails; the chat only stores the key).
export const CARRIERS: Array<[string, string]> = (carriersJson as { carriers: Array<{ key: string; label: string }> }).carriers.map((c) => [c.key, c.label]);
export const CARRIER_KEYS = CARRIERS.map((c) => c[0]);
/** Where a general account's appointments happen, the owner's choice (booking.location_mode; the same words as portal-b.js
 *  MEETING_TYPES). "remote" (phone or video, not said which) and "auto" stay valid in the config but are never offered. */
export const MEETING_TYPES: Array<[string, string]> = [["customer_site", "At the customer’s address"], ["business_site", "At my business"],
  ["phone", "By phone: I call the customer"], ["video", "By video call: I send the link"]];
/** Appointment length the owner can choose (booking.slot_minutes; the same list as portal-b.js SLOT_MINUTES) and how it reads. */
export const MEETING_MINUTES = [15, 30, 45, 60, 90, 120];
export const minutesText = (m: number): string => (m === 60 ? "1 hour" : m === 90 ? "1 hour 30 minutes" : m === 120 ? "2 hours" : `${m} minutes`);
/** What each meeting type means for the caller (the card note). */
export const MEETING_NOTES: Record<string, string> = {
  customer_site: "Callers are asked for their address and ZIP code.",
  business_site: "Callers are never asked for an address. They’re offered an exact time, like Wednesday at 10 AM.",
  phone: "Callers are never asked for an address. The receptionist confirms the number you’ll call and tells them you’ll call at the booked time.",
  video: "Callers are never asked for a street address. The receptionist asks for their email address so you can send the video call link.",
};
/** Same sentence as portal-b.js FAIR_HOUSING (the receptionist tab). */
export const FAIR_HOUSING = "We never ask about race or color, religion, national origin, sex, family status, disability or source of income, or why someone is moving, and the assistant never steers callers toward or away from an area (fair housing).";
export const DEFAULT_DAILY_SUMMARY = "19:00";
const DEFAULT_TIMES = ["08:00", "17:00", DEFAULT_DAILY_SUMMARY];   // default_tenant_config hours + the daily summary
const HHMM = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;
const EMAIL_RX = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

// ------------------------------------------------------------------ topics
export type Topic = "services" | "meeting" | "area" | "prices" | "re_leads" | "re_screening" | "faq" | "hours" | "after_hours" | "alerts" | "on_call"
  | "emergency" | "calendar" | "tools" | "business_phone" | "carrier" | "test_call";
export const DATA_TOPICS: Topic[] = ["services", "meeting", "area", "prices", "re_leads", "re_screening", "faq", "hours", "after_hours", "alerts", "on_call",
  "emergency", "calendar", "tools", "business_phone"];
export const ALL_TOPICS: Topic[] = [...DATA_TOPICS, "carrier", "test_call"];
export const SKIPPABLE: Topic[] = ["area", "prices", "faq", "on_call", "tools"];   // the "add later" topics (LATER_TOPICS)
export const TOPIC_ITEM: Record<Topic, ItemKey> = {
  services: "faq", meeting: "faq", area: "faq", prices: "faq", re_leads: "faq", re_screening: "faq", faq: "faq", hours: "hours", after_hours: "hours",
  alerts: "alerts", on_call: "alerts", emergency: "alerts", calendar: "calendar", tools: "tools", business_phone: "forward_calls",
  carrier: "forward_calls", test_call: "forward_calls",
};
/** The item data keys each topic owns (what a confirm of that topic changes). */
export const TOPIC_KEYS: Record<Topic, string[]> = {
  services: ["services"], meeting: ["location_mode", "slot_minutes", "max_parallel"], area: ["service_area"], prices: ["price_on_phone", "fixed_prices"], re_leads: ["re_lead_types"], re_screening: ["re_qualify"],
  faq: ["faq"], hours: ["hours", "timezone"], after_hours: ["after_hours"], alerts: ["notify"], on_call: ["on_call_number"], emergency: ["emergency"],
  calendar: ["booking_mode", "provider", "booking_link"], tools: ["zapier_webhook_url", "skipped"], business_phone: ["business_phone"], carrier: ["carrier"],
  test_call: [],
};
export const TITLES: Record<Topic, string> = {
  services: "Services you book", meeting: "Where appointments happen", area: "Where you work", prices: "Prices it may say", re_leads: "Leads that call you", re_screening: "Questions for every caller",
  faq: "Questions & answers", hours: "Business hours", after_hours: "After hours", alerts: "Lead alerts", on_call: "On-call number", emergency: "Emergency words",
  calendar: "Your calendar", tools: "Other tools", business_phone: "Your business number", carrier: "Your phone line", test_call: "Call forwarding",
};
const ORDER: Record<Niche, Topic[]> = {
  home_services: ["services", "area", "hours", "after_hours", "prices", "faq", "alerts", "on_call", "emergency", "calendar", "tools",
    "business_phone", "carrier", "test_call"],
  real_estate: ["services", "re_leads", "area", "re_screening", "hours", "after_hours", "faq", "alerts", "on_call", "emergency", "calendar", "tools",
    "business_phone", "carrier", "test_call"],
  // a general account has the home-services checklist (the same steps and keys); the playbook skips what does not apply.
  // "meeting" (2026-11-29): where its appointments happen is the owner's choice (booking.location_mode), asked after the services
  general: ["services", "meeting", "area", "hours", "after_hours", "prices", "faq", "alerts", "on_call", "emergency", "calendar", "tools",
    "business_phone", "carrier", "test_call"],
};
export const topicsFor = (niche: Niche): Topic[] => ORDER[niche] ?? ORDER.home_services;
/** A general account's own words for the trade-worded titles and choices (the same words as portal-b.js GEN_WORDS). */
const GENERAL_TITLES: Partial<Record<Topic, string>> = { on_call: "Number to ring", emergency: "Urgent words" };
export const titleFor = (topic: Topic, niche: Niche): string => (niche === "general" && GENERAL_TITLES[topic]) || TITLES[topic];
export const GENERAL_EMERGENCY_DIAL = "Take a message, and call my number for urgent calls";
/** The after-hours options with the account's words (a general account has no on-call technician). */
export const afterHoursFor = (niche: Niche): Array<[string, string]> =>
  niche === "general" ? AFTER_HOURS.map(([k, l]) => [k, k === "emergency_dial" ? GENERAL_EMERGENCY_DIAL : l] as [string, string]) : AFTER_HOURS;
export const isTopic = (t: unknown): t is Topic => typeof t === "string" && (ALL_TOPICS as string[]).includes(t);
export const OPTIONAL_ITEMS = ["tools", "sms"];   // go-live never waits for these (subscriptions.sql try_go_live)
/** The short setup (2026-12-04). Go-live needs the checklist steps done (subscriptions.sql try_go_live) and, in the runtime's
 *  go-live check (runtime/app/golive.py), one service to book, opening hours and an alert e-mail; it does not need a service
 *  area, prices, questions and answers, a number to ring or other tools. Those topics are "add later": never asked in the main
 *  flow, offered once in one closing message, opened when the owner names one, and a step is done without them. */
export const LATER_TOPICS: Topic[] = ["area", "prices", "faq", "on_call", "tools"];
export const FORWARDING_TOPICS: Topic[] = ["business_phone", "carrier", "test_call"];

/** Conversation memory the rules read (setup_conversations.state). */
export interface ConvState {
  skipped?: string[];           // optional topics the customer skipped
  answered?: string[];          // topics answered without a write (business number confirmed as is)
  revisit?: string | null;      // a done topic the customer asked to change
  [k: string]: Json;
}

const itemOf = (s: Snapshot, key: string) => s.items.find((i) => i.key === key);
const confirmedAt = (it: Item | undefined, t: Topic) => !!(it?.data?.setup_confirmed && it.data.setup_confirmed[t]);

/** Done for the flow: an "add later" topic never holds the setup up, unless the owner already gave an answer for it that
 *  waits as a card (state.drafts). Everything else: topicAnswered. */
export function topicDone(t: Topic, s: Snapshot, st: ConvState): boolean {
  if ((LATER_TOPICS as string[]).includes(t) && !(st.drafts && st.drafts[t])) return true;
  return topicAnswered(t, s, st);
}
/** Answered, from the item status and confirmed keys, not from chat memory (section 2.7). An item done in the forms is done here. */
export function topicAnswered(t: Topic, s: Snapshot, st: ConvState): boolean {
  const it = itemOf(s, TOPIC_ITEM[t]);
  if (!it) return true;   // no such checklist step for this client: nothing to ask
  if (it.status === "done" && t !== "test_call") return true;
  switch (t) {
    case "calendar": return false;                                                  // done only by OAuth / messages only
    case "tools": return !!(it.data.skipped || it.data.zapier_webhook_url || confirmedAt(it, t));
    case "carrier": return true;   // asked inside the forwarding card (forwarding.js: detected or a short list), never as a chat question
    case "business_phone": return confirmedAt(it, t) || (st.answered ?? []).includes(t);
    case "test_call": return it.status === "done";
    default: return confirmedAt(it, t) || ((SKIPPABLE as string[]).includes(t) && (st.skipped ?? []).includes(t));
  }
}
/** The topic to work on: an explicit revisit first, else the first topic not done in the niche order. null = all done. */
export function currentTopic(s: Snapshot, st: ConvState): Topic | null {
  if (st.revisit && isTopic(st.revisit) && topicsFor(s.niche).includes(st.revisit)) return st.revisit;
  return topicsFor(s.niche).find((t) => !topicDone(t, s, st)) ?? null;
}
/** Status to send with a confirmed topic (or several topics of one item, the starter card): done once every topic of the
 *  item that the flow needs is done, never down from done. */
export function itemStatusAfter(item: Item, topic: Topic | Topic[], s: Snapshot, st: ConvState): "todo" | "done" {
  if (item.status === "done") return "done";
  if (item.key === "calendar" || item.key === "forward_calls") return "todo";     // OAuth / test triggers only
  if (item.key === "tools") return "done";
  const mine = topicsFor(s.niche).filter((t) => TOPIC_ITEM[t] === item.key);
  const now = Object.fromEntries((Array.isArray(topic) ? topic : [topic]).map((t) => [t, "now"]));
  const marked: Item = { ...item, data: { ...item.data, setup_confirmed: { ...(item.data.setup_confirmed ?? {}), ...now } } };
  const s2: Snapshot = { ...s, items: s.items.map((i) => (i.key === item.key ? marked : i)) };
  return mine.every((t) => topicDone(t, s2, st)) ? "done" : "todo";
}

// ------------------------------------------------------------------ small helpers (ports)
/** portal-b.js toE164: US numbers only (+1 and 10 digits, area code not 0/1). null = empty, "invalid" = not a US number. */
export function toE164(s: unknown): string | null | "invalid" {
  const t = String(s ?? "").trim();
  if (!t) return null;
  const digits = t.replace(/\D/g, "");
  const e = t.startsWith("+") ? "+" + digits : digits.length === 10 ? "+1" + digits : digits.length === 11 && digits[0] === "1" ? "+" + digits : "";
  return /^\+1[2-9][0-9]{9}$/.test(e) ? e : "invalid";
}
export const fmtPhone = (e: string | null | undefined) => {
  const m = /^\+1(\d{3})(\d{3})(\d{4})$/.exec(e ?? "");
  return m ? `(${m[1]}) ${m[2]}-${m[3]}` : (e ?? "");
};
const trimSet = (s: string, chars: string) => {
  let a = 0, b = s.length;
  while (a < b && chars.includes(s[a])) a++;
  while (b > a && chars.includes(s[b - 1])) b--;
  return s.slice(a, b);
};
/** onboarding-config.js parsePrices == private.parse_price_lines (parity-tested). */
export function parsePrices(lines: unknown): Array<{ name: string; price_usd: number; note: string }> {
  const out: Array<{ name: string; price_usd: number; note: string }> = [];
  for (const raw of Array.isArray(lines) ? lines : []) {
    const line = String(raw).trim();
    let m = /\$\s?([0-9]{1,6}(?:\.[0-9]{1,2})?)\s*(.*)$/.exec(line), name: string;
    if (m) name = line.replace(/\s*[:–—-]?\s*\$\s?[0-9].*$/, "");
    else {
      m = /[:–—-]\s*([0-9]{1,6}(?:\.[0-9]{1,2})?)\s*(.*)$/.exec(line);
      if (!m) continue;
      name = line.replace(/\s*[:–—-]\s*[0-9]{1,6}(?:\.[0-9]{1,2})?\s*.*$/, "");
    }
    name = trimSet(name, " :–—-").slice(0, 80);
    const note = trimSet(m[2] || "", " ()").slice(0, 160);
    const price = Number(m[1]);
    if (!name || price > 100000) continue;
    out.push({ name, price_usd: price, note });
    if (out.length >= 30) break;
  }
  return out;
}
/** onboarding-config.js parseArea == private.parse_service_area. */
export function parseArea(text: unknown): { zips: string[]; places: string[] } {
  const s = String(text ?? ""), zips: string[] = [], places: string[] = [], seen: Record<string, 1> = {};
  (s.match(/\b[0-9]{5}\b/g) || []).forEach((z) => { if (!zips.includes(z) && zips.length < 500) zips.push(z); });
  s.split(/[,;\n]+/).forEach((x) => {
    const t = trimSet(x.replace(/\b[0-9]{5}\b/g, "").trim(), " .").slice(0, 80);
    if (!t || !/[A-Za-z]/.test(t) || seen[t.toLowerCase()] || places.length >= 50) return;
    seen[t.toLowerCase()] = 1; places.push(t);
  });
  return { zips, places };
}
export const priceLine = (p: { name: string; price_usd: number; note?: string }) =>
  `${p.name.trim()}: $${Number(p.price_usd)}${p.note && p.note.trim() ? ` (${p.note.trim()})` : ""}`;
const areaText = (places: string[], zips: string[]) => [...places, ...zips].join(", ");
const get = (o: Json, path: string) => path.split(".").reduce((a, k) => (a && typeof a === "object" ? a[k] : undefined), o);
const SCREEN_BACK: Record<string, string> = { timeline: "timeline", price_range: "budget", pre_approval: "preapproval", area: "areas", property_address: "property" };

// ------------------------------------------------------------------ full-item writes (section 2.5)
/** Every data key of an item rebuilt from the live config (falling back to the item's own value when the config has
 *  nothing for it), so a write never brings back a stale value. Invariant (tested): patch(key, fromConfig(key, cfg), cfg) == cfg
 *  on every path the item touches. */
export function fromConfig(itemKey: string, cfg: Json, data: Record<string, Json> = {}, niche: Niche = "home_services"): Record<string, Json> {
  const out: Record<string, Json> = {};
  const has = (k: string) => Object.prototype.hasOwnProperty.call(data, k);
  if (itemKey === "hours") {
    if (cfg?.hours && typeof cfg.hours === "object") out.hours = structuredClone(cfg.hours); else if (has("hours")) out.hours = data.hours;
    if (get(cfg, "business.timezone")) out.timezone = get(cfg, "business.timezone"); else if (has("timezone")) out.timezone = data.timezone;
    if (get(cfg, "after_hours.mode")) out.after_hours = { mode: get(cfg, "after_hours.mode") }; else if (has("after_hours")) out.after_hours = data.after_hours;
  } else if (itemKey === "faq") {
    const jt = get(cfg, "booking.job_types");
    if (Array.isArray(jt)) out.services = [...jt]; else if (has("services")) out.services = data.services;
    if (Array.isArray(cfg?.faq)) out.faq = cfg.faq.map((x: Json) => ({ q: x.q, a: x.a })); else if (has("faq")) out.faq = data.faq;
    const zips = get(cfg, "business.service_area_zips"), places = get(cfg, "business.service_area_places");
    if ((Array.isArray(zips) && zips.length) || (Array.isArray(places) && places.length) || has("service_area")) {
      out.service_area = areaText(Array.isArray(places) ? places : [], Array.isArray(zips) ? zips : []) || null;
    }
    const pr = cfg?.pricing;
    if (pr && pr.mode === "listed" && Array.isArray(pr.items)) {
      out.price_on_phone = "fixed"; out.fixed_prices = pr.items.map(priceLine);
    } else if (pr && pr.mode === "none") {
      out.price_on_phone = "no"; out.fixed_prices = [];
    } else {
      if (has("price_on_phone")) out.price_on_phone = data.price_on_phone;
      if (has("fixed_prices")) out.fixed_prices = data.fixed_prices;
    }
    if (niche === "real_estate") {
      const renters = get(cfg, "real_estate.renters");
      if (Array.isArray(data.re_lead_types)) {
        const t = data.re_lead_types.filter((x: string) => x !== "renters");
        out.re_lead_types = renters === true || (renters === undefined && data.re_lead_types.includes("renters")) ? [...t, "renters"] : t;
      }
      const scr = get(cfg, "real_estate.screening");
      if (Array.isArray(scr)) out.re_qualify = scr.map((k: string) => SCREEN_BACK[k]).filter(Boolean);
      else if (has("re_qualify")) out.re_qualify = data.re_qualify;
    }
    // the kind of business (setup_account.ts): only keys this step already carries, rebuilt from the live config, so a
    // write never brings back a stale trade, account type, location or rule list (call rules are add-only anyway)
    if (has("trade")) out.trade = typeof get(cfg, "business.trade") === "string" ? get(cfg, "business.trade") : data.trade;
    if (has("niche")) { const n = get(cfg, "business.niche"); out.niche = n === "general" || n === "home_services" ? n : data.niche; }
    if (has("location_mode")) out.location_mode = get(cfg, "booking.location_mode") ?? data.location_mode;
    if (has("slot_minutes")) out.slot_minutes = get(cfg, "booking.slot_minutes") ?? data.slot_minutes;
    if (has("max_parallel")) out.max_parallel = get(cfg, "booking.max_parallel") ?? data.max_parallel;
    if (has("call_rules")) { const r = get(cfg, "guard.rules"); out.call_rules = Array.isArray(r) ? [...r] : data.call_rules; }
  } else if (itemKey === "alerts") {
    const n = cfg?.notify;
    if (n && typeof n === "object" && ((n.sms?.length ?? 0) + (n.email?.length ?? 0) > 0 || has("notify"))) {
      out.notify = {} as Json;
      for (const k of ["sms", "email", "daily_summary"]) if (k in n) out.notify[k] = structuredClone(n[k]);
    } else if (has("notify")) out.notify = data.notify;
    if (cfg?.handoff && typeof cfg.handoff === "object") out.on_call_number = cfg.handoff.mode === "dial" ? (cfg.handoff.number ?? null) : null;
    else if (has("on_call_number")) out.on_call_number = data.on_call_number;
    const kw = get(cfg, "emergency.keywords");
    if (Array.isArray(kw)) out.emergency = { keywords: [...kw], dial: out.on_call_number ?? null };
    else if (has("emergency")) out.emergency = data.emergency;
    if (has("life_safety")) { const ls = get(cfg, "emergency.life_safety"); out.life_safety = ls === "words" || ls === "present_danger" ? ls : data.life_safety; }
  } else if (itemKey === "tools") {
    const z = get(cfg, "zapier.webhook_url");
    if (z !== undefined) out.zapier_webhook_url = z; else if (has("zapier_webhook_url")) out.zapier_webhook_url = data.zapier_webhook_url;
  } else if (itemKey === "forward_calls") {
    if (has("business_phone")) out.business_phone = get(cfg, "business.main_phone") ?? data.business_phone;
  }
  return out;
}

/** The config paths an item touches (base_hash input; the invariant test compares these). */
export const ITEM_PATHS: Record<string, string[]> = {
  hours: ["hours", "business.timezone", "after_hours"],
  faq: ["booking.job_types", "faq", "business.service_area_zips", "business.service_area_places", "pricing", "real_estate",
    "business.trade", "business.niche", "booking.location_mode", "booking.slot_minutes", "booking.max_parallel", "guard.rules"],
  alerts: ["notify", "handoff", "emergency"],
  calendar: ["booking.enabled", "booking.provider", "booking.booking_link"],
  tools: ["zapier"],
  forward_calls: ["business.main_phone"],
};
export const pathValues = (itemKey: string, cfg: Json) => Object.fromEntries((ITEM_PATHS[itemKey] ?? []).map((p) => [p, get(cfg, p) ?? null]));

/** SHA-256 of the item's data + the config subset it touches; a confirm on a changed base re-proposes. */
export async function baseHash(item: Item, cfg: Json): Promise<string> {
  const data = { ...item.data };
  for (const k of ["saved_at", "confirmed_at", "via"]) delete data[k];   // our own stamps do not make a proposal stale
  const bytes = new TextEncoder().encode(canonical({ status: item.status, data, cfg: pathValues(item.key, cfg) }));
  const h = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(h, (b) => b.toString(16).padStart(2, "0")).join("");
}

// ------------------------------------------------------------------ topic data -> item data (+ completeness)
export type Converted = { ok: true; patch: Record<string, Json>; note?: string } | { ok: false; reason: string };
const fail = (reason: string): Converted => ({ ok: false, reason });
const strList = (v: Json, max: number, each: number) =>
  Array.isArray(v) ? v.map((x) => String(x ?? "").trim()).filter(Boolean).filter((x, i, a) => a.indexOf(x) === i).slice(0, max).map((x) => x.slice(0, each)) : [];

export function topicToData(topic: Topic, td: Json, s: Snapshot): Converted {
  td = td && typeof td === "object" ? td : {};
  switch (topic) {
    case "services": {
      const items = strList(td.items, 31, 81);
      if (!items.length) return fail("The receptionist needs at least one service to book.");
      if (items.length > 30 || items.some((x) => x.length > 80)) return fail("invalid_setting:booking.job_types (1 to 30 services, each up to 80 characters)");
      return { ok: true, patch: { services: items } };
    }
    case "area": {
      const text = String(td.text ?? "").trim();
      if (!text) return fail("No area given. Ask once, or skip this optional topic.");
      if (text.length > 500) return fail("invalid_setting:service_area (up to 500 characters)");
      const a = parseArea(text);
      if (!a.zips.length && !a.places.length) return fail("No city, county, neighborhood or 5-digit ZIP code found in the area.");
      return { ok: true, patch: { service_area: text } };
    }
    case "prices": {
      if (td.mention === false) return { ok: true, patch: { price_on_phone: "no", fixed_prices: [] } };
      const items = Array.isArray(td.items) ? td.items : [];
      if (!items.length) return fail("Prices: add at least one price, or mention=false.");
      if (items.length > 30) return fail("Prices: up to 30 prices.");
      const lines: string[] = [];
      for (const p of items) {
        const name = String(p?.name ?? "").trim(), price = Number(p?.price_usd), note = String(p?.note ?? "").trim();
        if (!name || name.length > 80 || !Number.isFinite(price) || price < 0 || price > 100000 || note.length > 160) {
          return fail(`Prices: "${name.slice(0, 40)}" needs a name (up to 80 characters) and a price from $0 to $100,000.`);
        }
        const line = priceLine({ name, price_usd: Math.round(price * 100) / 100, note });
        const back = parsePrices([line]);   // must read back exactly like the server's parse_price_lines
        if (back.length !== 1 || back[0].name !== name || back[0].price_usd !== Math.round(price * 100) / 100 || back[0].note !== note) {
          return fail(`Prices: "${name.slice(0, 40)}" cannot be saved as a price line (avoid $, : and brackets in the name).`);
        }
        lines.push(line);
      }
      return { ok: true, patch: { price_on_phone: "fixed", fixed_prices: lines } };
    }
    case "re_leads": {
      const t = (Array.isArray(td.types) ? td.types : []).filter((x: string) => RE_LEAD_TYPES.some((r) => r[0] === x));
      if (!t.length) return fail("Pick at least one kind of lead (buyers, sellers, renters, investors).");
      return { ok: true, patch: { re_lead_types: [...new Set(t)] } };
    }
    case "re_screening": {
      const t = (Array.isArray(td.ask) ? td.ask : []).filter((x: string) => RE_QUALIFY.some((r) => r[0] === x));
      return { ok: true, patch: { re_qualify: [...new Set(t)] } };
    }
    case "faq": {
      const all = (Array.isArray(td.items) ? td.items : []).map((x: Json) => ({ q: String(x?.q ?? "").trim(), a: String(x?.a ?? "").trim() }))
        .filter((x: Json) => x.q || x.a);
      if (!all.length) return fail("Add at least one question and answer.");
      const items = all.slice(0, 25);
      const i = items.findIndex((x: Json) => !x.q || x.q.length > 300 || !x.a || x.a.length > 600);
      if (i !== -1) return fail(`invalid_setting:faq[${i}].${!items[i].q || items[i].q.length > 300 ? "q" : "a"} (question up to 300, answer up to 600 characters)`);
      return { ok: true, patch: { faq: items }, note: all.length > 25 ? "I kept the first 25 (the limit). Tell me which to swap." : undefined };
    }
    case "hours": {
      const days = td.days && typeof td.days === "object" ? td.days : null;
      if (!days) return fail("Hours: every day needs open and close times, or closed.");
      const hours: Record<string, Json> = {};
      for (const d of DAYS) {
        const v = days[d];
        if (!v || v.closed === true || v === "closed") { hours[d] = null; continue; }
        if (!HHMM.test(String(v.open)) || !HHMM.test(String(v.close)) || !(v.open < v.close)) {
          return fail(`invalid_setting:hours.${d} (opening must be before closing, HH:MM; ask about am/pm if unclear)`);
        }
        hours[d] = [v.open, v.close];
      }
      if (!DAYS.some((d) => Array.isArray(hours[d]))) return fail("Hours: at least one open day.");
      return { ok: true, patch: { hours, timezone: s.timezone } };
    }
    case "meeting": {
      if (!MEETING_TYPES.some((m) => m[0] === td.mode)) return fail("invalid_setting:booking.location_mode (customer_site, business_site, phone or video)");
      // the appointment length and how many at the same time (2026-11-29): only when the owner said so, and only where
      // exact times are offered (not at the customer's address, where an arrival window is)
      const patch: Json = { location_mode: td.mode }, exact = td.mode !== "customer_site";
      if (td.minutes !== null && td.minutes !== undefined) {
        if (!MEETING_MINUTES.includes(td.minutes)) return fail("invalid_setting:booking.slot_minutes (15, 30, 45, 60, 90 or 120 minutes)");
        if (exact) patch.slot_minutes = td.minutes;
      }
      if (td.parallel !== null && td.parallel !== undefined) {
        if (!Number.isInteger(td.parallel) || td.parallel < 1 || td.parallel > 20) return fail("invalid_setting:booking.max_parallel (a whole number, 1 to 20)");
        if (exact) patch.max_parallel = td.parallel;
      }
      return { ok: true, patch };
    }
    case "after_hours": {
      if (!AFTER_HOURS.some((a) => a[0] === td.mode)) return fail("invalid_setting:after_hours.mode");
      return { ok: true, patch: { after_hours: { mode: td.mode } } };
    }
    case "alerts": {
      const emails = strList(td.emails, 6, 321).map((e) => e.toLowerCase());
      const mobiles = strList(td.mobiles, 6, 40).map(toE164);
      if (emails.length > 5 || mobiles.length > 5) return fail("Alerts: up to 5 emails and 5 mobile numbers.");
      const be = emails.findIndex((e) => !EMAIL_RX.test(e) || e.length > 320);
      if (be !== -1) return fail(`invalid_setting:notify.email[${be}]`);
      const bm = mobiles.findIndex((m) => !m || m === "invalid");
      if (bm !== -1) return fail(`invalid_setting:notify.sms[${bm}] (a US mobile number)`);
      if (!emails.length && !mobiles.length) return fail("Alerts: at least one email or mobile number.");
      const ds = td.daily_summary === null || td.daily_summary === undefined || td.daily_summary === "" ? null : String(td.daily_summary);
      if (ds !== null && !HHMM.test(ds)) return fail("invalid_setting:notify.daily_summary");
      return { ok: true, patch: { notify: { sms: mobiles as string[], email: emails, daily_summary: ds } } };
    }
    case "on_call": {
      const n = td.number === null || td.number === undefined || td.number === "" ? null : toE164(td.number);
      if (n === "invalid") return fail("invalid_setting:on_call_number (a US phone number)");
      return { ok: true, patch: { on_call_number: n } };
    }
    case "emergency": {
      const kw = strList(td.keywords, 41, 61);
      // "no urgent words": valid on a general account, and where the playbook makes urgent words optional (setup_account.ts);
      // home services and real estate otherwise keep at least one word
      if (!kw.length && (s.allow_empty_urgency || s.niche === "general") && Array.isArray(td.keywords) && td.keywords.length === 0) return { ok: true, patch: { emergency: { keywords: [] } } };
      if (!kw.length) return fail("Add at least one emergency word.");
      if (kw.length > 40 || kw.some((k) => k.length > 60)) return fail("invalid_setting:emergency.keywords (up to 40 words, each up to 60 characters)");
      return { ok: true, patch: { emergency: { keywords: kw } } };
    }
    case "calendar": {
      if (td.choice === "messages_only") return { ok: true, patch: { booking_mode: "messages_only", provider: null } };
      // Google: the OAuth button. Apple: the form (Apple Account e-mail + app-specific password), never the chat.
      return fail("Google Calendar and Apple Calendar are connected with show_action connect_calendar (google or apple), not saved from a card.");
    }
    case "tools": {
      const u = String(td.zapier_webhook_url ?? "").trim();
      if (!/^https:\/\//.test(u) || u.length > 500) return fail("invalid_setting:zapier.webhook_url (starts with https://)");
      return { ok: true, patch: { zapier_webhook_url: u, skipped: false } };
    }
    case "business_phone": {
      const n = toE164(td.number);
      if (!n || n === "invalid") return fail("invalid_setting:business.main_phone (a US phone number)");
      return { ok: true, patch: { business_phone: n } };
    }
    default:
      return fail(`${topic} is not saved from a card.`);
  }
}

/** The full item data a proposal writes: fresh values for every other key + this topic's value + our stamps. */
export function fullItemData(topic: Topic, patch: Record<string, Json>, item: Item, s: Snapshot): Record<string, Json> {
  const base = fromConfig(item.key, s.cfg, item.data, s.niche);
  const out: Record<string, Json> = { ...base, ...patch };
  if (item.key === "alerts" && out.emergency) out.emergency = { keywords: out.emergency.keywords ?? [], dial: out.on_call_number ?? null };
  out.via = "setup_assistant";
  out.setup_confirmed = { ...(item.data.setup_confirmed ?? {}), [topic]: "pending" };
  return out;
}

/** The topic's current value as topic data (revisit: "change my hours" shows today's settings first). */
export function topicFromConfig(topic: Topic, s: Snapshot): Json | null {
  const it = itemOf(s, TOPIC_ITEM[topic]);
  const d = fromConfig(TOPIC_ITEM[topic], s.cfg, it?.data ?? {}, s.niche);
  switch (topic) {
    case "services": return Array.isArray(d.services) && d.services.length ? { items: d.services } : null;
    case "meeting": {
      const m = get(s.cfg, "booking.location_mode") ?? d.location_mode, sm = get(s.cfg, "booking.slot_minutes"), mp = get(s.cfg, "booking.max_parallel");
      return MEETING_TYPES.some((x) => x[0] === m) ? { mode: m, ...(Number.isInteger(sm) ? { minutes: sm } : {}), ...(Number.isInteger(mp) ? { parallel: mp } : {}) } : null;
    }
    case "area": return d.service_area ? { text: d.service_area } : null;
    case "prices": return d.price_on_phone === "no" ? { mention: false, items: [] }
      : d.price_on_phone === "fixed" ? { mention: true, items: parsePrices(d.fixed_prices) } : null;
    case "re_leads": return Array.isArray(d.re_lead_types) ? { types: d.re_lead_types } : null;
    case "re_screening": return Array.isArray(d.re_qualify) ? { ask: d.re_qualify } : null;
    case "faq": return Array.isArray(d.faq) && d.faq.length ? { items: d.faq } : null;
    case "hours": return d.hours ? { days: Object.fromEntries(DAYS.map((x) => [x, Array.isArray(d.hours[x])
      ? { closed: false, open: d.hours[x][0], close: d.hours[x][1] } : { closed: true, open: "", close: "" }])) } : null;
    case "after_hours": return d.after_hours ? { mode: d.after_hours.mode } : null;
    case "alerts": return d.notify ? { emails: d.notify.email ?? [], mobiles: d.notify.sms ?? [], daily_summary: d.notify.daily_summary ?? null } : null;
    case "on_call": return "on_call_number" in d ? { number: d.on_call_number } : null;
    case "emergency": return d.emergency?.keywords?.length ? { keywords: d.emergency.keywords } : null;
    case "tools": return d.zapier_webhook_url ? { zapier_webhook_url: d.zapier_webhook_url } : null;
    case "business_phone": { const p = d.business_phone ?? get(s.cfg, "business.main_phone"); return p ? { number: p } : null; }
    default: return null;
  }
}
/** Topic data rebuilt from a stored proposal's item data (a confirm on a changed base re-proposes the same answer). */
export function topicDataFromItemData(topic: Topic, data: Json, s: Snapshot): Json | null {
  // an empty config makes fromConfig fall back to the given item data
  const fake: Snapshot = { ...s, items: s.items.map((i) => i.key === TOPIC_ITEM[topic] ? { ...i, data } : i), cfg: {} };
  return topicFromConfig(topic, fake);
}

// ------------------------------------------------------------------ provenance (section 3.6)
/** What the customer said, as tokens (kept in conversation state, bounded): numbers, phone numbers, e-mails, links. */
export interface Prov { n: string[]; z: string[]; p: string[]; e: string[]; u: string[]; w: string[] }
export const emptyProv = (): Prov => ({ n: [], z: [], p: [], e: [], u: [], w: [] });
const normNum = (t: string) => String(Number(t));
const normUrl = (u: string) => u.toLowerCase().replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/[).,;!?]+$/, "").replace(/\/$/, "");
export function addProv(prov: Prov, text: string): Prov {
  const t = String(text ?? "");
  const push = (arr: string[], v: string, max: number) => { if (v && !arr.includes(v)) { arr.push(v); if (arr.length > max) arr.shift(); } };
  const plain = t.replace(/(\d),(\d{3})\b/g, "$1$2");
  for (const m of plain.match(/\d+(?:\.\d+)?/g) ?? []) { push(prov.n, normNum(m), 400); if (/^\d{5}$/.test(m)) push(prov.z, m, 200); }
  for (const m of t.match(/(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b/g) ?? []) {
    const d = m.replace(/\D/g, "").slice(-10); push(prov.p, d, 40);
  }
  for (const m of t.match(/[^\s@<>()"',;]+@[^\s@<>()"',;]+\.[A-Za-z]{2,}/g) ?? []) push(prov.e, m.toLowerCase(), 20);
  for (const m of t.match(/(?:https?:\/\/)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:\/[^\s]*)?/gi) ?? []) {
    if ((m.includes("/") || /^https?:/i.test(m)) && m.length <= 500) push(prov.u, normUrl(m), 10);
  }
  for (const w of ["noon", "midnight"]) if (new RegExp(`\\b${w}\\b`, "i").test(t)) push(prov.w, w, 4);
  return prov;
}
/** A time is justified when the customer said its hour (12- or 24-hour form) and, unless :00, its minutes. */
function timeOk(hhmm: string, prov: Prov): boolean {
  const [h, m] = hhmm.split(":").map(Number);
  const hours = new Set([String(h)]);
  if (h > 12) hours.add(String(h - 12));
  if (h === 12) { hours.add("12"); if (prov.w.includes("noon")) return m === 0 || prov.n.includes(String(m)); }
  if (h === 0) { hours.add("12"); if (prov.w.includes("midnight")) return m === 0; }
  const hourSaid = [...hours].some((x) => prov.n.includes(x));
  return hourSaid && (m === 0 || prov.n.includes(String(m)));
}
const digitRuns = (s: string, min = 2) => (String(s ?? "").replace(/(\d),(\d{3})\b/g, "$1$2").match(/\d+(?:\.\d+)?/g) ?? []).filter((d) => d.replace(".", "").length >= min);
/** Facts the server knows anyway: the config, the sign-up details, product defaults. */
function knownFacts(s: Snapshot): Prov {
  const p = emptyProv();
  addProv(p, JSON.stringify(s.cfg ?? {}));
  for (const it of s.items) addProv(p, JSON.stringify(it.data ?? {}));
  return p;
}
/** Problems with numbers / contacts that the customer never said. Empty = OK. */
export function provenance(topic: Topic, td: Json, said: Prov, s: Snapshot): string[] {
  const known = knownFacts(s), errs: string[] = [];
  const num = (t: string, what: string) => { if (!said.n.includes(normNum(t)) && !known.n.includes(normNum(t))) errs.push(`${what} "${t}" was not said by the customer`); };
  const free = (text: string, what: string) => digitRuns(text).forEach((d) => num(d, what));
  const phone = (e: string | null, what: string) => {
    if (!e) return;
    const d = e.replace(/\D/g, "").slice(-10);
    if (!said.p.includes(d) && !known.p.includes(d)) errs.push(`${what} ${fmtPhone(e)} was not given by the customer`);
  };
  const cfgTimes = new Set<string>(DEFAULT_TIMES);
  for (const d of DAYS) { const v = get(s.cfg, `hours.${d}`); if (Array.isArray(v)) v.forEach((x: string) => cfgTimes.add(x)); }
  const ds = get(s.cfg, "notify.daily_summary"); if (typeof ds === "string") cfgTimes.add(ds);
  const time = (t: string, what: string) => { if (!cfgTimes.has(t) && !timeOk(t, said)) errs.push(`${what} ${t} was not said by the customer (ask, do not guess)`); };
  td = td ?? {};
  switch (topic) {
    case "services": (td.items ?? []).forEach((x: string) => free(x, "number in a service")); break;
    case "area": {
      const a = parseArea(td.text);
      a.zips.forEach((z) => { if (!said.z.includes(z) && !known.z.includes(z)) errs.push(`ZIP ${z} was not said by the customer`); });
      free(String(td.text ?? "").replace(/\b\d{5}\b/g, ""), "number in the area");
      break;
    }
    case "prices": for (const p of td.items ?? []) { num(String(p.price_usd), `price for "${p.name}"`); free(`${p.name} ${p.note ?? ""}`, "number in a price line"); } break;
    case "faq": for (const x of td.items ?? []) { free(x.q, "number in a question"); free(x.a, "number in an answer"); } break;
    case "hours": for (const d of DAYS) { const v = td.days?.[d]; if (v && !v.closed) { time(v.open, `${DAY_LABEL[d]} opening`); time(v.close, `${DAY_LABEL[d]} closing`); } } break;
    case "alerts": {
      (td.mobiles ?? []).forEach((m: string) => { const e = toE164(m); if (e && e !== "invalid") phone(e, "mobile"); });
      const knownEmails = new Set([...known.e, ...said.e]);
      (td.emails ?? []).forEach((e: string) => { if (!knownEmails.has(String(e).toLowerCase())) errs.push(`email ${e} was not given by the customer`); });
      if (td.daily_summary) time(td.daily_summary, "daily summary time");
      break;
    }
    case "on_call": { const e = toE164(td.number); if (e && e !== "invalid") phone(e, "on-call number"); break; }
    case "business_phone": { const e = toE164(td.number); if (e && e !== "invalid") phone(e, "business number"); break; }
    case "emergency": (td.keywords ?? []).forEach((k: string) => free(k, "number in an emergency word")); break;
    case "tools": if (!said.u.includes(normUrl(String(td.zapier_webhook_url ?? "")))) errs.push("the webhook URL was not given by the customer"); break;
  }
  return errs;
}

// ------------------------------------------------------------------ opening hours the server reads itself (2026-12-04)
const DAY_WORDS: Record<string, number> = { mon: 0, monday: 0, mondays: 0, tue: 1, tues: 1, tuesday: 1, tuesdays: 1, wed: 2, weds: 2, wednesday: 2, wednesdays: 2,
  thu: 3, thur: 3, thurs: 3, thursday: 3, thursdays: 3, fri: 4, friday: 4, fridays: 4, sat: 5, saturday: 5, saturdays: 5, sun: 6, sunday: 6, sundays: 6 };
const DAY_SETS: Record<string, number[]> = { weekdays: [0, 1, 2, 3, 4], weekends: [5, 6], weekend: [5, 6], daily: [0, 1, 2, 3, 4, 5, 6], everyday: [0, 1, 2, 3, 4, 5, 6] };
type HTok = { k: "day"; d: number } | { k: "days"; d: number[] } | { k: "time"; h: number; m: number; ap: "am" | "pm" | null; h24: boolean }
  | { k: "to" } | { k: "closed" } | { k: "sep" };
function hoursTokens(text: string): HTok[] | null {
  let t = ` ${String(text ?? "").toLowerCase()} `.replace(/[–—−]/g, "-").replace(/\ba\.m\./g, "am").replace(/\bp\.m\./g, "pm")
    .replace(/\b(?:every ?day|7 days(?: a week)?|seven days(?: a week)?|all week)\b/g, " daily ")
    .replace(/\b(?:we(?:'re| are)|i(?:'m| am)|it'?s|our hours are|hours|open|from|is|are|on|at|then|the|and)\b/g, " ")
    .replace(/\b(?:through|thru|until|till|til|to)\b/g, " - ");
  t = t.replace(/(\d)\s*(am|pm)\b/g, "$1$2").replace(/\s*-\s*/g, " - ").replace(/[,;.&/]+(?!\d)/g, " , ");
  const out: HTok[] = [];
  for (const w of t.split(/\s+/).filter(Boolean)) {
    if (w === "-") { out.push({ k: "to" }); continue; }
    if (w === ",") { out.push({ k: "sep" }); continue; }
    if (w === "closed") { out.push({ k: "closed" }); continue; }
    if (w in DAY_WORDS) { out.push({ k: "day", d: DAY_WORDS[w] }); continue; }
    if (w in DAY_SETS) { out.push({ k: "days", d: DAY_SETS[w] }); continue; }
    if (w === "noon") { out.push({ k: "time", h: 12, m: 0, ap: "pm", h24: true }); continue; }
    const m = /^(\d{1,2})(?::([0-5]\d))?(am|pm)?$/.exec(w);
    if (!m) return null;                                   // a word this reader does not know: the model reads the message
    const h = Number(m[1]), ap = (m[3] as "am" | "pm" | undefined) ?? null;
    if (h > 23 || (ap && (h < 1 || h > 12))) return null;
    out.push({ k: "time", h, m: Number(m[2] ?? 0), ap, h24: !ap && (h >= 13 || (m[1].length === 2 && m[1][0] === "0") || h === 0) });
  }
  return out;
}
const hhmm = (h: number, m: number) => `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
/** One time span as the owner wrote it. Without am/pm: an opening hour from 5 to 11 is in the morning and the closing hour
 *  is after it on the same day ("9 to 6" = 09:00-18:00, "9 to 12" = 09:00-12:00). Anything else is not certain: null. */
function spanOf(a: Extract<HTok, { k: "time" }>, b: Extract<HTok, { k: "time" }>): [string, string] | null {
  const fix = (t: Extract<HTok, { k: "time" }>) => (t.ap === "am" ? t.h % 12 : t.ap === "pm" ? (t.h % 12) + 12 : t.h24 ? t.h : null);
  let o = fix(a), c = fix(b);
  if (o === null) { if (a.h >= 5 && a.h <= 11) o = a.h; else if (a.h === 12) o = 12; else return null; }
  if (c === null) { c = b.h === 12 ? 12 : b.h + 12; if (b.h < 1 || b.h > 12) return null; }
  const open = hhmm(o, a.m), close = hhmm(c, b.m);
  return open < close && c - o <= 18 ? [open, close] : null;
}
/** Opening hours the server can read with certainty from the owner's own words, as hours topic data; null = not certain
 *  (the model reads the message and the owner confirms its card). Certain means: every word is a day, a time, "to", "closed"
 *  or filler; each time span follows its days (or "closed" stands next to them); no day is given twice; a day that is not
 *  named is closed. Examples: "Tue to Sat 9 to 6", "mon-fri 8am-5pm, sat 9-1", "weekdays 8:30 to 5, closed weekends",
 *  "every day 9 to 9". Not certain: "9 to 5" (which days?), "mon-fri 2 to 10" (am or pm?), "friday we close at 4". */
export function parseHoursText(text: string): { days: Record<string, { closed: boolean; open: string; close: string }> } | null {
  const toks = hoursTokens(text);
  if (!toks || toks.length < 3 || toks.length > 60) return null;
  const set: Array<[string, string] | "closed" | undefined> = new Array(7).fill(undefined);
  const give = (ds: number[], v: [string, string] | "closed") => { for (const d of ds) { if (set[d] !== undefined) return false; set[d] = v; } return true; };
  let i = 0;
  const daysAt = (): number[] | null => {   // "mon", "mon - fri", "mon , wed , fri", "weekdays"
    const ds: number[] = [];
    for (;;) {
      const t = toks[i];
      if (t?.k === "days") { ds.push(...t.d); i++; }
      else if (t?.k === "day") {
        const n = toks[i + 1], e = toks[i + 2];
        if (n?.k === "to" && e?.k === "day") {
          if (e.d === t.d) return null;
          for (let d = t.d; ; d = (d + 1) % 7) { ds.push(d); if (d === e.d) break; }
          i += 3;
        } else { ds.push(t.d); i++; }
      } else break;
      if (toks[i]?.k === "sep" && (toks[i + 1]?.k === "day" || toks[i + 1]?.k === "days")) i++;
    }
    return ds.length && new Set(ds).size === ds.length ? ds : null;
  };
  while (i < toks.length) {
    if (toks[i].k === "sep") { i++; continue; }
    if (toks[i].k === "closed") {            // "closed sunday monday"
      i++;
      const ds = daysAt();
      if (!ds || !give(ds, "closed")) return null;
      continue;
    }
    const ds = daysAt();
    if (!ds) return null;
    const a = toks[i], to = toks[i + 1], b = toks[i + 2];
    if (a?.k === "closed") { i++; if (!give(ds, "closed")) return null; continue; }
    if (a?.k !== "time" || to?.k !== "to" || b?.k !== "time") return null;
    const span = spanOf(a, b);
    if (!span || !give(ds, span)) return null;
    i += 3;
  }
  if (!set.some((v) => Array.isArray(v))) return null;
  return { days: Object.fromEntries(DAYS.map((d, n) => { const v = set[n];
    return [d, Array.isArray(v) ? { closed: false, open: v[0], close: v[1] } : { closed: true, open: "", close: "" }]; })) };
}

// ------------------------------------------------------------------ redaction (section 4.5)
function luhn(d: string): boolean {
  let sum = 0;
  for (let i = 0; i < d.length; i++) {
    let x = Number(d[d.length - 1 - i]);
    if (i % 2 === 1) { x *= 2; if (x > 9) x -= 9; }
    sum += x;
  }
  return sum % 10 === 0;
}
/** An Apple app-specific password as Apple shows it: 16 letters in four groups (abcd-efgh-ijkl-mnop). */
export const APP_PASSWORD_RX = /(?<![A-Za-z0-9-])[A-Za-z]{4}-[A-Za-z]{4}-[A-Za-z]{4}-[A-Za-z]{4}(?![A-Za-z0-9-])/g;
/** Card numbers (13-19 digits passing Luhn), SSNs, "password: ..." and anything shaped like an Apple app-specific password
 *  are removed before storing or sending to the model. `app_password` says the last kind was found: that turn is answered
 *  by the server alone (no model call) and tells the customer to use the form and to revoke the password. */
export function redact(text: string): { text: string; redacted: boolean; app_password: boolean } {
  let out = String(text ?? ""), hit = false, app = false;
  out = out.replace(APP_PASSWORD_RX, () => { hit = true; app = true; return "[password removed]"; });
  out = out.replace(/\b\d(?:[ -]?\d){12,18}\b/g, (m) => {
    const d = m.replace(/\D/g, "");
    if (d.length >= 13 && d.length <= 19 && luhn(d)) { hit = true; return "[card number removed]"; }
    return m;
  });
  out = out.replace(/\b\d{3}-\d{2}-\d{4}\b/g, () => { hit = true; return "[removed]"; });
  out = out.replace(/\b(pass(?:word|code)?|pwd|pin)\s*(?:is|[:=])\s*\S+/gi, () => { hit = true; return "[removed]"; });
  return { text: out, redacted: hit, app_password: app };
}

// ------------------------------------------------------------------ the forms' error wording (portal-b.js settingsErr)
export function settingsErr(code: string, niche?: string): string {
  const m = String(code ?? ""), general = niche === "general";   // a general account's words: "urgent words", "number to ring"
  if (/not_your/.test(m)) return "You can only change your own settings.";
  const inv2 = /invalid_setting:(business\.timezone|booking\.job_types|emergency\.keywords|booking\.booking_link|booking\.provider|zapier\.webhook_url|business\.main_phone)/.exec(m);
  if (inv2) {
    return ({ "business.timezone": "Time zone wasn’t accepted. Pick one from the list.", "booking.job_types": "Services weren’t accepted (1 to 30 services, each up to 80 characters).",
      "emergency.keywords": `${general ? "Urgent" : "Emergency"} words weren’t accepted (up to 40 words, each up to 60 characters).`, "booking.booking_link": "That booking link wasn’t accepted.",
      "booking.provider": appleCalendar.on ? "Choose Google Calendar or Apple Calendar." : "Choose Google Calendar, or take messages only.", "zapier.webhook_url": "The Zapier webhook URL must start with https://",
      "business.main_phone": "Your business number should be a US phone number, like (713) 555-0100." } as Record<string, string>)[inv2[1]];
  }
  const inv = /invalid_setting:([\w.[\]]+)/.exec(m);
  if (inv) {
    const p = inv[1], n = /\[(\d+)\]/.exec(p), num = n ? " #" + (+n[1] + 1) : "";
    const what = /^faq/.test(p) ? "FAQ" + num + (/\.a$/.test(p) ? " answer (max 600 characters)" : /\.q$/.test(p) ? " question (max 300 characters)" : " (up to 25 questions)")
      : /^hours/.test(p) ? "Hours for " + (p.split(".")[1] || "a day") + " (opening must be before closing, HH:MM)"
      : /^notify\.sms/.test(p) ? "Text-alert number" + num + " (a US mobile number, up to 5)"
      : /^notify\.email/.test(p) ? "Alert email" + num + " (up to 5)"
      : /^notify\.daily/.test(p) ? "Daily summary time" : /^notify/.test(p) ? "Alerts (add at least one mobile number or email)"
      : /^booking\.slot_minutes/.test(p) ? "Appointment length (15 minutes to 2 hours)" : /^booking\.max_parallel/.test(p) ? "Appointments at the same time (1 to 20)"
      : /^after_hours/.test(p) ? "After-hours choice" : /^on_call/.test(p) ? `${general ? "Number to ring" : "On-call number"} (a US phone number)` : p;
    return what + " wasn’t accepted. Please check it and save again.";
  }
  if (/data_too_large/.test(m)) return "This is too long to save. Please shorten some answers.";
  if (/calendar_not_connected/.test(m)) return "Connect your calendar account first, or choose “No calendar: take messages only”.";
  if (/called_directly/.test(m)) return "That call came straight from your business phone, so it doesn’t test anything. Call your business number from another phone.";
  if (/no_test_call/.test(m)) return "We haven’t seen a call yet. From another phone, call your business number and let it ring.";
  if (/forwarding_not_verified/.test(m)) return "Open “Forward your missed calls” and tap “Check it now” so we can confirm it.";
  if (/no_forwarding_number/.test(m)) return "Your receptionist’s number isn’t ready yet. It appears here as soon as it is.";
  return "That didn’t save. Please try again, or use the form.";
}

// ------------------------------------------------------------------ cards
const TZ_NAME: Record<string, string> = { "America/New_York": "Eastern", "America/Detroit": "Eastern", "America/Chicago": "Central",
  "America/Denver": "Mountain", "America/Phoenix": "Arizona", "America/Los_Angeles": "Pacific", "America/Anchorage": "Alaska", "Pacific/Honolulu": "Hawaii" };
export const tzLabel = (tz: string) => (TZ_NAME[tz] ? `${TZ_NAME[tz]} time` : tz.replace(/_/g, " "));
export function fmtTime(hhmm: string): string {
  const [h, m] = hhmm.split(":").map(Number);
  return `${h % 12 === 0 ? 12 : h % 12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}
/** "Mon–Thu 7:00 AM–6:00 PM · Fri 7:00 AM–4:00 PM · Sat 8:00 AM–12:00 PM · Sun closed" */
export function hoursText(hours: Record<string, Json>): string {
  const parts: string[] = [];
  let i = 0;
  while (i < DAYS.length) {
    const v = hours[DAYS[i]] ?? null, key = JSON.stringify(v);
    let j = i;
    while (j + 1 < DAYS.length && JSON.stringify(hours[DAYS[j + 1]] ?? null) === key) j++;
    const days = i === j ? DAY_LABEL[DAYS[i]] : `${DAY_LABEL[DAYS[i]]}–${DAY_LABEL[DAYS[j]]}`;
    parts.push(Array.isArray(v) ? `${days} ${fmtTime(v[0])}–${fmtTime(v[1])}` : `${days} closed`);
    i = j + 1;
  }
  return parts.join(" · ");
}
export interface Field { key: string; label: string; kind: string; value: Json; text: string }
const label = (opts: Array<[string, string]>, k: string) => (opts.find((o) => o[0] === k) ?? [k, k])[1];

/** summary_card content for a converted proposal (title, fields with ready texts, optional note). */
export function cardFor(topic: Topic, patch: Record<string, Json>, s: Snapshot, note?: string): { title: string; fields: Field[]; note?: string } {
  const f = (key: string, lbl: string, kind: string, value: Json, text: string): Field => ({ key, label: lbl, kind, value, text: text.slice(0, 4000) });
  let fields: Field[] = [], n = note;
  switch (topic) {
    case "services": fields = [f("services", "Services", "list", patch.services, patch.services.join(" · "))]; break;
    case "meeting": fields = [f("location_mode", "Appointments", "choice", patch.location_mode, label(MEETING_TYPES, patch.location_mode)),
        ...(patch.slot_minutes ? [f("slot_minutes", "One appointment lasts", "text", patch.slot_minutes, minutesText(patch.slot_minutes))] : []),
        ...(patch.max_parallel ? [f("max_parallel", "At the same time", "text", patch.max_parallel,
          patch.max_parallel === 1 ? "1 appointment" : `Up to ${patch.max_parallel} appointments (an event on your own calendar still blocks its time)`)] : [])];
      n = n ?? MEETING_NOTES[patch.location_mode];
      break;
    case "area": {
      const a = parseArea(patch.service_area);
      fields = [f("service_area", "Area", "text", patch.service_area, [a.places.join(", "), a.zips.length ? "ZIPs " + a.zips.join(", ") : ""].filter(Boolean).join(" · "))];
      n = n ?? "Callers outside these get a polite “we don’t cover that area”.";
      break;
    }
    case "prices":
      fields = [f("fixed_prices", "Prices", "prices", parsePrices(patch.fixed_prices),
        patch.price_on_phone === "no" ? "No prices on the phone: your team gives prices." : parsePrices(patch.fixed_prices).map((p) =>
          `${p.name}: $${p.price_usd}${p.note ? ` (${p.note})` : ""}`).join(" · "))];
      if (patch.price_on_phone === "fixed") n = n ?? "Anything else is handed to you.";
      break;
    case "re_leads": fields = [f("re_lead_types", "Leads", "list", patch.re_lead_types, patch.re_lead_types.map((k: string) => label(RE_LEAD_TYPES, k)).join(" · "))]; break;
    case "re_screening":
      fields = [f("re_qualify", "Every caller is asked", "list", patch.re_qualify,
        patch.re_qualify.length ? patch.re_qualify.map((k: string) => label(RE_QUALIFY, k)).join(" · ") : "Only whether they are buying, selling or renting")];
      n = n ?? FAIR_HOUSING;
      break;
    case "faq": fields = [f("faq", `Questions & answers (${patch.faq.length})`, "faq", patch.faq,
      patch.faq.map((x: Json, i: number) => `${i + 1}. ${x.q} ${x.a}`).join("\n"))]; break;
    case "hours": fields = [f("hours", `Hours (${tzLabel(s.timezone)})`, "hours", patch.hours, hoursText(patch.hours))]; break;
    case "after_hours": fields = [f("after_hours", "After hours", "choice", patch.after_hours.mode, label(afterHoursFor(s.niche), patch.after_hours.mode))]; break;
    case "alerts": {
      const nt = patch.notify;
      fields = [f("email", "Lead alerts by email", "list", nt.email, nt.email.join(", ") || "none"),
        f("sms", "Text alerts", "list", nt.sms, nt.sms.map(fmtPhone).join(", ") || "none"),
        f("daily_summary", "Daily summary", "time", nt.daily_summary, nt.daily_summary ? fmtTime(nt.daily_summary) : "off")];
      if (nt.sms.length && !s.texting_on) n = n ?? "Texts start once business texting is approved; until then alerts come by email.";
      break;
    }
    case "on_call": fields = [f("on_call_number", titleFor("on_call", s.niche), "phone", patch.on_call_number,
      patch.on_call_number ? fmtPhone(patch.on_call_number) : "None: urgent calls become messages")]; break;
    case "emergency": fields = [f("keywords", titleFor("emergency", s.niche), "list", patch.emergency.keywords, patch.emergency.keywords.join(", ") || "None: no words count as urgent")];
      n = n ?? (patch.emergency.keywords.length ? "If a caller says one, you’re alerted right away (and anyone in danger is told to call 911 first)."
        : "You can add words later. Anyone in danger is still told to call 911 first.");
      break;
    case "calendar": fields = [patch.booking_mode === "messages_only"
      ? f("booking_mode", "Calendar", "choice", "messages_only", "No calendar: take messages only")
      : f("provider", "Calendar", "choice", patch.provider, patch.provider === "apple" ? "Apple Calendar (iCloud)" : "Google Calendar")]; break;
    case "tools": fields = [f("zapier_webhook_url", "Zapier webhook", "url", patch.zapier_webhook_url, patch.zapier_webhook_url)]; break;
    case "business_phone": fields = [f("business_phone", "Business number", "phone", patch.business_phone, fmtPhone(patch.business_phone))]; break;
  }
  return { title: topic === "hours" ? `Business hours, ${tzLabel(s.timezone)}` : titleFor(topic, s.niche), fields, ...(n ? { note: n } : {}) };
}

// ------------------------------------------------------------------ forwarding test state (portal-b.js forwardStateHtml)
export function testState(s: Snapshot, now = Date.now()): "ready" | "waiting" | "unverified" | "direct" | "mismatch" | "passed" | "no_number" {
  const it = itemOf(s, "forward_calls");
  if (it?.status === "done") return "passed";
  if (!s.tenant?.twilio_number) return "no_number";
  const d = it?.data ?? {};
  if (d.test_mismatch_from && (!d.test_unverified_at || d.test_mismatch_at >= d.test_unverified_at)) return "mismatch";
  if (d.test_unverified_at) return d.test_direct ? "direct" : "unverified";
  if (d.test_started_at && Date.parse(d.test_started_at) > now - 30 * 60000) return "waiting";
  return "ready";
}
