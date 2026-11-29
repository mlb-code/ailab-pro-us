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
// The engine's helpers (resolvePlaybook, detectPlaybook, playbookBlock) live in setup_playbooks.ts and are tested here.
// deno-lint-ignore-file no-explicit-any
import {
  AFTER_HOURS, ALL_TOPICS, DATA_TOPICS, emptyProv, ITEM_PATHS, type Niche, provenance, SKIPPABLE, type Snapshot, type Topic, TOPIC_ITEM, TOPIC_KEYS,
  topicsFor, topicToData,
} from "./setup_rules.ts";
import { SETUP_TURN_SCHEMA } from "./setup_prompt.ts";
import { customerText, detectPlaybook as detectIn, INDEX as SHIPPED_INDEX, ownerFlags, playbookBlock, PLAYBOOKS as SHIPPED, resolvePlaybook, topicPlan } from "./setup_playbooks.ts";
import { validate } from "./setup_schema.ts";
import { assert, eq } from "./test_util.ts";

const DIR = new URL("../../../config/setup_playbooks/", import.meta.url);
const readJson = (u: URL) => JSON.parse(Deno.readTextFileSync(u));
const SCHEMA = readJson(new URL("playbook.schema.json", DIR));
const INDEX = readJson(new URL("index.json", DIR));
const TENANT = readJson(new URL("../../../runtime/app/tenant_schema.json", import.meta.url));
const CONTRACT = readJson(new URL("./setup_contract.json", import.meta.url));
const check = (def: string, v: unknown) => validate(SCHEMA.$defs[def], v, SCHEMA);

// ------------------------------------------------------------------ the engine's helpers (setup_playbooks.ts, lifted from this file)
// (2026-11-28 integration: resolvePlaybook, detectPlaybook and playbookBlock moved to setup_playbooks.ts unchanged; the module
// reads the synced copies in _shared/setup_playbooks/, this test reads config/ and checks the two are the same.)

