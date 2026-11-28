// Setup assistant playbooks (config/setup_playbooks): an offline check that every playbook is well formed AND can only
// refer to settings the product really has. Nothing here calls a service.
//   schema      every family file, every merged playbook and index.json against playbook.schema.json (setup_schema.ts)
//   real rules  topics = the engine's topics for the account's niche (setup_rules.ts); every suggestion passes the real
//               turn schema (setup_prompt.ts), the real converter (topicToData) and the provenance gate with NOTHING said by
//               the customer, so a suggestion can never smuggle in a number the owner did not give
//   real config every item key and config path a playbook writes exists in setup_rules.ts and in runtime/app/tenant_schema.json;
//               a "product gap" path must NOT be a setting the setup chat can already write
//   contract    chips and hints fit the composer limits of setup_contract.json
//   detection   keywords are unique, every example business resolves to its own playbook, excluded audiences win
//   cost        the text one playbook adds to the model's system prompt stays under index.json prompt_block.max_chars
// The three helpers below (resolvePlaybook, detectPlaybook, playbookBlock) are the reference for the engine change described
// in the internal design note (setup-agent-playbooks-design-2026-11-28): the engine can lift them as they are.
// deno-lint-ignore-file no-explicit-any
import {
  AFTER_HOURS, ALL_TOPICS, DATA_TOPICS, emptyProv, ITEM_PATHS, type Niche, provenance, SKIPPABLE, type Snapshot, type Topic, TOPIC_ITEM, TOPIC_KEYS,
  topicsFor, topicToData,
} from "./setup_rules.ts";
import { SETUP_TURN_SCHEMA } from "./setup_prompt.ts";
import { validate } from "./setup_schema.ts";
import { assert, eq } from "./test_util.ts";

const DIR = new URL("../../../config/setup_playbooks/", import.meta.url);
const readJson = (u: URL) => JSON.parse(Deno.readTextFileSync(u));
const SCHEMA = readJson(new URL("playbook.schema.json", DIR));
const INDEX = readJson(new URL("index.json", DIR));
const TENANT = readJson(new URL("../../../runtime/app/tenant_schema.json", import.meta.url));
const CONTRACT = readJson(new URL("./setup_contract.json", import.meta.url));
const check = (def: string, v: unknown) => validate(SCHEMA.$defs[def], v, SCHEMA);

// ------------------------------------------------------------------ reference helpers (what the engine needs)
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
const rx = (kw: string) => {
  const esc = kw.replace(/\*$/, "").replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+");
  return new RegExp(`(^|[^a-z0-9])${esc}${kw.endsWith("*") ? "[a-z]*" : ""}(?![a-z0-9])`);
};
const hits = (text: string, kws: string[]) => kws.filter((k) => rx(k).test(text.toLowerCase()));
/** excluded audience first; then the longest keyword among playbooks of the account's niche; else the niche default; else null
 *  (= ask the opening question; an unmatched answer falls back to index.detection.fallback). */
export function detectPlaybook(text: string, niche: Niche, index: any, playbooks: any[]): { kind: "excluded" | "playbook" | "none"; id: string | null } {
  for (const ex of index.excluded) if (hits(text, ex.keywords).length) return { kind: "excluded", id: ex.id };
  let best: { id: string; len: number } | null = null;
  for (const p of playbooks.filter((x) => x.niche === niche)) {
    for (const k of hits(text, p.detect.keywords)) if (!best || k.length > best.len) best = { id: p.id, len: k.length };
  }
  if (best) return { kind: "playbook", id: best.id };
  const dflt = index.detection.signup_niche[niche];
  return dflt ? { kind: "playbook", id: dflt } : { kind: "none", id: null };
}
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
  ].filter(Boolean).join("\n");
}

