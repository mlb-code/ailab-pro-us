// Setup assistant playbooks in the turn engine (2026-11-28), fully offline like setup_engine_test.ts: a scripted model, the
// in-memory store (mirror of the SQL RPCs, including setup_agent_set_playbook) and an in-memory Supabase whose writes run the
// parity-tested onboarding_patch. One playbook per conversation, chosen from the sign-up facts or one opening question (no
// model call); excluded audiences stop the setup; one correction; server-authored wording, chips, presets and skips; the
// model gets the playbook as a second system block. Every test runs in both wire formats; every response matches the contract.
// deno-lint-ignore-file no-explicit-any
import { runTurn, type Input } from "./setup_engine.ts";
import { scriptedSetupModel as baseScripted, type SetupModel } from "./setup_model.ts";
import { accountPlan, SUPPORT_GENERAL, SUPPORT_TODAY, tradeFromAnswer } from "./setup_account.ts";
import { EXCLUDED_SAY, OPENING, playbookById, PLAYBOOKS, WRONG_KIND_TEXT } from "./setup_playbooks.ts";
import { assert, eq } from "./test_util.ts";
import { blocks, cards, confirmLatest, contractErrors, days, isAccountWrite, lastText, propose, settingWrites, stateMsg, turn, world } from "./setup_fixtures_test.ts";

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
Deno.test(`[${WIRE}] playbook plumber: chosen from the business name; its usual choices are the starter card; its wording and chips; the model gets it as a second system block`, async () => {
  const t = shop("Lopez Plumbing");
  const model = scriptedSetupModel([turn("Here's what I understood.", [propose("services", { items: ["Drain cleaning", "Leak repair"] })])]);
  let r = await send(t, model, { type: "resume" });
  eq([conv(t).playbook, conv(t).playbook_source], ["plumbing", "business_name"]);
  // choosing the profession writes only the profession (setup_account.ts): a trade keeps its account type
  eq(t.w.writes.filter(isAccountWrite).map((w) => [w.item === t.items.faq ? "faq" : "alerts", w.data.trade ?? w.data.life_safety, w.data.niche ?? null]),
    [["faq", "plumbing", null], ["alerts", "words", null]], "the plumber's words and the trade 911 mode; nothing else");
  eq(settingWrites(t).length, 0, "no topic is saved before the owner confirms one");
  eq(lastText(r), "From your business name I'm guessing plumbing. I'll set this up that way; tell me if that's off. Here's a starter setup with the usual choices for plumbing. Use it as it is, or change something.");
  eq([card(r).topic, card(r).fields[0].value], ["starter", playbookById("plumbing").topics.services.suggest.items]);
  eq(chips(r), ["Not my kind of business"]);
  assert(!/messages instead of booking/.test(lastText(r)), "no messages-only sentence");
  // the owner names the services as the item to change: the playbook's own question, hint and quick reply
  r = await send(t, model, { type: "change", proposal_id: card(r).proposal_id });
  r = await send(t, model, { type: "choose", choice_id: "starter:services" });
  assert(/^Saved the others\. What jobs should the receptionist book for you\? Plumbers usually list/.test(lastText(r)), lastText(r));
  eq(chips(r), ["Use these"]);
  eq(r.body.composer.hint, "List the jobs, separated by commas", "the playbook's hint");
  const useThese = r.body.composer.quick_replies[0].input.text;
  r = await send(t, model, msg("drains and leaks"));
  eq([card(r).topic, card(r).status], ["services", "pending"], "the model's reading is a card the owner confirms");
  const req: any = model.requests[0];
  assert(/^PLAYBOOK: Plumbing\n/.test(req.playbook) && !/PLAYBOOK: Heating/.test(req.playbook), "only the plumbing block reaches the model");
  assert(/\nplaybook: plumbing\n/.test(stateMsg(req)), "the state message names the playbook (one line)");
  assert(!stateMsg(req).includes("Callers often ask"), "the playbook text is not in the per-turn state message");
  // the quick reply's own words: the playbook's list, saved at once without the model
  r = await send(t, model, msg(useThese));
  eq([card(r).topic, card(r).status, model.requests.length], ["services", "confirmed", 1]);
  eq(t.cfg().booking.job_types, playbookById("plumbing").topics.services.suggest.items);
  eq(t.store.proposals.get(cards(r)[0].proposal_id)?.status ?? "none", "none", "a saved card is not a stored proposal");
});