// ------------------------------------------------------------------ load
const FAMILIES: Array<{ file: string; doc: any }> = INDEX.families.map((f: string) => ({ file: `${f}.json`, doc: readJson(new URL(`${f}.json`, DIR)) }));
const PLAYBOOKS: any[] = FAMILIES.flatMap(({ doc }) => doc.playbooks.map((e: any) => ({ ...resolvePlaybook(doc.base, e), family: doc.family.id })));
const GAPS = new Map<string, any>(INDEX.product_gaps.map((g: any) => [g.id, g]));
const CLOSED_GAPS = new Map<string, any>(INDEX.closed_gaps.map((g: any) => [g.id, g]));
// not profession-specific: never in a playbook. "meeting" (where a general account's appointments happen, 2026-11-29) is a
// server-written choice question whose suggested answer is the playbook's own location_mode field, not a topics entry.
const FORWARDING: Topic[] = ["business_phone", "carrier", "test_call", "meeting"];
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
        // urgent words are the one non-skippable topic that may be optional: "no urgent words" is an empty list, which the
        // real converter accepts for such a playbook (setup_account.ts emptyUrgency) and the tenant schema allows
        assert(t === "emergency", `${p.id}.${t}: "optional" needs a skippable topic, or the urgent words`);
        const s = { ...snap(p.niche), allow_empty_urgency: true };
        assert(topicToData("emergency", { keywords: [] }, s).ok, `${p.id}.${t}: "no urgent words" is accepted by the converter`);
        assert(cfg.suggest?.keywords?.length >= 1, `${p.id}.${t}: offer at least one phrase the owner can accept`);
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
  const writes = (path: string) => writable.some((w) => path === w || path.startsWith(w + "."));
  // closed gaps (2026-11-28 combined release): each names what closed it; a setting it names really exists AND the setup
  // chat writes it; no playbook may still depend on a closed gap
  for (const g of INDEX.closed_gaps) {
    assert(!GAPS.has(g.id), `gap ${g.id} is both open and closed`);
    assert(/^\d{4}-\d{2}-\d{2}$/.test(String(g.closed)) && String(g.closed_by ?? "").length > 10, `closed gap ${g.id}: when and by what`);
    assert(!g.path_status, `closed gap ${g.id}: a closed gap has no path status`);
    if (g.config_path) {
      assert(tenantHas(g.config_path), `closed gap ${g.id}: ${g.config_path} is not in tenant_schema.json (reopen the gap)`);
      assert(writes(g.config_path), `closed gap ${g.id}: the setup chat cannot write ${g.config_path} (reopen the gap)`);
    }
  }
  eq(INDEX.closed_gaps.map((g: any) => g.id).sort(), ["call_rules", "emergency_optional", "fixed_texts_trade_wording", "general_niche", "keyword_substring_match",
    "life_safety_mode", "location_mode", "signup_picker", "trade_write"], "the gaps this release closes");
  for (const p of PLAYBOOKS) {
    const refs = [...p.gaps, ...p.wished_questions.map((w: any) => w.gap), ...p.guardrails.map((g: any) => g.gap).filter(Boolean)];
    for (const id of refs) assert(!CLOSED_GAPS.has(id), `${p.id}: still refers to the closed gap ${id}`);
  }
  const rank: Record<string, number> = { polish: 0, needed: 1, blocker: 2 }, fitOf = ["ready", "small_additions", "not_yet"];
  for (const g of INDEX.product_gaps) {
    if (g.path_status === "missing") assert(!tenantHas(g.config_path), `gap ${g.id}: ${g.config_path} now exists in the tenant config. Move it out of the gaps.`);
    if (g.path_status === "missing") assert(!writes(g.config_path), `gap ${g.id}: ${g.config_path} is written by the setup chat`);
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

// ------------------------------------------------------------------ the three settings the assistant writes with the profession
// (setup_account.ts accountPlan: faq step niche / trade / location_mode / call_rules, alerts step life_safety). The values are
// pinned here, playbook by playbook, so a change is a deliberate edit of this table.
/** The family defaults the review started from (the release brief), and the professions that differ, with the reason. */
const LIFE_SAFETY_FAMILY: Record<string, string> = {
  field_emergency: "words", field_scheduled: "words", field_project: "words", real_estate: "words",
  advisory: "present_danger", appointments: "present_danger", independent: "present_danger", personal: "present_danger", multi_team: "present_danger",
  generic: "present_danger",
};
const LIFE_SAFETY_OVERRIDE: Record<string, [string, string]> = {
  auto_repair: ["words", "vehicles on the road: a car smoking, a fuel smell or a car on fire is reported in the words the 911 line knows"],
};
// 2026-11-29: the office-or-phone professions suggest "by phone" (the owner's decision: phone appointments will be common); the
// owner confirms or changes it in the meeting question. "remote" (phone or video, not said which) is no longer suggested.
const LOCATION: Record<string, string> = {
  insurance_agent: "phone", mortgage_broker: "phone", consultant: "phone", accountant_bookkeeper: "business_site",
  salon_barber: "business_site", auto_repair: "business_site", pet_groomer_trainer: "auto", fitness_trainer: "auto", tutor: "auto",
  photographer: "auto", event_services: "customer_site", freelancer: "auto", private_individual: "auto", multi_team: "auto", generic: "auto",
};
const RULES: Record<string, string[]> = { insurance_agent: ["insurance"], mortgage_broker: ["lending"], accountant_bookkeeper: ["tax_financial"], property_manager: ["fair_housing"] };
const GENERAL_FAMILIES = ["advisory", "appointments", "independent", "personal", "multi_team", "generic"];

Deno.test("playbooks: the account type, the 911 mode, where appointments happen and the call rules, per profession", () => {
  const lifeEnum = SCHEMA.$defs.Playbook.properties.life_safety.enum, tenantLife = TENANT.$defs.Emergency.properties.life_safety.anyOf[0].enum;
  eq(lifeEnum, ["words", "present_danger"], "two 911 modes, none of them off");
  eq(tenantLife, lifeEnum, "the tenant schema has exactly the same two modes (plus null = by account type)");
  eq(SCHEMA.$defs.Playbook.properties.location_mode.enum, TENANT.$defs.Booking.properties.location_mode.enum, "location modes = the runtime's");
  eq(SCHEMA.$defs.Playbook.properties.call_rules.items.enum, TENANT.$defs.Guard.properties.rules.items.enum, "call rules = the runtime's guard.rules");
  for (const k of ["life_safety", "location_mode", "call_rules"]) assert(SCHEMA.$defs.Playbook.required.includes(k), `every playbook states ${k}`);
  for (const p of PLAYBOOKS) {
    eq(p.niche, GENERAL_FAMILIES.includes(p.family) ? "general" : p.family === "real_estate" ? "real_estate" : "home_services", `${p.id}: account type`);
    eq(p.life_safety, LIFE_SAFETY_OVERRIDE[p.id]?.[0] ?? LIFE_SAFETY_FAMILY[p.family], `${p.id}: 911 mode`);
    if (p.niche === "general") {
      eq(p.location_mode, LOCATION[p.id], `${p.id}: where appointments happen`);
      // the runtime reads the service area only when the customer is visited (tenants.py visits_customer): a playbook that
      // never visits does not ask for an area, and one that always visits does not skip it
      if (["business_site", "remote", "phone", "video"].includes(p.location_mode)) {
        eq(p.topics.area.mode, "skip", `${p.id}: ${p.location_mode} never reads a service area, so the area is not asked`);
        assert(!p.extra_questions.some((x: any) => x.maps_to.topic === "area"), `${p.id}: no question lands in the unused service area`);
      }
      if (p.location_mode === "customer_site") assert(p.topics.area.mode !== "skip", `${p.id}: visits customers, so the area is asked`);
      assert(p.trade_label || p.id === "generic" || p.label, `${p.id}: a kind of business for business.trade`);
    } else eq(p.location_mode, "customer_site", `${p.id}: trades and real estate always visit (the runtime ignores the field for them)`);
    assert(p.location_mode !== "remote", `${p.id}: suggests phone or video, not the older "remote"`);
    eq(p.call_rules, RULES[p.id] ?? [], `${p.id}: call rules`);
    eq(new Set(p.call_rules).size, p.call_rules.length, `${p.id}: no repeated rule`);
  }
  for (const id of [...Object.keys(LOCATION), ...Object.keys(RULES), ...Object.keys(LIFE_SAFETY_OVERRIDE)]) assert(PLAYBOOKS.some((p) => p.id === id), `${id} exists`);
  // every one of these lands in a setting the runtime has and the step writes (a renamed field fails here)
  const W: Array<[string, string]> = [["faq", "business.niche"], ["faq", "business.trade"], ["faq", "booking.location_mode"], ["faq", "guard.rules"], ["alerts", "emergency.life_safety"]];
  for (const [item, path] of W) {
    assert(tenantHas(path), `${path} is in tenant_schema.json`);
    assert(ITEM_PATHS[item].some((b) => path === b || path.startsWith(b + ".")), `the ${item} step writes ${path} (setup_rules ITEM_PATHS)`);
  }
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
      eq(detectIn(name, p.niche), want, `"${name}" (${p.niche})`);
    }
    if (p.id !== INDEX.detection.fallback) assert(p.detect.keywords.length >= 3 && p.detect.examples.length >= 1, `${p.id}: keywords and an example`);
  }
  for (const ex of INDEX.excluded) for (const name of ex.examples) {
    for (const niche of ["home_services", "real_estate"] as Niche[]) eq(detectIn(name, niche), { kind: "excluded", id: ex.id }, `"${name}"`);
  }
  // spot checks: the owner's answer to "what kind of work do you do?", and near misses
  const hs = (t: string) => detectIn(t, "home_services").id, re = (t: string) => detectIn(t, "real_estate").id;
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

// ------------------------------------------------------------------ what the function ships (2026-11-28 integration)
Deno.test("playbooks: the function bundle carries exactly config/setup_playbooks (synced copies, statically imported)", () => {
  eq(SHIPPED_INDEX, INDEX, "_shared/setup_playbooks/index.json = config/setup_playbooks/index.json (python3 tools/sync_config.py)");
  eq(SHIPPED, PLAYBOOKS, "the module's merged playbooks = the ones built here from config/");
  const src = Deno.readTextFileSync(new URL("./setup_playbooks.ts", import.meta.url));
  for (const f of INDEX.families) assert(src.includes(`from "./setup_playbooks/${f}.json" with { type: "json" }`), `${f}.json is imported with a literal specifier`);
});

Deno.test("playbooks: nothing the server shows from a playbook carries a price, a time or a phone number", () => {
  const TOPICS = Object.keys(SCHEMA.$defs.Partial.properties.topics.properties) as Topic[];
  let shown = 0, dropped = 0;
  for (const p of PLAYBOOKS) {
    for (const t of TOPICS) {
      const plan = topicPlan(p, t);
      if (!plan) continue;
      for (const s of [plan.ask, plan.hint, plan.why, ...plan.chips.flatMap((c) => [c.label, c.text])]) {
        if (s === null) continue;
        shown++;
        assert(!/\$/.test(s) && !/\d/.test(s.replace(/\b911\b/g, "")), `${p.id}.${t}: "${s.slice(0, 60)}" reaches the customer with a number`);
      }
      for (const raw of [p.topics[t].ask, p.topics[t].hint, p.topics[t].why]) if (raw && customerText(raw) === null) dropped++;
    }
    for (const f of ownerFlags(p)) assert(f.length <= NOTICE_MAX && !/\d/.test(f.replace(/\b911\b/g, "")), `${p.id}: owner flag "${f.slice(0, 40)}"`);
  }
  assert(shown > 500, `the playbooks still say most things (${shown} strings shown)`);
  assert(dropped > 0 && dropped < 100, `hints with an example number fall back to today's wording (${dropped})`);
  eq(customerText("For example: haircut is 35"), null); eq(customerText("Mon-Fri 9 to 5"), null); eq(customerText("call (713) 555-0100"), null);
  eq(customerText("Tell them to call 911 first."), "Tell them to call 911 first.");
});
