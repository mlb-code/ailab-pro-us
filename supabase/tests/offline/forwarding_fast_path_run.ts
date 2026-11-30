// Offline runner for supabase/tests/forwarding_fast_path_test.sql (20261204100100_us_forwarding_fast_path.sql,
// 20261204100200_us_forwarding_daily_cap.sql, 20261204100300_us_forwarding_failed_check.sql):
// shim + all migrations in PGlite, the test, then mutation self-tests (each breaks one rule; the test must fail).
//   deno run -A --node-modules-dir=none supabase/tests/offline/forwarding_fast_path_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const test = read("tests/forwarding_fast_path_test.sql");
const PASS = "FORWARDING_FAST_PATH_TESTS_PASSED";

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
  ["a client may mark the step done", patch("onboarding_forwarding_guard", "raise exception 'forwarding_not_verified' using errcode = 'P0001';", "null;", "private")],
  ["a client may write the proof keys", patch("forwarding_server_keys", "'verified', ", "", "private")],
  ["green without proof", patch("forwarding_state", "when d ->> 'verified' in ('probe', 'forwarded_from', 'own_number') then 'connected'", "when true then 'connected'", "private")],
  ["a lost connection still shown as connected", patch("forwarding_state", "or (d ->> 'lost_at') is not null", "", "private")],
  ["no gap between checks", patch("forwarding_check_begin", "raise exception 'check_too_soon' using errcode = 'P0001';", "null;")],
  ["no cap per hour", patch("forwarding_check_begin", "raise exception 'check_limit' using errcode = 'P0001';", "null;")],
  ["a check call for an own-number account", patch("forwarding_check_begin", "or it.data ->> 'mode' = 'own_number' then raise exception 'own_number'", "then raise exception 'own_number'")],
  ["an old check's result is accepted", patch("runtime_forwarding_result", "or it.data #>> '{probe,id}' is distinct from p_probe then return false;", "then return false;")],
  ["two results for one check", patch("runtime_forwarding_result", "if pr ->> 'status' = 'done' then return false; end if;", "")],
  ["a failed check keeps the green state", patch("runtime_forwarding_result", "then jsonb_build_object('lost_at', now()) else '{}'::jsonb end);", "then '{}'::jsonb else '{}'::jsonb end);")],
  ["a dry run counts as a failed check", patch("runtime_forwarding_result", "if p_outcome in ('answered_elsewhere', 'no_answer', 'busy') then", "if p_outcome <> 'forwarded' then")],
  ["'it is set' without trying a check", patch("forwarding_mark_set", "raise exception 'check_first' using errcode = 'P0001';", "null;")],
  ["the owner's word shown as proof", patch("forwarding_mark_set", "'verified', 'owner_said'", "'verified', 'probe'")],
  ["no admin mail for an unconfirmed step", patch("forwarding_unverified_alert", "perform private.enqueue_email_safe(", "perform private.enqueue_email_safe('x' || ", "private")],
  ["a forwarded call outside a test is ignored", patch("calls_forwarding_test", "if fwd is not null and fwd = main then", "if fwd is not null and fwd = main and it.data ->> 'test_started_at' is not null then", "private")],
  ["steps mail without a daily cap", patch("forwarding_send_steps", "if n >= 5 then raise exception 'email_limit' using errcode = 'P0001'; end if;", "")],
  ["steps mail to any text", patch("forwarding_send_steps", "raise exception 'bad_email' using errcode = 'P0001';", "null;")],
  ["a second automatic reminder", patch("enqueue_forwarding_reminders", "and (o.data ->> 'reminder_queued_at') is null", "", "private") + " delete from private.email_outbox where false; " +
    patch("enqueue_forwarding_reminders", "'forwarding_reminder:' || r.id,", "'forwarding_reminder:' || r.id || ':' || p_now::text,", "private")],
  ["reminder for a setup that has not begun", patch("enqueue_forwarding_reminders", "and (o.data ? 'carrier' or", "and (true or", "private")],
  ["reminder ignores the delay", patch("enqueue_forwarding_reminders", "< p_now - make_interval(hours => greatest(s.forwarding_reminder_delay_hours, 1))", "< p_now + interval '1 day'", "private")],
  ["reminder goes out to a connected account", patch("email_context", "if o.template = 'forwarding_reminder' and (st <> 'not_connected'", "if o.template = 'forwarding_reminder' and (false", "private")],
  ["quiet notice ignores the account's rhythm", patch("enqueue_forwarding_quiet", "ceil(4 * 30.0 / r.n30)::int", "0", "private")],
  ["quiet notice for an own-number account", patch("enqueue_forwarding_quiet", "and coalesce(o.data ->> 'mode', '') <> 'own_number'", "", "private") + patch("forwarding_state", "p_status is distinct from 'done'", "p_status is distinct from 'done'", "private")],
  ["silent re-check of a missed-calls account", patch("runtime_forwarding_due", "and o.data ->> 'mode' = 'all'", "")],
  ["no mail after a failed silent re-check", patch("runtime_forwarding_result", "perform private.enqueue_email_safe('forwarding_quiet',", "perform private.enqueue_email_safe('forwarding_x',")],
  ["the account owner's mail goes to the signed-in owner", patch("email_context", "too := coalesce(nullif(btrim(o.payload ->> 'to_email'), ''), ", "too := coalesce(", "private")],
  ["a failed check leaves the step done (go-live on a failed check)", patch("runtime_forwarding_result", "then 'todo'::public.onboarding_status end,", "then null::public.onboarding_status end,")],
  ["the daily cap back at 25", "update private.settings set forwarding_probe_max_per_day = 25 where id = 1;"],
  ["no check_failed mail once the step is back to to do", patch("email_context", "if o.template = 'forwarding_quiet' and (it.data ->> 'mode' = 'own_number'", "if o.template = 'forwarding_quiet' and (it.status <> 'done' or it.data ->> 'mode' = 'own_number'", "private")],
  ["the admin read loses the state", patch("admin_subscriptions_extra", "'state', private.forwarding_state(o.status::text, o.data),", "'state', 'connected',")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
}
console.log(failed ? `\n${failed} FAILED` : "\nFORWARDING FAST PATH OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
