// The setup checklist -> tenant config rules exist twice: in SQL (private.onboarding_patch, the real path) and in the
// browser (site/start/assets/onboarding-config.js: mock backend + admin merge button). This runs both on the same inputs
// and fails on any difference (result or error code).
//   deno run -A --node-modules-dir=none supabase/tests/offline/onboarding_parity_run.ts     exit 0 = same
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const db = new PGlite();
await db.exec(read("tests/offline/supabase_shim.sql"));
for (const m of [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort()) {
  await db.exec(offline(read("migrations/" + m)));
}
(0, eval)(Deno.readTextFileSync(new URL("../site/start/assets/onboarding-config.js", root)));
// deno-lint-ignore no-explicit-any
const JS = (globalThis as any).OnboardingConfig;

const base = { business: { name: "Cool Breeze HVAC", niche: "home_services", timezone: "America/Chicago", main_phone: "+17135550100" },
  hours: { mon: ["08:00", "17:00"] }, booking: { provider: "calendly", windows: [["08:00", "12:00"]], job_types: ["Service call"] },
  notify: { sms: [], email: ["a@example.com"] } };
const re = { ...base, business: { ...base.business, niche: "real_estate" } };
const gen = { ...base, business: { ...base.business, niche: "general", trade: "hair salon" }, guard: { daily_budget_usd: 3, rules: ["insurance"] },
  emergency: { keywords: ["server down"], dial: "+17135550111" }, handoff: { mode: "dial", number: "+17135550111", hours: "business" } };
const bare = {};
const CASES: Array<[string, unknown, unknown?]> = [
  ["hours", { timezone: "America/New_York", hours: { mon: ["07:00", "18:00"], sat: null }, after_hours: { mode: "message_only" } }],
  ["hours", { hours: { mon: ["18:00", "07:00"] } }], ["hours", { hours: { funday: ["08:00", "09:00"] } }], ["hours", { hours: { mon: null } }],
  ["hours", { timezone: "Mars/Olympus" }], ["hours", { after_hours: { mode: "sleep" } }],
  ["faq", { services: ["AC repair", " Furnace "], faq: [{ q: "Trane?", a: "Yes." }], service_area: "77005, 77006; Bellaire, harris county, Harris County\nWest U 77005",
    price_on_phone: "fixed", fixed_prices: ["Service call: $89", "Drain cleaning - 150", "AC tune-up $79.99 (per unit)", "Tune-up – 60", "call us", "Big $200000"] }],
  ["faq", { price_on_phone: "fixed", fixed_prices: ["ask"] }], ["faq", { price_on_phone: "no" }], ["faq", { services: [] }],
  ["faq", { faq: [{ q: "Q", a: "y".repeat(601) }] }], ["faq", { re_lead_types: ["renters"], re_qualify: ["budget", "timeline"] }, re],
  ["alerts", { notify: { sms: ["+17135550111"], email: ["x@example.com"], daily_summary: null }, on_call_number: "+17135550188",
    emergency: { keywords: [" gas smell ", "flooding"] } }],
  ["alerts", { notify: { sms: [], email: [] } }], ["alerts", { notify: { sms: ["+447700900123"] } }], ["alerts", { on_call_number: null }],
  ["alerts", { notify: { email: ["nope"] } }],
  ["calendar", { booking_mode: "messages_only" }], ["calendar", { provider: "google" }], ["calendar", { provider: "outlook" }],
  ["calendar", { provider: "calendly", booking_link: "https://calendly.com/coolbreeze/visit" }], ["calendar", { booking_link: "http://calendly.com/x" }],
  // Apple iCloud Calendar (20261202100100_us_apple_calendar.sql)
  ["calendar", { provider: "apple" }], ["calendar", { provider: "apple", connected_at: "2026-11-29T10:00:00Z", booking_mode: null }],
  ["calendar", { provider: "apple", booking_mode: "messages_only" }], ["calendar", { provider: "apple" }, gen], ["calendar", { provider: "Apple" }],
  ["calendar", { provider: "apple", booking_link: "http://calendly.com/x" }], ["calendar", { provider: "icloud" }],
  ["tools", { zapier_webhook_url: "https://hooks.zapier.com/hooks/catch/1/abc/" }], ["tools", { zapier_webhook_url: null }],
  ["tools", { zapier_webhook_url: "http://x" }], ["forward_calls", { business_phone: "+17135550199" }], ["forward_calls", { business_phone: "713" }],
  ["sms", { legal_name: "X", ein: "12-3456789" }],
  // general account type (20261201100200_us_general_account.sql)
  ["faq", { trade: "  hair salon ", niche: "general", location_mode: "business_site", call_rules: [] }],
  ["faq", { niche: "general", services: ["Haircut", "Color"], call_rules: ["insurance", "tax_financial"] }],
  ["faq", { niche: "home_services" }, gen], ["faq", { niche: "general" }, re], ["faq", { niche: "real_estate" }], ["faq", { niche: "dental" }],
  ["faq", { niche: 7 }], ["faq", { trade: "x".repeat(61) }], ["faq", { trade: 5 }], ["faq", { trade: "" }], ["faq", { location_mode: "everywhere" }],
  ["faq", { location_mode: "remote" }, gen], ["faq", { call_rules: ["hipaa"] }], ["faq", { call_rules: ["lending", "lending"] }],
  ["faq", { call_rules: "lending" }], ["faq", { call_rules: ["fair_housing"] }, bare],
  ["alerts", { emergency: { keywords: [] } }, gen], ["alerts", { on_call_number: "+17135550188", handoff_number: null }],
  ["alerts", { urgent_number: "+17135550177" }], ["alerts", { handoff_number: "+17135550166", urgent_number: null }, gen],
  ["faq", { call_rules: [] }, gen], ["faq", { call_rules: ["lending"] }, gen], ["faq", { call_rules: ["tax_financial", "insurance", "lending"] }, gen],
  ["faq", { call_rules: ["lending"] }, { ...gen, guard: { rules: "x" } }],
  // 'legal' is the admin's alone (20261230100000_us_legal_call_rule.sql): refused unless the account already has it
  ["faq", { call_rules: ["legal"] }, gen], ["faq", { call_rules: ["legal"] }, bare], ["faq", { call_rules: ["insurance", "legal"] }, gen],
  ["faq", { call_rules: ["legal"] }, { ...gen, guard: { rules: ["legal"] } }], ["faq", { call_rules: [] }, { ...gen, guard: { rules: ["legal"] } }],
  ["faq", { call_rules: ["legal", "insurance"], services: ["Free case review"] }, { ...gen, guard: { rules: ["legal"] } }],
  ["faq", { call_rules: ["insurance", "legal"] }, { ...gen, guard: { rules: ["lending", "legal"] } }],
  ["faq", { call_rules: ["legal", "legal"] }, { ...gen, guard: { rules: ["legal"] } }], ["faq", { call_rules: ["legal"] }, { ...gen, guard: { rules: "legal" } }],
  ["faq", { services: ["Callback"] }, { ...gen, guard: { rules: ["legal"] } }],
  ["alerts", { life_safety: "words" }, gen], ["alerts", { life_safety: "present_danger" }], ["alerts", { life_safety: null }, gen],
  ["alerts", { life_safety: "off" }], ["alerts", { life_safety: false }], ["alerts", { life_safety: "" }],
  ["alerts", { handoff_number: "713" }], ["alerts", { urgent_number: "+447700900123" }], ["hours", { niche: "general", trade: "x" }],
  // the owner's meeting type (20261201100500_us_meeting_type.sql)
  ["faq", { location_mode: "phone" }, gen], ["faq", { location_mode: "video" }, gen], ["faq", { location_mode: "phone", trade: "coaching", services: ["Intro call"] }, gen],
  ["faq", { location_mode: "zoom" }, gen], ["faq", { location_mode: null }, gen], ["faq", { location_mode: 3 }], ["faq", { location_mode: "phone", trade: 5 }, gen],
  ["faq", { location_mode: "customer_site", niche: "general" }, bare], ["faq", { location_mode: "phone" }, re], ["hours", { location_mode: "zoom" }],
  // appointment length and parallel appointments (20261203100000_us_appointment_settings.sql)
  ["faq", { slot_minutes: 30 }, gen], ["faq", { slot_minutes: 15, max_parallel: 20 }, gen], ["faq", { max_parallel: 2, location_mode: "business_site", services: ["Haircut"] }, gen],
  ["faq", { slot_minutes: 240, max_parallel: 1 }, bare], ["faq", { slot_minutes: 14 }, gen], ["faq", { slot_minutes: 241 }, gen], ["faq", { slot_minutes: 30.5 }, gen],
  ["faq", { slot_minutes: "30" }, gen], ["faq", { slot_minutes: null }, gen], ["faq", { max_parallel: 0 }, gen], ["faq", { max_parallel: 21 }, gen],
  ["faq", { max_parallel: 1.5 }, gen], ["faq", { max_parallel: [2] }, gen], ["faq", { slot_minutes: 60, location_mode: "zoom" }, gen],
  ["faq", { slot_minutes: 60, trade: 5 }, gen], ["faq", { slot_minutes: 45, max_parallel: 3 }, re], ["hours", { slot_minutes: 5, max_parallel: 99 }],
];
const norm = (v: unknown): unknown => Array.isArray(v) ? v.map(norm) : v && typeof v === "object"
  ? Object.fromEntries(Object.keys(v as object).sort().map((k) => [k, norm((v as Record<string, unknown>)[k])])) : v;
let bad = 0;
for (const [key, data, cfg = base] of CASES) {
  let sql: string, js: string;
  try {
    const r = await db.query<{ c: unknown }>("select private.onboarding_patch($1, $2::jsonb, $3::jsonb) c", [key, JSON.stringify(data), JSON.stringify(cfg)]);
    sql = JSON.stringify(norm(r.rows[0].c));
  } catch (e) { sql = "ERR " + (e instanceof Error ? e.message : String(e)); }
  try { js = JSON.stringify(norm(JS.patch(key, data, cfg))); } catch (e) { js = "ERR " + (e as Error).message; }
  if (sql === js) console.log(`✅ ${key} ${JSON.stringify(data).slice(0, 70)}`);
  else { bad++; console.log(`❌ ${key} ${JSON.stringify(data).slice(0, 70)}\n   sql: ${sql}\n   js:  ${js}`); }
}
// the step copies of the account keys an admin's tenant save writes (private.onboarding_account_keys == OnboardingConfig.accountKeys)
const phoneCfg = { ...gen, booking: { ...gen.booking, location_mode: "phone" }, emergency: { ...gen.emergency, life_safety: "words" } };
const KEYS: Array<[string, unknown, unknown]> = [
  ["faq", { trade: "hair salon", niche: "general", location_mode: "business_site", call_rules: ["insurance"], services: ["Haircut"] }, phoneCfg],
  ["faq", { services: ["Haircut"] }, phoneCfg], ["faq", { location_mode: "remote" }, gen], ["faq", { niche: "general", trade: "x" }, re],
  ["faq", { trade: "x", call_rules: ["lending"] }, bare], ["faq", { location_mode: "phone" }, { booking: { location_mode: "zoom" } }],
  ["faq", { trade: "old" }, { business: { trade: "  " + "y".repeat(70) } }], ["alerts", { life_safety: "present_danger", notify: { sms: [] } }, phoneCfg],
  ["alerts", { life_safety: "words" }, gen], ["alerts", { notify: { sms: [] } }, phoneCfg], ["hours", { trade: "x", life_safety: "words" }, phoneCfg],
  ["faq", null, phoneCfg],
  ["faq", { slot_minutes: 30, max_parallel: 1, location_mode: "phone" }, { ...phoneCfg, booking: { ...phoneCfg.booking, slot_minutes: 60, max_parallel: 3 } }],
  ["faq", { slot_minutes: 30, max_parallel: 2 }, phoneCfg], ["faq", { services: ["Haircut"] }, { booking: { slot_minutes: 60, max_parallel: 3 } }],
  ["faq", { slot_minutes: 30, max_parallel: 2 }, { booking: { slot_minutes: 999, max_parallel: "many" } }], ["alerts", { slot_minutes: 30 }, { booking: { slot_minutes: 60 } }],
];
for (const [key, data, cfg] of KEYS) {
  let sql: string, js: string;
  try {
    const r = await db.query<{ c: unknown }>("select private.onboarding_account_keys($1, $2::jsonb, $3::jsonb) c", [key, data === null ? null : JSON.stringify(data), JSON.stringify(cfg)]);
    sql = JSON.stringify(norm(r.rows[0].c));
  } catch (e) { sql = "ERR " + (e instanceof Error ? e.message : String(e)); }
  try { js = JSON.stringify(norm(JS.accountKeys(key, data, cfg))); } catch (e) { js = "ERR " + (e as Error).message; }
  if (sql === js) console.log(`✅ account keys ${key} ${JSON.stringify(data).slice(0, 60)}`);
  else { bad++; console.log(`❌ account keys ${key} ${JSON.stringify(data).slice(0, 60)}\n   sql: ${sql}\n   js:  ${js}`); }
}
console.log(bad ? `\n${bad} DIFFER` : `\nONBOARDING PARITY PASSED (${CASES.length} cases, ${KEYS.length} account-key cases)`);
Deno.exit(bad ? 1 : 0);
