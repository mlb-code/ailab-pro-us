// Setup assistant rules (design step 0b): the full-item invariant on the onboarding parity cases, parity of the ported
// readers with onboarding-config.js, converters + completeness, provenance, redaction, wording, topic order.
// deno-lint-ignore-file no-explicit-any
import {
  cardFor, currentTopic, fromConfig, hoursText, ITEM_PATHS, parseArea, parsePrices, pathValues, priceLine, provenance, addProv, emptyProv, redact,
  settingsErr, type Snapshot, testState, toE164, topicToData, topicsFor, fullItemData, MEETING_NOTES, MEETING_TYPES, TOPIC_ITEM, TOPIC_KEYS,
  topicFromConfig, itemStatusAfter, LATER_TOPICS, parseHoursText, topicAnswered, topicDone,
} from "./setup_rules.ts";
import { isAffirmative } from "./setup_engine.ts";
import { assert, eq } from "./test_util.ts";
import { days, defaultConfig, onboardingConfig } from "./setup_fixtures_test.ts";

const OC = onboardingConfig();
const snap = (over: Partial<Snapshot> = {}): Snapshot => ({ niche: "home_services", timezone: "America/Chicago", cfg: defaultConfig(), items:
  ["hours", "faq", "alerts", "calendar", "tools", "forward_calls"].map((k, i) => ({ id: "i" + i, key: k, status: "todo", data: {} })),
  tenant: { id: "t", twilio_number: "+13465550199" }, owner_name: "Maria Lopez", business_name: "Lopez Plumbing", plan_code: "FR_PRO", texting_on: false, ...over });

// the parity runner's cases (supabase/tests/offline/onboarding_parity_run.ts), applied to the base config
const base = { business: { name: "Cool Breeze HVAC", niche: "home_services", timezone: "America/Chicago", main_phone: "+17135550100" },
  hours: { mon: ["08:00", "17:00"] }, booking: { provider: "calendly", windows: [["08:00", "12:00"]], job_types: ["Service call"] },
  notify: { sms: [], email: ["a@example.com"] } };
const re = { ...base, business: { ...base.business, niche: "real_estate" } };
const CASES: Array<[string, any, any?]> = [
  ["hours", { timezone: "America/New_York", hours: { mon: ["07:00", "18:00"], sat: null }, after_hours: { mode: "message_only" } }],
  ["faq", { services: ["AC repair", " Furnace "], faq: [{ q: "Trane?", a: "Yes." }], service_area: "77005, 77006; Bellaire, harris county, Harris County\nWest U 77005",
    price_on_phone: "fixed", fixed_prices: ["Service call: $89", "Drain cleaning - 150", "AC tune-up $79.99 (per unit)", "Tune-up – 60", "call us", "Big $200000"] }],
  ["faq", { price_on_phone: "fixed", fixed_prices: ["ask"] }], ["faq", { price_on_phone: "no" }],
  ["faq", { re_lead_types: ["renters"], re_qualify: ["budget", "timeline"] }, re], ["faq", { re_lead_types: ["buyers"], re_qualify: [] }, re],
  ["alerts", { notify: { sms: ["+17135550111"], email: ["x@example.com"], daily_summary: null }, on_call_number: "+17135550188", emergency: { keywords: [" gas smell ", "flooding"] } }],
  ["alerts", { on_call_number: null }], ["calendar", { booking_mode: "messages_only" }], ["calendar", { provider: "calendly", booking_link: "https://calendly.com/coolbreeze/visit" }],
  ["tools", { zapier_webhook_url: "https://hooks.zapier.com/hooks/catch/1/abc/" }], ["tools", { zapier_webhook_url: null }], ["forward_calls", { business_phone: "+17135550199" }],
  // the kind of business (2026-11-28 combined release: setup_account.ts writes these with the profession)
  ["faq", { niche: "general", trade: "hair and beauty", location_mode: "business_site", call_rules: ["insurance"], services: ["Haircut"] }],
  ["faq", { trade: "plumbing" }], ["alerts", { life_safety: "present_danger", emergency: { keywords: [] } }], ["alerts", { life_safety: "words" }],
];