// ------------------------------------------------------------------ load
const FAMILIES: Array<{ file: string; doc: any }> = INDEX.families.map((f: string) => ({ file: `${f}.json`, doc: readJson(new URL(`${f}.json`, DIR)) }));
const PLAYBOOKS: any[] = FAMILIES.flatMap(({ doc }) => doc.playbooks.map((e: any) => ({ ...resolvePlaybook(doc.base, e), family: doc.family.id })));
const GAPS = new Map<string, any>(INDEX.product_gaps.map((g: any) => [g.id, g]));
const FORWARDING: Topic[] = ["business_phone", "carrier", "test_call"];   // not profession-specific: never in a playbook
const contentTopics = (niche: Niche) => topicsFor(niche).filter((t) => !FORWARDING.includes(t));
const strings = (v: any, out: string[] = []): string[] => {
  if (typeof v === "string") out.push(v);
  else if (v && typeof v === "object") Object.values(v).forEach((x) => strings(x, out));
  return out;
};
/** a path like "business.service_area_places" or "faq" resolved through the tenant config JSON schema */
function tenantHas(path: string): boolean {
  let node: any = TENANT;
  for (const part of path.split(".")) {
    while (node?.$ref) node = TENANT.$defs[String(node.$ref).replace("#/$defs/", "")];
    node = node?.properties?.[part];
    if (!node) return false;
  }
  return true;
}
const snap = (niche: Niche): Snapshot => ({
  niche, timezone: "America/Chicago", cfg: { business: { name: "Test Co", niche, timezone: "America/Chicago" } },
  items: ["hours", "faq", "alerts", "calendar", "tools", "forward_calls"].map((k, i) => ({ id: "i" + i, key: k, status: "todo" as const, data: {} })),
  tenant: { id: "t", twilio_number: null }, owner_name: "Sam Owner", business_name: "Test Co", plan_code: "FR_PRO", texting_on: false,
});
const NOTICE_MAX: number = CONTRACT.$defs.Block.anyOf.find((b: any) => b.properties.type.const === "notice").properties.text.maxLength;
const failures = (label: string, errs: string[]) => assert(errs.length === 0, `${label}: ${errs.slice(0, 6).join("; ")}`);

// ------------------------------------------------------------------ files and schema
Deno.test("playbooks: every file in the folder is listed, and every file and the index match the schema", () => {
  const onDisk = [...Deno.readDirSync(DIR)].map((e) => e.name).filter((n) => n.endsWith(".json")).sort();
  eq(onDisk, [...FAMILIES.map((f) => f.file), "index.json", "playbook.schema.json"].sort(), "config/setup_playbooks holds exactly the listed files");
  failures("index.json", check("Index", INDEX));
  for (const { file, doc } of FAMILIES) {
    failures(file, check("FamilyFile", doc));
    eq(`${doc.family.id}.json`, file, `${file}: family.id is the file name`);
  }
});

Deno.test("playbooks: each merged playbook is complete; ids are unique; the required audiences are covered", () => {
  for (const p of PLAYBOOKS) { const { family: _f, ...body } = p; failures(p.id, check("Playbook", body)); }
  const ids = PLAYBOOKS.map((p) => p.id);
  eq(new Set(ids).size, ids.length, "playbook ids are unique");
  const need = ["plumbing", "hvac", "electrical", "roofing", "garage_door", "pest_control", "landscaping", "cleaning", "appliance_repair", "locksmith",
    "real_estate_agent", "property_manager", "insurance_agent", "mortgage_broker", "consultant", "accountant_bookkeeper", "salon_barber", "auto_repair",
    "pet_groomer_trainer", "fitness_trainer", "photographer", "tutor", "event_services", "moving_company", "contractor_remodeler", "freelancer",
    "private_individual", "multi_team", "generic"];
  eq(need.filter((n) => !ids.includes(n)), [], "every audience the owner asked for has a playbook");
  assert(ids.includes(INDEX.detection.fallback), "the fallback playbook exists");
  for (const [niche, id] of Object.entries(INDEX.detection.signup_niche)) {
    if (id) eq(PLAYBOOKS.find((p) => p.id === id)?.niche, niche, `signup_niche.${niche} points to a playbook of that niche`);
  }
});

