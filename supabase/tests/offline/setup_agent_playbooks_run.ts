// Offline runner for supabase/tests/setup_agent_playbooks_test.sql (20261201100300_us_setup_agent_playbooks.sql) in PGlite:
//   1. every migration BEFORE this one, then a conversation that already exists (as in production), then this migration:
//      the existing row reads playbook 'legacy' (today's behaviour), a new row starts null; nothing else in the row changed
//   2. this migration a SECOND time (idempotency), then the test
//   3. mutation self-tests (each breaks one rule; the test must fail)
//   deno run -A --node-modules-dir=none supabase/tests/offline/setup_agent_playbooks_run.ts      exit 0 = pass
import { PGlite } from "npm:@electric-sql/pglite@0.5.8";

const root = new URL("../../", import.meta.url);
const read = (rel: string) => Deno.readTextFileSync(new URL(rel, root));
const offline = (sql: string) => sql.replace(/^\s*create extension if not exists (pg_cron|pg_net)\b[^;]*;/gim, "-- [offline] $1 skipped");
const MIGRATION = "20261201100300_us_setup_agent_playbooks.sql";
const migrations = [...Deno.readDirSync(new URL("migrations/", root))].map((e) => e.name).filter((n) => n.endsWith(".sql")).sort();
const before = migrations.filter((m) => m < MIGRATION), after = migrations.filter((m) => m >= MIGRATION);
const test = read("tests/setup_agent_playbooks_test.sql");
const PASS = "SETUP_AGENT_PLAYBOOKS_TESTS_PASSED";
const patch = (schema: string, fn: string, from: string, to: string) =>
  `do $p$ begin
     if not exists (select 1 from pg_catalog.pg_proc where proname = '${fn}' and pronamespace = '${schema}'::regnamespace
                     and strpos(prosrc, $q$${from}$q$) > 0) then raise exception 'mutation target not found in ${schema}.${fn}'; end if;
   end $p$;
   update pg_catalog.pg_proc set prosrc = replace(prosrc, $q$${from}$q$, $q$${to}$q$) where proname = '${fn}' and pronamespace = '${schema}'::regnamespace;`;

let failed = 0;
const ok = (m: string) => console.log("✅ " + m);
const bad = (m: string) => { failed++; console.log("❌ " + m); };
async function fresh(): Promise<PGlite> {
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of migrations) await db.exec(offline(read("migrations/" + m)));
  return db;
}
async function run(db: PGlite): Promise<string> {
  try { await db.exec(test); return "did not raise"; } catch (e) { return e instanceof Error ? e.message : String(e); }
}

