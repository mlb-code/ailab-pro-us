// End-to-end, offline: what the setup assistant writes is exactly what the receptionist runtime reads (combined release
// 2026-11-28). Full chats on the real turn engine (scripted model, in-memory store, writes through the parity-tested
// onboarding_patch) for four owners:
//   salon      signs up as "Other business" (niche general, "What kind of business?" = hair salon): the starter card except
//              the urgent words (none), hours, Apple Calendar, two optional extras, to the forwarding step: a general account
//              at the business, booking on, no urgent words, present danger
//   insurance  signs up as home services ("Shield Insurance Group"): moved to general, the insurance rule written before the
//              starter card and still there at the end (add-only), messages only, by phone, no prices by phone
//   plumber    a trade: stays home services, its words and the word-based 911 line; the starter card, hours, a service area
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
    turn("Your answers.", [propose("faq", { items: [{ q: "Where are you located?", a: "We are at 210 Elm Street, next to the public library." },
      { q: "Do you take walk-ins?", a: "We work by appointment, and I can book one for you." }] })]),
  ]);
  let r = await send(t, model, { type: "resume" });
  eq([conv(t).playbook, conv(t).playbook_source], ["salon_barber", "business_name"], "chosen from the sign-up answer, no opening question");
  eq(lastText(r), "From what you told us at sign-up, I'll set this up for hair and beauty; tell me if that's off. Here's a starter setup with the usual choices for hair and beauty. Use it as it is, or change something.");
  eq(t.w.writes.filter(isAccountWrite).map((w) => Object.keys(w.data).filter((k) => ["trade", "niche", "location_mode", "call_rules", "life_safety"].includes(k))),
    [["location_mode"], ["life_safety"]], "the owner's own words and the general niche are already there; only where and the 911 mode are written");
  // the starter card, except the urgent words: this owner wants none
  r = await send(t, model, { type: "change", proposal_id: card(r).proposal_id });
  r = await send(t, model, { type: "choose", choice_id: "starter:emergency" });
  eq([t.cfg().booking.location_mode, t.cfg().after_hours.mode, t.cfg().booking.job_types.includes("Haircut")], ["business_site", "book_next_day", true]);
  r = await send(t, model, msg("no urgent words")); eq([card(r).topic, card(r).title, card(r).status], ["emergency", "Urgent words", "confirmed"]);
  assert(/When are you open\?/.test(lastText(r)), "no service area for a salon: " + lastText(r));
  r = await send(t, model, msg("mon to fri 9 to 6, saturday 10 to 3")); eq([card(r).topic, card(r).status], ["hours", "confirmed"]);
  r = await send(t, model, { type: "choose", choice_id: "calendar:apple" });
  assert(blocks(r, "action").some((b: any) => b.action === "connect_calendar" && b.provider === "apple"), "the Apple Calendar form button");
  // the form (apple-calendar.js): the runtime stores the encrypted sign-in, then the portal marks the step done
  t.w.credentials.add(`${t.tenantId}:apple`);
  await t.db.update(t.items.calendar, "done", { provider: "apple", connected_at: "2026-11-29T10:00:00.000Z", booking_mode: null });
  r = await send(t, model, { type: "event", event: "calendar_returned" });
  assert(/^Apple Calendar connected\. Your receptionist has the basics\. It has no prepared answers yet, so when a caller asks a question it takes a message\./.test(lastText(r)), lastText(r));
  assert(/Is that the number your customers call\?/.test(lastText(r)), lastText(r));
  // the optional extras, in a general account's words (no service area: customers come to the salon)
  eq(blocks(r, "choices")[0].options.map((o: any) => o.label), ["Add prices", "Add questions & answers", "Add a number to ring", "Connect other tools"]);
  eq(model.requests.length, 0, "everything a salon needs to go live, without one model call");
  r = await send(t, model, { type: "choose", choice_id: "later:on_call" });
  assert(!/on-call|emergenc|technician/i.test(lastText(r)), "a general account's question for the number to ring: " + lastText(r));
  // live test 2026-11-29: the button "No, just take messages" put "no on-call number" in the owner's own bubble
  // the chip sends the button's own words (the owner's bubble shows what they pressed), and needs no model call
  eq(r.body.composer.quick_replies.map((q: any) => [q.label, q.input.text]), [["No, just take messages", "No, just take messages"]]);
  r = await send(t, model, msg("No, just take messages")); eq([card(r).topic, card(r).status], ["on_call", "confirmed"]);
  eq(model.requests.length, 0, "no model call for the chip");
  assert(lastText(r).startsWith("OK, no number to ring. Want to add anything else?"), lastText(r));
  eq([card(r).title, card(r).fields[0].label, card(r).fields[0].text], ["Number to ring", "Number to ring", "None: urgent calls become messages"]);
  r = await send(t, model, { type: "choose", choice_id: "later:faq" });
  r = await send(t, model, msg("we're at 210 Elm Street next to the library, and it's by appointment")); eq(card(r).topic, "faq");
  assert(/words: this is not a trade business\. Say "number to ring" \(never "on-call"\)/.test(stateMsg(model.requests[model.requests.length - 1])), "the model is told the account's words");
  r = await confirm(t, model, r);
  r = await send(t, model, msg("yes"));
  eq(blocks(r, "action").map((b: any) => b.action), ["test_call"], "the forwarding card asks who the line is with; the chat does not");
  eq(r.body.progress.topic, "test_call", "everything is done; only the forwarding test is left");
  eq([r.body.progress.done, r.body.progress.total], [4, 5]);
  eq(model.left(), 0, "every scripted model turn was used");
  return t;
}
async function insurance() {
  const t = world();
  t.cfg().business.name = "Shield Insurance Group";
  t.cfg().notify.email = ["dana@shieldins.test"];
  const model = scriptedSetupModel([]);
  let r = await send(t, model, { type: "resume" });
  eq(conv(t).playbook, "insurance_agent");
  eq([t.cfg().business.niche, t.cfg().guard?.rules], ["general", ["insurance"]], "the rule is written before the first question");
  eq(card(r).fields.filter((f: any) => ["location_mode", "fixed_prices"].includes(f.key)).map((f: any) => f.text),
    ["By phone: I call the customer", "No prices on the phone: your team gives prices."], "insurance: by phone, and the playbook's 'no prices' preset");
  r = await confirm(t, model, r);
  r = await send(t, model, msg("weekdays 8:30 to 5"));
  r = await send(t, model, { type: "choose", choice_id: "calendar:messages_only" });
  r = await send(t, model, msg("yes"));
  eq(blocks(r, "action").map((b: any) => b.action), ["test_call"], "the forwarding card asks who the line is with; the chat does not");
  eq(r.body.progress.topic, "test_call");
  eq(model.requests.length, 0, "the happy path of a regulated profession: no model call");
  return t;
}
async function plumber() {
  const t = world();
  // the starter card, the hours, then the service area (an optional extra the owner brings up in words) before the calendar,
  // so the booking settings stay as the sign-up wrote them (the runtime's booking checks run on this config)
  const model = scriptedSetupModel([turn("Sure.", [{ op: "switch_topic", topic: "area" }]), turn("Area.", [propose("area", { text: "Houston, Bellaire, 77005" })])]);
  let r = await send(t, model, { type: "resume" });
  r = await confirm(t, model, r);
  r = await send(t, model, msg("mon-fri 7 to 6"));
  r = await send(t, model, msg("I want to add my service area"));
  eq(r.body.progress.topic, "area", "an optional extra opened in words");
  r = await send(t, model, msg("houston, bellaire and 77005")); r = await confirm(t, model, r);
  eq([t.cfg().business.service_area_zips, r.body.progress.topic], [["77005"], "calendar"], "saved; back to the calendar");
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
