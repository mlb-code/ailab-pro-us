// POST {action, item_id} — signed-in client (or admin) -> the call-forwarding step's two server actions.
//   action "check"    start the automatic check call: our system calls the business number from our probe number and
//                     watches whether the call comes back to the customer's own number (runtime/app/forwarding_probe.py).
//                     -> {mode: "auto", from, ring_seconds, silent_ring}   the call is ringing; the portal polls the item
//                        {mode: "manual"}                                   no call was placed (no probe number yet, dry
//                                                                           mode, runtime unreachable): the portal shows
//                                                                           the manual test (call it from another phone)
//                        {mode: "limited"} | {mode: "blocked"}              rate limit in the runtime | a number we do not dial
//   action "lookup"   which phone company the business number belongs to (Twilio Lookup, Line Type Intelligence, through
//                     the runtime; cached on the checklist item; off unless config/forwarding.json lookup.enabled).
//                     -> {found, carrier, label, line_type, options: [{key, label}]}   options = the short list to ask with
// How a request travels:
//   1. who is calling: Supabase Auth /auth/v1/user with the caller's JWT;
//   2. ownership + the rate limit + whether the number may be dialled at all (only the account's own verified business
//      number): the database decides, AS THE CALLER (RPC forwarding_check_begin; RLS on the item); dial = false -> "blocked";
//   3. the runtime is called with RUNTIME_ADMIN_TOKEN and only {tenant_id, probe_id, mode, business_phone}: it reads the
//      number to dial from the tenant row itself, never from the browser, and dials only if it still equals the
//      business_phone the database checked (the owner may change the number in between).
// Nothing is stored here. Env: SUPABASE_URL + the public key (_shared/keys.ts), RUNTIME_URL, RUNTIME_ADMIN_TOKEN.
import { bearer, errorReply, json, readJson } from "../_shared/http.ts";
import { QuoteError } from "../_shared/quote_engine.ts";
import { publicKey, supabaseUrl } from "../_shared/keys.ts";
import carriers from "../_shared/carriers.json" with { type: "json" };
import settings from "../_shared/forwarding.json" with { type: "json" };
import { carrierFromLookup, carrierOf, shortList } from "../_shared/forwarding_steps.mjs";

export type Env = { supabaseUrl: string; anonKey: string; runtimeUrl: string; runtimeToken: string; lookupOn?: boolean };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
/** database refusals the portal has a sentence for; anything else is "check_failed" */
const DB_CODES = ["check_too_soon", "check_limit", "own_number", "no_business_number", "no_forwarding_number", "not_your_item", "not_signed_in"];
const LINE_TYPES = ["mobile", "landline", "fixedVoip", "nonFixedVoip", "tollFree", "voicemail", "pager", "unknown"];

export function envFromDeno(): Env {
  const g = (k: string) => Deno.env.get(k) ?? "";
  return { supabaseUrl: supabaseUrl(), anonKey: publicKey(), runtimeUrl: g("RUNTIME_URL"), runtimeToken: g("RUNTIME_ADMIN_TOKEN"),
    lookupOn: (settings as { lookup?: { enabled?: boolean } }).lookup?.enabled === true };
}

/** What the portal needs to ask "Looks like you're with X. Right?" or to show the short list. */
export function lookupAnswer(lineType: string, carrierName: string) {
  const lt = LINE_TYPES.includes(lineType) ? lineType : "unknown";
  const key = carrierFromLookup(carriers, carrierName, lt);
  return { found: !!key, carrier: (key || null) as string | null, label: (key ? carrierOf(carriers, key).label : null) as string | null, line_type: lt,
    options: shortList(carriers, key, lt) as Array<{ key: string; label: string }> };
}

