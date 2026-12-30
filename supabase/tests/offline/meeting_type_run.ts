// Offline runner for supabase/tests/meeting_type_test.sql (20261201100500_us_meeting_type.sql): shim + all migrations in
// PGlite, the test, a second run of the migration (idempotent: the rename happens once), then mutation self-tests (each
// breaks one rule; the test must fail). The "admin edit undone" mutation is the bug this migration fixes: the test fails
// on it the way it failed before the fix.
//   deno run -A --node-modules-dir=none supabase/tests/offline/meeting_type_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const MIGRATION = "20261201100500_us_meeting_type.sql";
const test = read("tests/meeting_type_test.sql");
const PASS = "MEETING_TYPE_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  // the migration under test is applied twice in its place (idempotent: the rename happens once); a later migration wraps
  // its functions again (20261203100000_us_appointment_settings.sql), so it is never re-run after those
  for (const m of migrations) { await db.exec(offline(read("migrations/" + m))); if (m === MIGRATION) await db.exec(offline(read("migrations/" + m))); }
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const patch = (schema: string, fn: string, from: string, to: string) =>
  `update pg_catalog.pg_proc set prosrc = replace(prosrc, $q$${from}$q$, $q$${to}$q$) where proname in ('${fn}', '${fn}_before_appointment_settings', '${fn}_v1') and pronamespace = '${schema}'::regnamespace ` +
  `and position($q$${from}$q$ in prosrc) > 0;`;

let failed = 0;
const check = (ok: boolean, label: string) => { if (!ok) failed++; console.log((ok ? "✅ " : "❌ ") + label); };
if (!migrations.includes(MIGRATION)) { console.log(`❌ ${MIGRATION} missing`); Deno.exit(1); }
const db = await fresh();
const msg = await run(db);
check(msg.startsWith(PASS), msg);
const left = (await db.query<{ n: number }>("select count(*)::int n from public.clients")).rows[0].n;
check(left === 0, "test left no rows behind" + (left ? ": " + left : ""));

const src = async () => (await db.query<{ proname: string; prosrc: string }>(
  "select proname, prosrc from pg_catalog.pg_proc where proname like 'onboarding_patch%' or proname like 'onboarding_account_keys%' or proname = 'admin_save_tenant' order by proname")).rows;
check((await src()).map((r) => r.proname).join(",") === "admin_save_tenant,onboarding_account_keys,onboarding_account_keys_v1,onboarding_patch," +
  "onboarding_patch_base,onboarding_patch_base_v1,onboarding_patch_before_appointment_settings,onboarding_patch_before_meeting_type," +
  "onboarding_patch_general_keys",   // 20261230100000_us_legal_call_rule.sql: the general-account body under its new name
  "the migration applied twice in its place left one function of each name: " + (await src()).map((r) => r.proname).join(", "));
// the wrapper does not copy the general-account rules: it calls the renamed function and checks only location_mode (its body
// now lives under the name the next wrapper gave it)
const wrapper = (await src()).find((r) => r.proname === "onboarding_patch_before_appointment_settings")!.prosrc;
check(/private\.onboarding_patch_before_meeting_type\(/.test(wrapper) && !/call_rules|life_safety|niche/.test(wrapper),
  "the meeting-type wrapper wraps the previous function (no copy of its rules)");

const MUTATIONS: Array<[string, string]> = [
  ["phone is refused", patch("private", "onboarding_patch", "'remote', 'phone', 'video'", "'remote', 'video'")],
  ["video is refused", patch("private", "onboarding_patch", "'remote', 'phone', 'video'", "'remote', 'phone'")],
  ["any meeting type is accepted", patch("private", "onboarding_patch", "or t not in ('auto', 'customer_site', 'business_site', 'remote', 'phone', 'video') then", "and false then")],
  ["the meeting type is not written", patch("private", "onboarding_patch", "jsonb_build_object('location_mode', t)", "jsonb_build_object('location_mode_off', t)")],
  ["the admin's edit is undone by the next save (the bug)", patch("public", "admin_save_tenant",
    "set data = private.onboarding_account_keys(o.key, o.data, p_config)", "set data = o.data")],
  ["the trade copy is not rebuilt", patch("private", "onboarding_account_keys", "if data ? 'trade' then", "if data ? 'trade_off' then")],
  ["the meeting type copy is not rebuilt", patch("private", "onboarding_account_keys", "if data ? 'location_mode' then", "if data ? 'location_mode_off' then")],
  ["a removed 911 mode comes back", patch("private", "onboarding_account_keys", "then v else 'null'::jsonb end", "then v else to_jsonb('present_danger'::text) end")],
  ["the 911 mode copy is not rebuilt", patch("private", "onboarding_account_keys", "elsif p_key = 'alerts' then", "elsif p_key = 'alerts_off' then")],
  ["anyone can use the admin editor", patch("public", "admin_save_tenant", "or not private.is_admin() then", "then")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  const hit = (await m.query<{ n: number }>(sql.replace(/^update /, "with u as (update ").replace(/;$/, " returning 1) select count(*)::int n from u"))).rows[0].n;
  const changed = hit === 1;   // the text was found in exactly one function
  const out = await run(m);
  if (!changed) { failed++; console.log(`❌ mutation "${name}" could not be applied`); continue; }
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}

console.log(failed ? `\n${failed} FAILED` : "\nMEETING TYPE OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