// ------------------------------------------------------------------ against the real engine rules
Deno.test("playbooks: the schema's topic list is the engine's topic list (a new engine topic must be added to the schema)", () => {
  eq(Object.keys(SCHEMA.$defs.Partial.properties.topics.properties).sort(), DATA_TOPICS.filter((t) => !FORWARDING.includes(t)).sort());
  eq(SCHEMA.$defs.MapsTo.properties.topic.enum.slice().sort(), DATA_TOPICS.filter((t) => !FORWARDING.includes(t)).sort());
  for (const t of FORWARDING) assert(ALL_TOPICS.includes(t), `${t} is still an engine topic`);
});

Deno.test("playbooks: the niche exists in the tenant config, the label fits business.trade, topics are exactly the niche's topics", () => {
  const niches = TENANT.$defs.Business.properties.niche.enum, tradeMax = TENANT.$defs.Business.properties.trade.maxLength;
  eq(SCHEMA.$defs.Partial.properties.niche.enum.slice().sort(), niches.slice().sort(), "schema niches = tenant config niches");
  for (const p of PLAYBOOKS) {
    assert(niches.includes(p.niche), `${p.id}: niche ${p.niche} is not offered by the receptionist`);
    assert(p.trade_label.length <= tradeMax, `${p.id}: trade_label is longer than business.trade allows`);
    eq(Object.keys(p.topics).sort(), contentTopics(p.niche).slice().sort(), `${p.id}: topics`);
    for (const t of Object.keys(p.topics)) assert(typeof p.topics[t].mode === "string", `${p.id}.${t}: mode is set after the merge`);
  }
});

Deno.test("playbooks: modes only ask for what the engine can do today, or name the product gap", () => {
  for (const p of PLAYBOOKS) {
    for (const [t, cfg] of Object.entries<any>(p.topics)) {
      const skippable = (SKIPPABLE as string[]).includes(t);
      if (cfg.mode === "skip") assert(skippable, `${p.id}.${t}: "skip" needs a topic the engine can skip (${SKIPPABLE.join(", ")})`);
      if (cfg.mode === "optional" && !skippable) {
        assert(t === "emergency" && p.gaps.includes("emergency_optional"), `${p.id}.${t}: "optional" needs a skippable topic, or emergency with the emergency_optional gap`);
        assert(cfg.suggest?.keywords?.length >= 1, `${p.id}.${t}: until emergency_optional ships, offer at least one phrase the owner can accept`);
      }
      if (cfg.mode === "preset") assert(cfg.suggest, `${p.id}.${t}: "preset" needs a suggestion to show as the card`);
      if (cfg.caller_questions) eq(t, "faq", `${p.id}.${t}: caller_questions belongs to faq`);
      if (cfg.price_names) eq(t, "prices", `${p.id}.${t}: price_names belongs to prices`);
      if (cfg.mode !== "skip" && !["alerts", "tools"].includes(t)) assert(cfg.ask, `${p.id}.${t}: a question for this audience`);
    }
    assert(p.topics.faq.caller_questions?.length >= 4, `${p.id}: at least four typical caller questions`);
  }
});