Deno.test("full-item invariant: patch(key, fromConfig(key, cfg), cfg) == cfg on every path the item touches (parity cases + defaults)", () => {
  const configs: Array<[string, any, any]> = [["default HS", defaultConfig(), {}], ["default RE", defaultConfig("real_estate"), {}]];
  for (const [key, data, cfg = base] of CASES) configs.push([`${key} ${JSON.stringify(data).slice(0, 40)}`, OC.patch(key, data, cfg), data]);
  let checked = 0;
  for (const [name, cfg, itemData] of configs) {
    const niche = cfg.business?.niche === "real_estate" ? "real_estate" : cfg.business?.niche === "general" ? "general" : "home_services";
    for (const key of Object.keys(ITEM_PATHS)) {
      if (key === "calendar") continue;   // calendar keys are always written whole by the calendar topic
      const d = fromConfig(key, cfg, itemData, niche as any);
      const after = OC.patch(key, d, cfg);
      eq(pathValues(key, after), pathValues(key, cfg), `${name} / ${key}`);
      checked++;
    }
  }
  assert(checked >= 60, "enough combinations");
});
Deno.test("a chat write over a stale item never brings old values back (the receptionist tab changed the config)", () => {
  const s = snap();
  const live = OC.patch("faq", { faq: [{ q: "New Q?", a: "New answer." }], services: ["Live service"] }, defaultConfig());
  s.cfg = live;
  const item = { id: "f", key: "faq", status: "todo" as const, data: { faq: [{ q: "Old?", a: "Old." }], services: ["Old service"] } };
  const conv = topicToData("prices", { mention: false, items: [] }, s);
  assert(conv.ok);
  const data = fullItemData("prices", (conv as any).patch, item, s);
  eq([data.faq, data.services], [[{ q: "New Q?", a: "New answer." }], ["Live service"]], "other keys come from the live config");
  const after = OC.patch("faq", { ...item.data, ...data }, live);
  eq([after.faq, after.booking.job_types, after.pricing.mode], [[{ q: "New Q?", a: "New answer." }], ["Live service"], "none"]);
});
Deno.test("ported readers equal onboarding-config.js (= SQL parse_price_lines / parse_service_area)", () => {
  const lines = ["Service call: $89", "Drain cleaning - 150", "AC tune-up $79.99 (per unit)", "Tune-up – 60", "call us", "Big $200000", " $5 ", "Name: $1,000"];
  eq(parsePrices(lines), OC.parsePrices(lines));
  for (const a of ["77005, 77006; Bellaire, harris county, Harris County\nWest U 77005", "", "Houston", "zip 77001.", "a;b;c 12345"]) eq(parseArea(a), OC.parseArea(a), a);
});
Deno.test("price lines round-trip through the server's reader; area text round-trips", () => {
  for (const p of [{ name: "Service call", price_usd: 89, note: "" }, { name: "AC tune-up", price_usd: 79.99, note: "per unit" }, { name: "Drain cleaning - basic", price_usd: 150, note: "" }]) {
    eq(OC.parsePrices([priceLine(p)]), [p], priceLine(p));
  }
  const s = snap();
  for (const text of ["Houston, Bellaire, West University, 77005, 77401", "Katy; Sugar Land 77479"]) {
    const conv: any = topicToData("area", { text }, s);
    const cfg = OC.patch("faq", conv.patch, defaultConfig());
    const back = fromConfig("faq", cfg, {}).service_area;
    eq(OC.parseArea(back), OC.parseArea(text), "config -> text -> config is stable");
  }
});
Deno.test("the kind of business is rebuilt from the live config, never from a stale step (trade, account type, location, rules, 911 mode)", () => {
  let cfg = OC.patch("faq", { niche: "general", trade: "hair and beauty", location_mode: "business_site", call_rules: ["insurance"] }, defaultConfig());
  cfg = OC.patch("alerts", { life_safety: "present_danger" }, cfg);
  // an admin changed them since (admin_set_call_rules, the JSON editor)
  cfg = { ...cfg, business: { ...cfg.business, trade: "barbershop" }, guard: { rules: [] }, booking: { ...cfg.booking, location_mode: "customer_site" },
    emergency: { ...cfg.emergency, life_safety: "words" } };
  const stale = { niche: "general", trade: "hair and beauty", location_mode: "business_site", call_rules: ["insurance"], life_safety: "present_danger" };
  const f = fromConfig("faq", cfg, stale, "general"), a = fromConfig("alerts", cfg, stale, "general");
  eq([f.trade, f.niche, f.location_mode, f.call_rules, a.life_safety], ["barbershop", "general", "customer_site", [], "words"]);
  eq(Object.keys(fromConfig("faq", cfg, {}, "general")).filter((k) => ["trade", "niche", "location_mode", "call_rules"].includes(k)), [], "a step that never carried them writes none");
  eq(fromConfig("faq", defaultConfig("real_estate"), {}, "real_estate").niche, undefined, "never a niche key on a real-estate account");
});
Deno.test("the 911 line cannot be switched off from a checklist step: only words or present_danger (or null = by account type)", () => {
  for (const bad of ["off", "none", "", false, 0, "never", ["words"]]) {
    let code = "";
    try { OC.patch("alerts", { life_safety: bad }, defaultConfig()); } catch (e) { code = (e as any).code; }
    eq(code, "invalid_setting:emergency.life_safety", `life_safety ${JSON.stringify(bad)} is refused`);
  }
  for (const okv of ["words", "present_danger", null]) eq(OC.patch("alerts", { life_safety: okv }, defaultConfig()).emergency.life_safety, okv);
  // the chat never sends one from the model: no topic carries the key, it comes only from the playbook (setup_account.ts)
  for (const t of ["alerts", "on_call", "emergency"] as const) {
    const r: any = topicToData(t, { life_safety: "off", keywords: ["flood"], number: null, emails: ["a@b.co"], mobiles: [] }, snap());
    assert(!r.ok || !("life_safety" in r.patch), `${t}: the model's data cannot set the 911 mode`);
  }
});
Deno.test("urgent words: an empty list on a general account and where the playbook allows it; at least one word otherwise", () => {
  const empty = { keywords: [] };
  eq((topicToData("emergency", empty, snap({ niche: "general" })) as any).patch, { emergency: { keywords: [] } }, "general: no urgent words");
  eq((topicToData("emergency", empty, snap({ allow_empty_urgency: true })) as any).patch, { emergency: { keywords: [] } }, "playbook with optional urgent words");
  for (const niche of ["home_services", "real_estate"] as const) {
    const r: any = topicToData("emergency", empty, snap({ niche }));
    eq(r.ok ? "ok" : r.reason, "Add at least one emergency word.", `${niche}: today's rule`);
  }
  eq(topicsFor("general").filter((t) => t !== "meeting"), topicsFor("home_services"), "a general account has the home-services checklist");
  eq(topicsFor("general").slice(0, 3), ["services", "meeting", "area"], "plus where its appointments happen, right after the services");
  assert(!topicsFor("home_services").includes("meeting") && !topicsFor("real_estate").includes("meeting"), "the trades and real estate always visit: no question");
  const card = cardFor("emergency", { emergency: { keywords: [] } }, snap({ niche: "general" }));
  eq([card.title, card.fields[0].text], ["Urgent words", "None: no words count as urgent"]);
  eq(cardFor("emergency", { emergency: { keywords: ["flood"] } }, snap()).title, "Emergency words", "home services unchanged");
  eq(cardFor("after_hours", { after_hours: { mode: "emergency_dial" } }, snap({ niche: "general" })).fields[0].text, "Take a message, and call my number for urgent calls");
  eq(cardFor("after_hours", { after_hours: { mode: "emergency_dial" } }, snap()).fields[0].text, "Take a message, and call my on-call number for emergencies");
});
Deno.test("converters: the forms' completeness rules, with the reason", () => {
  const s = snap();
  const reason = (t: any, d: any) => { const r: any = topicToData(t, d, s); return r.ok ? "ok" : r.reason; };
  eq(reason("services", { items: [] }), "The receptionist needs at least one service to book.");
  eq(reason("services", { items: ["x".repeat(81)] }).startsWith("invalid_setting:booking.job_types"), true);
  eq(reason("faq", { items: [] }), "Add at least one question and answer.");
  const many: any = topicToData("faq", { items: Array.from({ length: 30 }, (_, i) => ({ q: `Q${i}?`, a: "A." })) }, s);
  eq([many.patch.faq.length, many.note], [25, "I kept the first 25 (the limit). Tell me which to swap."]);
  eq(reason("faq", { items: [{ q: "Q", a: "y".repeat(601) }] }).startsWith("invalid_setting:faq[0].a"), true);
  eq(reason("hours", { days: days({ mon: ["18:00", "07:00"] }) }).startsWith("invalid_setting:hours.mon"), true);
  eq(reason("hours", { days: days({}) }), "Hours: at least one open day.");
  eq(reason("alerts", { emails: [], mobiles: [], daily_summary: null }), "Alerts: at least one email or mobile number.");
  eq(reason("alerts", { emails: [], mobiles: ["+44 7700 900123"], daily_summary: null }).startsWith("invalid_setting:notify.sms[0]"), true);
  // a calendar is never saved from a card: Google = the OAuth button, Apple = the form; Calendly is retired
  for (const choice of ["google", "apple", "calendly", "outlook"]) {
    eq(reason("calendar", { choice }).startsWith("Google Calendar and Apple Calendar are connected with show_action connect_calendar"), true, choice);
  }
  eq(topicToData("calendar", { choice: "apple", app_password: "abcd-efgh-ijkl-mnop", apple_id: "a@icloud.com" }, s).ok, false, "no card can carry a sign-in");
  eq((topicToData("calendar", { choice: "messages_only" }, s) as any).patch, { booking_mode: "messages_only", provider: null });
  eq(reason("tools", { zapier_webhook_url: "http://hooks.zapier.com" }).startsWith("invalid_setting:zapier.webhook_url"), true);
  eq(reason("prices", { mention: true, items: [{ name: "Fee: $5 extra", price_usd: 5, note: "" }] }).includes("cannot be saved as a price line"), true);
  eq(reason("area", { text: "!!!" }), "No city, county, neighborhood or 5-digit ZIP code found in the area.");
  eq((topicToData("on_call", { number: "713 555 0177" }, s) as any).patch, { on_call_number: "+17135550177" });
  eq((topicToData("hours", { days: days({ mon: ["07:00", "18:00"] }) }, s) as any).patch.timezone, "America/Chicago", "time zone from sign-up, shown, not asked");
  // whatever passes the converter also passes the database rule set (onboarding-config.js == onboarding_patch)
  for (const [t, d] of [["services", { items: ["A", "B"] }], ["hours", { days: days({ sat: ["08:00", "12:00"] }) }], ["alerts", { emails: ["a@b.co"], mobiles: ["7135550111"], daily_summary: "19:00" }],
    ["emergency", { keywords: ["flood"] }], ["prices", { mention: true, items: [{ name: "Call", price_usd: 89, note: "" }] }], ["tools", { zapier_webhook_url: "https://hooks.zapier.com/x" }]] as const) {
    const r: any = topicToData(t as any, d, s);
    OC.patch(t === "hours" ? "hours" : t === "tools" ? "tools" : t === "alerts" || t === "emergency" ? "alerts" : "faq", r.patch, defaultConfig());
  }
});
Deno.test("toE164: the portal's rules (US numbers only)", () => {
  eq([toE164("(713) 555-0100"), toE164("713.555.0100"), toE164("1 713 555 0100"), toE164("+17135550100"), toE164(""), toE164("+447700900123"), toE164("555-0100"), toE164("011 555 0100")],
    ["+17135550100", "+17135550100", "+17135550100", "+17135550100", null, "invalid", "invalid", "invalid"]);
});
Deno.test("provenance: numbers, times, phones, emails and links must come from the customer, the config or a default", () => {
  const s = snap();
  const said = (t: string) => addProv(emptyProv(), t);
  eq(provenance("hours", { days: days({ mon: ["07:00", "18:00"], sat: ["08:00", "12:00"] }) }, said("mon-fri 7 to 6, saturday 8-12"), s), []);
  eq(provenance("hours", { days: days({ mon: ["09:00", "12:00"] }) }, said("9 till noon"), s), []);
  eq(provenance("hours", { days: days({ mon: ["07:30", "16:00"] }) }, said("7:30 to 4"), s), []);
  eq(provenance("hours", { days: days({ mon: ["08:00", "17:00"] }) }, said("the usual"), s), [], "default hours are known");
  eq(provenance("hours", { days: days({ mon: ["06:00", "17:00"] }) }, said("early till 5"), s), ["Mon opening 06:00 was not said by the customer (ask, do not guess)"]);
  eq(provenance("prices", { items: [{ name: "Service call", price_usd: 89, note: "" }] }, said("service call 89 bucks"), s), []);
  eq(provenance("prices", { items: [{ name: "Service call", price_usd: 1200, note: "" }] }, said("it's 1,200"), s), []);
  eq(provenance("prices", { items: [{ name: "Service call", price_usd: 99, note: "" }] }, said("service call 89"), s).length, 1);
  eq(provenance("area", { text: "Houston, 77005, 77099" }, said("houston 77005"), s), ["ZIP 77099 was not said by the customer"]);
  eq(provenance("faq", { items: [{ q: "Licensed?", a: "Yes, license M-12345." }] }, said("licensed - yes M-12345"), s), []);
  eq(provenance("faq", { items: [{ q: "Licensed?", a: "Yes, license M-99999, 15 years in business." }] }, said("yes we are licensed"), s).length, 2);
  eq(provenance("on_call", { number: "713-555-0177" }, said("call 713 555 0177"), s), []);
  eq(provenance("on_call", { number: "713-555-0188" }, said("call 713 555 0177"), s).length, 1);
  eq(provenance("business_phone", { number: "+17135550100" }, said("yes"), s), [], "the sign-up number is known");
  eq(provenance("alerts", { emails: ["maria@lopezplumbing.com"], mobiles: [], daily_summary: "19:00" }, said("just email"), s), [], "sign-up email + default summary");
  eq(provenance("alerts", { emails: ["boss@other.com"], mobiles: [], daily_summary: null }, said("just email"), s), ["email boss@other.com was not given by the customer"]);
  eq(provenance("tools", { zapier_webhook_url: "https://hooks.zapier.com/hooks/catch/1/abc/" }, said("here: https://hooks.zapier.com/hooks/catch/1/abc/"), s), []);
});
Deno.test("redaction: Luhn card numbers, SSNs, passwords; phone numbers and prices stay", () => {
  eq(redact("card 4111-1111-1111-1111 ok").text, "card [card number removed] ok");
  eq(redact("4242424242424242").redacted, true);
  eq(redact("call 713 555 0100 or 713 555 0177, service call $89").redacted, false);
  eq(redact("1234 5678 9012 3456").redacted, false, "not a valid card number (Luhn)");
  eq(redact("ssn 123-45-6789").text, "ssn [removed]");
  eq(redact("my password is hunter2 and pin: 1234").text, "my [removed] and [removed]");
  // an Apple app-specific password (abcd-efgh-ijkl-mnop), in any letter case, anywhere in the text
  eq(redact("here: abcd-efgh-ijkl-mnop thanks"), { text: "here: [password removed] thanks", redacted: true, app_password: true });
  eq(redact("ABCD-EFGH-IJKL-MNOP").text, "[password removed]");
  eq(redact("password: abcd-efgh-ijkl-mnop").text.includes("abcd"), false);
  eq(redact("x abcd-efgh-ijkl-mnop, and wxyz-abcd-efgh-ijkl.").text, "x [password removed], and [password removed].");
  for (const plain of ["drop-off and pick-up", "abcd-efgh-ijkl", "abcd-efgh-ijkl-mnop-qrst", "ab12-efgh-ijkl-mnop", "mon-fri 8-5", "abcd efgh ijkl mnop", "state-of-the-art"]) {
    eq(redact(plain), { text: plain, redacted: false, app_password: false }, plain);
  }
});
Deno.test("settingsErr: the forms' wording", () => {
  eq(settingsErr("invalid_setting:faq[2].a"), "FAQ #3 answer (max 600 characters) wasn’t accepted. Please check it and save again.");
  eq(settingsErr("invalid_setting:booking.booking_link"), "That booking link wasn’t accepted.");
  eq(settingsErr("invalid_setting:booking.provider"), "Choose Google Calendar or Apple Calendar.");
  eq(settingsErr("calendar_not_connected"), "Connect your calendar account first, or choose “No calendar: take messages only”.");
  eq(settingsErr("not_your_item"), "You can only change your own settings.");
});
Deno.test("cards: hours grouped with the time zone; prices; alerts note while texting is off", () => {
  eq(hoursText({ mon: ["07:00", "18:00"], tue: ["07:00", "18:00"], wed: ["07:00", "18:00"], thu: ["07:00", "18:00"], fri: ["07:00", "16:00"], sat: ["08:00", "12:00"], sun: null }),
    "Mon–Thu 7:00 AM–6:00 PM · Fri 7:00 AM–4:00 PM · Sat 8:00 AM–12:00 PM · Sun closed");
  const s = snap();
  eq(cardFor("hours", { hours: { mon: ["09:00", "17:00"] } }, s).title, "Business hours, Central time");
  const a = cardFor("alerts", { notify: { email: ["a@b.co"], sms: ["+17135550111"], daily_summary: "19:00" } }, s);
  eq([a.fields[1].text, a.fields[2].text, a.note], ["(713) 555-0111", "7:00 PM", "Texts start once business texting is approved; until then alerts come by email."]);
});
Deno.test("typed confirmation: only a short, complete yes", () => {
  for (const y of ["yes", "Yes!", "yep", "ok", "OK thanks", "looks good", "Looks right.", "correct", "👍", "✅", "yes, that's right", "sure"]) assert(isAffirmative(y), y);
  for (const n of ["yes but change friday to 4", "no", "yes, and add Sunday 10-2", "ok so actually", "yesterday", "y".repeat(41), "okay please also add leaks"]) assert(!isAffirmative(n), n);
});
Deno.test("topics: order per niche, optional skips, revisit first; test-call states", () => {
  eq(topicsFor("home_services").slice(0, 6), ["services", "area", "hours", "after_hours", "prices", "faq"]);
  eq(topicsFor("real_estate").slice(0, 4), ["services", "re_leads", "area", "re_screening"]);
  const s = snap();
  eq(currentTopic(s, {}), "services");
  s.items[1].data.setup_confirmed = { services: "x" };
  // the short setup (2026-12-04): area, prices, questions and answers, the number to ring and other tools never hold the flow
  eq(LATER_TOPICS, ["area", "prices", "faq", "on_call", "tools"]);
  eq(currentTopic(s, {}), "hours", "the service area is an optional extra"); eq(currentTopic(s, { revisit: "area" }), "area", "opened when the owner names it");
  eq(currentTopic(s, { drafts: { prices: { mention: false, items: [] } } }), "hours"); eq(currentTopic(s, { revisit: "services" }), "services");
  eq([topicDone("prices", s, {}), topicAnswered("prices", s, {}), topicDone("prices", s, { drafts: { prices: {} } })], [true, false, false],
    "done for the flow, not answered; an answer the owner already gave waits as a card");
  eq(itemStatusAfter(s.items[1], "services", s, {}), "done", "the services step is done without the optional topics");
  eq(itemStatusAfter(s.items[2], "alerts", s, {}), "todo"); eq(itemStatusAfter(s.items[2], ["alerts", "emergency"], s, {}), "done", "several topics of one step (the starter card)");
  s.items[0].status = "done"; eq(currentTopic(s, {}), "alerts", "a step done in the forms is done for the chat");
  s.items[0].status = "todo";
  s.items[0].data.setup_confirmed = { hours: "x" }; eq(currentTopic(s, { drafts: { prices: {} } }), "after_hours");
  s.items[0].data.setup_confirmed = { hours: "x", after_hours: "x" }; eq(currentTopic(s, { drafts: { prices: {} } }), "prices", "the waiting answer comes up in its place");
  s.items[0].data.setup_confirmed = {};
  const fc = s.items[5];
  eq(testState(s), "ready");
  fc.data.test_started_at = new Date().toISOString(); eq(testState(s), "waiting");
  fc.data.test_unverified_at = new Date().toISOString(); eq(testState(s), "unverified");
  fc.data.test_direct = true; eq(testState(s), "direct");
  fc.data.test_mismatch_from = "+12815550100"; fc.data.test_mismatch_at = new Date(Date.now() + 1000).toISOString(); eq(testState(s), "mismatch");
  fc.status = "done"; eq(testState(s), "passed");
  eq(testState(snap({ tenant: { id: "t", twilio_number: null } })), "no_number");
});

