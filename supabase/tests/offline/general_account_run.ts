// Offline runner for supabase/tests/general_account_test.sql (20261201100100_us_general_niche_enum.sql +
// 20261201100200_us_general_account.sql): shim + all migrations in PGlite, the test, a second run of the two migrations
// (idempotent), the configs the database builds checked against the runtime's own schema (runtime/app/tenant_schema.json,
// with the portal's validator), then mutation self-tests (each breaks one rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/general_account_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const test = read("tests/general_account_test.sql");
const PASS = "GENERAL_ACCOUNT_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
// "onboarding_patch" = the wrapper that holds the text (a later wrapper renames the previous one: since
// 20261201100500_us_meeting_type.sql the general-account keys are in private.onboarding_patch_before_meeting_type, and since
// 20261230100000_us_legal_call_rule.sql in private.onboarding_patch_general_keys)
const where = (fn: string, from: string) => fn === "onboarding_patch"
  ? `proname in ('onboarding_patch', 'onboarding_patch_before_meeting_type', 'onboarding_patch_general_keys') and position($q$${from}$q$ in prosrc) > 0`
  : `proname = '${fn}'`;
const patch = (fn: string, from: string, to: string) =>
  `update pg_catalog.pg_proc set prosrc = replace(prosrc, $q$${from}$q$, $q$${to}$q$) where ${where(fn, from)} and pronamespace = 'private'::regnamespace;`;

let failed = 0;
const check = (ok: boolean, label: string) => { if (!ok) failed++; console.log((ok ? "✅ " : "❌ ") + label); };
const db = await fresh();
const msg = await run(db);
check(msg.startsWith(PASS), msg);
const left = (await db.query<{ n: number }>("select count(*)::int n from public.clients")).rows[0].n;
check(left === 0, "test left no rows behind" + (left ? ": " + left : ""));

// applying the two migrations again changes nothing and does not fail (the rename happens once)
const src = async () => (await db.query<{ proname: string; prosrc: string }>(
  "select proname, prosrc from pg_catalog.pg_proc where pronamespace = 'private'::regnamespace and proname in ('onboarding_patch', 'onboarding_patch_base', 'onboarding_patch_before_meeting_type', 'default_tenant_config') order by proname")).rows;
const before = JSON.stringify(await src());
let again = "";
// the migrations from the general account type on, in order, as a real second run would apply them (a later wrapper of
// onboarding_patch is applied again after the general one)
try { for (const m of migrations.filter((n) => n >= "20261201100100")) await db.exec(offline(read("migrations/" + m))); } catch (e) { again = String(e); }
check(!again && JSON.stringify(await src()) === before && (await src()).length === 4, "the general migrations are idempotent" + (again ? ": " + again : ""));
check((await run(db)).startsWith(PASS), "the test passes again after the second run");

const MUTATIONS: Array<[string, string]> = [
  ["general sign-up falls back to home services", patch("default_tenant_config", "when 'general' then 'general'", "when 'general' then 'home_services'")],
  ["the profile's trade is ignored", patch("default_tenant_config", "p.trade, ''", "''")],
  ["general default service is the trades'", patch("default_tenant_config", "when 'general' then '[\"Appointment\"]'::jsonb", "when 'generic' then '[\"Appointment\"]'::jsonb")],
  ["a real-estate account can be switched", patch("onboarding_patch", "or (cfg #>> '{business,niche}') = 'real_estate' then", "then")],
  ["any niche value is accepted", patch("onboarding_patch", "t not in ('general', 'home_services')", "t not in ('general', 'home_services', 'real_estate')")],
  ["unknown call rules are accepted", patch("onboarding_patch", "not in ('fair_housing', 'lending', 'insurance', 'tax_financial')", "not in ('fair_housing', 'lending', 'insurance', 'tax_financial', 'hipaa')")],
  ["call rules are not written", patch("onboarding_patch", "jsonb_build_object('rules', v)", "jsonb_build_object('rules_off', v)")],
  ["the owner can remove a rule", patch("onboarding_patch", "where not coalesce(cfg #> '{guard,rules}', '[]'::jsonb) ? a.x), '[]'::jsonb);", "where not coalesce(cfg #> '{guard,rules}', '[]'::jsonb) ? a.x), '[]'::jsonb); v := d -> 'call_rules';")],
  ["anyone can call the admin function", patch("admin_set_call_rules", "or not private.is_admin() then", "then").replace("'private'::regnamespace", "'public'::regnamespace")],
  ["the admin's removal is undone by the next save", patch("admin_set_call_rules", "update public.onboarding_items o set data", "update public.onboarding_items o set updated_at = o.updated_at, data = o.data --").replace("'private'::regnamespace", "'public'::regnamespace")],
  ["the 911 line can be switched off", patch("onboarding_patch", "in ('words', 'present_danger')", "in ('words', 'present_danger', 'off')")],
  ["urgent_number is ignored", patch("onboarding_patch", "if d ? 'urgent_number' then", "if d ? 'urgent_number_off' then")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  const hit = (await m.query<{ n: number }>(sql.replace(/^update /, "with u as (update ").replace(/;$/, " returning 1) select count(*)::int n from u"))).rows[0].n;
  const changed = hit === 1;
  const out = await run(m);
  if (!changed) { failed++; console.log(`❌ mutation "${name}" could not be applied`); continue; }
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
// what the database builds for a general tenant is a valid tenant config for the runtime (last: the portal's validator
// needs a `window`, and PGlite must not see one when it starts)
const schema = JSON.parse(Deno.readTextFileSync(new URL("../runtime/app/tenant_schema.json", root)));
// deno-lint-ignore no-explicit-any
const g = globalThis as any;
g.window = g; g.fetch = () => Promise.resolve({ ok: true, json: () => Promise.resolve(schema) });
(0, eval)(Deno.readTextFileSync(new URL("../site/start/assets/tenant-schema.js", root)));
await g.TenantSchema.load();
const base = { business: { name: "Luna Hair Studio", niche: "general", trade: "hair salon", timezone: "America/Chicago", service_area_zips: [], main_phone: "+13125550100" },
  voice: { greeting: "" }, hours: { mon: ["08:00", "17:00"], sat: null }, booking: { provider: "calendly", enabled: true, job_types: ["Appointment"], windows: [["08:00", "12:00"]] },
  notify: { sms: [], email: ["a@example.com"], daily_summary: "19:00" }, paused: false };
const steps: Array<[string, unknown]> = [
  ["faq", { trade: "hair salon", niche: "general", location_mode: "business_site", call_rules: ["insurance", "lending", "tax_financial", "fair_housing"], services: ["Haircut"] }],
  ["alerts", { emergency: { keywords: [] }, handoff_number: "+13125550111", urgent_number: null }],
];
let cfg: unknown = base;
for (const [key, data] of steps) {
  cfg = (await db.query<{ c: unknown }>("select private.onboarding_patch($1, $2::jsonb, $3::jsonb) c", [key, JSON.stringify(data), JSON.stringify(cfg)])).rows[0].c;
}
const errs = g.TenantSchema.validate(cfg);
check(errs.length === 0, "a general config written by the database validates against runtime/app/tenant_schema.json" + (errs.length ? ": " + JSON.stringify(errs).slice(0, 300) : ""));
const bad = g.TenantSchema.validate({ ...(cfg as object), guard: { rules: ["hipaa"] } });
check(bad.length > 0, "the validator is live (an unknown rule is refused by the schema)");

console.log(failed ? `\n${failed} FAILED` : "\nGENERAL ACCOUNT OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
