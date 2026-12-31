// The short setup (2026-12-04), counted. The greeting, the portal, the landing page and the welcome e-mail say the setup
// chat takes "about 3 minutes"; this file is what backs that sentence. An owner who accepts the usual choices is counted
// from the first screen to the call-forwarding step on the real turn engine (in-memory store, writes through the
// parity-tested onboarding_patch, a model that fails the test if it is ever called):
//   interactions = every tap or typed message of the owner (a button, a choice, a quick reply, a typed answer).
//   Not counted, as agreed: the calendar sign-in itself (Google's or Apple's own screens) and the call-forwarding step.
// The count may not grow: MAX_INTERACTIONS is the owner's target ("about 5 to 6 taps"), and each profession has its own exact
// number below. A change that adds a question to the main flow fails here and has to be argued for.
// deno-lint-ignore-file no-explicit-any
import { runTurn, type Input } from "./setup_engine.ts";
import { type SetupModel, scriptedSetupModel } from "./setup_model.ts";
import { FORWARDING_TOPICS, LATER_TOPICS } from "./setup_rules.ts";
import { PLAYBOOKS } from "./setup_playbooks.ts";
import { assert, eq } from "./test_util.ts";
import { blocks, cards, contractErrors, days, lastText, propose, turn, world } from "./setup_fixtures_test.ts";

const realFetch = globalThis.fetch;
globalThis.fetch = (() => Promise.reject(new Error("network disabled in tests"))) as typeof fetch;
addEventListener("unload", () => { globalThis.fetch = realFetch; });

/** The owner's target for an owner who accepts the usual choices (calendar sign-in and call forwarding not counted). */
export const MAX_INTERACTIONS = 6;
/** Seconds an owner needs per interaction, generously: read a card of seven lines and tap (45), read a question and tap a
 *  choice (20), read a question and type one short line (35). The claim "about 3 minutes" must hold with these. */
const SECONDS = { card: 45, tap: 20, typed: 35, greeting: 20 };
const CLAIM_SECONDS = 180;
/** "About": the slowest case (a business we have no playbook for, asked its services and where it meets customers) may take
 *  up to half a minute more than the claim; every recognised profession in the three tests below stays inside it. */
const SLACK_SECONDS = 30;

type T = ReturnType<typeof world>;
const noModel = { wire: "compact", keySource: "test", call: () => { throw new Error("the happy path must not call the model"); } } as unknown as SetupModel;
let n = 0, ms = Date.parse("2026-12-04T15:00:00Z");
function owner(t: T, model: SetupModel = noModel) {
  const log: Array<{ kind: "card" | "tap" | "typed"; what: string }> = [];
  const raw = async (input: Input) => {
    ms += 6000; (t.store as any).clock = () => ms;
    const r = await runTurn({ store: t.store, db: t.db, model, log: () => {}, now: () => ms }, { userId: t.uid, client_turn_id: `short-${String(++n).padStart(6, "0")}`, input });
    const errs = contractErrors(r.body, r.status === 200 ? "Response" : "Error");
    if (errs.length) throw new Error(`response does not match the contract:\n${errs.join("\n")}`);
    return r;
  };
  return {
    log,
    /** opening the page, the calendar provider's own sign-in coming back: not the owner's interactions with the chat */
    system: raw,
    type: (text: string) => { log.push({ kind: "typed", what: text }); return raw({ type: "message", text }); },
    tap: (input: Input, what: string, kind: "card" | "tap" = "tap") => { log.push({ kind, what }); return raw(input); },
  };
}
const card = (r: any) => cards(r.body).pop();
const seconds = (log: Array<{ kind: "card" | "tap" | "typed" }>) => SECONDS.greeting + log.reduce((a, x) => a + SECONDS[x.kind], 0);
/** Google Calendar connected on Google's own screens (the OAuth return writes the step: portal-b.js handleCalendarReturn). */
async function googleConnected(t: T, o: ReturnType<typeof owner>) {
  t.w.credentials.add(`${t.tenantId}:google`);
  await t.db.update(t.items.calendar, "done", { provider: "google", connected_at: new Date(ms).toISOString(), booking_mode: null });
  return o.system({ type: "event", event: "calendar_returned" });
}
/** What "ready for call forwarding" means: every step go-live waits for is done except the forwarding test itself
 *  (subscriptions.sql try_go_live: every checklist step but tools and sms), and the chat is on the forwarding topic. */
