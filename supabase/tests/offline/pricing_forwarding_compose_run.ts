// Offline proof that the pricing and the call-forwarding migrations compose (PGlite): supabase/tests/pricing_forwarding_compose_test.sql.
//   20261204100000_us_pricing_2026_12.sql        number_release_sync, billing_sync, billing_mock_checkout redefined
//   20261204100100_us_forwarding_fast_path.sql   guard trigger on the checklist, email_templates / email_context wrapped
// The forwarding migration must come right after the pricing one. Every migration is applied in order, then the two are
// applied once more in the same order (idempotent: the wrappers rename once), then the test; then mutation self-tests.
//   deno run -A --node-modules-dir=none supabase/tests/offline/pricing_forwarding_compose_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const PRICING = "20261204100000_us_pricing_2026_12.sql", FORWARDING = "20261204100100_us_forwarding_fast_path.sql";
const test = read("tests/pricing_forwarding_compose_test.sql");
const PASS = "PRICING_FORWARDING_COMPOSE_PASSED";

let failed = 0;
const check = (ok: boolean, label: string) => { if (!ok) failed++; console.log((ok ? "✅ " : "❌ ") + label); };
const ip = migrations.indexOf(PRICING), iff = migrations.indexOf(FORWARDING);
check(ip >= 0 && iff === ip + 1, `the forwarding migration follows the pricing one (${PRICING} -> ${FORWARDING})`);
const recent = migrations.filter((m) => m >= "20261204");   // older shared timestamps are already applied in production
check(new Set(recent.map((m) => m.slice(0, 14))).size === recent.length, `no two migrations from 2026-12-04 on share a timestamp (${recent.join(", ")})`);

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  await db.exec(offline(read("migrations/" + PRICING)));
  await db.exec(offline(read("migrations/" + FORWARDING)));
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const fn = (schema: string, name: string, body: string) =>
  `update pg_catalog.pg_proc set prosrc = ${body} where proname = '${name}' and pronamespace = '${schema}'::regnamespace;`;

const db = await fresh();
const msg = await run(db);
check(msg.startsWith(PASS), msg);
const before = (await db.query<{ n: number }>("select count(*)::int n from pg_proc where proname like 'email_context%'")).rows[0].n;
check(before === 2, `one wrapper level after a second run: email_context + email_context_before_forwarding (${before})`);

const MUTATIONS: Array<[string, string]> = [
  ["the reminder ignores an ended service when queued",
    fn("private", "enqueue_forwarding_reminders", "replace(prosrc, $q$and coalesce(t.config #>> '{plan,service}', 'full') = 'full'$q$, '')")],
  ["the reminder ignores an ended service when sent",
    fn("private", "email_context", "replace(prosrc, $q$coalesce(t.config #>> '{plan,service}', 'full') <> 'full'$q$, 'false')")],
  ["the pricing hold replaced by the old 30 days", fn("private", "number_hold_days", "replace(prosrc, 'sub.first_paid_at is null and sub.current_period_start is null', 'false')")],
  ["the wrapper drops the earlier templates", fn("private", "email_context", "replace(prosrc, 'return private.email_context_before_forwarding(p_id);', $q$return '{\"skip\": \"lost\"}'::jsonb;$q$)")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nPRICING + FORWARDING COMPOSE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