// ---- 1. additive: an existing conversation keeps today's behaviour
{
  const db = new PGlite();
  await db.exec(read("tests/offline/supabase_shim.sql"));
  for (const m of before) await db.exec(offline(read("migrations/" + m)));
  const uid = crypto.randomUUID();
  await db.exec(`insert into auth.users (id, email) values ('${uid}', 'old@example.com');
    update public.profiles set company = 'Lopez Plumbing', phone = '(713) 555-0100' where id = '${uid}';
    update private.settings set billing_mock_enabled = true where id = 1;
    set role authenticated; select set_config('request.jwt.claims', '{"sub": "${uid}", "role": "authenticated"}', false);
    select public.billing_mock_checkout('FR_PRO', 14); reset role; select set_config('request.jwt.claims', '', false);
    set role service_role; select set_config('request.jwt.claims', '{"role": "service_role"}', false);
    select public.setup_agent_open('${uid}'); reset role; select set_config('request.jwt.claims', '', false);
    update public.setup_conversations set state = '{"notes": {"hours": "mon-fri"}}', turns = 7, cost_usd = 0.05;`);
  const row0 = (await db.query<{ j: string }>("select (to_jsonb(c) - 'last_activity_at')::text j from public.setup_conversations c")).rows[0].j;
  for (const m of after) await db.exec(offline(read("migrations/" + m)));
  const row1 = (await db.query<{ j: string; p: string | null; s: string | null; x: string | null }>(
    "select (to_jsonb(c) - 'last_activity_at' - 'playbook' - 'playbook_source' - 'excluded_audience')::text j, playbook p, playbook_source s, excluded_audience x from public.setup_conversations c")).rows[0];
  (row1.p === "legacy" && row1.s === "legacy" && row1.x === null) ? ok("an existing conversation reads playbook 'legacy' (today's behaviour)") : bad(`existing row: ${JSON.stringify(row1)}`);
  row1.j === row0 ? ok("every other column of the existing row is unchanged") : bad(`existing row changed:\n  before ${row0}\n  after  ${row1.j}`);
  const uid2 = crypto.randomUUID();
  await db.exec(`insert into auth.users (id, email) values ('${uid2}', 'new@example.com');
    update public.profiles set company = 'Studio Nine', phone = '(713) 555-0102' where id = '${uid2}';
    set role authenticated; select set_config('request.jwt.claims', '{"sub": "${uid2}", "role": "authenticated"}', false);
    select public.billing_mock_checkout('FR_PRO', 14); reset role; select set_config('request.jwt.claims', '', false);
    set role service_role; select set_config('request.jwt.claims', '{"role": "service_role"}', false);
    select public.setup_agent_open('${uid2}'); reset role; select set_config('request.jwt.claims', '', false);`);
  const fresh2 = (await db.query<{ p: string | null; s: string | null }>(`select playbook p, playbook_source s from public.setup_conversations where user_id = '${uid2}'`)).rows[0];
  (fresh2.p === null && fresh2.s === null) ? ok("a new conversation starts with no playbook (chosen in the chat)") : bad(`new row: ${JSON.stringify(fresh2)}`);
  const fns = (await db.query<{ n: number }>(`select count(*)::int n from pg_catalog.pg_proc where proname = 'onboarding_patch'`)).rows[0].n;
  fns >= 1 ? ok("private.onboarding_patch untouched (not redefined here)") : bad("onboarding_patch missing");
  await db.close();
}
if (read("migrations/" + MIGRATION).match(/function\s+private\.onboarding_patch\b|function\s+public\.setup_agent_(open|begin_turn|finish_turn|decide|alert)\b/i)) {
  bad("the migration redefines an existing function");
} else ok("the migration defines no existing function (additive)");

// ---- 2. idempotent + the test
{
  const db = await fresh();
  try { await db.exec(offline(read("migrations/" + MIGRATION))); ok("second application of the migration is a no-op"); }
  catch (e) { bad("second application failed: " + (e instanceof Error ? e.message : e)); }
  const msg = await run(db);
  msg.startsWith(PASS) ? ok(msg) : bad(msg);
  const left = (await db.query<{ n: number }>("select count(*)::int n from public.setup_conversations")).rows[0].n;
  left === 0 ? ok("test left no rows behind") : bad("rows left behind: " + left);
  await db.close();
}

// ---- 3. mutations
const MUTATIONS: Array<[string, string]> = [
  ["RPC granted to clients", "grant execute on function public.setup_agent_set_playbook(uuid, uuid, text, text, text) to authenticated;"],
  ["no lock check", patch("public", "setup_agent_set_playbook", "cv := private.setup_agent_held(p_conversation, p_lock);",
    "select * into cv from public.setup_conversations c where c.id = p_conversation;")],
  ["chosen twice", patch("public", "setup_agent_set_playbook", "or (p_source <> 'correction' and cv.playbook is not null)", "")],
  ["corrected twice", patch("public", "setup_agent_set_playbook", "or cv.playbook_source = 'correction'", "")],
  ["exclusion not final", patch("public", "setup_agent_set_playbook", "cv.excluded_audience is not null or ", "")],
  ["no admin event", patch("public", "setup_agent_set_playbook", "'setup_agent_excluded',", "'setup_agent_other',")],
  ["no admin e-mail", patch("public", "setup_agent_set_playbook", "jsonb_build_object('step', 'setup_agent_excluded',", "jsonb_build_object('step', 'other',")],
];
for (const [name, sql] of MUTATIONS) {
  const m = await fresh();
  try { await m.exec(sql); } catch (e) { failed++; console.log(`❌ mutation "${name}" could not be applied: ${e}`); await m.close(); continue; }
  const out = await run(m);
  if (out.startsWith(PASS)) { failed++; console.log(`❌ mutation "${name}" NOT caught`); }
  else console.log(`✅ mutation "${name}" caught → ${out.slice(0, 110)}`);
  await m.close();
}
console.log(failed ? `\n${failed} FAILED` : "\nSETUP AGENT PLAYBOOKS OFFLINE CHECKS PASSED");
Deno.exit(failed ? 1 : 0);
