// Offline proof that the three migrations after the live schema compose when applied in timestamp order (PGlite):
//   20261201100500_us_meeting_type.sql          private.onboarding_patch -> onboarding_patch_before_meeting_type (wrapper)
//   20261202100000_us_apple_calendar_enum.sql   cred_provider 'apple'
//   20261202100100_us_apple_calendar.sql        private.onboarding_patch_base -> onboarding_patch_base_v1 (wrapper)
// The live schema is every migration through LIVE_LAST. On it, a set of probes (older keys, valid and refused) is recorded;
// after each new migration the same probes must answer exactly the same, and at the end one call chain
//   onboarding_patch -> onboarding_patch_before_meeting_type -> onboarding_patch_base -> onboarding_patch_base_v1
// accepts provider apple AND location_mode phone | video, through the function directly and through the customer's own
// save (public.update_onboarding_item). The three are then applied a second time (idempotent: each rename happens once).
//   deno run -A --node-modules-dir=none supabase/tests/offline/release_compose_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const LIVE_LAST = "20261201100300_us_setup_agent_playbooks.sql";
const NEW = ["20261201100500_us_meeting_type.sql", "20261202100000_us_apple_calendar_enum.sql", "20261202100100_us_apple_calendar.sql"];

let failed = 0;
const check = (ok: boolean, label: string) => { if (!ok) failed++; console.log((ok ? "✅ " : "❌ ") + label); };
const live = migrations.filter((m) => m <= LIVE_LAST), later = migrations.filter((m) => m > LIVE_LAST);
check(JSON.stringify(later.slice(0, 3)) === JSON.stringify(NEW), "the three migrations follow the live schema in this order: " + later.slice(0, 3).join(", "));

const db = new PGlite();
await db.exec(read("tests/offline/supabase_shim.sql"));
for (const m of live) await db.exec(offline(read("migrations/" + m)));

// one subscription account with a tenant config, made on the LIVE schema (an existing customer)
await db.exec(`
  insert into auth.users (id, email) values ('00000000-0000-4000-8000-0000000000c1', 'compose@example.com');
  update public.profiles set company = 'Compose Salon', phone = '(713) 555-0141' where id = '00000000-0000-4000-8000-0000000000c1';
  update private.settings set billing_mock_enabled = true where id = 1;
  begin;
  select set_config('role', 'authenticated', true), set_config('request.jwt.claims', '{"sub":"00000000-0000-4000-8000-0000000000c1","role":"authenticated"}', true);
  select public.billing_mock_checkout('FR_PRO', 14);
  commit;`);
const cfg0 = (await db.query<{ config: unknown }>("select config from public.tenants limit 1")).rows[0].config;

const patch = async (key: string, d: unknown): Promise<string> => {
  try {
    const r = await db.query<{ c: unknown }>("select private.onboarding_patch($1, $2::jsonb, $3::jsonb) c", [key, JSON.stringify(d), JSON.stringify(cfg0)]);
    return JSON.stringify(r.rows[0].c);
  } catch (e) { return "ERROR " + (e instanceof Error ? e.message : String(e)); }
};
// older keys: every one of these must answer the same before and after the three migrations
const OLD: Array<[string, unknown]> = [
  ["calendar", { provider: "google" }], ["calendar", { booking_mode: "messages_only", provider: null }], ["calendar", { provider: "outlook" }],
  ["calendar", { provider: "calendly", booking_link: "https://calendly.com/a/b" }], ["calendar", null],
  ["hours", { timezone: "America/Denver" }], ["hours", { timezone: "Mars/Olympus" }],
  ["faq", { trade: "  hair salon " }], ["faq", { niche: "general" }], ["faq", { niche: "spaceport" }],
  ["faq", { location_mode: "business_site" }], ["faq", { location_mode: "customer_site" }], ["faq", { location_mode: "remote" }],
  ["faq", { location_mode: "auto" }], ["faq", { location_mode: "moon" }], ["faq", { call_rules: [] }],
  ["faq", { trade: "tutor", niche: "general", location_mode: "remote" }],
  ["alerts", { life_safety: "present_danger" }], ["alerts", { life_safety: "words" }], ["alerts", { life_safety: "nope" }],
  ["no_such_step", { a: 1 }],
];
const snapshot = async () => { const out: string[] = []; for (const [k, d] of OLD) out.push(await patch(k, d)); return out; };
const base = await snapshot();
check(base.filter((r) => !r.startsWith("ERROR")).length >= 12, `live schema: ${base.length} probes recorded (${base.filter((r) => r.startsWith("ERROR")).length} refused, as they should be)`);
check((await patch("faq", { location_mode: "phone" })).startsWith("ERROR") && (await patch("calendar", { provider: "apple" })).startsWith("ERROR"),
  "live schema refuses location_mode phone and provider apple (the probes mean something)");
const same = async (label: string) => {
  const now = await snapshot(), diff = OLD.map((p, i) => (now[i] === base[i] ? "" : `${p[0]} ${JSON.stringify(p[1])}: ${base[i].slice(0, 90)} -> ${now[i].slice(0, 90)}`)).filter(Boolean);
  check(diff.length === 0, `${label}: the ${OLD.length} older probes answer exactly as on the live schema` + (diff.length ? "\n   " + diff.join("\n   ") : ""));
};
const booking = (s: string) => (s.startsWith("ERROR") ? s : JSON.stringify((JSON.parse(s).booking ?? {})));

