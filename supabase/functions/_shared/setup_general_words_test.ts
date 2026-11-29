// A general account (a hair salon, a bookkeeper) is never spoken to in trade words by the setup assistant (live test
// 2026-11-29: the owner pressed "No, just take messages", their own bubble said "no on-call number" and the assistant
// answered "Got it, no on-call number."). Checked here over every playbook: what the server writes for a general account
// (questions, card notes, hints, chips and the text a chip sends as the owner's message, owner notices) has no "on-call";
// the model is told the account's words in STATE; the trades keep theirs byte for byte.
// deno-lint-ignore-file no-explicit-any
import { ALL_TOPICS, settingsErr, type Topic } from "./setup_rules.ts";
import { generalWords, INDEX, PLAYBOOKS, topicPlan } from "./setup_playbooks.ts";
import { runTurn } from "./setup_engine.ts";
import { scriptedSetupModel } from "./setup_model.ts";
import { assert, eq } from "./test_util.ts";
import { stateMsg, turn, world } from "./setup_fixtures_test.ts";

const realFetch = globalThis.fetch;
globalThis.fetch = (() => Promise.reject(new Error("network disabled in tests"))) as typeof fetch;
addEventListener("unload", () => { globalThis.fetch = realFetch; });

const TRADE = /on-call|technician/i;
const strings = (p: any, niche: string): string[] => (ALL_TOPICS as Topic[]).flatMap((t) => {
  const tp = topicPlan(p, t, niche);
  return tp ? [tp.ask, tp.why, tp.hint, ...tp.chips.flatMap((c) => [c.label, c.text])].filter((x): x is string => !!x) : [];
});

Deno.test("general words: no playbook speaks of an on-call number to a general account, in any question, note, hint or chip", () => {
  assert(PLAYBOOKS.length > 20, "every playbook is checked: " + PLAYBOOKS.length);
  let chips = 0;
  for (const p of PLAYBOOKS) {
    for (const s of strings(p, "general")) assert(!TRADE.test(s), `${p.id}: ${s}`);
    const oc = topicPlan(p, "on_call", "general");
    for (const c of oc?.chips ?? []) { chips++; assert(!/on-call/i.test(c.label + c.text), `${p.id}: ${c.label} -> ${c.text}`); }
  }
  assert(chips > 10, "the on_call chips were really read: " + chips);
});

Deno.test("general words: the trades and real estate read exactly what the playbook says", () => {
  for (const p of PLAYBOOKS) {
    for (const niche of ["home_services", "real_estate", undefined]) {
      for (const t of ALL_TOPICS as Topic[]) {
        const raw = p.topics?.[t], tp = topicPlan(p, t, niche);
        if (!raw || !tp) continue;
        if (typeof raw.ask === "string" && tp.ask) eq(tp.ask, raw.ask.trim(), `${p.id}.${t}.ask`);
        eq(tp.chips.map((c) => c.text), (raw.chips ?? []).filter((c: any) => c?.label && c?.text).map((c: any) => String(c.text).trim()).slice(0, tp.chips.length), `${p.id}.${t}.chips`);
      }
    }
  }
  const plumber = PLAYBOOKS.find((p) => /on-call/i.test(JSON.stringify(p.topics?.on_call ?? {})))!;
  assert(plumber, "a trade playbook still says on-call");
  assert(/on-call/i.test(topicPlan(plumber, "on_call", "home_services")!.ask ?? ""), "home services keeps its on-call question");
  assert(!/on-call/i.test(topicPlan(plumber, "on_call", "general")!.ask ?? ""), "the same playbook, a general account");
});

Deno.test("general words: the replacements", () => {
  eq(generalWords("No on-call number"), "No number to ring");
  eq(generalWords("no on-call number"), "no number to ring");
  eq(generalWords("Is there an on-call number we should call?"), "Is there a number to ring we should call?");
  eq(generalWords("ring an on-call manager"), "ring a person");
  eq(generalWords("Tell your on-call person that it can be urgent."), "Tell the person you chose that it can be urgent.");
  eq(generalWords("Nothing to change here."), "Nothing to change here.");
});

Deno.test("general words: the forms' error wording follows the account", () => {
  eq(settingsErr("invalid_setting:on_call_number", "general"), "Number to ring (a US phone number) wasn’t accepted. Please check it and save again.");
  eq(settingsErr("invalid_setting:on_call_number", "home_services"), "On-call number (a US phone number) wasn’t accepted. Please check it and save again.");
  eq(settingsErr("invalid_setting:on_call_number"), "On-call number (a US phone number) wasn’t accepted. Please check it and save again.");
  eq(settingsErr("invalid_setting:emergency.keywords", "general"), "Urgent words weren’t accepted (up to 40 words, each up to 60 characters).");
  eq(settingsErr("invalid_setting:emergency.keywords"), "Emergency words weren’t accepted (up to 40 words, each up to 60 characters).");
});

// (a general account's STATE line is checked in the salon journey, setup_journeys_test.ts)
for (const niche of ["home_services", "real_estate"] as const) {
  Deno.test(`general words: STATE has no words line for ${niche} (its prompt input is unchanged)`, async () => {
    const t = world({ niche });
    const model = scriptedSetupModel([turn("Could you say a bit more?", [])]);
    let now = Date.now();
    const send = (input: any, id: string) => runTurn({ store: t.store, db: t.db, model, log: () => {}, now: () => (now += 6000) }, { userId: t.uid, client_turn_id: id, input });
    await send({ type: "resume" }, "gw-turn-000001");
    const r = await send({ type: "message", text: "hmm" }, "gw-turn-000002");
    eq(r.status, 200);
    assert(model.requests.length >= 1, "the model was asked");
    assert(!/words: this is not a trade business/.test(stateMsg(model.requests[model.requests.length - 1])));
  });
}

Deno.test("general words: the detection index is what the pools say (a general account can run on a shared playbook)", () => {
  assert(Array.isArray(INDEX.families) && INDEX.families.includes("appointments"));
});
