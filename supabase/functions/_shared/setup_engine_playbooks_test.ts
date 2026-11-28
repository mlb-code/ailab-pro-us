// Setup assistant playbooks in the turn engine (2026-11-28), fully offline like setup_engine_test.ts: a scripted model, the
// in-memory store (mirror of the SQL RPCs, including setup_agent_set_playbook) and an in-memory Supabase whose writes run the
// parity-tested onboarding_patch. One playbook per conversation, chosen from the sign-up facts or one opening question (no
// model call); excluded audiences stop the setup; one correction; server-authored wording, chips, presets and skips; the
// model gets the playbook as a second system block. Every test runs in both wire formats; every response matches the contract.
// deno-lint-ignore-file no-explicit-any
import { runTurn, type Input } from "./setup_engine.ts";
import { scriptedSetupModel as baseScripted, type SetupModel } from "./setup_model.ts";
import { accountPlan, MESSAGES_ONLY_NOTICE, SUPPORT_GENERAL, SUPPORT_TODAY } from "./setup_account.ts";
import { EXCLUDED_SAY, OPENING, playbookById, PLAYBOOKS, WRONG_KIND_TEXT } from "./setup_playbooks.ts";
import { assert, eq } from "./test_util.ts";
import { blocks, cards, confirmLatest, contractErrors, days, lastText, propose, stateMsg, turn, world } from "./setup_fixtures_test.ts";

const realFetch = globalThis.fetch;
globalThis.fetch = (() => Promise.reject(new Error("network disabled in tests"))) as typeof fetch;
addEventListener("unload", () => { globalThis.fetch = realFetch; });

let n = 0;
const tid = () => `pbturn-${String(++n).padStart(6, "0")}`;
type T = ReturnType<typeof world>;
function clockOf(store: any): () => number {
  if (!store.__now) { let ms = Date.now(); store.__now = () => ms; store.__adv = () => { ms += 6000; }; store.clock = store.__now; }
  store.__adv();
  return store.__now;
}
async function send(t: T, model: SetupModel | null, input: Input) {
  const r = await runTurn({ store: t.store, db: t.db, model, log: () => {}, now: clockOf(t.store) }, { userId: t.uid, client_turn_id: tid(), input });
  const errs = contractErrors(r.body, r.status === 200 ? "Response" : "Error");
  if (errs.length) throw new Error(`response does not match the contract:\n${errs.join("\n")}\n${JSON.stringify(r.body).slice(0, 600)}`);
  return r;
}
const msg = (text: string): Input => ({ type: "message", text });
const card = (r: any) => cards(r.body).pop();
const chips = (r: any) => r.body.composer.quick_replies.map((q: any) => q.label);
const conv = (t: T) => [...t.store.convs.values()][0];
/** A plan client whose business is called `name` (the sign-up company), on the given niche. */
function shop(name: string, niche = "home_services"): T {
  const t = world({ niche });
  t.cfg().business.name = name;
  return t;
}
const item = (t: T, k: string) => t.item(k);