function atForwarding(t: T, r: any) {
  eq(["hours", "faq", "alerts", "calendar"].map((k) => t.item(k).status), ["done", "done", "done", "done"], "the steps go-live waits for");
  assert(FORWARDING_TOPICS.includes(r.body.progress.topic), `on the forwarding topic: ${r.body.progress.topic}`);
  eq([r.body.progress.done, r.body.progress.total], [4, 5]);
  // what the runtime's go-live check needs from the settings (runtime/app/golive.py): a service to book, open hours, an alert e-mail
  const cfg = t.cfg();
  assert(cfg.booking.job_types.length >= 1 && Object.values(cfg.hours).some((v) => Array.isArray(v)) && cfg.notify.email.length >= 1, "bookable settings");
}
/** The forwarding step (not counted): "yes" to the business number, then ONE card, the portal's forwarding step
 *  (forwarding.js asks who the line is with, saves the line and "Only calls I miss" / "Every call" itself, and runs the
 *  automatic check call). The chat asks no phone-company question and says the result by what was proven. Ends with every
 *  required step done. */
async function forwarding(t: T, o: ReturnType<typeof owner>) {
  let r = await o.system({ type: "message", text: "yes" });
  eq(blocks(r, "action").map((b: any) => [b.action, b.state]), [["test_call", "ready"]], "the forwarding card, and only it");
  eq(blocks(r, "choices").length, 0, "no phone-company question; the extras are not offered again");
  assert(/Now let's send your calls to your receptionist at .+\. The card below takes about a minute, and then we help you check it\./.test(lastText(r)), lastText(r));
  // inside the card (forwarding.js -> update_onboarding_item): the line and the choice, then the automatic check call
  Object.assign(t.item("forward_calls").data, { carrier: "verizon", mode: "missed", test_started_at: new Date(ms).toISOString() });
  r = await o.system({ type: "event", event: "test_changed" });
  eq(r.body.messages.filter((m: any) => m.role === "assistant").length, 0, "the card shows every step itself: the chat says nothing while it is open");
  Object.assign(t.item("forward_calls"), { status: "done" });
  Object.assign(t.item("forward_calls").data, { verified: "probe" });   // the check call reached the receptionist
  r = await o.system({ type: "event", event: "test_changed" });
  assert(/Connected\. A call to your business number reached your receptionist\./.test(r.body.messages.map((m: any) => m.text ?? "").join(" ")), lastText(r));
  eq([r.body.status, r.body.progress.done, r.body.progress.total, r.body.progress.go_live], ["complete", 5, 5, "testing"], "ready for the automatic go-live check");
  return r;
}

Deno.test("short setup, a trade (plumber, known from the business name): 3 interactions to call forwarding, no model call", async () => {
  const t = world();   // "Lopez Plumbing"
  const o = owner(t);
  let r = await o.system({ type: "resume" });
  assert(/About 3 minutes, then call forwarding\./.test(r.body.messages[0].text), "the claim this test backs: " + r.body.messages[0].text);
  r = await o.tap({ type: "confirm", proposal_id: card(r).proposal_id }, "Use this", "card");
  r = await o.type("Mon to Fri 8 to 5");
  r = await o.tap({ type: "choose", choice_id: "calendar:google" }, "Google Calendar");
  r = await googleConnected(t, o);
  atForwarding(t, r);
  eq(o.log.length, 3, JSON.stringify(o.log));
  assert(o.log.length <= MAX_INTERACTIONS && seconds(o.log) <= CLAIM_SECONDS, `${o.log.length} interactions, ${seconds(o.log)} s`);
  // the extras are offered once, in this one message, and nothing waits for them
  eq(blocks(r, "choices")[0].options.map((x: any) => x.id), LATER_TOPICS.map((x) => `later:${x}`));
  assert(/Your receptionist has the basics\. It has no prepared answers yet, so when a caller asks a question it takes a message\./.test(lastText(r)), lastText(r));
  await forwarding(t, o);
  eq(t.item("tools").status, "todo", "optional: still open in the checklist, never asked");
});

Deno.test("short setup, a salon (general account, one opening question): 4 interactions to call forwarding, no model call", async () => {
  const t = world();
  t.cfg().business.name = "Studio Nine";   // the name says nothing: the opening question is the first interaction
  const o = owner(t);
  let r = await o.system({ type: "resume" });
  r = await o.type("hair salon");
  eq([t.cfg().business.niche, t.cfg().booking.location_mode], ["general", "business_site"]);
  r = await o.tap({ type: "confirm", proposal_id: card(r).proposal_id }, "Use this", "card");
  r = await o.type("Tue to Sat 9 to 6");
  eq(t.cfg().hours, { mon: null, tue: ["09:00", "18:00"], wed: ["09:00", "18:00"], thu: ["09:00", "18:00"], fri: ["09:00", "18:00"], sat: ["09:00", "18:00"], sun: null });
  r = await o.tap({ type: "choose", choice_id: "calendar:google" }, "Google Calendar");
  r = await googleConnected(t, o);
  atForwarding(t, r);
  eq(o.log.length, 4, JSON.stringify(o.log));
  assert(o.log.length <= MAX_INTERACTIONS && seconds(o.log) <= CLAIM_SECONDS, `${o.log.length} interactions, ${seconds(o.log)} s`);
  eq([t.cfg().booking.slot_minutes, t.cfg().after_hours.mode, t.cfg().notify.email], [30, "book_next_day", ["maria@lopezplumbing.com"]],
    "the appointment length, the after-hours choice and the alert e-mail came with the starter card");
  await forwarding(t, o);
});

Deno.test("short setup, an advisory profession (insurance agency): 3 interactions, the locked call rule written before the first one", async () => {
  const t = world();
  t.cfg().business.name = "Shield Insurance Group";
  const o = owner(t);
  let r = await o.system({ type: "resume" });
  eq(t.cfg().guard.rules, ["insurance"], "locked call rules are written as soon as the profession is known, before any tap");
  r = await o.tap({ type: "confirm", proposal_id: card(r).proposal_id }, "Use this", "card");
  r = await o.type("weekdays 8:30 to 5");
  r = await o.tap({ type: "choose", choice_id: "calendar:messages_only" }, "No calendar: take messages only");
  atForwarding(t, r);
  eq(o.log.length, 3, JSON.stringify(o.log));
  assert(o.log.length <= MAX_INTERACTIONS && seconds(o.log) <= CLAIM_SECONDS, `${o.log.length} interactions, ${seconds(o.log)} s`);
  eq([t.cfg().guard.rules, t.cfg().pricing.mode, t.cfg().booking.location_mode, t.cfg().emergency.life_safety], [["insurance"], "none", "phone", "present_danger"]);
  await forwarding(t, o);
});

Deno.test("short setup, every playbook: an owner who accepts the usual choices stays within the target, without the model", async () => {
  const worst: Array<[string, number]> = [];
  for (const pb of PLAYBOOKS) {
    const t = world({ niche: pb.niche === "real_estate" ? "real_estate" : "home_services" });
    // a name that says nothing, so the opening question is counted; a real-estate account is never asked it (its sign-up
    // niche chooses), so the property manager is recognised from an example name
    t.cfg().business.name = pb.id === "property_manager" ? pb.detect.examples[0] : "Northside Co";
    const o = owner(t);
    let r = await o.system({ type: "resume" });
    if (!cards(r.body).length && !blocks(r, "choices").length) r = await o.type(String(pb.detect.keywords[0]).replace(/\*$/, ""));   // the opening question
    eq([...t.store.convs.values()][0].playbook, pb.id, `the opening answer picks ${pb.id}`);
    for (let guard = 0; guard < 8 && !FORWARDING_TOPICS.includes(r.body.progress.topic); guard++) {
      const c = card(r), ch = blocks(r, "choices")[0], quick = r.body.composer.quick_replies;
      if (c?.status === "pending") r = await o.tap({ type: "confirm", proposal_id: c.proposal_id }, c.title, "card");
      else if (ch) r = await o.tap({ type: "choose", choice_id: ch.id === "calendar" ? "calendar:messages_only" : ch.options[0].id }, ch.options[0].label);
      else if (r.body.progress.topic === "hours") r = await o.type("Mon to Fri 9 to 5");
      else if (quick.length) r = await o.tap(quick[0].input, quick[0].label);   // a quick reply sends its own words
      else throw new Error(`${pb.id}: a question with nothing to tap at ${r.body.progress.topic}: ${lastText(r)}`);
    }
    atForwarding(t, r);
    assert(o.log.length <= MAX_INTERACTIONS, `${pb.id}: ${o.log.length} interactions ${JSON.stringify(o.log.map((x) => x.what))}`);
    assert(seconds(o.log) <= CLAIM_SECONDS + SLACK_SECONDS, `${pb.id}: ${seconds(o.log)} s`);
    worst.push([pb.id, o.log.length]);
    await forwarding(t, o);   // the hand-over to the forwarding card holds for every playbook (not counted)
  }
  // the whole table, so a change shows where it added a step
  eq(Object.fromEntries(worst), {
    plumbing: 4, hvac: 4, electrical: 4, roofing: 4, garage_door: 4, appliance_repair: 4, locksmith: 4,
    pest_control: 4, landscaping: 4, cleaning: 4, handyman: 4, contractor_remodeler: 4, moving_company: 4,
    real_estate_agent: 3, property_manager: 3,
    insurance_agent: 4, mortgage_broker: 4, consultant: 4, accountant_bookkeeper: 4,
    salon_barber: 4, auto_repair: 4, pet_groomer_trainer: 5, fitness_trainer: 5, tutor: 5,
    photographer: 5, event_services: 4, freelancer: 5, private_individual: 5, multi_team: 5, generic: 6,
  }, "interactions per playbook, the opening question included");
});

Deno.test("short setup: hours are saved at once only as a first answer; a change to saved hours, or words under a waiting card, is a card", async () => {
  const t = world();
  const steps: any[] = [];
  const model = scriptedSetupModel(steps, undefined, "compact");
  const o = owner(t, model);
  let r = await o.system({ type: "resume" });
  r = await o.tap({ type: "confirm", proposal_id: card(r).proposal_id }, "Use this", "card");
  r = await o.type("mon-fri 7 to 6");
  const saved = card(r);
  eq([saved.topic, saved.status, saved.actions.map((a: any) => a.label)], ["hours", "confirmed", ["Change"]], "a first answer: saved at once");
  eq(model.requests.length, 0);
  // "Change" on the saved card: the bubble says the button's own word, the question comes again
  r = await o.tap({ type: "change", proposal_id: saved.proposal_id }, "Change");
  eq(r.body.messages[0].text, "Change", "the owner's bubble: the saved card's button");
  assert(/^Sure\. When is someone usually there to answer\?/.test(lastText(r)), lastText(r));
  // "saturday 8 to noon" reads as a whole week (Saturday only) to the server's reader: after a "Change" it goes to the model
  const week = (sat: [string, string] | null) => days({ mon: ["07:00", "18:00"], tue: ["07:00", "18:00"], wed: ["07:00", "18:00"], thu: ["07:00", "18:00"], fri: ["07:00", "16:00"], sat });
  steps.push(turn("Your hours.", [propose("hours", { days: week(null) })]));
  r = await o.type("friday till 4");
  eq([model.requests.length, card(r).status], [1, "pending"], "a change is read by the model and shown as a card");
  steps.push(turn("Updated.", [propose("hours", { days: week(["08:00", "12:00"]) })]));
  r = await o.type("saturday 8 to noon");
  eq([model.requests.length, card(r).status], [2, "pending"], "under a waiting card: the model reads it (it is a correction, not the whole week)");
  eq(t.cfg().hours.mon, ["07:00", "18:00"], "nothing saved until the owner confirms");
  r = await o.tap({ type: "confirm", proposal_id: card(r).proposal_id }, "Looks right", "card");
  eq([t.cfg().hours.fri, t.cfg().hours.sat], [["07:00", "16:00"], ["08:00", "12:00"]]);
});

Deno.test("short setup: an optional extra opened from the closing message can be skipped without the model", async () => {
  const t = world();
  const o = owner(t);
  let r = await o.system({ type: "resume" });
  r = await o.tap({ type: "confirm", proposal_id: card(r).proposal_id }, "Use this", "card");
  r = await o.type("Mon to Fri 8 to 5");
  r = await o.tap({ type: "choose", choice_id: "calendar:messages_only" }, "No calendar");
  r = await o.tap({ type: "choose", choice_id: "later:faq" }, "Add questions & answers");
  eq(r.body.progress.topic, "faq");
  eq(r.body.composer.quick_replies.map((q: any) => q.label), ["Skip for now"]);
  r = await o.type("skip");
  assert(/^No problem, skipped\./.test(lastText(r)) && FORWARDING_TOPICS.includes(r.body.progress.topic), lastText(r));
  eq(t.item("faq").status, "done", "the step stays done: questions and answers are optional");
  eq(blocks(r, "choices")[0].options.map((x: any) => x.id), ["later:area", "later:prices", "later:on_call", "later:tools"], "the extras left, offered again");
});
