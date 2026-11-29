// Offline runner for supabase/tests/apple_calendar_test.sql (20261202100000_us_apple_calendar_enum.sql +
// 20261202100100_us_apple_calendar.sql): shim + all migrations in PGlite (the two Apple migrations applied TWICE: the rename
// must happen once, or the wrapper would call itself), the test, then mutation self-tests (each breaks one rule; the test
// must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/apple_calendar_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const test = read("tests/apple_calendar_test.sql");
const PASS = "APPLE_CALENDAR_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  for (const m of migrations.filter((n) => n.includes("_us_apple_calendar"))) await db.exec(offline(read("migrations/" + m)));
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const patch = (schema: string, fn: string, from: string, to: string) =>
  `do $m$ declare n int; begin update pg_catalog.pg_proc set prosrc = replace(prosrc, $q$${from}$q$, $q$${to}$q$)
     where proname = '${fn}' and pronamespace = '${schema}'::regnamespace and position($q$${from}$q$ in prosrc) > 0;
   get diagnostics n = row_count; if n <> 1 then raise exception 'mutation matched % functions', n; end if; end $m$;`;

let failed = 0;
const db = await fresh();
const msg = await run(db);
const okMain = msg.startsWith(PASS);
console.log((okMain ? "✅ " : "❌ ") + msg);
if (!okMain) failed++;
const left = (await db.query<{ n: number }>("select count(*)::int n from public.clients")).rows[0].n;
left === 0 ? console.log("✅ test left no rows behind") : (failed++, console.log("❌ rows left behind: " + left));
const enumOk = (await db.query<{ v: string }>("select unnest(enum_range(null::public.cred_provider))::text v")).rows.map((r) => r.v);
enumOk.includes("apple") && enumOk.includes("google") ? console.log("✅ cred_provider: " + enumOk.join(", ")) : (failed++, console.log("❌ cred_provider: " + enumOk));

const MUTATIONS: Array<[string, string]> = [
  ["apple not accepted by the calendar step", patch("private", "onboarding_patch_base", "d ->> 'provider' = 'apple'", "d ->> 'provider' = 'apple-off'")],
  ["apple wins over messages only", patch("private", "onboarding_patch_base", "and coalesce(d ->> 'booking_mode', '') <> 'messages_only'", "")],
  ["apple does not switch booking on", patch("private", "onboarding_patch_base", "'{booking,enabled}', 'true'::jsonb", "'{booking,enabled}', 'false'::jsonb")],
  // two layers protect the delete (no execute grant for client roles + the role check inside): the grant alone is caught
  // by the privilege check, and with both layers gone a signed-in client really deletes the row
  ["clients may execute the delete", "grant execute on function public.runtime_delete_credential(uuid, text) to authenticated;"],
  ["any role may delete a credential", "grant execute on function public.runtime_delete_credential(uuid, text) to authenticated, anon; revoke all on function public.runtime_delete_credential(uuid, text) from public; "
    + patch("public", "runtime_delete_credential", "if private.api_role() not in ('service_role', '') then", "if false then")
    + " create or replace function pg_catalog.has_function_privilege(name, text, text) returns boolean language sql as $f$ select false $f$;"],
  ["delete removes nothing", patch("public", "runtime_delete_credential", "where c.tenant_id = p_tenant_id and c.provider::text = p_provider", "where false")],
  ["delete removes every provider of the tenant", patch("public", "runtime_delete_credential", "and c.provider::text = p_provider", "")],
  ["calendar step done without a credential", `create or replace function private.is_client_call() returns boolean language sql stable as $f$ select false $f$;`],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nAPPLE CALENDAR OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
