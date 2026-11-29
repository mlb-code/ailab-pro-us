// POST {tenant_id, action, ...} — signed-in client (or admin) -> Apple iCloud Calendar connection for their receptionist.
//   action "connect"     + apple_id, app_password, calendar_id?   test the sign-in with Apple, store it encrypted (runtime)
//   action "test"                                                 re-check the stored connection
//   action "calendar"    + calendar_id                            book into another calendar of the same account
//   action "disconnect"                                           delete the stored sign-in
//   action "status"                                               what is connected
// Apple has no OAuth for calendars: the owner types their Apple Account e-mail and an app-specific password into the
// portal form. This function is the only path they travel: browser -> here (TLS) -> runtime (TLS, shared secret).
//   1. who is calling: Supabase Auth /auth/v1/user with the caller's JWT;
//   2. ownership: the tenant is read through PostgREST AS THE CALLER, so RLS (own client or admin) decides;
//   3. the request is forwarded to <RUNTIME_URL>/calendar/apple/<action> with RUNTIME_ADMIN_TOKEN
//      (runtime/app/calendar/apple_routes.py), which encrypts and stores the sign-in (CRED_KEY) and talks to Apple.
// Nothing is stored here and NOTHING the owner typed is logged: no console output carries the body, and the answer holds
// only {ok, connected, account (masked, "a…@icloud.com"), calendar {id, name}, calendars [{id, name}], connected_at,
// events_next_7_days} or {ok: false, error: <code>}. Any other field the runtime might send is dropped.
// Env: SUPABASE_URL + the public key (_shared/keys.ts), RUNTIME_URL, RUNTIME_ADMIN_TOKEN (the same secrets as calendar-connect).
import { bearer, errorReply, json, readJson } from "../_shared/http.ts";
import { QuoteError } from "../_shared/quote_engine.ts";
import { publicKey, supabaseUrl } from "../_shared/keys.ts";
import { BRAND } from "../_shared/config.ts";

// Kill switch: brand.json apple_calendar.enabled (absent or anything but true = off). Off: every request is refused with
// 404 not_available before anything is read or forwarded, so the feature cannot be reached by a hand-made request.
export type Env = { supabaseUrl: string; anonKey: string; runtimeUrl: string; runtimeToken: string; appleOn?: boolean };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ACTIONS = ["connect", "test", "calendar", "disconnect", "status"];
/** What the runtime may answer with on a refused request; anything else becomes "runtime_error". */
const CODES = ["bad_apple_id", "bad_password_format", "auth_failed", "no_calendars", "unknown_calendar", "apple_unreachable",
  "too_many_attempts", "not_connected", "calendar_read_only"];
const str = (v: unknown, max: number) => (typeof v === "string" ? v : "").slice(0, max);

export function envFromDeno(): Env {
  const g = (k: string) => Deno.env.get(k) ?? "";
  return { supabaseUrl: supabaseUrl(), anonKey: publicKey(), runtimeUrl: g("RUNTIME_URL"), runtimeToken: g("RUNTIME_ADMIN_TOKEN"),
    appleOn: (BRAND as any).apple_calendar?.enabled === true };
}

type Cal = { id: string; name: string };
const cal = (v: unknown): Cal | null => {
  const o = v as Record<string, unknown> | null;
  return o && typeof o === "object" && typeof o.id === "string" && typeof o.name === "string" ? { id: o.id.slice(0, 64), name: o.name.slice(0, 120) } : null;
};
/** Only the fields the portal shows; a masked account must really be masked (never a full address). */
export function publicAnswer(out: Record<string, unknown>): Record<string, unknown> {
  if (out.ok !== true) return { ok: false, error: CODES.includes(String(out.error)) ? String(out.error) : "runtime_error" };
  const res: Record<string, unknown> = { ok: true, connected: out.connected === true };
  if (typeof out.account === "string" && /^.?…@[^@\s]{1,255}$/.test(out.account)) res.account = out.account;
  const chosen = cal(out.calendar);
  if (chosen) res.calendar = chosen;
  if (Array.isArray(out.calendars)) res.calendars = out.calendars.map(cal).filter((c): c is Cal => c !== null).slice(0, 50);
  if (typeof out.connected_at === "string") res.connected_at = out.connected_at.slice(0, 40);
  if (Number.isInteger(out.events_next_7_days)) res.events_next_7_days = out.events_next_7_days;
  return res;
}

export function makeHandler(deps: { env: () => Env; fetch?: typeof fetch }) {
  const f = deps.fetch ?? fetch;
  return async (req: Request): Promise<Response> => {
    if (req.method === "OPTIONS") return json(req, {});
    try {
      if (req.method !== "POST") throw new QuoteError("method_not_allowed", 405);
      const env = deps.env();
      if (env.appleOn !== true) throw new QuoteError("not_available", 404);
      const jwt = bearer(req);
      if (!jwt) throw new QuoteError("not_signed_in", 401);
      const b = await readJson(req, 2048);
      const tenant = String(b.tenant_id ?? ""), action = String(b.action ?? "");
      if (!UUID.test(tenant)) throw new QuoteError("bad_tenant_id");
      if (!ACTIONS.includes(action)) throw new QuoteError("unknown_action");
      if (!env.supabaseUrl || !env.anonKey) throw new QuoteError("server_not_configured", 503);
      const base = env.supabaseUrl.replace(/\/$/, "");
      const auth = { apikey: env.anonKey, Authorization: `Bearer ${jwt}` };
      const u = await f(`${base}/auth/v1/user`, { headers: auth });
      if (!u.ok) throw new QuoteError("not_signed_in", 401);
      const t = await f(`${base}/rest/v1/tenants?select=id&id=eq.${tenant}`, { headers: { ...auth, Accept: "application/json" } });
      if (!t.ok) throw new QuoteError("not_your_tenant", 403);
      const rows = await t.json();
      if (!Array.isArray(rows) || rows.length !== 1) throw new QuoteError("not_your_tenant", 403);
      if (!env.runtimeUrl || !env.runtimeToken) throw new QuoteError("apple calendar connection not configured", 503);
      // only the fields each action needs go on (the password only with "connect")
      const body: Record<string, string> = { tenant_id: tenant };
      if (action === "connect") { body.apple_id = str(b.apple_id, 320); body.app_password = str(b.app_password, 64); }
      if (action === "connect" || action === "calendar") { const c = str(b.calendar_id, 64); if (c) body.calendar_id = c; }
      let r: Response;
      try {
        r = await f(`${env.runtimeUrl.replace(/\/$/, "")}/calendar/apple/${action}`, {
          method: "POST", headers: { Authorization: `Bearer ${env.runtimeToken}`, "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
      } catch {
        throw new QuoteError("runtime_unreachable", 503);
      }
      if (r.status === 503) throw new QuoteError("apple calendar connection not configured", 503);
      if (r.status === 404) throw new QuoteError("unknown_tenant", 404);
      if (!r.ok) throw new QuoteError("runtime_error", 502);
      const out = await r.json().catch(() => null);
      if (!out || typeof out !== "object" || Array.isArray(out)) throw new QuoteError("runtime_error", 502);
      return json(req, publicAnswer(out as Record<string, unknown>));
    } catch (e) {
      return errorReply(req, e);
    }
  };
}

if (import.meta.main) Deno.serve(makeHandler({ env: envFromDeno }));