Deno.test("playbooks: every suggestion is valid topic data, converts with the real converter and needs no number from the owner", () => {
  for (const p of PLAYBOOKS) {
    const s = snap(p.niche);
    for (const [t, cfg] of Object.entries<any>(p.topics)) {
      if (!cfg.suggest) continue;
      const topic = t as Topic;
      failures(`${p.id}.${t}.suggest (turn schema)`, validate(SETUP_TURN_SCHEMA, { reply: "ok", ops: [{ op: "propose", topic, data: cfg.suggest }] }));
      const conv = topicToData(topic, cfg.suggest, s);
      assert(conv.ok, `${p.id}.${t}.suggest: ${conv.ok ? "" : conv.reason}`);
      failures(`${p.id}.${t}.suggest (provenance with nothing said)`, provenance(topic, cfg.suggest, emptyProv(), s));
      assert(!["hours", "alerts", "on_call", "business_phone", "tools"].includes(t), `${p.id}.${t}: no suggestions for hours, contacts or links`);
      if (t === "prices") eq(cfg.suggest, { mention: false, items: [] }, `${p.id}.prices: the only price suggestion is "no prices on the phone"`);
      if (t === "calendar") eq(cfg.suggest.choice, "messages_only", `${p.id}.calendar: only messages_only can be preset`);
    }
    for (const [t, cfg] of Object.entries<any>(p.topics)) {
      if (!cfg.recommend) continue;
      const [group, value] = cfg.recommend.split(":");
      eq(group, t, `${p.id}.${t}.recommend names its own topic`);
      const options = t === "after_hours" ? AFTER_HOURS.map((a) => a[0]) : ["google", "calendly", "messages_only"];   // the engine's choice ids
      assert(options.includes(value), `${p.id}.${t}.recommend: ${value} is not an option the engine offers`);
    }
  }
});

Deno.test("playbooks: urgent phrases are specific (they are matched anywhere in what a caller says)", () => {
  const common = new Set(["today", "tomorrow", "help", "now", "asap", "call", "urgent", "emergency", "please", "problem", "issue", "water", "broken", "late"]);
  for (const p of PLAYBOOKS) {
    for (const k of p.topics.emergency.suggest?.keywords ?? []) {
      assert(k.length >= 6 && !common.has(k.toLowerCase()), `${p.id}: urgent phrase "${k}" is too short or too common`);
      assert(!/\d/.test(k), `${p.id}: urgent phrase "${k}" has a number`);
    }
  }
});

// ------------------------------------------------------------------ against the real config
Deno.test("playbooks: every setting a playbook writes exists in the setup rules and in the tenant config schema", () => {
  for (const [item, paths] of Object.entries(ITEM_PATHS)) for (const path of paths) assert(tenantHas(path), `setup_rules ITEM_PATHS ${item}: ${path} is not in tenant_schema.json`);
  for (const p of PLAYBOOKS) {
    for (const t of Object.keys(p.topics) as Topic[]) {
      assert(TOPIC_KEYS[t]?.length, `${p.id}.${t}: the engine has no item keys for this topic`);
      assert(ITEM_PATHS[TOPIC_ITEM[t]]?.length, `${p.id}.${t}: the engine has no config paths for this topic`);
    }
    const qids = new Set<string>();
    for (const x of p.extra_questions) {
      assert(!qids.has(x.id), `${p.id}: extra question id ${x.id} twice`); qids.add(x.id);
      const m = x.maps_to, topic = m.topic as Topic;
      assert(contentTopics(p.niche).includes(topic), `${p.id}.${x.id}: ${topic} is not a topic of this niche`);
      assert(p.topics[topic].mode !== "skip", `${p.id}.${x.id}: maps to ${topic}, which this playbook skips`);
      assert(TOPIC_KEYS[topic].includes(m.item_key), `${p.id}.${x.id}: ${m.item_key} is not an item key of ${topic}`);
      assert(ITEM_PATHS[TOPIC_ITEM[topic]].some((base) => m.config_path === base || m.config_path.startsWith(base + ".")),
        `${p.id}.${x.id}: ${m.config_path} is not a config path the ${TOPIC_ITEM[topic]} step writes`);
      assert(tenantHas(m.config_path), `${p.id}.${x.id}: ${m.config_path} is not in tenant_schema.json`);
      eq(topic === "faq", typeof x.faq_q === "string", `${p.id}.${x.id}: faq_q goes with a faq mapping, and only with it`);
    }
    assert(p.extra_questions.length >= 1, `${p.id}: at least one profession question`);
  }
});

