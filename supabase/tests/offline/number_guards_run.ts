// Offline runner for supabase/tests/number_guards_test.sql (20261204100400_us_provisioning_kick.sql): shim + pg_net / Vault
// stand-ins (net._calls records every request) + all migrations in PGlite, the test, then mutation self-tests (each breaks one
// rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/number_guards_run.ts      exit 0 = pass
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
const test = read("tests/number_guards_test.sql");
const PASS = "NUMBER_GUARDS_TESTS_PASSED";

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
  ["no guard on the claim", "drop trigger if exists provisioning_jobs_gate on public.provisioning_jobs;"],
  ["no daily limit", patch("number_guard_reasons", "if n >= cap then out := out || 'daily_cap'::text; end if;", "")],
  ["the limit counts every day", patch("number_guard_reasons", "and j.purchase_started_at >= (date_trunc('day', p_now at time zone 'utc') at time zone 'utc')", "and j.purchase_started_at is not null")],
  ["no hold on a failed payment", patch("number_guard_reasons", "out := out || 'payment_failed'::text;", "null;")],
  ["the switch ignored", patch("number_guard_reasons", "coalesce(st.number_hold_on_payment_failure, true) and", "")],
  ["a payment after the failure ignored", patch("number_guard_reasons", "(sub.first_paid_at is null or sub.last_payment_failed_at > sub.first_paid_at)", "true")],
  ["no admin e-mail", patch("provisioning_jobs_gate", "perform private.enqueue_email_safe('admin_provisioning_alert',", "perform private.enqueue_email_safe('admin_provisioning_x',")],
  ["approval ignored", patch("provisioning_jobs_gate", "if new.approved_at is null then", "if true then")],
  ["a waiting job revived by a later event", patch("provisioning_jobs_gate", "new.status := old.status; new.last_error := old.last_error;", "new.last_error := old.last_error;")],
  ["a retry is checked again", patch("provisioning_jobs_gate", "or new.purchase_started_at is not null then return new; end if;", "then return new; end if;")],
  ["anyone may approve", patch("admin_approve_number", "if (select auth.uid()) is null or not private.is_admin() then", "if false then", "public")],
  ["no early release", patch("number_release_window", "reason := 'payment_failed';", "return next; return;")],
  ["early release despite calls", patch("number_release_window", "and not exists (select 1 from public.calls c join public.tenants t on t.id = c.tenant_id where t.client_id = sub.client_id)", "")],
  ["early release for a paying customer", patch("number_release_window", "sub.first_paid_at is null and sub.last_payment_failed_at is not null", "sub.last_payment_failed_at is not null")],
  ["early release switch ignored", patch("number_release_window", "coalesce(st.early_release_enabled, true) and", "")],
  ["no notice day", patch("number_release_sync", "rel := greatest(w.ended_at + make_interval(days => days), p_now + interval '1 day');", "rel := w.ended_at + make_interval(days => days);")],
  ["a call does not cancel at once", "drop trigger if exists calls_cancel_early_release on public.calls;"],
  ["the customer view says \"restart your plan\" for an early release", patch("client_billing", "and r.status = 'scheduled' and r.reason <> 'payment_failed'", "and r.status = 'scheduled'", "public")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nNUMBER GUARDS OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
