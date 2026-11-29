// End-to-end, offline: what the setup assistant writes is exactly what the receptionist runtime reads (combined release
// 2026-11-28). Full chats on the real turn engine (scripted model, in-memory store, writes through the parity-tested
// onboarding_patch) for four owners:
//   salon      signs up as "Other business" (niche general, "What kind of business?" = hair salon), goes through every data
//              topic to the forwarding step: a general account at the business, booking on, no urgent words, present danger
//   insurance  signs up as home services ("Shield Insurance Group"): moved to general, the insurance rule written before the
//              first question and still there at the end (add-only), messages only, by phone or video
//   plumber    a trade, unchanged: stays home services, its words and the word-based 911 line
//   dentist    stopped at once: the config is not touched
// The final configs are compared with runtime/tests/fixtures/setup_agent_final_configs.json, and that file is what
// runtime/tests/test_setup_agent_final_configs.py loads with the runtime's own tenant validation, the go-live checks and a
// simulated call. Changed the engine on purpose? Regenerate: UPDATE_SETUP_FIXTURES=1 deno test -A --node-modules-dir=none _shared/setup_journeys_test.ts
// deno-lint-ignore-file no-explicit-any
import { runTurn, type Input } from "./setup_engine.ts";
import { scriptedSetupModel, type SetupModel } from "./setup_model.ts";
import { assert, eq } from "./test_util.ts";
import { blocks, cards, confirmLatest, contractErrors, days, defaultConfig, isAccountWrite, lastText, propose, stateMsg, turn, world } from "./setup_fixtures_test.ts";

const realFetch = globalThis.fetch;
globalThis.fetch = (() => Promise.reject(new Error("network disabled in tests"))) as typeof fetch;
addEventListener("unload", () => { globalThis.fetch = realFetch; });

const FIXTURE = new URL("../../../runtime/tests/fixtures/setup_agent_final_configs.json", import.meta.url);
const TENANT_SCHEMA = JSON.parse(Deno.readTextFileSync(new URL("../../../runtime/app/tenant_schema.json", import.meta.url)));
type T = ReturnType<typeof world>;
let n = 0, ms = Date.parse("2026-11-30T15:00:00Z");
async function send(t: T, model: SetupModel | null, input: Input) {
  ms += 6000; (t.store as any).clock = () => ms;
  const r = await runTurn({ store: t.store, db: t.db, model, log: () => {}, now: () => ms }, { userId: t.uid, client_turn_id: `journey-${String(++n).padStart(6, "0")}`, input });
  const errs = contractErrors(r.body, r.status === 200 ? "Response" : "Error");
  if (errs.length) throw new Error(`response does not match the contract:\n${errs.join("\n")}`);
  return r;
}
const msg = (text: string): Input => ({ type: "message", text });
const card = (r: any) => cards(r.body).pop();
const conv = (t: T) => [...t.store.convs.values()][0];
const confirm = (t: T, model: SetupModel, r: any) => send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
/** The browser copy of the runtime's tenant schema validator (site/start/assets/tenant-schema.js), as a first check here;
 *  the runtime's own pydantic validation reads the same configs in test_setup_agent_final_configs.py. */
function schemaErrors(cfg: any): string[] {
  return (globalThis as any).TenantSchema.validate(cfg).map((e: any) => `${e.path}: ${e.code}`);
}
async function loadSchema() {
  const g = globalThis as any;
  g.window ??= g;
  g.fetch = (() => Promise.resolve(new Response(JSON.stringify(TENANT_SCHEMA)))) as typeof fetch;
  (0, eval)(Deno.readTextFileSync(new URL("../../../site/start/assets/tenant-schema.js", import.meta.url)));
  await g.TenantSchema.load();
  g.fetch = (() => Promise.reject(new Error("network disabled in tests"))) as typeof fetch;
}

