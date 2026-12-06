// Offline runner for supabase/tests/forwarding_verified_number_test.sql (20261206100000_us_forwarding_verified_number.sql):
// shim + all migrations in PGlite, the test, then mutation self-tests (each breaks one rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/forwarding_verified_number_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const test = read("tests/forwarding_verified_number_test.sql");
const PASS = "FORWARDING_VERIFIED_NUMBER_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const patch = (fn: string, from: string, to: string, schema = "public") =>
  `do $m$ begin if (select position($q$${from}$q$ in prosrc) from pg_catalog.pg_proc where proname = '${fn}' and pronamespace = '${schema}'::regnamespace) = 0 then raise exception 'mutation text not found in ${fn}'; end if; end $m$;
   update pg_catalog.pg_proc set prosrc = replace(prosrc, $q$${from}$q$, $q$${to}$q$) where proname = '${fn}' and pronamespace = '${schema}'::regnamespace;`;

let failed = 0;
const db = await fresh();
const msg = await run(db);
const okMain = msg.startsWith(PASS);
console.log((okMain ? "✅ " : "❌ ") + msg);
if (!okMain) failed++;
const left = (await db.query<{ n: number }>("select count(*)::int n from public.clients")).rows[0].n;
left === 0 ? console.log("✅ test left no rows behind") : (failed++, console.log("❌ rows left behind: " + left));

const MUTATIONS: Array<[string, string]> = [
  ["any number is dialled", patch("forwarding_check_begin", "dial := private.is_admin() or private.forwarding_dial_allowed(it.client_id, t.id, biz);", "dial := true;")],
  ["an admin check is blocked", patch("forwarding_check_begin", "dial := private.is_admin() or ", "dial := ")],
  ["silent re-checks of any number", patch("runtime_forwarding_due", "and private.forwarding_dial_allowed(o.client_id, t.id, x.biz)", "")],
  ["unverified rows filtered after the LIMIT (they stall the queue)", patch("runtime_forwarding_due", "and private.forwarding_dial_allowed(o.client_id, t.id, x.biz)", "") +
    patch("runtime_forwarding_due", "    biz := r.biz;", "    biz := r.biz;\n    continue when not private.forwarding_dial_allowed(r.client_id, r.tenant_id, biz);")],
  ["a forwarded call is not proof", patch("forwarding_dial_allowed", "or exists (select 1 from public.calls c", "and exists (select 1 from public.calls c", "private")],
  ["any subscription number counts", patch("forwarding_dial_allowed", "s.client_id = p_client and s.business_phone = p_biz", "s.business_phone is not null", "private")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nFORWARDING VERIFIED NUMBER OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