Deno.test(`[${WIRE}] playbook real-estate agent: the sign-up niche, today's meeting types in the starter card, the playbook's lead chips`, async () => {
  const t = shop("Rivera Realty", "real_estate");
  const model = scriptedSetupModel([turn("Got it.", [propose("re_leads", { types: ["buyers", "sellers"] })])]);
  let r = await send(t, model, { type: "resume" });
  eq([conv(t).playbook, conv(t).playbook_source], ["real_estate_agent", "business_name"]);
  assert(!/guessing/.test(lastText(r)), "the niche's own playbook needs no guess line");
  eq([card(r).topic, card(r).fields[0].text], ["starter", "Buyer consultation · Listing consultation · Home showing"], "the meeting types sign-up gave it");
  eq(lastText(r), "Here's a starter setup with the usual choices for real estate. Use it as it is, or change something.");
  r = await send(t, model, { type: "change", proposal_id: card(r).proposal_id });
  r = await send(t, model, { type: "choose", choice_id: "starter:re_leads" });
  eq(chips(r), ["Buyers and sellers", "All four"]);
  r = await send(t, model, msg("mostly buyers, and sellers"));
  eq(card(r).fields[0].text, "Buyers · Sellers");
  assert(/^PLAYBOOK: Real estate agent or team/.test((model.requests[0] as any).playbook));
  r = await send(t, model, msg("buyers, sellers, renters and investors"));   // the "All four" quick reply's own words
  eq([card(r).status, card(r).fields[0].text, model.requests.length], ["confirmed", "Buyers · Sellers · Renters · Investors", 1]);
});

