// Offline runner for supabase/tests/appointment_settings_test.sql (20261203100000_us_appointment_settings.sql): shim + all
// migrations in PGlite (the migration applied TWICE in its place: each rename must happen once, or a wrapper would call
// itself), the test, then mutation self-tests (each breaks one rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/appointment_settings_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const MIGRATION = "20261203100000_us_appointment_settings.sql";
const test = read("tests/appointment_settings_test.sql");
const PASS = "APPOINTMENT_SETTINGS_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) { await db.exec(offline(read("migrations/" + m))); if (m === MIGRATION) await db.exec(offline(read("migrations/" + m))); }
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const patch = (fn: string, from: string, to: string) =>
  `do $m$ declare n int; begin update pg_catalog.pg_proc set prosrc = replace(prosrc, $q$${from}$q$, $q$${to}$q$)
     where proname = '${fn}' and pronamespace = 'private'::regnamespace and position($q$${from}$q$ in prosrc) > 0;
   get diagnostics n = row_count; if n <> 1 then raise exception 'mutation matched % functions', n; end if; end $m$;`;

let failed = 0;
const check = (ok: boolean, label: string) => { if (!ok) failed++; console.log((ok ? "✅ " : "❌ ") + label); };
check(migrations.includes(MIGRATION) && migrations.indexOf(MIGRATION) > migrations.indexOf("20261202100100_us_apple_calendar.sql"), `${MIGRATION} comes after the Apple Calendar migration`);
const db = await fresh();
const msg = await run(db);
check(msg.startsWith(PASS), msg);
const left = (await db.query<{ n: number }>("select count(*)::int n from public.clients")).rows[0].n;
check(left === 0, "test left no rows behind" + (left ? ": " + left : ""));
const src = Object.fromEntries((await db.query<{ proname: string; prosrc: string }>(
  "select proname, prosrc from pg_catalog.pg_proc where pronamespace = 'private'::regnamespace and (proname like 'onboarding_patch%' or proname like 'onboarding_account_keys%')")).rows.map((r) => [r.proname, r.prosrc]));
const calls = (fn: string, callee: string) => new RegExp(`private\\.${callee}\\(`).test(src[fn] ?? "");
check(calls("onboarding_patch", "onboarding_patch_before_appointment_settings") && calls("onboarding_patch_before_appointment_settings", "onboarding_patch_before_meeting_type")
  && calls("onboarding_patch_before_meeting_type", "onboarding_patch_general_keys") && calls("onboarding_patch_general_keys", "onboarding_patch_base") && calls("onboarding_patch_base", "onboarding_patch_base_v1")
  && !calls("onboarding_patch_before_appointment_settings", "onboarding_patch_before_appointment_settings"),
  "chain: onboarding_patch -> _before_appointment_settings -> _before_meeting_type -> onboarding_patch_general_keys -> onboarding_patch_base -> onboarding_patch_base_v1");
check(calls("onboarding_account_keys", "onboarding_account_keys_v1") && !calls("onboarding_account_keys_v1", "onboarding_account_keys_v1")
  && !/call_rules|life_safety|niche|location_mode/.test(src.onboarding_account_keys) && !/call_rules|life_safety|niche|location_mode/.test(src.onboarding_patch),
  "both wrappers call the previous function and copy none of its rules");

const MUTATIONS: Array<[string, string]> = [
  ["a too short appointment is accepted", patch("onboarding_patch", "or n < 15 or n > 240", "or n < 1 or n > 240")],
  ["a too long appointment is accepted", patch("onboarding_patch", "or n < 15 or n > 240", "or n < 15 or n > 2400")],
  ["half minutes are accepted", patch("onboarding_patch", "if n <> trunc(n) or n < 15", "if n < 15")],
  ["zero parallel appointments are accepted", patch("onboarding_patch", "or n < 1 or n > 20", "or n < 0 or n > 20")],
  ["21 parallel appointments are accepted", patch("onboarding_patch", "or n < 1 or n > 20", "or n < 1 or n > 200")],
  ["the appointment length is not written", patch("onboarding_patch", "jsonb_build_object('slot_minutes', n::int)", "jsonb_build_object('slot_minutes_off', n::int)")],
  ["the parallel number is not written", patch("onboarding_patch", "jsonb_build_object('max_parallel', n::int)", "jsonb_build_object('max_parallel_off', n::int)")],
  ["the other keys of the same save are dropped", patch("onboarding_patch", "private.onboarding_patch_before_appointment_settings(p_key, d - 'slot_minutes' - 'max_parallel', cfg)", "cfg")],
  ["the admin's appointment length is undone by the next save", patch("onboarding_account_keys", "if data ? 'slot_minutes' then", "if data ? 'slot_minutes_off' then")],
  ["the admin's parallel number is undone by the next save", patch("onboarding_account_keys", "if data ? 'max_parallel' then", "if data ? 'max_parallel_off' then")],
  ["the older step copies are no longer rebuilt", patch("onboarding_account_keys", "data := private.onboarding_account_keys_v1(p_key, data, cfg);", "")],
  ["clients may execute the patch", "grant execute on function private.onboarding_patch_before_appointment_settings(text, jsonb, jsonb) to authenticated;"],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nAPPOINTMENT SETTINGS OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