// ------------------------------------------------------------------ the four owners
async function salon() {
  const t = world({ niche: "general" });
  Object.assign(t.cfg().business, { name: "Luna Hair Studio", trade: "hair salon" });   // private.default_tenant_config from the sign-up
  t.cfg().booking.job_types = ["Appointment"];
  t.cfg().notify.email = ["owner@lunahair.test"];
  const model = scriptedSetupModel([
    turn("Here's what I understood.", [propose("services", { items: ["Haircut", "Color", "Blowout"] })]), confirmLatest(),
    turn("Your hours.", [propose("hours", { days: days({ mon: ["09:00", "18:00"], tue: ["09:00", "18:00"], wed: ["09:00", "18:00"], thu: ["09:00", "18:00"], fri: ["09:00", "18:00"], sat: ["10:00", "15:00"] }) })]),
    turn("Prices.", [propose("prices", { mention: true, items: [{ name: "Haircut", price_usd: 45, note: "" }, { name: "Blowout", price_usd: 35, note: "" }] })]),
    turn("Your answers.", [propose("faq", { items: [{ q: "Where are you located?", a: "We are at 210 Elm Street, next to the public library." },
      { q: "Do you take walk-ins?", a: "We work by appointment, and I can book one for you." }] })]),
    turn("Alerts.", [propose("alerts", { emails: ["owner@lunahair.test"], mobiles: [], daily_summary: "19:00" })]),
  ]);
  let r = await send(t, model, { type: "resume" });
  eq([conv(t).playbook, conv(t).playbook_source], ["salon_barber", "business_name"], "chosen from the sign-up answer, no opening question");
  assert(/From what you told us at sign-up, I'll set this up for hair and beauty; tell me if that's off\. First: what should the receptionist book/.test(lastText(r)), lastText(r));
  eq(t.w.writes.filter(isAccountWrite).map((w) => Object.keys(w.data).filter((k) => ["trade", "niche", "location_mode", "call_rules", "life_safety"].includes(k))),
    [["location_mode"], ["life_safety"]], "the owner's own words and the general niche are already there; only where and the 911 mode are written");
  r = await send(t, model, msg("haircut, color and blowouts")); eq(card(r).topic, "services");
  r = await send(t, model, msg("yes"));
  assert(/Where do your appointments happen\?/.test(lastText(r)), lastText(r));
  r = await send(t, model, { type: "choose", choice_id: "meeting:business_site" });
  assert(/When are you open\?/.test(lastText(r)), "no service area for a salon: " + lastText(r));
  r = await send(t, model, msg("mon to fri 9 to 6, saturday 10 to 3")); eq(card(r).topic, "hours");
  r = await confirm(t, model, r);
  eq(blocks(r, "choices")[0].options[0].id, "after_hours:book_next_day", "booking is offered");
  r = await send(t, model, { type: "choose", choice_id: "after_hours:book_next_day" });
  r = await send(t, model, msg("a haircut is 45 and a blowout 35")); eq(card(r).topic, "prices");
  r = await confirm(t, model, r);
  r = await send(t, model, msg("we're at 210 Elm Street next to the library, and it's by appointment")); eq(card(r).topic, "faq");
  r = await confirm(t, model, r);
  r = await send(t, model, msg("just email")); eq(card(r).topic, "alerts");
  r = await confirm(t, model, r);
  assert(!/on-call|emergenc|technician/i.test(lastText(r)), "a general account's question for the number to ring: " + lastText(r));
  // live test 2026-11-29: the button "No, just take messages" put "no on-call number" in the owner's own bubble
  // the chip sends the button's own words (the owner's bubble shows what they pressed), and needs no model call
  eq(r.body.composer.quick_replies.map((q: any) => [q.label, q.input.text]), [["No, just take messages", "No, just take messages"]]);
  const before = model.requests.length;
  r = await send(t, model, msg("No, just take messages")); eq(card(r).topic, "on_call");
  eq(model.requests.length, before, "no model call for the chip");
  eq(lastText(r), "OK, no number to ring.");
  eq([card(r).title, card(r).fields[0].label, card(r).fields[0].text], ["Number to ring", "Number to ring", "None: urgent calls become messages"]);
  assert(/words: this is not a trade business\. Say "number to ring" \(never "on-call"\)/.test(stateMsg(model.requests[model.requests.length - 1])), "the model is told the account's words");
  r = await confirm(t, model, r);
  r = await send(t, model, msg("no urgent words")); eq([card(r).topic, card(r).title], ["emergency", "Urgent words"]);
  r = await confirm(t, model, r);
  r = await send(t, model, { type: "choose", choice_id: "calendar:apple" });
  assert(blocks(r, "action").some((b: any) => b.action === "connect_calendar" && b.provider === "apple"), "the Apple Calendar form button");
  // the form (apple-calendar.js): the runtime stores the encrypted sign-in, then the portal marks the step done
  t.w.credentials.add(`${t.tenantId}:apple`);
  await t.db.update(t.items.calendar, "done", { provider: "apple", connected_at: "2026-11-29T10:00:00.000Z", booking_mode: null });
  r = await send(t, model, { type: "event", event: "calendar_returned" });
  assert(/^Apple Calendar connected\./.test(lastText(r)), lastText(r));
  r = await send(t, model, { type: "choose", choice_id: "tools:skip" });
  assert(/Is that the number your customers call\?/.test(lastText(r)), lastText(r));
  r = await send(t, model, msg("yes"));
  r = await send(t, model, { type: "choose", choice_id: "carrier:verizon" });
  eq(r.body.progress.topic, "test_call", "every data topic is done; only the forwarding test is left");
  eq(model.left(), 0, "every scripted model turn was used");
  return t;
}
async function insurance() {
  const t = world();
  t.cfg().business.name = "Shield Insurance Group";
  t.cfg().notify.email = ["dana@shieldins.test"];
  const model = scriptedSetupModel([
    turn("Here's what I understood.", [propose("services", { items: ["Quote review call", "Policy review call"] })]), confirmLatest(),
    turn("Your hours.", [propose("hours", { days: days({ mon: ["08:30", "17:00"], tue: ["08:30", "17:00"], wed: ["08:30", "17:00"], thu: ["08:30", "17:00"], fri: ["08:30", "17:00"] }) })]),
    turn("Your answers.", [propose("faq", { items: [{ q: "Which kinds of insurance do you write?", a: "Auto, home, renters and small business." }] })]),
    turn("Alerts.", [propose("alerts", { emails: ["dana@shieldins.test"], mobiles: [], daily_summary: "19:00" })]),
  ]);
  let r = await send(t, model, { type: "resume" });
  eq(conv(t).playbook, "insurance_agent");
  eq([t.cfg().business.niche, t.cfg().guard?.rules], ["general", ["insurance"]], "the rule is written before the first question");
  r = await send(t, model, msg("quote reviews and policy reviews")); r = await send(t, model, msg("yes"));
  eq(blocks(r, "choices")[0].options[0], { id: "meeting:phone", label: "By phone: I call the customer (most common)" }, "insurance: by phone suggested");
  r = await send(t, model, { type: "choose", choice_id: "meeting:phone" });
  r = await send(t, model, msg("weekdays 8:30 to 5")); r = await confirm(t, model, r);
  r = await send(t, model, { type: "choose", choice_id: "after_hours:message_only" });
  eq([card(r).topic, card(r).fields[0].text], ["prices", "No prices on the phone: your team gives prices."], "the playbook's preset");
  r = await confirm(t, model, r);
  r = await send(t, model, msg("auto, home, renters and small business")); r = await confirm(t, model, r);
  r = await send(t, model, msg("just email")); r = await confirm(t, model, r);
  r = await send(t, model, msg("no number to ring")); r = await confirm(t, model, r);
  r = await send(t, model, msg("no urgent words")); r = await confirm(t, model, r);
  r = await send(t, model, { type: "choose", choice_id: "calendar:messages_only" });
  r = await send(t, model, { type: "choose", choice_id: "tools:skip" });
  r = await send(t, model, msg("yes"));
  r = await send(t, model, { type: "choose", choice_id: "carrier:att" });
  eq(r.body.progress.topic, "test_call");
  eq(model.left(), 0);
  return t;
}
async function plumber() {
  const t = world();
  const model = scriptedSetupModel([turn("Here's what I understood.", [propose("services", { items: ["Drain cleaning", "Leak repair", "Water heater repair"] })]), confirmLatest(),
    turn("Area.", [propose("area", { text: "Houston, Bellaire, 77005" })])]);
  await send(t, model, { type: "resume" });
  await send(t, model, msg("drains, leaks and water heaters")); await send(t, model, msg("yes"));
  const r = await send(t, model, msg("houston, bellaire and 77005")); await confirm(t, model, r);
  return t;
}

