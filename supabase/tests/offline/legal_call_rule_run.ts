// Offline runner for supabase/tests/legal_call_rule_test.sql (20261230100000_us_legal_call_rule.sql): shim + all
// migrations in PGlite, the test, a second run of the migration (idempotent), then mutation self-tests (each breaks one
// rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/legal_call_rule_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const MIGRATION = "20261230100000_us_legal_call_rule.sql";
const test = read("tests/legal_call_rule_test.sql");
const PASS = "LEGAL_CALL_RULE_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const patch = (fn: string, schema: string, from: string, to: string) =>
  `update pg_catalog.pg_proc set prosrc = replace(prosrc, $q$${from}$q$, $q$${to}$q$) where proname = '${fn}' and pronamespace = '${schema}'::regnamespace and position($q$${from}$q$ in prosrc) > 0;`;

let failed = 0;
const check = (ok: boolean, label: string) => { if (!ok) failed++; console.log((ok ? "✅ " : "❌ ") + label); };
const db = await fresh();
const msg = await run(db);
check(msg.startsWith(PASS), msg);
const left = (await db.query<{ n: number }>("select count(*)::int n from public.clients")).rows[0].n;
check(left === 0, "test left no rows behind" + (left ? ": " + left : ""));

const src = async () => (await db.query<{ proname: string; prosrc: string }>(
  "select proname, prosrc from pg_catalog.pg_proc where proname in ('onboarding_patch', 'onboarding_patch_before_meeting_type', 'onboarding_patch_general_keys', 'admin_set_call_rules') order by proname")).rows;
const before = JSON.stringify(await src());
let again = "";
try { await db.exec(offline(read("migrations/" + MIGRATION))); } catch (e) { again = String(e); }
check(!again && JSON.stringify(await src()) === before && (await src()).length === 4, "the migration is idempotent" + (again ? ": " + again : ""));
check((await run(db)).startsWith(PASS), "the test passes again after the second run");
const rows = await src();
const body = (name: string) => rows.find((r) => r.proname === name)?.prosrc ?? "";
check(/'fair_housing', 'lending', 'insurance', 'tax_financial'\)/.test(body("onboarding_patch_general_keys")) && !/legal/.test(body("onboarding_patch_general_keys")),
  "the owner's rule list is the earlier body, unchanged (four rules, no 'legal')");
check(/private\.onboarding_patch_general_keys\(/.test(body("onboarding_patch_before_meeting_type")) && !/fair_housing|niche|location_mode/.test(body("onboarding_patch_before_meeting_type")),
  "the wrapper copies no rule");

const MUTATIONS: Array<[string, string]> = [
  ["the owner can add the legal rule", patch("onboarding_patch_before_meeting_type", "private", "or not coalesce(jsonb_typeof(cfg #> '{guard,rules}') = 'array' and (cfg #> '{guard,rules}') ? 'legal', false) then", "then")],
  ["the owner's save fails on a legal account", patch("onboarding_patch_before_meeting_type", "private", "where e.x <> '\"legal\"'::jsonb), '[]'::jsonb));", "), '[]'::jsonb));")],
  ["legal twice is accepted", patch("onboarding_patch_before_meeting_type", "private", "x where x = '\"legal\"'::jsonb) <> 1", "x where x = '\"legal\"'::jsonb) < 1")],
  ["the admin cannot set the legal rule", patch("admin_set_call_rules", "public", "'tax_financial', 'legal')", "'tax_financial')")],
  ["anyone can call the admin function", patch("admin_set_call_rules", "public", "or not private.is_admin() then", "then")],
  ["the admin's removal is undone by the next save", patch("admin_set_call_rules", "public", "update public.onboarding_items o set data", "update public.onboarding_items o set updated_at = o.updated_at, data = o.data --")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  const hit = (await m.query<{ n: number }>(sql.replace(/^update /, "with u as (update ").replace(/;$/, " returning 1) select count(*)::int n from u"))).rows[0].n;
  const out = await run(m);
  if (hit !== 1) { failed++; console.log(`❌ mutation "${name}" could not be applied`); continue; }
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}

console.log(failed ? `\n${failed} FAILED` : "\nLEGAL CALL RULE OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
