// POST (service-role key only; called every minute by pg_cron via pg_net, see private.install_email_jobs()):
//   {"task":"email"}          (default) claim due outbox rows -> render -> Resend; one quote-draft task per run
//   {"task":"storage_purge"}  delete files queued in private.storage_purge_queue (A1 retention) via the Storage API
//   {"task":"provision","job_id"}  the database's kick when a receptionist-number job is queued (private.provisioning_jobs_kick,
//                             2026-12-01): POST <RUNTIME_URL>/jobs/provision with RUNTIME_ADMIN_TOKEN, so the number is bought
//                             seconds after the subscription starts. The runtime's cron tick stays the fallback; the runtime
//                             claims the job atomically, so a kick and a tick never buy two numbers. Env: RUNTIME_URL,
//                             RUNTIME_ADMIN_TOKEN (the same secrets as calendar-connect / calendar-apple / forwarding).
// Env (Edge runtime): SUPABASE_URL + the server key (_shared/keys.ts: SUPABASE_SECRET_KEYS / SB_SERVICE_KEY / legacy
// SUPABASE_SERVICE_ROLE_KEY), RESEND_API_KEY (function secret). The caller (pg_net, Vault ailab_us_service_role_key) must
// present one of our server keys as Bearer (or apikey), so a named secret key in Vault and the "default" one both work.
import { BRAND } from "../_shared/config.ts";
import { type EmailDb, runDispatch, runStoragePurge } from "../_shared/email/dispatch.ts";
import type { EmailBrand } from "../_shared/email/layout.ts";
import { type Mailer, ResendMailer } from "../_shared/email/mailer.ts";
import { RestEmailDb, safeEqual } from "../_shared/email/rest_db.ts";
import { serverKey, serverKeys, supabaseUrl } from "../_shared/keys.ts";

export interface Deps {
  db: () => EmailDb;
  mailer: () => Mailer | null;
  supabaseUrl: () => string;
  serviceKey: () => string;
  /** every key a trusted caller may present (default: just serviceKey) */
  serviceKeys?: () => string[];
  brand?: EmailBrand;
  now?: () => Date;
  fetchFn?: typeof fetch;
  /** task "provision": the runtime's base URL and admin token (empty = not configured: 503, the cron tick buys the number) */
  runtimeUrl?: () => string;
  runtimeToken?: () => string;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** One provisioning job now: the runtime runs it only if it is still due (TWILIO_PROVISION_LIVE, dry run and the job claim
 *  stay the runtime's business). Only the job id travels; the answer is the runtime's one-word result, nothing else. */
export async function kickProvisioning(jobId: string, runtimeUrl: string, runtimeToken: string, fetchFn: typeof fetch = fetch):
  Promise<{ status: number; body: Record<string, unknown> }> {
  if (!UUID.test(jobId)) return { status: 400, body: { error: "bad_job_id" } };
  if (!runtimeUrl || !runtimeToken) return { status: 503, body: { error: "runtime_not_configured" } };
  try {
    const r = await fetchFn(`${runtimeUrl.replace(/\/$/, "")}/jobs/provision`, {
      method: "POST", headers: { Authorization: `Bearer ${runtimeToken}`, "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: jobId }), signal: AbortSignal.timeout(60_000) });
    const out = await r.json().catch(() => null) as Record<string, unknown> | null;
    const result = out && typeof out.result === "string" ? out.result.slice(0, 40) : null;
    return { status: r.ok ? 200 : 502, body: { result, runtime_status: r.status } };
  } catch {
    return { status: 502, body: { error: "runtime_unreachable" } };
  }
}

const reply = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });

export function makeHandler(deps: Deps) {
  return async (req: Request): Promise<Response> => {
    if (req.method !== "POST") return reply({ error: "method_not_allowed" }, 405);
    const tok = (req.headers.get("authorization") ?? "").replace(/^Bearer\s+/i, "").trim() || (req.headers.get("apikey") ?? "").trim();
    const accepted = (deps.serviceKeys?.() ?? [deps.serviceKey()]).filter(Boolean);
    if (!tok || !accepted.some((k) => safeEqual(tok, k))) return reply({ error: "forbidden" }, 403);
    let body: Record<string, unknown> = {};
    try {
      const v = JSON.parse((await req.text()) || "{}");
      if (v && typeof v === "object" && !Array.isArray(v)) body = v as Record<string, unknown>;
    } catch { /* default */ }
    const task = String(body.task ?? "email");
    try {
      if (task === "provision") {
        const k = await kickProvisioning(String(body.job_id ?? ""), deps.runtimeUrl?.() ?? "", deps.runtimeToken?.() ?? "", deps.fetchFn);
        return reply(k.body, k.status);
      }
      const common = { db: deps.db(), supabaseUrl: deps.supabaseUrl(), serviceKey: deps.serviceKey(), fetchFn: deps.fetchFn };
      if (task === "storage_purge") return reply(await runStoragePurge(common));
      if (task !== "email") return reply({ error: "bad_task" }, 400);
      return reply(await runDispatch({ ...common, mailer: deps.mailer(), brand: deps.brand ?? (BRAND as EmailBrand), now: deps.now }));
    } catch (e) {
      console.error("events_dispatch_error", e instanceof Error ? e.message.slice(0, 200) : "unknown"); // no payloads, no PII
      return reply({ error: "server_error" }, 500);
    }
  };
}

if (import.meta.main) {
  Deno.serve(makeHandler({
    db: () => RestEmailDb.fromEnv(),
    mailer: () => ResendMailer.fromEnv(),
    supabaseUrl: () => supabaseUrl(),
    serviceKey: () => serverKey(),
    serviceKeys: () => serverKeys(),
    runtimeUrl: () => Deno.env.get("RUNTIME_URL") ?? "",
    runtimeToken: () => Deno.env.get("RUNTIME_ADMIN_TOKEN") ?? "",
  }));
}
