// Offline runner for supabase/tests/pricing_2026_12_test.sql (20261204100000_us_pricing_2026_12.sql): shim + all migrations
// in PGlite (the pricing one twice: idempotent), the test, then mutation self-tests (each breaks one rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/pricing_2026_12_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const test = read("tests/pricing_2026_12_test.sql");
const PASS = "PRICING_2026_12_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  await db.exec(offline(read("migrations/20261204100000_us_pricing_2026_12.sql")));   // re-run: idempotent
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const fn = (name: string, body: string) =>
  `update pg_catalog.pg_proc set prosrc = ${body} where proname = '${name}' and pronamespace = 'private'::regnamespace;`;

let failed = 0;
const db = await fresh();
const msg = await run(db);
const okMain = msg.startsWith(PASS);
console.log((okMain ? "✅ " : "❌ ") + msg);
if (!okMain) failed++;
const left = (await db.query<{ n: number }>("select count(*)::int n from public.subscriptions")).rows[0].n;
left === 0 ? console.log("✅ test left no rows behind") : (failed++, console.log("❌ rows left behind: " + left));

const MUTATIONS: Array<[string, string]> = [
  ["the old three-plan order", fn("plan_rank", "$q$ select case p_code when 'FR_STARTER' then 1 when 'FR_PRO' then 2 when 'FR_BUSINESS' then 3 else 99 end $q$")],
  ["every number kept 30 days", fn("number_hold_days", "replace(prosrc, 'sub.first_paid_at is null and sub.current_period_start is null', 'false')")],
  ["a first payment ignored", fn("number_hold_days", "replace(prosrc, 'sub.first_paid_at is null and ', '')")],
  ["the hold days typed instead of read", fn("number_hold_days", "replace(prosrc, 'coalesce(st.number_release_unpaid_trial_days, 14)', '14')")],
  ["the reminder fixed at 3 days", fn("billing_sync", "replace(prosrc, 'make_interval(days => remind)', $q$interval '3 days'$q$)")],
  ["the mock trial still 14 days", `create or replace function public.billing_mock_checkout(p_plan_code text, p_trial_days int default 14,
     p_business_phone text default null) returns jsonb language plpgsql security definer set search_path = '' as $f$
     begin return private.upsert_subscription_core('mock', 'mock_' || replace(gen_random_uuid()::text, '-', ''), 'trialing', p_plan_code,
       (select auth.uid()), 'mock_cus', now() + make_interval(days => p_trial_days), null, null, false, true, null, null, now(), p_business_phone); end $f$;`],
  ["clients may run number_hold_days", "grant execute on function private.number_hold_days(public.subscriptions) to authenticated; grant usage on schema private to authenticated;"],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nPRICING 2026-12 OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
