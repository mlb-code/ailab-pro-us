// Offline runner for supabase/tests/number_on_demand_test.sql (20261204100700_us_number_on_demand.sql): shim + pg_net / Vault
// stand-ins (net._calls records every request) + all migrations in PGlite, the test, then mutation self-tests (each breaks one
// rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/number_on_demand_run.ts      exit 0 = pass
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
const test = read("tests/number_on_demand_test.sql");
const PASS = "NUMBER_ON_DEMAND_TESTS_PASSED";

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
  ["bought at sign-up", patch("provision_client", "when private.number_on_demand_for(cl.id) then 'deferred'", "when false then 'deferred'")],
  ["the kill switch ignored", patch("number_on_demand_for", "coalesce((select s.number_on_demand from private.settings s where s.id = 1), true)", "true")],
  ["a restart after a release waits", patch("number_on_demand_for", "and not exists (select 1 from public.number_releases r where r.client_id = p_client)", "")],
  ["forwarding done but it waits", patch("number_on_demand_for", "and o.key = 'forward_calls' and o.status = 'done'", "and false")],
  ["a deferred job can be claimed", "drop trigger if exists provisioning_jobs_deferred_guard on public.provisioning_jobs;"],
  ["a request is not idempotent", patch("request_number", "where x.id = j.id and x.status = 'deferred' returning * into j;", "where x.id = j.id returning * into j;")
    + patch("request_number", "if j.status = 'deferred' then", "if j.status in ('deferred', 'pending', 'running') then")],
  ["a request revives a held job", patch("request_number", "if j.status = 'deferred' then", "if j.status in ('deferred', 'held') then")
    + patch("request_number", "where x.id = j.id and x.status = 'deferred' returning * into j;", "where x.id = j.id and x.status in ('deferred', 'held') returning * into j;")],
  ["anyone's number", patch("request_my_number", "me := private.my_sub_client();",
    "select * into me from public.clients x where x.billing_mode = 'subscription' and x.user_id is distinct from (select auth.uid()) order by x.created_at limit 1;", "public")],
  ["anon may request", patch("request_my_number", "if (select auth.uid()) is null then raise exception 'not_signed_in' using errcode = '42501'; end if;", "", "public")],
  ["any source", patch("request_my_number", "or p_source not in ('portal', 'setup_chat')", "", "public")],
  ["a cancelled plan buys", patch("request_number", "if sub.status in ('trialing', 'active', 'past_due') then", "if true then")],
  ["deferred shown as taking longer", patch("number_job_view", "when p_status = 'deferred' then 'deferred'", "")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nNUMBER ON DEMAND OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