for (const WIRE of ["compact", "json"] as const) {
const scriptedSetupModel = (steps: any[]) => baseScripted(steps, undefined, WIRE);

// ------------------------------------------------------------------ selection
Deno.test(`[${WIRE}] playbook plumber: chosen from the business name, its wording and chips; the model gets it as a second system block`, async () => {
  const t = shop("Lopez Plumbing");
  const model = scriptedSetupModel([turn("Here's what I understood.", [propose("services", { items: ["Drain cleaning", "Leak repair"] })])]);
  let r = await send(t, model, { type: "resume" });
  eq([conv(t).playbook, conv(t).playbook_source], ["plumbing", "business_name"]);
  eq(t.w.writes.length, 0, "choosing a playbook writes no setting today (setup_account.ts SUPPORT_TODAY)");
  assert(/^From your business name I'm guessing plumbing\. I'll set this up that way; tell me if that's off\. First: what jobs should the receptionist book for you\? Plumbers usually list/.test(lastText(r)), lastText(r));
  eq(chips(r), ["Use these", "Not my kind of business"]);
  eq(r.body.composer.hint, "List the jobs, separated by commas", "the playbook's hint");
  assert(!/messages instead of booking/.test(lastText(r)), "a trade is served as is: no messages-only sentence");
  r = await send(t, model, msg(r.body.composer.quick_replies[0].input.text));
  eq(card(r).topic, "services");
  const req: any = model.requests[0];
  assert(/^PLAYBOOK: Plumbing\n/.test(req.playbook) && !/PLAYBOOK: Heating/.test(req.playbook), "only the plumbing block reaches the model");
  assert(/\nplaybook: plumbing\n/.test(stateMsg(req)), "the state message names the playbook (one line)");
  assert(!stateMsg(req).includes("Callers often ask"), "the playbook text is not in the per-turn state message");
});

Deno.test(`[${WIRE}] playbook real-estate agent: the sign-up niche, today's meeting types preset, the playbook's lead chips`, async () => {
  const t = shop("Rivera Realty", "real_estate");
  const model = scriptedSetupModel([turn("Got it.", [propose("re_leads", { types: ["buyers", "sellers"] })])]);
  let r = await send(t, model, { type: "resume" });
  eq([conv(t).playbook, conv(t).playbook_source], ["real_estate_agent", "business_name"]);
  assert(!/guessing/.test(lastText(r)), "the niche's own playbook needs no guess line");
  eq([card(r).topic, card(r).fields[0].text], ["services", "Buyer consultation · Listing consultation · Home showing"], "the meeting types sign-up gave it");
  assert(/^First: which meetings should the receptionist book\? I've started with the usual ones\./.test(lastText(r)));
  r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
  eq(chips(r), ["Buyers and sellers", "All four"]);
  r = await send(t, model, msg("Buyers and sellers"));
  eq(card(r).fields[0].text, "Buyers · Sellers");
  assert(/^PLAYBOOK: Real estate agent or team/.test((model.requests[0] as any).playbook));
});

Deno.test(`[${WIRE}] playbook hair salon: one opening question, no model call; area skipped; messages only; "no urgent words" allowed`, async () => {
  const t = shop("Studio Nine");
  const model = scriptedSetupModel([
    turn("Here's what I understood.", [propose("services", { items: ["Haircut", "Color or highlights"] })]), confirmLatest(),
    turn("Your hours.", [propose("hours", { days: days({ tue: ["09:00", "18:00"], wed: ["09:00", "18:00"], thu: ["09:00", "18:00"], fri: ["09:00", "18:00"], sat: ["09:00", "18:00"] }) })]),
  ]);
  let r = await send(t, model, { type: "resume" });
  eq(r.body.messages.map((m: any) => m.role), ["assistant", "note", "assistant"]);
  eq(lastText(r), OPENING.ask, "the opening question");
  eq(r.body.composer.hint, OPENING.hint); eq(conv(t).playbook, null, "not chosen yet");
  r = await send(t, model, msg("hair salon, mostly color"));
  eq(model.requests.length, 0, "the opening answer is read by the server");
  eq([conv(t).playbook, conv(t).playbook_source], ["salon_barber", "opening_question"]);
  assert(lastText(r).startsWith("Got it. I'll set this up the way hair and beauty businesses usually need; tell me if anything doesn't fit. " + MESSAGES_ONLY_NOTICE), lastText(r));
  assert(/First: what should the receptionist book for you\? Salons and barbers usually list/.test(lastText(r)));
  r = await send(t, model, msg("use these: Haircut, Color or highlights"));
  r = await send(t, model, msg("yes"));
  assert(/^Saved\. When are you open\?/.test(lastText(r)), "area does not apply to a salon: skipped without a question [" + lastText(r) + "]");
  r = await send(t, model, msg("tue-sat 9 to 6"));
  r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
  const opts = blocks(r, "choices")[0].options;
  eq(opts.map((o: any) => o.id), ["after_hours:message_only", "after_hours:emergency_dial"], "messages only: 'Book the next open slot' is not offered");
  r = await send(t, model, { type: "choose", choice_id: "after_hours:book_next_day" });
  assert(/isn't open any more/.test(lastText(r)), "a forged choice is refused");
  r = await send(t, model, { type: "choose", choice_id: "after_hours:message_only" });
  eq(t.cfg().after_hours.mode, "message_only");
  // prices, questions and answers, alerts and on-call through the forms (not the point here)
  item(t, "faq").status = "done";
  item(t, "alerts").data = { setup_confirmed: { alerts: "x", on_call: "x" } };
  r = await send(t, model, { type: "event", event: "forms_saved" });
  assert(/running late/.test(lastText(r)), lastText(r));
  // the emergency topic: the playbook's phrases, and "No urgent words" (empty list accepted by the tenant schema)
  const calls = model.requests.length;
  r = await send(t, model, msg("no urgent words"));
  eq(model.requests.length, calls, "'no urgent words' needs no model");
  eq([card(r).topic, card(r).fields[0].text], ["emergency", "None: no words count as urgent"]);
  r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
  eq(t.cfg().emergency.keywords, [], "saved as an empty list");
  // calendar: preset "No calendar: take messages only", never the Google button
  eq([card(r).topic, card(r).fields[0].text], ["calendar", "No calendar: take messages only"]);
  assert(blocks(r, "choices").length === 0, "no calendar choices on a messages-only account");
  r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
  eq([item(t, "calendar").status, t.cfg().booking.enabled], ["done", false]);
});

Deno.test(`[${WIRE}] playbook salon: the emergency question shows the playbook's phrases and "No urgent words"`, async () => {
  const t = shop("Fade Kings Barbershop");
  const model = scriptedSetupModel([]);
  await send(t, model, { type: "resume" });
  eq(conv(t).playbook, "salon_barber");
  for (const k of ["hours", "faq"]) item(t, k).status = "done";
  item(t, "alerts").data = { setup_confirmed: { alerts: "x", on_call: "x" } };
  const r = await send(t, model, { type: "event", event: "forms_saved" });
  assert(/running late/.test(lastText(r)) && !/burst pipe/.test(lastText(r)), lastText(r));
  eq(chips(r), ["Use those", "No urgent words"]);
});

Deno.test(`[${WIRE}] playbook bookkeeper: opening answer, area skipped, the owner's heads-ups when questions and answers open`, async () => {
  const t = shop("Ledger & Co");
  const model = scriptedSetupModel([turn("Got it.", [propose("services", { items: ["Tax preparation appointment"] })]), confirmLatest(),
    turn("No prices.", [propose("prices", { mention: false, items: [] })]), confirmLatest()]);
  await send(t, model, { type: "resume" });
  let r = await send(t, model, msg("we do bookkeeping and payroll for small businesses"));
  eq(conv(t).playbook, "accountant_bookkeeper");
  r = await send(t, model, msg("tax appointments"));
  r = await send(t, model, msg("yes"));
  assert(/^Saved\. When is someone usually there to answer\? If your hours change in tax season/.test(lastText(r)), lastText(r));
  item(t, "hours").status = "done";
  r = await send(t, model, { type: "event", event: "forms_saved" });
  assert(/Many firms say none by phone/.test(lastText(r)), lastText(r));
  r = await send(t, model, msg("no prices on the phone"));
  r = await send(t, model, msg("yes"));
  const flags = blocks(r, "notice").map((b: any) => b.text);
  eq(flags.length, 3, "the accounting playbook's three heads-ups");
  assert(flags.every((f: string) => f.length <= 600 && !/\$\s?\d/.test(f)));
  assert(/What do callers ask you most/.test(lastText(r)));
  item(t, "faq").data.note = "changed in the form";
  r = await send(t, model, { type: "event", event: "forms_saved" });
  assert(/What do callers ask you most/.test(lastText(r)));
  eq(blocks(r, "notice").length, 0, "shown once");
});

Deno.test(`[${WIRE}] playbook wedding photographer: the opening answer picks photography, not event services`, async () => {
  const t = shop("Ever After");
  const model = scriptedSetupModel([]);
  await send(t, model, { type: "resume" });
  const r = await send(t, model, msg("I'm a wedding photographer"));
  eq(conv(t).playbook, "photographer");
  assert(/the way photography businesses usually need/.test(lastText(r)) && /Photographers usually list/.test(lastText(r)), lastText(r));
});

Deno.test(`[${WIRE}] playbook insurance agent: from the name; prices preset to none; messages only; the model never books`, async () => {
  const t = shop("Shield Insurance Group");
  const model = scriptedSetupModel([turn("Calendar.", [{ op: "show_action", action: "connect_calendar", provider: "google" }])]);
  let r = await send(t, model, { type: "resume" });
  eq(conv(t).playbook, "insurance_agent");
  assert(lastText(r).includes(MESSAGES_ONLY_NOTICE), "the one plain sentence");
  item(t, "hours").status = "done";
  t.item("faq").data = { setup_confirmed: { services: "x", area: "x" } };
  r = await send(t, model, { type: "event", event: "forms_saved" });
  eq([card(r).topic, card(r).fields[0].text], ["prices", "No prices on the phone: your team gives prices."], "preset, confirmed by the owner");
  assert(/I've set the receptionist to say no prices by phone\. OK\?/.test(lastText(r)));
  item(t, "faq").status = "done"; item(t, "alerts").status = "done";
  r = await send(t, model, { type: "event", event: "forms_saved" });
  eq(card(r).topic, "calendar");
  r = await send(t, model, msg("connect my google calendar"));
  assert(!blocks(r, "action").some((b: any) => b.action === "connect_calendar"), "no Google button on a messages-only account");
  assert(/^PLAYBOOK: Insurance agent or agency/.test((model.requests[0] as any).playbook));
  assert(/messages only for now/.test(stateMsg(model.requests[0])));
});

Deno.test(`[${WIRE}] playbook unlisted business: the opening answer matches nothing -> the generic playbook`, async () => {
  const t = shop("Blue Heron");
  const model = scriptedSetupModel([]);
  await send(t, model, { type: "resume" });
  const r = await send(t, model, msg("kayak rentals on the lake"));
  eq([conv(t).playbook, conv(t).playbook_source], ["generic", "fallback"]);
  assert(lastText(r).startsWith("Thanks. I don't have a ready-made setup for that kind of business"), lastText(r));
  assert(/First: what do people call you for\?/.test(lastText(r)), lastText(r));
  eq(model.requests.length, 0);
});

Deno.test(`[${WIRE}] playbook ambiguous name ("Drain Doctor"): asked, not stopped; the answer decides`, async () => {
  const t = shop("Drain Doctor");
  const model = scriptedSetupModel([]);
  let r = await send(t, model, { type: "resume" });
  eq(lastText(r), OPENING.ask);
  r = await send(t, model, msg("plumbing and drains"));
  eq(conv(t).playbook, "plumbing");
  eq(conv(t).excluded_audience, null);
});

// ------------------------------------------------------------------ excluded audiences
Deno.test(`[${WIRE}] excluded: a dental office (name) is stopped at once, a person is asked, nothing else is offered`, async () => {
  const t = shop("Smile Bright Dental");
  const model = scriptedSetupModel([]);
  let r = await send(t, model, { type: "resume" });
  assert(lastText(r).startsWith("From your business name, it looks like your office is one we can't set up yet. We don't set up the receptionist for medical"), lastText(r));
  assert(lastText(r).endsWith(EXCLUDED_SAY.replace(/^Thanks for telling me\.\s*/, "")), "then the index's sentence");
  assert(!/receptionist book/.test(lastText(r)), "no setup question");
  eq(blocks(r, "notice").map((b: any) => b.kind), ["ok"], "sent to our team");
  eq(r.body.composer, { enabled: false, hint: "Our team will contact you", quick_replies: [] });
  eq(conv(t).excluded_audience, "healthcare");
  eq(t.store.events.map((e: any) => [e.type, e.payload.audience]), [["setup_agent_excluded", "healthcare"]], "admin-visible event");
  const help = Object.values(t.items).map((id) => t.w.items.get(id)!).find((i) => i.status === "need_help");
  assert(help && /audience we don't serve yet/.test(help.data.help_message), "a checklist step is marked Needs help for the admin");
  r = await send(t, model, msg("our front desk just books cleanings, no clinical stuff"));
  eq(lastText(r), "Our team will contact you about your options. Nothing else is needed from you here.");
  eq(model.requests.length, 0, "never a model call");
  r = await send(t, model, { type: "resume" });
  eq(r.body.composer.enabled, false, "still stopped after a reload");
});

Deno.test(`[${WIRE}] excluded: "dentist front desk" and "law firm" as opening answers stop the setup`, async () => {
  for (const [answer, audience] of [["front desk for a dentist", "healthcare"], ["we're a small law firm", "legal"]]) {
    const t = shop("Northside Office Services");
    const model = scriptedSetupModel([]);
    let r = await send(t, model, { type: "resume" });
    eq(lastText(r), OPENING.ask);
    r = await send(t, model, msg(answer));
    eq(conv(t).excluded_audience, audience, answer);
    assert(lastText(r).startsWith(EXCLUDED_SAY));
    eq(model.requests.length, 0);
    eq(r.body.composer.enabled, false);
  }
});

// ------------------------------------------------------------------ correction
Deno.test(`[${WIRE}] correction: "I'm actually a hair salon" switches once without a restart; saved answers stay; a second time goes to a person`, async () => {
  const t = shop("Lopez Plumbing");
  const model = scriptedSetupModel([turn("Here's what I understood.", [propose("services", { items: ["Haircut"] })]), confirmLatest()]);
  await send(t, model, { type: "resume" });
  eq(conv(t).playbook, "plumbing");
  let r = await send(t, model, msg("haircuts"));
  r = await send(t, model, msg("yes"));
  r = await send(t, model, msg("I'm actually a hair salon, not a plumber"));
  eq([conv(t).playbook, conv(t).playbook_source], ["salon_barber", "correction"]);
  assert(/^Thanks for telling me\. I'll use the questions for hair and beauty from here; what you already saved stays\./.test(lastText(r)), lastText(r));
  assert(lastText(r).includes(MESSAGES_ONLY_NOTICE));
  eq(t.cfg().booking.job_types, ["Haircut"], "the saved services stay");
  assert(/When are you open\?/.test(lastText(r)), "goes on with the salon's next question (area skipped)");
  const calls = model.requests.length;
  r = await send(t, model, msg("we're actually a pet groomer"));
  eq(conv(t).playbook, "salon_barber", "only one correction");
  assert(/already changed the kind of business once/.test(lastText(r)));
  eq(model.requests.length, calls);
});

Deno.test(`[${WIRE}] correction: the "Not my kind of business" quick reply asks the opening question again`, async () => {
  const t = shop("Bright Air");   // "air" alone is not a keyword: asked
  const model = scriptedSetupModel([]);
  let r = await send(t, model, { type: "resume" });
  r = await send(t, model, msg("heating and cooling"));
  eq(conv(t).playbook, "hvac");
  r = await send(t, model, msg(WRONG_KIND_TEXT));
  eq(lastText(r), "No problem. What kind of work do you do? A few words is fine.");
  r = await send(t, model, msg("we install garage doors"));
  eq([conv(t).playbook, conv(t).playbook_source], ["garage_door", "correction"]);
  eq(model.requests.length, 0);
});

Deno.test(`[${WIRE}] correction: an ordinary answer with "we're actually" is not a correction`, async () => {
  const t = shop("Lopez Plumbing");
  const model = scriptedSetupModel([turn("Here's what I understood.", [propose("services", { items: ["Drain cleaning"] })])]);
  await send(t, model, { type: "resume" });
  const r = await send(t, model, msg("we're actually mostly drain cleaning"));
  eq(conv(t).playbook, "plumbing");
  eq(card(r).topic, "services");
});

// ------------------------------------------------------------------ conversations from before playbooks
Deno.test(`[${WIRE}] legacy conversation (before the migration): today's wording, no playbook anywhere`, async () => {
  const t = shop("Lopez Plumbing");
  await t.store.open(t.uid);
  conv(t).playbook = "legacy"; conv(t).playbook_source = "legacy";
  const model = scriptedSetupModel([turn("Here's what I understood.", [propose("services", { items: ["Drain cleaning"] })])]);
  let r = await send(t, model, { type: "resume" });
  assert(/^First: what jobs should the receptionist book for you\?$/.test(lastText(r)), lastText(r));
  eq(chips(r), []); eq(r.body.composer.hint, "List the jobs you book");
  r = await send(t, model, msg("drains"));
  const req: any = model.requests[0];
  eq(req.playbook, undefined); assert(!/playbook:/.test(stateMsg(req)));
  eq(conv(t).playbook, "legacy");
});

Deno.test(`[${WIRE}] a store without the playbook columns (function deployed before the migration) behaves as legacy`, async () => {
  const t = shop("Studio Nine");
  await t.store.open(t.uid);
  const cv: any = conv(t);
  delete cv.playbook; delete cv.playbook_source; delete cv.excluded_audience;
  const r = await send(t, scriptedSetupModel([]), { type: "resume" });
  assert(/^First: what jobs should the receptionist book for you\?$/.test(lastText(r)), "no opening question, today's first question");
});
}

// ------------------------------------------------------------------ the store rules (mirror of setup_agent_set_playbook)
Deno.test("store: a playbook is chosen once, corrected once; an exclusion is final; legacy rows never change", async () => {
  const t = world();
  const o = await t.store.open(t.uid);
  const b: any = await t.store.begin({ conversation_id: o.conversation.id, user_id: t.uid, client_turn_id: null, role: "none", text: "", blocks: [], needs_model: false });
  const set = (playbook: string | null, source: any, excluded: string | null = null) => t.store.setPlaybook(o.conversation.id, b.lock, { playbook, source, excluded });
  const refused = async (p: Promise<unknown>) => { try { await p; return ""; } catch (e) { return (e as any).code; } };
  eq(await refused(t.store.setPlaybook(o.conversation.id, "not-the-lock", { playbook: "plumbing", source: "business_name", excluded: null })), "lock_lost");
  eq(await refused(set("plumbing", "correction")), "playbook_final", "nothing to correct yet");
  eq((await set("plumbing", "business_name")).playbook, "plumbing");
  eq(await refused(set("hvac", "opening_question")), "playbook_final", "chosen once");
  eq((await set("hvac", "correction")).playbook, "hvac");
  eq(await refused(set("roofing", "correction")), "playbook_final", "one correction");
  eq(await refused(set("Bad Id", "business_name")), "bad_input");
  eq((await set(null, "correction", "legal")).excluded, "legal");
  eq(await refused(set(null, "correction", "healthcare")), "playbook_final", "an exclusion is final");
  eq(t.store.events.length, 1);
});

// ------------------------------------------------------------------ the one mapping module
Deno.test("account mapping: once the general account type is accepted, the profession is written when it is chosen (call rules are add-only)", async () => {
  const t = shop("Shield Insurance Group");
  const run = (input: Input) => runTurn({ store: t.store, db: t.db, model: baseScripted([]), log: () => {}, now: clockOf(t.store), accountSupport: SUPPORT_GENERAL },
    { userId: t.uid, client_turn_id: tid(), input });
  let r = await run({ type: "resume" });
  const faqW = t.w.writes.find((w) => w.item === t.items.faq), alW = t.w.writes.find((w) => w.item === t.items.alerts);
  eq([faqW?.data.niche, faqW?.data.trade, faqW?.data.call_rules, faqW?.status], ["general", "insurance agency", ["insurance"], null], "faq step: niche, trade, rules; status untouched");
  eq(alW?.data.life_safety, "present_danger");
  assert(!lastText(r.body).includes(MESSAGES_ONLY_NOTICE), "booking is offered once the general account exists");
  r = await run({ type: "message", text: "I'm actually a hair salon" });
  eq(conv(t).playbook, "salon_barber");
  const help = Object.values(t.items).map((id) => t.w.items.get(id)!).find((i) => i.status === "need_help");
  assert(help && /call rules insurance no longer apply/.test(help.data.help_message), "a person removes the insurance rule (owners cannot)");
  eq(contractErrors(r.body), []);
});

Deno.test("account mapping: today nothing extra is written; the general account type is one switch", () => {
  const salon = playbookById("salon_barber"), plumbing = playbookById("plumbing"), ins = playbookById("insurance_agent"), re = playbookById("property_manager");
  eq(accountPlan(null, "home_services"), { booking: true, notice: null, faqExtra: {}, alertsExtra: {}, emptyUrgency: false }, "legacy: today's behaviour");
  eq(accountPlan(plumbing, "home_services"), { booking: true, notice: null, faqExtra: {}, alertsExtra: {}, emptyUrgency: false });
  eq(accountPlan(salon, "home_services"), { booking: false, notice: MESSAGES_ONLY_NOTICE, faqExtra: {}, alertsExtra: {}, emptyUrgency: true }, "today: messages only, nothing written");
  eq(SUPPORT_TODAY.general_niche, null);
  eq(accountPlan(salon, "home_services", SUPPORT_GENERAL), { booking: true, notice: null, faqExtra: { niche: "general", trade: "hair and beauty" },
    alertsExtra: { life_safety: "present_danger" }, emptyUrgency: true });
  eq(accountPlan(plumbing, "home_services", SUPPORT_GENERAL).alertsExtra, { life_safety: "words" }, "an emergency trade keeps the 911 line on any fire / gas wording");
  for (const p of PLAYBOOKS) assert(["words", "present_danger"].includes(String(accountPlan(p, p.niche, SUPPORT_GENERAL).alertsExtra.life_safety)), `${p.id}: a life_safety value`);
  eq(accountPlan(ins, "home_services", SUPPORT_GENERAL).faqExtra, { niche: "general", trade: "insurance agency", call_rules: ["insurance"] });
  eq(accountPlan(re, "real_estate", SUPPORT_GENERAL).faqExtra, { trade: "property management", call_rules: ["fair_housing"] }, "real estate keeps its niche");
  eq(accountPlan(plumbing, "home_services", SUPPORT_GENERAL).faqExtra, { trade: "plumbing" }, "a trade stays home services");
});
