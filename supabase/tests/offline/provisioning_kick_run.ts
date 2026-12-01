// Offline runner for supabase/tests/provisioning_kick_test.sql (20261204100400_us_provisioning_kick.sql): shim + pg_net / Vault
// stand-ins (net._calls records every request) + all migrations in PGlite, the test, then mutation self-tests (each breaks one
// rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/provisioning_kick_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const NET_VAULT_SHIM = `
create schema if not exists vault;
create table if not exists vault.decrypted_secrets (name text primary key, decrypted_secret text);
create schema if not exists net;
create table if not exists net._calls (id bigint generated always as identity primary key, url text, body jsonb, headers jsonb, timeout_ms int);
create or replace function net.http_post(url text, body jsonb default '{}'::jsonb, params jsonb default '{}'::jsonb,
  headers jsonb default '{}'::jsonb, timeout_milliseconds int default 5000) returns bigint language sql as $$
  insert into net._calls (url, body, headers, timeout_ms) values (url, body, headers, timeout_milliseconds) returning id $$;`;
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const test = read("tests/provisioning_kick_test.sql");
const PASS = "PROVISIONING_KICK_TESTS_PASSED";

async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  await db.exec(NET_VAULT_SHIM);
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}
const patch = (fn: string, from: string, to: string, schema = "private") =>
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
  ["no kick at all", "drop trigger if exists provisioning_jobs_kick on public.provisioning_jobs;"],
  ["a kick on every write of a pending job", patch("provisioning_jobs_kick", "and (tg_op = 'INSERT' or old.status is distinct from 'pending')", "")],
  ["a kick during the runtime's own backoff", patch("provisioning_jobs_kick", "and (new.next_attempt_at is null or new.next_attempt_at <= now())", "")],
  ["the go-live check kicked too", patch("provisioning_jobs_kick", "if new.kind = 'number' and", "if")],
  ["a held job kicked", patch("provisioning_jobs_kick", "new.status = 'pending'", "new.status in ('pending', 'held')")],
  ["a kick error fails the sign-up", patch("kick_provisioning", "exception when others then", "exception when division_by_zero then")],
  ["the job id is not sent", patch("kick_provisioning", "'job_id', p_job", "'job', p_job")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nPROVISIONING KICK OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