export function makeHandler(deps: { env: () => Env; fetch?: typeof fetch; now?: () => Date }) {
  const f = deps.fetch ?? fetch;
  return async (req: Request): Promise<Response> => {
    if (req.method === "OPTIONS") return json(req, {});
    try {
      if (req.method !== "POST") throw new QuoteError("method_not_allowed", 405);
      const env = deps.env();
      const jwt = bearer(req);
      if (!jwt) throw new QuoteError("not_signed_in", 401);
      const b = await readJson(req, 1024);
      const item = String(b.item_id ?? ""), action = String(b.action ?? "");
      if (!UUID.test(item)) throw new QuoteError("bad_item_id");
      if (action !== "check" && action !== "lookup") throw new QuoteError("unknown_action");
      if (!env.supabaseUrl || !env.anonKey) throw new QuoteError("server_not_configured", 503);
      const base = env.supabaseUrl.replace(/\/$/, "");
      const auth = { apikey: env.anonKey, Authorization: `Bearer ${jwt}` };
      const u = await f(`${base}/auth/v1/user`, { headers: auth });
      if (!u.ok) throw new QuoteError("not_signed_in", 401);
      const rpc = (name: string, body: unknown) => f(`${base}/rest/v1/rpc/${name}`, {
        method: "POST", headers: { ...auth, "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) });
      const runtime = async (path: string, body: unknown): Promise<Record<string, unknown> | null> => {
        if (!env.runtimeUrl || !env.runtimeToken) return null;
        try {
          const r = await f(`${env.runtimeUrl.replace(/\/$/, "")}${path}`, {
            method: "POST", headers: { Authorization: `Bearer ${env.runtimeToken}`, "Content-Type": "application/json" }, body: JSON.stringify(body),
            signal: AbortSignal.timeout(12_000) });
          if (!r.ok) return null;
          const out = await r.json().catch(() => null);
          return out && typeof out === "object" && !Array.isArray(out) ? out as Record<string, unknown> : null;
        } catch { return null; }
      };

      if (action === "check") {
        const r = await rpc("forwarding_check_begin", { p_item: item });
        const begun = await r.json().catch(() => null) as Record<string, unknown> | null;
        if (!r.ok) {
          const code = String(begun?.message ?? "");
          const known = DB_CODES.includes(code) ? code : "check_failed";
          throw new QuoteError(known, known === "check_too_soon" || known === "check_limit" ? 429 : known === "not_your_item" ? 403 : 400);
        }
        if (!begun || !UUID.test(String(begun.tenant_id)) || !UUID.test(String(begun.probe_id))) throw new QuoteError("check_failed", 502);
        const base_ = { number: String(begun.number ?? ""), business_phone: String(begun.business_phone ?? ""), started_at: String(begun.started_at ?? ""),
          window_minutes: 30 };
        // not the account's own verified business number (20261206100000_us_forwarding_verified_number.sql): nothing is
        // dialled, the owner gets the manual test ("We can't call this number automatically")
        if (begun.dial === false) return json(req, { ...base_, mode: "blocked" });
        // the number the database checked goes along: the runtime dials nothing unless the tenant's number is still that one
        const out = await runtime("/forwarding/probe", { tenant_id: begun.tenant_id, probe_id: begun.probe_id, mode: begun.mode === "all" ? "all" : "missed",
          business_phone: String(begun.business_phone ?? "") });
        const mode = out && ["auto", "manual", "limited", "blocked"].includes(String(out.mode)) ? String(out.mode) : "manual";
        if (mode !== "auto" || out?.placed === false) return json(req, { ...base_, mode: mode === "auto" ? "failed" : mode });
        return json(req, { ...base_, mode: "auto", from: String(out!.from ?? "").slice(0, 20), ring_seconds: Number(out!.ring_seconds) || 40,
          silent_ring: out!.silent_ring === true });
      }

      // lookup: the item as the caller (RLS), the cached answer first
      const it = await f(`${base}/rest/v1/onboarding_items?select=id,key,client_id,data&id=eq.${item}`, { headers: { ...auth, Accept: "application/json" } });
      const rows = it.ok ? await it.json().catch(() => null) : null;
      if (!Array.isArray(rows) || rows.length !== 1 || rows[0].key !== "forward_calls") throw new QuoteError("not_your_item", 403);
      const saved = rows[0].data?.lookup;
      if (saved && typeof saved.line_type === "string") return json(req, { ...lookupAnswer(saved.line_type, String(saved.carrier_name ?? "")), source: "saved" });
      if (env.lookupOn !== true) return json(req, { ...lookupAnswer("unknown", ""), source: "off" });
      const t = await f(`${base}/rest/v1/tenants?select=id&client_id=eq.${rows[0].client_id}&order=created_at&limit=1`, { headers: { ...auth, Accept: "application/json" } });
      const tenants = t.ok ? await t.json().catch(() => null) : null;
      if (!Array.isArray(tenants) || tenants.length !== 1) return json(req, { ...lookupAnswer("unknown", ""), source: "no_tenant" });
      const out = await runtime("/forwarding/lookup", { tenant_id: tenants[0].id });
      if (!out || out.found !== true) return json(req, { ...lookupAnswer("unknown", ""), source: "none" });
      const lineType = String(out.line_type ?? ""), name = String(out.carrier_name ?? "").slice(0, 120);
      // remembered on the item (an owner-writable key), so the paid lookup runs once per account
      await rpc("update_onboarding_item", { p_id: item, p_status: null, p_data: { lookup: { line_type: lineType, carrier_name: name,
        at: (deps.now ? deps.now() : new Date()).toISOString() } } }).catch(() => null);
      return json(req, { ...lookupAnswer(lineType, name), source: "lookup" });
    } catch (e) {
      return errorReply(req, e);
    }
  };
}

if (import.meta.main) Deno.serve(makeHandler({ env: envFromDeno }));
