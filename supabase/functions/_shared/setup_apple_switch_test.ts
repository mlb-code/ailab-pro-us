// The Apple Calendar kill switch in the setup assistant (brand.json apple_calendar.enabled -> setup_rules.ts appleCalendar).
// On (shipped): Google Calendar, Apple Calendar (iCloud) or messages only. Off: Google Calendar or messages only; an Apple
// choice or action is ignored, the prompt does not name Apple, a pasted app-specific password is still removed.
// deno-lint-ignore-file no-explicit-any
import { appleCalendar, settingsErr } from "./setup_rules.ts";
import { runTurn } from "./setup_engine.ts";
import { systemFor } from "./setup_prompt.ts";
import { scriptedSetupModel } from "./setup_model.ts";
import { assert, eq } from "./test_util.ts";
import { blocks, lastText, turn, world } from "./setup_fixtures_test.ts";
import BRAND from "./brand.json" with { type: "json" };

const realFetch = globalThis.fetch;
globalThis.fetch = (() => Promise.reject(new Error("network disabled in tests"))) as typeof fetch;
addEventListener("unload", () => { globalThis.fetch = realFetch; });

async function withSwitch<T>(on: boolean, fn: () => Promise<T>): Promise<T> {
  const was = appleCalendar.on;
  appleCalendar.on = on;
  try { return await fn(); } finally { appleCalendar.on = was; }
}
let n = 0;
function atCalendar(steps: any[] = []) {
  const t = world({ niche: "real_estate" });   // its playbook is known from the sign-up: no opening question
  for (const k of ["hours", "faq", "alerts"]) t.item(k).status = "done";
  const model = scriptedSetupModel(steps);
  let now = Date.now();
  const send = (input: any) => runTurn({ store: t.store, db: t.db, model, log: () => {}, now: () => (now += 6000) },
    { userId: t.uid, client_turn_id: `apple-sw-${String(++n).padStart(6, "0")}`, input });
  return { t, model, send };
}
const strip = (l: string) => l.replace(" (most common)", "");
const APPLE_ON = [["calendar:google", "Google Calendar"], ["calendar:apple", "Apple Calendar (iCloud)"], ["calendar:messages_only", "No calendar: take messages only"]];
const APPLE_OFF = [["calendar:google", "Google Calendar"], ["calendar:messages_only", "No calendar: take messages only"]];
const options0 = (r: any) => (blocks(r, "choices")[0]?.options ?? []).map((o: any) => [o.id, o.label]);
const options = (r: any) => options0(r).map(([id, l]: [string, string]) => [id, strip(l)]).sort();
const appleActions = (r: any) => blocks(r, "action").filter((b: any) => b.provider === "apple");

Deno.test("apple switch: the committed flag is an explicit true/false, and the engine starts from it", () => {
  eq(typeof (BRAND as any).apple_calendar?.enabled, "boolean");
  eq(appleCalendar.on, (BRAND as any).apple_calendar.enabled === true);
});

Deno.test("apple switch on: the calendar question offers Google, Apple and messages only; Apple opens the form", async () => {
  await withSwitch(true, async () => {
    const { send } = atCalendar();
    let r = await send({ type: "resume" });
    eq(options(r), [...APPLE_ON].sort());
    r = await send({ type: "choose", choice_id: "calendar:apple" });
    eq(appleActions(r).length, 1);
    assert(/Apple Calendar connects with a short form/.test(lastText(r)));
    assert(/Apple Calendar \(iCloud\) is connected with show_action/.test(systemFor("compact")) && /google or apple/.test(systemFor("json")));
    eq(settingsErr("invalid_setting:booking.provider"), "Choose Google Calendar or Apple Calendar.");
  });
});

Deno.test("apple switch off: only Google Calendar and messages only; an Apple choice, action or password paste shows nothing of Apple", async () => {
  await withSwitch(false, async () => {
    const { t, send, model } = atCalendar([turn("Let me set that up.", [{ op: "show_action", action: "connect_calendar", provider: "apple" }])]);
    let r = await send({ type: "resume" });
    eq(options(r), [...APPLE_OFF].sort());
    assert(!/Apple|iCloud/.test(JSON.stringify(r.body)), "nothing in the answer names Apple");
    // a hand-made choice
    r = await send({ type: "choose", choice_id: "calendar:apple" });
    eq(appleActions(r).length, 0);
    assert(!/Apple|iCloud/.test(JSON.stringify(r.body.messages)), JSON.stringify(r.body.messages).slice(0, 300));
    // the model asks for the Apple form anyway: dropped
    r = await send({ type: "message", text: "I use my iPhone calendar" });
    eq(model.requests.length, 1);
    eq(appleActions(r).length, 0);
    // a pasted app-specific password is still removed, with no Apple form offered
    r = await send({ type: "message", text: "here it is abcd-efgh-ijkl-mnop" });
    eq(appleActions(r).length, 0);
    assert(/That looks like a password\. I removed it from this chat/.test(lastText(r)) && !/Apple/.test(lastText(r)), lastText(r));
    assert(!JSON.stringify(t.w.writes).includes("abcd-efgh"), "the password is stored nowhere");
    eq(t.cfg().booking.provider, "calendly", "nothing was written to the calendar setting");
    // the prompt the model reads
    for (const wire of ["compact", "json"] as const) {
      const p = systemFor(wire);
      assert(!/Apple|apple\b/.test(p), `the ${wire} prompt does not name Apple`);
      assert(/Other calendars \(Outlook, iCloud, Calendly, a booking app\) cannot be connected/.test(p) && /Never ask for a password/.test(p));
    }
    eq(settingsErr("invalid_setting:booking.provider"), "Choose Google Calendar, or take messages only.");
    // Google still works
    r = await send({ type: "choose", choice_id: "calendar:google" });
    eq(blocks(r, "action").map((b: any) => b.provider), ["google"]);
  });
});