// ------------------------------------------------------------------ the journeys, then the file the runtime test reads
Deno.test("journeys: salon (general sign-up), insurance (rules locked), plumber (unchanged), dentist (stopped); the final configs are the runtime fixture", async () => {
  await loadSchema();
  const s = await salon(), i = await insurance(), p = await plumber();
  const sc = s.cfg(), ic = i.cfg(), pc = p.cfg();
  eq([sc.business.niche, sc.business.trade, sc.booking.location_mode, sc.booking.enabled, sc.booking.provider, sc.emergency.keywords, sc.emergency.life_safety, sc.guard],
    ["general", "hair salon", "business_site", true, "apple", [], "present_danger", undefined], "salon: what the receptionist will run on");
  eq([sc.business.service_area_zips, sc.business.service_area_places ?? []], [[], []], "salon: no area, so no ZIP is ever asked");
  eq([ic.business.niche, ic.business.trade, ic.booking.location_mode, ic.booking.enabled, ic.guard.rules, ic.emergency.life_safety, ic.pricing.mode],
    ["general", "insurance agency", "phone", false, ["insurance"], "present_danger", "none"], "insurance: moved to general, rule locked in, by phone");
  eq([pc.business.niche, pc.business.trade, pc.emergency.life_safety, pc.booking.location_mode, pc.guard], ["home_services", "plumbing", "words", undefined, undefined],
    "plumber: home services as before (its words and the trade 911 mode)");
  for (const [name, cfg] of [["salon", sc], ["insurance", ic], ["plumber", pc]] as const) eq(schemaErrors(cfg), [], `${name}: valid against tenant_schema.json`);
  // the dentist: stopped, nothing about the business written
  const d = world();
  d.cfg().business.name = "Smile Bright Dental";
  const before = structuredClone(d.cfg());
  const r = await send(d, scriptedSetupModel([]), { type: "resume" });
  eq([conv(d).excluded_audience, r.body.composer.enabled], ["healthcare", false]);
  eq(d.cfg(), before, "dentist: the tenant config is untouched");
  eq(d.w.writes.filter(isAccountWrite).length, 0);
  eq(defaultConfig().business.niche, "home_services");

  const out = { $comment: "Generated by supabase/functions/_shared/setup_journeys_test.ts (UPDATE_SETUP_FIXTURES=1): the tenant configs the setup " +
      "assistant ends with. Read by runtime/tests/test_setup_agent_final_configs.py. Do not edit by hand.",
    salon: sc, insurance: ic, plumber: pc };
  const text = JSON.stringify(out, null, 2) + "\n";
  if (Deno.env.get("UPDATE_SETUP_FIXTURES") === "1") Deno.writeTextFileSync(FIXTURE, text);
  eq(Deno.readTextFileSync(FIXTURE), text, "runtime/tests/fixtures/setup_agent_final_configs.json is what the assistant writes today (regenerate: UPDATE_SETUP_FIXTURES=1)");
});