Deno.test(`[${WIRE}] playbook hair salon: one opening question, no model call; the account becomes general; the starter card; "no urgent words" allowed`, async () => {
  const t = shop("Studio Nine");
  const model = scriptedSetupModel([]);
  const PB = playbookById("salon_barber");
  let r = await send(t, model, { type: "resume" });
  eq(r.body.messages.map((m: any) => m.role), ["assistant", "note", "assistant"]);
  eq(lastText(r), OPENING.ask, "the opening question");
  eq(r.body.composer.hint, OPENING.hint); eq(conv(t).playbook, null, "not chosen yet");
  r = await send(t, model, msg("hair salon, mostly color"));
  eq([conv(t).playbook, conv(t).playbook_source], ["salon_barber", "opening_question"]);
  eq([t.cfg().business.niche, t.cfg().business.trade, t.cfg().booking.location_mode, t.cfg().emergency.life_safety, t.cfg().guard],
    ["general", "hair and beauty", "business_site", "present_danger", undefined], "the profession is written at once: a general account at the business");
  eq(lastText(r), "Got it. I'll set this up the way hair and beauty businesses usually need; tell me if anything doesn't fit. Here's a starter setup with the usual choices for hair and beauty. Use it as it is, or change something.");
  assert(!/messages instead of booking|take messages instead/.test(lastText(r)), "booking is offered: no messages-only sentence");
  const st = card(r);
  eq(st.fields.map((f: any) => [f.label, f.text]), [["Services", PB.topics.services.suggest.items.join(" · ")], ["Appointments", "At my business"],
    ["One appointment lasts", "30 minutes"], ["After hours", "Book the next open slot"], ["Lead alerts by email", "maria@lopezplumbing.com"], ["Daily summary", "7:00 PM"],
    ["Urgent words", PB.topics.emergency.suggest.keywords.join(", ")]], "the salon's usual choices, in a general account's words");
  eq(st.note, "You can change any of this later, here in the chat or in the forms.");
  // the owner names the urgent words: the others are saved; the playbook's phrases, and "No urgent words" (empty list accepted)
  r = await send(t, model, { type: "change", proposal_id: st.proposal_id });
  eq(blocks(r, "choices")[0].options.map((o: any) => o.label), ["Services you book", "Where appointments happen", "After hours", "Lead alerts", "Urgent words"]);
  r = await send(t, model, { type: "choose", choice_id: "starter:emergency" });
  eq([t.cfg().booking.location_mode, t.cfg().booking.slot_minutes, item(t, "faq").data.location_mode, !!item(t, "faq").data.setup_confirmed?.meeting, item(t, "faq").status],
    ["business_site", 30, "business_site", true, "done"]);
  eq([t.cfg().after_hours.mode, t.cfg().booking.job_types], ["book_next_day", PB.topics.services.suggest.items]);
  assert(/^Saved the others\. .*running late/.test(lastText(r)), lastText(r));
  eq(chips(r), ["Use those", "No urgent words"]);
  r = await send(t, model, msg("no urgent words"));
  eq([card(r).topic, card(r).status, card(r).fields[0].text, card(r).fields[0].label, card(r).title], ["emergency", "confirmed", "None: no words count as urgent", "Urgent words", "Urgent words"],
    "a general account's words on the card");
  eq(t.cfg().emergency.keywords, [], "saved as an empty list");
  assert(/^OK, no urgent words\. You can add some later\. When are you open\?/.test(lastText(r)), "area does not apply to a salon: never asked [" + lastText(r) + "]");
  r = await send(t, model, msg("tue-sat 9 to 6"));
  eq([card(r).status, card(r).fields[0].text], ["confirmed", "Mon closed · Tue–Sat 9:00 AM–6:00 PM · Sun closed"]);
  // calendar: the normal choices (Google first, the playbook's recommendation), and the Google button
  assert(/so the receptionist can book/.test(lastText(r)), lastText(r));
  eq(blocks(r, "choices")[0].options.map((o: any) => o.id), ["calendar:google", "calendar:apple", "calendar:messages_only"]);
  // after hours, opened again from the saved starter card: booking is offered, in a general account's words
  r = await send(t, model, { type: "change", proposal_id: cards(await send(t, model, { type: "resume" })).find((c: any) => c.topic === "starter" && c.status === "confirmed").proposal_id });
  eq(lastText(r), "Which one should I change?");
  r = await send(t, model, { type: "choose", choice_id: "starter:after_hours" });
  const opts = blocks(r, "choices")[0].options;
  eq(opts.map((o: any) => o.id), ["after_hours:book_next_day", "after_hours:message_only", "after_hours:emergency_dial"], "booking is offered again");
  eq(opts.map((o: any) => o.label), ["Book the next open slot (most common)", "Take a message", "Take a message, and call my number for urgent calls"],
    "a general account's words: no on-call technician");
  r = await send(t, model, { type: "choose", choice_id: "after_hours:not_an_option" });
  assert(/isn't open any more/.test(lastText(r)), "a forged choice is refused");
  r = await send(t, model, { type: "choose", choice_id: "after_hours:message_only" });
  eq(t.cfg().after_hours.mode, "message_only");
  r = await send(t, model, { type: "choose", choice_id: "calendar:google" });
  assert(blocks(r, "action").some((b: any) => b.action === "connect_calendar" && b.provider === "google"), "booking returns: the Google button");
  eq(r.body.progress.steps.find((x: any) => x.key === "alerts").title, "Alerts & urgent calls", "a general account's step title");
  eq(model.requests.length, 0, "the whole salon setup up to the calendar: no model call");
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

Deno.test(`[${WIRE}] playbook bookkeeper: opening answer, the starter card, the owner's heads-ups when questions and answers open`, async () => {
  const t = shop("Ledger & Co");
  const model = scriptedSetupModel([]);
  await send(t, model, { type: "resume" });
  let r = await send(t, model, msg("we do bookkeeping and payroll for small businesses"));
  eq(conv(t).playbook, "accountant_bookkeeper");
  eq(card(r).fields.find((f: any) => f.key === "location_mode").text, "At my business", "an accounting office: at the business");
  assert(!card(r).fields.some((f: any) => f.key === "service_area"), "no service area for an office");
  r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
  assert(/^Saved\. When is someone usually there to answer\? If your hours change in tax season/.test(lastText(r)), lastText(r));
  item(t, "hours").status = "done"; item(t, "calendar").status = "done";
  r = await send(t, model, { type: "event", event: "forms_saved" });
  eq(blocks(r, "choices")[0].options.map((o: any) => o.id), ["later:prices", "later:faq", "later:on_call", "later:tools"], "the extras of an office: no service area");
  r = await send(t, model, { type: "choose", choice_id: "later:prices" });
  assert(/Many firms say none by phone/.test(lastText(r)), lastText(r));
  r = await send(t, model, msg("no prices on the phone"));
  eq([card(r).status, t.cfg().pricing.mode], ["confirmed", "none"]);
  r = await send(t, model, { type: "choose", choice_id: "later:faq" });
  const flags = blocks(r, "notice").map((b: any) => b.text);
  eq(flags.length, 3, "the accounting playbook's three heads-ups");
  assert(flags.every((f: string) => f.length <= 600 && !/\$\s?\d/.test(f)));
  assert(/What do callers ask you most/.test(lastText(r)));
  item(t, "faq").data.note = "changed in the form";
  r = await send(t, model, { type: "event", event: "forms_saved" });
  assert(/What do callers ask you most/.test(lastText(r)));
  eq(blocks(r, "notice").length, 0, "shown once");
  eq(model.requests.length, 0);
});

Deno.test(`[${WIRE}] playbook wedding photographer: the opening answer picks photography, not event services`, async () => {
  const t = shop("Ever After");
  const model = scriptedSetupModel([]);
  await send(t, model, { type: "resume" });
  const r = await send(t, model, msg("I'm a wedding photographer"));
  eq(conv(t).playbook, "photographer");
  assert(/the way photography businesses usually need/.test(lastText(r)) && /Here's a starter setup with the usual choices for photography\./.test(lastText(r)), lastText(r));
  assert(!card(r).fields.some((f: any) => f.key === "location_mode"), "a photographer works in more than one place: where appointments happen is asked, not assumed");
});

Deno.test(`[${WIRE}] playbook insurance agent: from the name; the insurance rule written at once and locked; "no prices" in the starter card; booking by phone`, async () => {
  const t = shop("Shield Insurance Group");
  const model = scriptedSetupModel([turn("Calendar.", [{ op: "show_action", action: "connect_calendar", provider: "google" }])]);
  let r = await send(t, model, { type: "resume" });
  eq(conv(t).playbook, "insurance_agent");
  eq([t.cfg().business.niche, t.cfg().business.trade, t.cfg().booking.location_mode, t.cfg().guard?.rules, t.cfg().emergency.life_safety],
    ["general", "insurance agency", "phone", ["insurance"], "present_danger"], "written before the first question and before the starter card is accepted");
  assert(!/messages instead of booking/.test(lastText(r)), "no messages-only sentence");
  // the owner cannot drop the rule: a faq write without it (or with []) keeps it (add-only), and the model is told it is locked
  const OC = (await import("./setup_fixtures_test.ts")).onboardingConfig();
  eq(OC.patch("faq", { call_rules: [] }, t.cfg()).guard.rules, ["insurance"], "add-only: [] removes nothing");
  const st = card(r);
  eq([st.fields.find((f: any) => f.key === "fixed_prices").text, st.fields.find((f: any) => f.key === "location_mode").text],
    ["No prices on the phone: your team gives prices.", "By phone: I call the customer"], "the profession's preset is part of the starter card");
  r = await send(t, model, { type: "confirm", proposal_id: st.proposal_id });
  eq([t.cfg().pricing.mode, t.cfg().guard.rules, item(t, "faq").data.call_rules], ["none", ["insurance"], ["insurance"]], "saved with the rule in place");
  item(t, "hours").status = "done";
  r = await send(t, model, { type: "event", event: "forms_saved" });
  eq(blocks(r, "choices")[0].options[0].id, "calendar:google", "the calendar question with its choices (booking is offered)");
  r = await send(t, model, msg("connect my google calendar"));
  assert(blocks(r, "action").some((b: any) => b.action === "connect_calendar"), "booking by phone: the Google button");
  const req: any = model.requests[0];
  assert(/^PLAYBOOK: Insurance agent or agency/.test(req.playbook));
  assert(/Profession call rules \(insurance\) are saved with this kind of business and are locked: never offer to remove/.test(req.playbook), "the model knows the rule is locked");
  assert(/profession call rules insurance \(locked\)/.test(stateMsg(req)));
  eq(t.cfg().guard.rules, ["insurance"], "still there at the end");
});

Deno.test(`[${WIRE}] playbook unlisted business: the opening answer matches nothing -> the generic playbook`, async () => {
  const t = shop("Blue Heron");
  const model = scriptedSetupModel([]);
  await send(t, model, { type: "resume" });
  const r = await send(t, model, msg("kayak rentals on the lake"));
  eq([conv(t).playbook, conv(t).playbook_source], ["generic", "fallback"]);
  assert(lastText(r).startsWith("Thanks. I don't have a ready-made setup for that kind of business"), lastText(r));
  assert(/Here's a starter setup\. Use it as it is, or change something\.$/.test(lastText(r)), lastText(r));
  eq(card(r).fields.map((f: any) => f.key), ["after_hours", "email", "daily_summary", "keywords"], "no usual services for an unknown business: they are asked");
  const r2 = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
  assert(/^Saved\. What do people call you for\?/.test(lastText(r2)), lastText(r2));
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
  eq([t.cfg().business.niche, t.cfg().business.trade, t.cfg().booking.location_mode, t.cfg().emergency.life_safety],
    ["general", "hair and beauty", "business_site", "present_danger"], "the corrected profession replaces the plumber's words and moves the account");
  eq(t.cfg().booking.job_types, ["Haircut"], "the saved services stay");
  assert(/Here's the rest of the starter setup\.$/.test(lastText(r)), "goes on with the salon's starter card [" + lastText(r) + "]");
  eq(card(r).fields.map((f: any) => f.key), ["after_hours", "email", "daily_summary", "keywords"],
    "the salon's usual choices, without the saved services (that step is done, so where appointments happen keeps the profession's value written above)");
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

// ------------------------------------------------------------------ the one mapping module (setup_account.ts)
Deno.test("account mapping: the profession is written when it is chosen; a correction away from call rules goes to a person", async () => {
  const t = shop("Shield Insurance Group");
  const run = (input: Input) => runTurn({ store: t.store, db: t.db, model: baseScripted([]), log: () => {}, now: clockOf(t.store), accountSupport: SUPPORT_GENERAL },
    { userId: t.uid, client_turn_id: tid(), input });
  let r = await run({ type: "resume" });
  const faqW = t.w.writes.find((w) => w.item === t.items.faq), alW = t.w.writes.find((w) => w.item === t.items.alerts);
  eq([faqW?.data.niche, faqW?.data.trade, faqW?.data.call_rules, faqW?.data.location_mode, faqW?.status], ["general", "insurance agency", ["insurance"], "phone", null],
    "faq step: account type, trade, rules, location; status untouched");
  eq(alW?.data.life_safety, "present_danger");
  r = await run({ type: "message", text: "I'm actually a hair salon" });
  eq(conv(t).playbook, "salon_barber");
  const help = Object.values(t.items).map((id) => t.w.items.get(id)!).find((i) => i.status === "need_help");
  assert(help && /call rules insurance no longer apply/.test(help.data.help_message), "a person removes the insurance rule (owners cannot)");
  eq(t.cfg().guard.rules, ["insurance"], "the rule stays until an admin removes it");
  eq(contractErrors(r.body), []);
});

Deno.test("account mapping: a failed profession write is retried on the next turn; call rules that could not be saved go to a person", async () => {
  const t = shop("Shield Insurance Group");
  const db: any = t.db, preview = db.preview.bind(db);
  let refuse = true;
  db.preview = (id: string, data: any, status: any) => (refuse && "call_rules" in data ? Promise.reject(Object.assign(new Error("x"), { code: "invalid_setting:guard.rules" })) : preview(id, data, status));
  const model = baseScripted([]);
  await send(t, model, { type: "resume" });
  eq(t.cfg().guard?.rules, undefined, "refused this time");
  const help = Object.values(t.items).map((id) => t.w.items.get(id)!).find((i) => i.status === "need_help");
  assert(help && /could not save the profession call rules insurance/.test(help.data.help_message), "a person is asked at once");
  refuse = false;
  await send(t, model, { type: "event", event: "forms_saved" });
  eq(t.cfg().guard.rules, ["insurance"], "written on the next turn, before anything else");
});

Deno.test("account mapping: a playbook can never turn on an admin-only call rule (legal)", async () => {
  const OC = (await import("./setup_fixtures_test.ts")).onboardingConfig();
  const pb = { id: "law", niche: "general", label: "Law firm", call_rules: ["legal"], topics: {} };
  let msg = "";
  try { accountPlan(pb, "general"); } catch (e) { msg = e instanceof Error ? e.message : String(e); }
  assert(/playbook law: call rule legal is set by an admin only/.test(msg), "accountPlan refuses loudly: " + msg);
  for (const p of PLAYBOOKS as any[]) assert(!(p.call_rules ?? []).includes("legal"), `${p.id}: no playbook lists the legal rule`);
  // an account that already has the rule (an admin set it): the step's copy goes back unchanged and the rule stays
  const cfg = { ...world({ niche: "general" }).cfg(), guard: { rules: ["legal"] } };
  eq(OC.patch("faq", { call_rules: ["legal"], services: ["Free case review"] }, cfg).guard.rules, ["legal"], "the copy is accepted");
  eq(OC.patch("faq", { call_rules: [] }, cfg).guard.rules, ["legal"], "[] removes nothing");
  let refused = "";
  try { OC.patch("faq", { call_rules: ["legal"] }, world({ niche: "general" }).cfg()); } catch (e) { refused = String((e as any).code ?? (e as any).message ?? e); }
  assert(/guard\.rules/.test(refused), "the owner cannot add it: " + refused);
});

Deno.test("account mapping: what each kind of business is written as (accountPlan)", () => {
  const salon = playbookById("salon_barber"), plumbing = playbookById("plumbing"), ins = playbookById("insurance_agent"), re = playbookById("property_manager"),
    generic = playbookById("generic"), auto = playbookById("auto_repair");
  eq(SUPPORT_TODAY, SUPPORT_GENERAL, "the general account type is the active one");
  eq(accountPlan(null, "home_services"), { faqExtra: {}, alertsExtra: {}, niche: "home_services", callRules: [], emptyUrgency: false }, "legacy: nothing written");
  eq(accountPlan(salon, "home_services"), { faqExtra: { niche: "general", trade: "hair and beauty", location_mode: "business_site" },
    alertsExtra: { life_safety: "present_danger" }, niche: "general", callRules: [], emptyUrgency: true });
  eq(accountPlan(salon, "general", SUPPORT_GENERAL, { currentTrade: "Barbershop" }).faqExtra, { location_mode: "business_site" }, "the owner's sign-up words are kept");
  eq(accountPlan(salon, "general", SUPPORT_GENERAL, { currentTrade: "plumbing", replaceTrade: true }).faqExtra.trade, "hair and beauty", "a correction replaces them");
  eq(accountPlan(plumbing, "home_services"), { faqExtra: { trade: "plumbing" }, alertsExtra: { life_safety: "words" }, niche: "home_services", callRules: [], emptyUrgency: false },
    "a trade stays home services, no location mode, urgent words required");
  eq(accountPlan(plumbing, "general").faqExtra, { niche: "home_services", trade: "plumbing" }, "a plumber who signed up as Other business gets the trade script");
  eq(accountPlan(ins, "home_services").faqExtra, { niche: "general", trade: "insurance agency", location_mode: "phone", call_rules: ["insurance"] });
  eq(accountPlan(re, "real_estate").faqExtra, { trade: "property management", call_rules: ["fair_housing"] }, "real estate keeps its niche");
  eq(accountPlan(auto, "home_services").alertsExtra, { life_safety: "words" }, "auto repair: the word-based 911 line");
  eq(accountPlan(generic, "home_services", SUPPORT_GENERAL, { answer: "We're kayak rentals on the lake." }).faqExtra, { niche: "general", trade: "kayak rentals on the lake", location_mode: "auto" },
    "the generic playbook takes the owner's own words");
  eq(tradeFromAnswer("x".repeat(30) + " " + "y".repeat(40)), "x".repeat(30), "cut at a word, 60 characters at most");
  eq(tradeFromAnswer("ok"), "", "too short to be a kind of business");
  for (const p of PLAYBOOKS) {
    const plan = accountPlan(p, p.niche === "real_estate" ? "real_estate" : "home_services");
    assert(["words", "present_danger"].includes(String(plan.alertsExtra.life_safety)), `${p.id}: a 911 mode, never off`);
    if (p.niche === "general") assert(plan.niche === "general" && String(plan.faqExtra.trade ?? "").length > 0 || p.id === "generic", `${p.id}: general with a trade`);
  }
});