Deno.test("meeting type: the four choices of the portal, converted to booking.location_mode, with what it means for callers", () => {
  const s = snap({ niche: "general" });
  eq(MEETING_TYPES.map((m) => m[0]), ["customer_site", "business_site", "phone", "video"]);
  for (const [mode] of MEETING_TYPES) eq((topicToData("meeting", { mode }, s) as any).patch, { location_mode: mode });
  for (const mode of ["remote", "auto", "zoom", "", null]) {
    const r: any = topicToData("meeting", { mode }, s);
    assert(!r.ok && r.reason.startsWith("invalid_setting:booking.location_mode"), `${mode} is not offered`);
  }
  const card = cardFor("meeting", { location_mode: "phone" }, s);
  eq([card.title, card.fields[0].label, card.fields[0].text, card.note],
    ["Where appointments happen", "Appointments", "By phone: I call the customer", MEETING_NOTES.phone]);
  eq(cardFor("meeting", { location_mode: "video" }, s).note, "Callers are never asked for a street address. The receptionist asks for their email address so you can send the video call link.");
  eq(cardFor("meeting", { location_mode: "business_site" }, s).note, "Callers are never asked for an address. They’re offered an exact time, like Wednesday at 10 AM.");
  eq(cardFor("meeting", { location_mode: "customer_site" }, s).note, "Callers are asked for their address and ZIP code.");
  eq([TOPIC_ITEM.meeting, TOPIC_KEYS.meeting], ["faq", ["location_mode", "slot_minutes", "max_parallel"]], "saved with the services step");
  // the appointment length and how many at the same time (2026-11-29): only what the owner said, only where exact times are offered
  eq((topicToData("meeting", { mode: "business_site", minutes: 60, parallel: 2 }, s) as any).patch, { location_mode: "business_site", slot_minutes: 60, max_parallel: 2 });
  eq((topicToData("meeting", { mode: "phone", minutes: 45, parallel: null }, s) as any).patch, { location_mode: "phone", slot_minutes: 45 });
  eq((topicToData("meeting", { mode: "customer_site", minutes: 60, parallel: 3 }, s) as any).patch, { location_mode: "customer_site" }, "an arrival window has no length to set");
  for (const bad of [{ minutes: 50 }, { minutes: 10 }, { minutes: "60" }, { parallel: 0 }, { parallel: 21 }, { parallel: 1.5 }]) {
    const r: any = topicToData("meeting", { mode: "video", ...bad }, s);
    assert(!r.ok && /invalid_setting:booking\.(slot_minutes|max_parallel)/.test(r.reason), JSON.stringify(bad));
  }
  const both = cardFor("meeting", { location_mode: "business_site", slot_minutes: 60, max_parallel: 2 }, s);
  eq(both.fields.map((f: any) => [f.label, f.text]), [["Appointments", "At my business"], ["One appointment lasts", "1 hour"],
    ["At the same time", "Up to 2 appointments (an event on your own calendar still blocks its time)"]]);
  eq(cardFor("meeting", { location_mode: "phone", slot_minutes: 30, max_parallel: 1 }, s).fields.slice(1).map((f: any) => f.text), ["30 minutes", "1 appointment"]);
  eq(topicFromConfig("meeting", { ...s, cfg: { booking: { location_mode: "video", slot_minutes: 45, max_parallel: 3 } } }), { mode: "video", minutes: 45, parallel: 3 });
  eq(settingsErr("invalid_setting:booking.slot_minutes"), "Appointment length (15 minutes to 2 hours) wasn’t accepted. Please check it and save again.");
  eq(settingsErr("invalid_setting:booking.max_parallel"), "Appointments at the same time (1 to 20) wasn’t accepted. Please check it and save again.");
  // the current value, for "change where my appointments happen": only a value the owner can pick is shown as the saved one
  const cfg = (m: string) => ({ ...s, cfg: { booking: { location_mode: m } } });
  eq(topicFromConfig("meeting", cfg("video")), { mode: "video" });
  eq(topicFromConfig("meeting", cfg("remote")), null);
  eq(topicFromConfig("meeting", cfg("auto")), null);
  // a full faq write carries the owner's choice, and the location copy the step already has is rebuilt from the live config
  const item = { id: "i", key: "faq", status: "todo" as const, data: { location_mode: "business_site", services: ["Haircut"] } };
  eq(fullItemData("meeting", { location_mode: "phone" }, item, cfg("business_site")).location_mode, "phone");
  eq(fullItemData("services", { services: ["Cut"] }, item, cfg("video")).location_mode, "video");
});