Deno.test("playbooks: product gaps are honest (a 'missing' setting is really missing, fit follows the gaps)", () => {
  const writable = Object.values(ITEM_PATHS).flat();
  const rank: Record<string, number> = { polish: 0, needed: 1, blocker: 2 }, fitOf = ["ready", "small_additions", "not_yet"];
  for (const g of INDEX.product_gaps) {
    if (g.path_status === "missing") assert(!tenantHas(g.config_path), `gap ${g.id}: ${g.config_path} now exists in the tenant config. Move it out of the gaps.`);
    if (g.path_status === "exists_not_writable") {
      assert(tenantHas(g.config_path), `gap ${g.id}: ${g.config_path} should exist in the tenant config`);
      assert(!writable.some((w) => g.config_path === w || g.config_path.startsWith(w + ".")) || g.config_path === "real_estate.agent_name",
        `gap ${g.id}: the setup chat can already write ${g.config_path}`);
    }
    eq(!!g.config_path, !!g.path_status, `gap ${g.id}: config_path and path_status go together`);
    if (!g.global) assert(PLAYBOOKS.some((p) => p.gaps.includes(g.id)), `gap ${g.id}: no playbook refers to it`);
  }
  for (const p of PLAYBOOKS) {
    for (const id of p.gaps) assert(GAPS.has(id), `${p.id}: unknown gap ${id}`);
    for (const w of p.wished_questions) assert(GAPS.has(w.gap), `${p.id}: wished question refers to unknown gap ${w.gap}`);
    const worst = Math.max(0, ...p.gaps.map((id: string) => rank[GAPS.get(id).severity]));
    eq(p.fit, fitOf[worst], `${p.id}: fit follows its worst gap`);
    const gids = new Set<string>();
    for (const g of p.guardrails) {
      assert(!gids.has(g.id), `${p.id}: guardrail ${g.id} twice`); gids.add(g.id);
      eq(g.layer === "setup", g.status === "setup_assistant", `${p.id}.${g.id}: setup rules have status setup_assistant, and only they`);
      eq(g.status === "needs_runtime", typeof g.gap === "string", `${p.id}.${g.id}: a rule that needs a product change names the gap, and only then`);
      if (g.gap) assert(p.gaps.includes(g.gap), `${p.id}.${g.id}: gap ${g.gap} is not listed on the playbook`);
    }
    assert(p.guardrails.some((g: any) => g.layer === "receptionist") && p.guardrails.some((g: any) => g.layer === "setup"), `${p.id}: rules for both the receptionist and the assistant`);
  }
  // the real-estate guard rule (fair housing) runs only for real-estate accounts: a playbook may call it "today" only there
  for (const p of PLAYBOOKS) for (const g of p.guardrails) if (g.id === "fair_housing") eq([p.niche, g.status], ["real_estate", "runtime_today"]);
});

