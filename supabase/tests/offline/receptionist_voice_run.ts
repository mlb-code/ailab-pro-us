// Offline runner for supabase/tests/receptionist_voice_test.sql (20261231100000_us_receptionist_voice.sql): shim + all
// migrations in PGlite, the test, a second run of the migration (idempotent), then mutation self-tests (each breaks one
// rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/receptionist_voice_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const MIGRATION = "20261231100000_us_receptionist_voice.sql";
const test = read("tests/receptionist_voice_test.sql");
const PASS = "RECEPTIONIST_VOICE_TESTS_PASSED";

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
  "select proname, prosrc from pg_catalog.pg_proc where proname in ('receptionist_voices', 'set_receptionist_voice', 'update_tenant_settings') order by proname")).rows;
const before = JSON.stringify(await src());
let again = "";
try { await db.exec(offline(read("migrations/" + MIGRATION))); } catch (e) { again = String(e); }
check(!again && JSON.stringify(await src()) === before && (await src()).length === 3, "the migration is idempotent" + (again ? ": " + again : ""));
check((await run(db)).startsWith(PASS), "the test passes again after the second run");
check(!/voice_key|receptionist_voices/.test((await src()).find((r) => r.proname === "update_tenant_settings")?.prosrc ?? "x"), "tenant settings are untouched");

const MUTATIONS: Array<[string, string]> = [
  ["any voice is accepted", patch("set_receptionist_voice", "public", "if p_voice is null or not (p_voice = any (private.receptionist_voices())) then", "if false then")],
  ["another user's tenant", patch("set_receptionist_voice", "public", "if not (private.owns_tenant(p_tenant_id) or private.is_admin()) then", "if false then")],
  ["the key is not written", patch("set_receptionist_voice", "public", "jsonb_build_object('voice_key', p_voice))", "'{}'::jsonb)")],
  ["the save is not logged", patch("set_receptionist_voice", "public", "'settings_updated', jsonb_build_object('fields', jsonb_build_array('voice')), true);", "'x', '{}'::jsonb, true);")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  const hit = (await m.query<{ n: number }>(sql.replace(/^update /, "with u as (update ").replace(/;$/, " returning 1) select count(*)::int n from u"))).rows[0].n;
  const out = await run(m);
  if (hit !== 1) { failed++; console.log(`❌ mutation "${name}" could not be applied`); continue; }
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}

console.log(failed ? `\n${failed} FAILED` : "\nRECEPTIONIST VOICE OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