// The short setup (2026-12-04): opening hours the server reads itself are saved without a second "Looks right" tap, so the
// reader says null whenever anything is left to guess.
Deno.test("opening hours read by the server: certain forms only; anything open to a guess goes to the model", () => {
  const read = (t: string) => { const r = parseHoursText(t); return r ? hoursText(Object.fromEntries(Object.entries(r.days).map(([d, v]) => [d, v.closed ? null : [v.open, v.close]]))) : null; };
  for (const [text, want] of [
    ["Tue to Sat 9 to 6", "Mon closed · Tue–Sat 9:00 AM–6:00 PM · Sun closed"],
    ["tue-sat 9 to 6", "Mon closed · Tue–Sat 9:00 AM–6:00 PM · Sun closed"],
    ["mon-fri 8am-5pm, sat 9-1", "Mon–Fri 8:00 AM–5:00 PM · Sat 9:00 AM–1:00 PM · Sun closed"],
    ["Mon–Fri 9 to 5", "Mon–Fri 9:00 AM–5:00 PM · Sat–Sun closed"],
    ["weekdays 8:30 to 5, closed weekends", "Mon–Fri 8:30 AM–5:00 PM · Sat–Sun closed"],
    ["every day 9 to 9", "Mon–Sun 9:00 AM–9:00 PM"],
    ["monday through friday 7 to 6, saturday 8-12", "Mon–Fri 7:00 AM–6:00 PM · Sat 8:00 AM–12:00 PM · Sun closed"],
    ["tuesday to friday 9 to 7, saturday 8 to 4, closed sunday monday", "Mon closed · Tue–Fri 9:00 AM–7:00 PM · Sat 8:00 AM–4:00 PM · Sun closed"],
    ["Mon-Fri 08:00-17:00", "Mon–Fri 8:00 AM–5:00 PM · Sat–Sun closed"],
    ["mon, wed, fri 10 to 2", "Mon 10:00 AM–2:00 PM · Tue closed · Wed 10:00 AM–2:00 PM · Thu closed · Fri 10:00 AM–2:00 PM · Sat–Sun closed"],
    ["Mon-Thu 9-5 and Fri 9-noon", "Mon–Thu 9:00 AM–5:00 PM · Fri 9:00 AM–12:00 PM · Sat–Sun closed"],
    ["We're open Monday to Saturday from 10am until 8pm.", "Mon–Sat 10:00 AM–8:00 PM · Sun closed"],
    ["sat-mon 10 to 4", "Mon 10:00 AM–4:00 PM · Tue–Fri closed · Sat–Sun 10:00 AM–4:00 PM"],
  ] as const) eq(read(text), want, text);
  for (const text of ["9 to 5", "mon-fri 2 to 10", "friday we close at 4", "24/7", "mon-fri 9 to 5, mon 10 to 2", "mon-fri 9-5 by appointment", "mon-fri 9pm to 5", "mon-fri 6 to 6am",
    "we do monday 9 to 5", "monday", "closed", "mon-mon 9 to 5", "mon-fri 25 to 30", "weekdays nine to five", "Monday to Friday 7am to 6pm, Saturday 8 to noon, closed Sunday. After hours only emergencies.", ""]) {
    eq(read(text), null, `not certain: ${text}`);
  }
  // what it reads is valid hours topic data (the same converter the model's proposals go through)
  const s = snap();
  eq((topicToData("hours", parseHoursText("Tue to Sat 9 to 6"), s) as any).patch.hours, { mon: null, tue: ["09:00", "18:00"], wed: ["09:00", "18:00"], thu: ["09:00", "18:00"], fri: ["09:00", "18:00"], sat: ["09:00", "18:00"], sun: null });
});