// ------------------------------------------------------------------ against the client contract and the page checks
Deno.test("playbooks: chips, hints and questions fit the contract; no prices, links or markup in any text", () => {
  const comp = CONTRACT.$defs.Composer.properties, qr = comp.quick_replies;
  const maxChips = qr.maxItems, maxLabel = qr.items.properties.label.maxLength, maxText = qr.items.properties.input.properties.text.maxLength;
  for (const p of PLAYBOOKS) {
    for (const [t, cfg] of Object.entries<any>(p.topics)) {
      assert((cfg.chips ?? []).length <= maxChips, `${p.id}.${t}: more than ${maxChips} chips`);
      for (const c of cfg.chips ?? []) assert(c.label.length <= maxLabel && c.text.length <= maxText, `${p.id}.${t}: chip "${c.label}" is too long`);
      if (cfg.hint) assert(cfg.hint.length <= comp.hint.maxLength, `${p.id}.${t}: hint is longer than the composer allows`);
      if ((cfg.chips ?? []).length && ["after_hours", "calendar", "tools"].includes(t)) assert(false, `${p.id}.${t}: this topic shows the engine's own choices, not chips`);
    }
    const flags = p.guardrails.filter((g: any) => g.owner_flag);
    assert(flags.length <= CONTRACT.$defs.Message.properties.blocks.maxItems - 1, `${p.id}: ${flags.length} owner heads-ups do not fit one message`);
    for (const g of flags) assert(g.owner_flag.length <= NOTICE_MAX, `${p.id}.${g.id}: owner_flag is longer than a notice allows`);
    for (const s of strings({ ...p, detect: null })) {
      assert(!/\$\s?\d/.test(s), `${p.id}: a dollar amount in "${s.slice(0, 60)}" (playbooks never carry prices)`);
      assert(!/https?:|www\.|[*#`<>]/.test(s), `${p.id}: a link or markup in "${s.slice(0, 60)}"`);
      assert(!/\p{Extended_Pictographic}/u.test(s), `${p.id}: an emoji in "${s.slice(0, 60)}"`);
    }
  }
});

// ------------------------------------------------------------------ detection
Deno.test("playbooks: keywords belong to one audience; examples resolve to their own playbook; excluded audiences win", () => {
  const owner = new Map<string, string>();
  const claim = (k: string, who: string) => {
    eq(k, k.toLowerCase().trim(), `keyword "${k}" is lower case`);
    assert(!owner.has(k), `keyword "${k}" is used by ${owner.get(k)} and ${who}`); owner.set(k, who);
  };
  for (const ex of INDEX.excluded) ex.keywords.forEach((k: string) => claim(k, `excluded:${ex.id}`));
  for (const p of PLAYBOOKS) p.detect.keywords.forEach((k: string) => claim(k, p.id));
  for (const p of PLAYBOOKS) {
    for (const name of p.detect.examples) {
      const want = p.detect.keywords.length ? { kind: "playbook", id: p.id } : { kind: "none", id: null };   // the fallback has no keywords
      eq(detectPlaybook(name, p.niche, INDEX, PLAYBOOKS), want, `"${name}" (${p.niche})`);
    }
    if (p.id !== INDEX.detection.fallback) assert(p.detect.keywords.length >= 3 && p.detect.examples.length >= 1, `${p.id}: keywords and an example`);
  }
  for (const ex of INDEX.excluded) for (const name of ex.examples) {
    for (const niche of ["home_services", "real_estate"] as Niche[]) eq(detectPlaybook(name, niche, INDEX, PLAYBOOKS), { kind: "excluded", id: ex.id }, `"${name}"`);
  }
  // spot checks: the owner's answer to "what kind of work do you do?", and near misses
  const hs = (t: string) => detectPlaybook(t, "home_services", INDEX, PLAYBOOKS).id, re = (t: string) => detectPlaybook(t, "real_estate", INDEX, PLAYBOOKS).id;
  eq(hs("we do lawn care and mowing"), "landscaping");            // "lawn" is not "law"
  eq(hs("I'm a mortgage broker"), "mortgage_broker");
  eq(hs("insurance agency, mostly auto and home"), "insurance_agent");
  eq(hs("mobile dog grooming"), "pet_groomer_trainer");
  eq(hs("photo booth rentals for weddings"), "event_services");   // the longest keyword wins over "photo*"
  eq(hs("massage therapy studio"), "mental_health");              // conservative: any therapy wording goes to a person
  eq(hs("family dental front desk"), "healthcare");
  eq(hs("personal injury attorney"), "legal");
  eq(hs("kayak rentals"), null);                                   // no match: ask the opening question, then the fallback
  eq(re("Sunset Realty"), "real_estate_agent");
  eq(re("Sunset Property Management"), "property_manager");
  eq(re("Lopez Plumbing"), "real_estate_agent");                   // a real-estate account never gets a trade playbook
});

// ------------------------------------------------------------------ cost
Deno.test("playbooks: one playbook adds a bounded block to the model's prompt", () => {
  const max = INDEX.prompt_block.max_chars;
  let worst = 0;
  for (const p of PLAYBOOKS) {
    const block = playbookBlock(p);
    worst = Math.max(worst, block.length);
    assert(block.length <= max, `${p.id}: the prompt block is ${block.length} characters (limit ${max})`);
    assert(block.includes(p.brief) && !block.includes("undefined"), `${p.id}: block is well formed`);
  }
  assert(worst > 600, "blocks carry real content");
});
