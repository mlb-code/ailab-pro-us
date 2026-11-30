// The setup assistant's meeting-type question (2026-11-29, the owner's decision: where appointments happen is the business
// owner's choice, and by phone will be common). Fully offline like setup_engine_playbooks_test.ts (scripted model, in-memory
// store, writes through the parity-tested onboarding_patch). A general account is asked right after its services, with the
// playbook's usual answer first; a click saves it (no model call); the owner can say otherwise in words, or change it later;
// at the customer's address brings the service-area question back; the trades and real estate are never asked.
// deno-lint-ignore-file no-explicit-any
import { type Input, runTurn } from "./setup_engine.ts";
import { scriptedSetupModel as baseScripted, type SetupModel } from "./setup_model.ts";
import { assert, eq } from "./test_util.ts";
import { blocks, cards, contractErrors, lastText, propose, turn, world } from "./setup_fixtures_test.ts";

const realFetch = globalThis.fetch;
globalThis.fetch = (() => Promise.reject(new Error("network disabled in tests"))) as typeof fetch;
addEventListener("unload", () => { globalThis.fetch = realFetch; });

let n = 0;
const tid = () => `meetturn-${String(++n).padStart(6, "0")}`;
type T = ReturnType<typeof world>;
function clockOf(store: any): () => number {
  if (!store.__now) { let ms = Date.now(); store.__now = () => ms; store.__adv = () => { ms += 6000; }; }
  store.__adv();
  return store.__now;
}
async function send(t: T, model: SetupModel | null, input: Input) {
  const r = await runTurn({ store: t.store, db: t.db, model, log: () => {}, now: clockOf(t.store) }, { userId: t.uid, client_turn_id: tid(), input });
  const errs = contractErrors(r.body, r.status === 200 ? "Response" : "Error");
  if (errs.length) throw new Error(`response does not match the contract:\n${errs.join("\n")}`);
  return r;
}
const msg = (text: string): Input => ({ type: "message", text });
const card = (r: any) => cards(r.body).pop();
const options = (r: any) => (blocks(r, "choices")[0]?.options ?? []).map((o: any) => o.id);
/** A plan client named `name` who asks to change where appointments happen on the starter card (the rest of the card is
 *  saved): the question is where appointments happen. */
async function atMeeting(name: string, wire: "compact" | "json", steps: any[] = []) {
  const t = world();
  t.cfg().business.name = name;
  const model = baseScripted([...steps], undefined, wire);
  let r = await send(t, model, { type: "resume" });
  r = await send(t, model, { type: "change", proposal_id: card(r).proposal_id });
  r = await send(t, model, { type: "choose", choice_id: "starter:meeting" });
  return { t, model, r };
}