// ---- 1: meeting type
await db.exec(offline(read("migrations/" + NEW[0])));
await same("after " + NEW[0]);
check(JSON.parse(await patch("faq", { location_mode: "phone" })).booking.location_mode === "phone"
  && JSON.parse(await patch("faq", { location_mode: "video" })).booking.location_mode === "video", "after the meeting-type migration: phone and video are accepted");
check((await patch("calendar", { provider: "apple" })).startsWith("ERROR"), "…and provider apple is still refused (its migration is not applied yet)");
// ---- 2 + 3: Apple Calendar (the enum value in its own transaction, then the wrapper)
await db.exec(offline(read("migrations/" + NEW[1])));
await db.exec(offline(read("migrations/" + NEW[2])));
await same("after " + NEW[2]);
const apple = await patch("calendar", { provider: "apple" });
check(!apple.startsWith("ERROR") && JSON.parse(apple).booking.provider === "apple" && JSON.parse(apple).booking.enabled === true, "provider apple is accepted: " + booking(apple).slice(0, 120));
for (const mode of ["phone", "video"]) {
  const r = await patch("faq", { location_mode: mode, trade: "coach", niche: "general" });
  const c = r.startsWith("ERROR") ? null : JSON.parse(r);
  check(!!c && c.booking.location_mode === mode && c.business.trade === "coach" && c.business.niche === "general", `location_mode ${mode} is accepted next to the older general-account keys`);
}
check((await patch("faq", { location_mode: "moon" })).includes("invalid_setting:booking.location_mode") && (await patch("calendar", { provider: "outlook" })).includes("invalid_setting:booking.provider"),
  "an unknown meeting type and an unknown calendar are still refused");

// the chain, read from the catalog: each wrapper calls the one before it, and none calls itself
const src = async () => Object.fromEntries((await db.query<{ proname: string; prosrc: string }>(
  "select proname, prosrc from pg_catalog.pg_proc where pronamespace = 'private'::regnamespace and proname like 'onboarding_patch%' order by proname")).rows.map((r) => [r.proname, r.prosrc]));
const s = await src();
const calls = (fn: string, callee: string) => new RegExp(`private\\.${callee}\\(`).test(s[fn] ?? "");
check(Object.keys(s).join(",") === "onboarding_patch,onboarding_patch_base,onboarding_patch_base_v1,onboarding_patch_before_meeting_type", "functions: " + Object.keys(s).join(", "));
check(calls("onboarding_patch", "onboarding_patch_before_meeting_type") && calls("onboarding_patch_before_meeting_type", "onboarding_patch_base")
  && calls("onboarding_patch_base", "onboarding_patch_base_v1") && !calls("onboarding_patch", "onboarding_patch_base") && !calls("onboarding_patch_base_v1", "onboarding_patch"),
  "chain: onboarding_patch -> onboarding_patch_before_meeting_type -> onboarding_patch_base -> onboarding_patch_base_v1");

// through the customer's own save, on the account that existed before the migrations: both new values land in one config
const viaSave = await (async () => {
  try {
    await db.exec(`
      begin;
      select set_config('role', 'service_role', true), set_config('request.jwt.claims', '{"role":"service_role"}', true);
      select public.runtime_put_credential((select id from public.tenants limit 1), 'apple', 'v1.cipher');
      select set_config('role', 'authenticated', true), set_config('request.jwt.claims', '{"sub":"00000000-0000-4000-8000-0000000000c1","role":"authenticated"}', true);
      select public.update_onboarding_item((select id from public.onboarding_items where key = 'calendar' limit 1), 'done', '{"provider": "apple", "booking_mode": null}');
      select public.update_onboarding_item((select id from public.onboarding_items where key = 'faq' limit 1), null, '{"location_mode": "video"}');
      select public.update_onboarding_item((select id from public.onboarding_items where key = 'hours' limit 1), null, '{"timezone": "America/Denver"}');
      commit;`);
    return (await db.query<{ config: any }>("select config from public.tenants limit 1")).rows[0].config;
  } catch (e) { try { await db.exec("rollback"); } catch { /* no transaction */ } return { error: String(e) }; }
})();
check(viaSave?.booking?.provider === "apple" && viaSave?.booking?.enabled === true && viaSave?.booking?.location_mode === "video" && viaSave?.business?.timezone === "America/Denver",
  "an existing customer's saves: Apple Calendar + video call + an older step, all in the tenant config" + (viaSave?.error ? ": " + viaSave.error : ""));

// ---- idempotent: all three again, nothing changes (a second rename would make a wrapper call itself)
let again = "";
try { for (const m of NEW) await db.exec(offline(read("migrations/" + m))); } catch (e) { again = String(e); }
check(!again && JSON.stringify(await src()) === JSON.stringify(s), "the three migrations applied a second time change nothing" + (again ? ": " + again : ""));
await same("after the second run");
// ---- and any later migration in the tree still leaves the chain working
for (const m of later.slice(3)) await db.exec(offline(read("migrations/" + m)));
if (later.length > 3) {
  await same("after " + later[later.length - 1]);
  check(!(await patch("calendar", { provider: "apple" })).startsWith("ERROR") && !(await patch("faq", { location_mode: "phone" })).startsWith("ERROR"), "apple and phone still accepted after the later migrations");
}
console.log(failed ? `\n${failed} FAILED` : "\nRELEASE COMPOSE OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