for (const WIRE of ["compact", "json"] as const) {
  Deno.test(`[${WIRE}] meeting type: asked on its own, the usual answer first; a click saves it without the model`, async () => {
    const { t, model, r } = await atMeeting("Shield Insurance Group", WIRE);
    eq(t.cfg().booking.location_mode, "phone", "the playbook's suggestion is already written with the profession");
    assert(/^Saved the others\. Where do your appointments happen\?/.test(lastText(r)), lastText(r));
    eq(options(r), ["meeting:phone", "meeting:customer_site", "meeting:business_site", "meeting:video"]);
    eq(r.body.progress.topic, "meeting");
    const calls = model.requests.length;
    const r2 = await send(t, model, { type: "choose", choice_id: "meeting:video" });
    eq(model.requests.length, calls, "no model call for a click");
    eq([t.cfg().booking.location_mode, t.item("faq").data.location_mode], ["video", "video"], "the owner said otherwise: by video call");
    assert(/^Saved: by video call\. /.test(lastText(r2)) && !/cities or ZIP/i.test(lastText(r2)), "no area question for a video call: " + lastText(r2));
    eq(t.cfg().guard.rules, ["insurance"], "the profession's rule is untouched");
  });

  Deno.test(`[${WIRE}] meeting type: said in words, it is a card the owner confirms; anything else is refused`, async () => {
    const { t, model, r: r0 } = await atMeeting("Shield Insurance Group", WIRE, [
      turn("By video call, then.", [propose("meeting", { mode: "video" })]),
      turn("Saved.", [{ op: "confirm", proposal_id: "x" }]),
    ]);
    assert(/Where do your appointments happen/.test(lastText(r0)));
    let r = await send(t, model, msg("we meet clients over zoom"));
    eq([card(r).topic, card(r).title, card(r).fields[0].text], ["meeting", "Where appointments happen", "By video call: I send the link"]);
    eq(card(r).note, "Callers are never asked for a street address. The receptionist asks for their email address so you can send the video call link.");
    eq(t.cfg().booking.location_mode, "phone", "nothing saved before the confirm");
    r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
    eq(t.cfg().booking.location_mode, "video");
    assert(!!t.item("faq").data.setup_confirmed?.meeting, "the topic is done");
    // a forged option is refused like any other
    const r2 = await send(t, model, { type: "choose", choice_id: "meeting:remote" });
    assert(/isn't open any more/.test(lastText(r2)), lastText(r2));
    eq(t.cfg().booking.location_mode, "video");
  });

  Deno.test(`[${WIRE}] meeting type: changed later ("my appointments are by phone now"), from the saved value`, async () => {
    const { t, model } = await atMeeting("Shield Insurance Group", WIRE, [
      turn("Let's change that.", [{ op: "switch_topic", topic: "meeting" }]),
      turn("By phone.", [propose("meeting", { mode: "phone" })]),
    ]);
    await send(t, model, { type: "choose", choice_id: "meeting:business_site" });
    eq(t.cfg().booking.location_mode, "business_site");
    let r = await send(t, model, msg("actually, change where my appointments happen"));
    eq([card(r).topic, card(r).fields[0].text], ["meeting", "At my business"], "the saved value is shown first");
    assert(/Here's what's saved now/.test(card(r).note ?? ""), card(r).note);
    r = await send(t, model, msg("by phone, I call them"));
    eq([card(r).topic, card(r).fields[0].text], ["meeting", "By phone: I call the customer"]);
    r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
    eq(t.cfg().booking.location_mode, "phone", "changed later");
  });

  Deno.test(`[${WIRE}] meeting type: at the customer's address the service area is one of the optional extras, even where the playbook skips it`, async () => {
    const { t, model, r } = await atMeeting("Ledger & Co Bookkeeping", WIRE);
    eq(options(r)[0], "meeting:business_site", "an accounting office: at the business suggested");
    const r2 = await send(t, model, { type: "choose", choice_id: "meeting:customer_site" });
    eq(t.cfg().booking.location_mode, "customer_site");
    assert(/^Saved: at the customer’s address\. When/.test(lastText(r2)), "on to the hours: " + lastText(r2));
    eq(r2.body.progress.topic, "hours");
    t.item("hours").status = "done"; t.item("calendar").status = "done";
    const r3 = await send(t, model, { type: "event", event: "forms_saved" });
    eq(options(r3)[0], "later:area", "the area can be added: appointments are at the customer's address");
    const r4 = await send(t, model, { type: "choose", choice_id: "later:area" });
    assert(/(cities|ZIP)/i.test(lastText(r4)), "the area question: " + lastText(r4));
  });
}

Deno.test("meeting type: never asked of a trade (it always visits; real estate likewise, setup_rules_test.ts)", async () => {
  const t = world();
  const model = baseScripted([]);
  const r0 = await send(t, model, { type: "resume" });
  assert(!card(r0).fields.some((f: any) => f.key === "location_mode"), "not on the plumber's starter card");
  const r = await send(t, model, { type: "confirm", proposal_id: card(r0).proposal_id });
  assert(/^Saved\. When is someone usually there/.test(lastText(r)) && !options(r).length, "the plumber's next question is the hours: " + lastText(r));
  eq(t.cfg().booking.location_mode, undefined, "nothing written");
});

// Owner decision 2026-11-29 (c): a business that already finished its services step is not made to choose a meeting type.
// The question belongs to the services step; once that step is done the chat moves on, the form field stays optional
// (portal-b.js sends location_mode only when the owner changed it), and go-live never waits for it.
Deno.test("meeting type: optional for an existing account (services step already done: not asked, nothing forced)", async () => {
  const t = world({ niche: "general" });
  Object.assign(t.cfg().business, { name: "Luna Hair Studio", trade: "hair salon" });
  t.cfg().booking.job_types = ["Haircut"];
  const faq = t.item("faq");
  faq.status = "done";
  faq.data = { ...faq.data, services: ["Haircut"] };
  const model = baseScripted([]);
  const r = await send(t, model, { type: "resume" });
  assert(r.body.progress.topic !== "meeting" && r.body.progress.topic !== "services", "the chat is past the services step: " + r.body.progress.topic);
  const said = r.body.messages.filter((m: any) => m.role === "assistant").map((m: any) => m.text).join(" ");
  assert(!/Where do your appointments happen/.test(said), said);
  eq(options(r).filter((o: string) => o.startsWith("meeting:")), [], "no meeting choices are shown");
  eq(model.requests.length, 0, "no model call");
});

// Owner decision 2026-11-29: the owner sets how long one appointment lasts and how many can run at the same time. No extra
// question is asked; when the owner says it ("appointments are one hour", "we have two chairs") it is part of the meeting card.
for (const WIRE of ["compact", "json"] as const) {
  Deno.test(`[${WIRE}] meeting type: "appointments are one hour, two at a time" becomes a card and is saved with the meeting type`, async () => {
    const { t, model, r: r0 } = await atMeeting("Luna Hair Studio", WIRE, [
      turn("One hour each, two at a time.", [propose("meeting", { mode: "business_site", minutes: 60, parallel: 2 })]),
    ]);
    assert(/Where do your appointments happen/.test(lastText(r0)));
    let r = await send(t, model, msg("at my salon, appointments are one hour and we have two chairs"));
    eq(card(r).fields.map((f: any) => [f.key, f.text]), [["location_mode", "At my business"], ["slot_minutes", "1 hour"],
      ["max_parallel", "Up to 2 appointments (an event on your own calendar still blocks its time)"]]);
    eq([t.cfg().booking.slot_minutes, t.cfg().booking.max_parallel], [undefined, undefined], "nothing saved before the confirm");
    r = await send(t, model, { type: "confirm", proposal_id: card(r).proposal_id });
    eq([t.cfg().booking.location_mode, t.cfg().booking.slot_minutes, t.cfg().booking.max_parallel], ["business_site", 60, 2]);
    eq([t.item("faq").data.slot_minutes, t.item("faq").data.max_parallel], [60, 2]);
    assert(!/how long|how many/i.test(lastText(r)), "no extra question: " + lastText(r));
  });
}

Deno.test("meeting type: a click saves only the meeting type; the length and the number keep the product defaults", async () => {
  const { t, model } = await atMeeting("Luna Hair Studio", "compact");
  await send(t, model, { type: "choose", choice_id: "meeting:business_site" });
  eq([t.cfg().booking.location_mode, t.cfg().booking.slot_minutes, t.cfg().booking.max_parallel], ["business_site", undefined, undefined]);
});
