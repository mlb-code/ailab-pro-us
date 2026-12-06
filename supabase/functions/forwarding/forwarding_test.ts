// Offline tests for the forwarding function: Supabase Auth, PostgREST (the caller's own rights) and the runtime are mocked fetches.
import { lookupAnswer, makeHandler, type Env } from "./index.ts";
import { assert, eq } from "../_shared/test_util.ts";

const ITEM = "11111111-2222-4333-8444-555555555555", TENANT = "aaaaaaaa-2222-4333-8444-555555555555", PROBE = "bbbbbbbb-2222-4333-8444-555555555555";
const env: Env = { supabaseUrl: "https://proj.supabase.co", anonKey: "anon", runtimeUrl: "https://rt.example", runtimeToken: "rt-secret", lookupOn: true };
type Call = { url: string; init?: RequestInit };
type Opts = { user?: boolean; begin?: { status: number; body: unknown }; runtime?: unknown | "down" | number; item?: unknown; env?: Partial<Env> };
const BEGUN = { probe_id: PROBE, tenant_id: TENANT, business_phone: "+17135550100", number: "+17135550142", mode: "missed", started_at: "2026-12-01T15:00:00Z" };

function fakeFetch(o: Opts) {
  const calls: Call[] = [];
  const fn = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input); calls.push({ url, init });
    if (url.endsWith("/auth/v1/user")) return new Response(o.user === false ? "{}" : '{"id":"u1"}', { status: o.user === false ? 401 : 200 });
    if (url.endsWith("/rpc/forwarding_check_begin")) return new Response(JSON.stringify(o.begin?.body ?? BEGUN), { status: o.begin?.status ?? 200 });
    if (url.endsWith("/rpc/update_onboarding_item")) return new Response("{}", { status: 200 });
    if (url.includes("/rest/v1/onboarding_items")) return new Response(JSON.stringify(o.item === undefined ? [{ id: ITEM, key: "forward_calls", client_id: "c1", data: {} }] : o.item), { status: 200 });
    if (url.includes("/rest/v1/tenants")) return new Response(JSON.stringify([{ id: TENANT }]), { status: 200 });
    if (url.startsWith("https://rt.example/")) {
      if (o.runtime === "down") throw new TypeError("connect refused");
      if (typeof o.runtime === "number") return new Response("{}", { status: o.runtime });
      return new Response(JSON.stringify(o.runtime ?? { mode: "auto", placed: true, from: "+12025550143", ring_seconds: 40, silent_ring: false }), { status: 200 });
    }
    return new Response("nope", { status: 404 });
  }) as typeof fetch;
  return { fn, calls };
}
async function call(body: unknown, o: Opts = {}, jwt = "user-jwt") {
  const ff = fakeFetch(o);
  const res = await makeHandler({ env: () => ({ ...env, ...(o.env ?? {}) }), fetch: ff.fn, now: () => new Date("2026-12-01T15:00:00Z") })(
    new Request("https://fn/forwarding", { method: "POST", headers: jwt ? { Authorization: `Bearer ${jwt}`, "Content-Type": "application/json" } : {}, body: JSON.stringify(body) }));
  return { status: res.status, body: await res.json(), calls: ff.calls };
}
const rt = (calls: Call[]) => calls.find((c) => c.url.startsWith("https://rt.example/"));

Deno.test("forwarding check: the database decides as the caller, then the runtime gets only tenant, probe and mode", async () => {
  const r = await call({ action: "check", item_id: ITEM, business_phone: "+19005551234" });
  eq(r.status, 200);
  eq(r.body, { number: "+17135550142", business_phone: "+17135550100", started_at: "2026-12-01T15:00:00Z", window_minutes: 30, mode: "auto",
    from: "+12025550143", ring_seconds: 40, silent_ring: false });
  const begin = r.calls.find((c) => c.url.endsWith("/rpc/forwarding_check_begin"))!;
  eq((begin.init!.headers as Record<string, string>).Authorization, "Bearer user-jwt", "the rate limit and ownership run as the caller");
  eq(JSON.parse(String(begin.init!.body)), { p_item: ITEM });
  eq(rt(r.calls)!.url, "https://rt.example/forwarding/probe");
  eq((rt(r.calls)!.init!.headers as Record<string, string>).Authorization, "Bearer rt-secret");
  eq(JSON.parse(String(rt(r.calls)!.init!.body)), { tenant_id: TENANT, probe_id: PROBE, mode: "missed", business_phone: "+17135550100" },
    "the number to dial never comes from the browser; the database's checked number goes along (the runtime compares it)");
  for (const c of r.calls.filter((c) => c.url.includes("supabase"))) assert(!(c.url + JSON.stringify(c.init ?? {})).includes("rt-secret"));
});
Deno.test("forwarding check: no probe number, runtime down or not configured -> the manual test, never an error", async () => {
  for (const o of [{ runtime: { mode: "manual" } }, { runtime: "down" as const }, { runtime: 503 }, { env: { runtimeUrl: "" } }, { runtime: { mode: "weird" } }]) {
    const r = await call({ action: "check", item_id: ITEM }, o);
    eq(r.status, 200); eq(r.body.mode, "manual"); eq(r.body.number, "+17135550142"); assert(!("from" in r.body));
  }
  eq((await call({ action: "check", item_id: ITEM }, { runtime: { mode: "limited" } })).body.mode, "limited");
  eq((await call({ action: "check", item_id: ITEM }, { runtime: { mode: "blocked" } })).body.mode, "blocked");
  eq((await call({ action: "check", item_id: ITEM }, { runtime: { mode: "auto", placed: false } })).body.mode, "failed");
});
Deno.test("forwarding check: a number the database has not verified is never dialled -> the manual test", async () => {
  const r = await call({ action: "check", item_id: ITEM }, { begin: { status: 200, body: { ...BEGUN, business_phone: "+12125550199", dial: false } } });
  eq(r.status, 200);
  eq(r.body, { number: "+17135550142", business_phone: "+12125550199", started_at: "2026-12-01T15:00:00Z", window_minutes: 30, mode: "blocked" });
  assert(!rt(r.calls), "the runtime is not asked to place a call");
  const ok = await call({ action: "check", item_id: ITEM }, { begin: { status: 200, body: { ...BEGUN, dial: true } } });
  eq(ok.body.mode, "auto"); assert(rt(ok.calls));
});
Deno.test("forwarding check: the database's refusals reach the portal as codes; the runtime is not called", async () => {
  for (const [code, status] of [["check_too_soon", 429], ["check_limit", 429], ["own_number", 400], ["no_business_number", 400], ["no_forwarding_number", 400], ["not_your_item", 403]] as const) {
    const r = await call({ action: "check", item_id: ITEM }, { begin: { status: 400, body: { code: "P0001", message: code } } });
    eq(r.status, status, code); eq(r.body.error, code); assert(!rt(r.calls));
  }
  const odd = await call({ action: "check", item_id: ITEM }, { begin: { status: 500, body: { message: "relation does not exist" } } });
  eq(odd.body.error, "check_failed"); assert(!rt(odd.calls));
});
Deno.test("forwarding: sign-in and input checks", async () => {
  eq((await call({ action: "check", item_id: ITEM }, {}, "")).status, 401);
  const b = await call({ action: "check", item_id: ITEM }, { user: false });
  eq(b.status, 401); assert(!b.calls.some((c) => c.url.includes("/rest/v1/")));
  eq((await call({ action: "check", item_id: "x" })).body.error, "bad_item_id");
  eq((await call({ action: "dial", item_id: ITEM })).body.error, "unknown_action");
});
Deno.test("forwarding lookup: a clear mobile answer, saved on the item so it is paid for once", async () => {
  const r = await call({ action: "lookup", item_id: ITEM }, { runtime: { ok: true, found: true, line_type: "mobile", carrier_name: "Verizon Wireless" } });
  eq(r.status, 200); eq(r.body.found, true); eq(r.body.carrier, "verizon"); eq(r.body.label, "Verizon"); eq(r.body.source, "lookup");
  assert(r.body.options.some((x: { key: string }) => x.key === "xfinity_mobile") && r.body.options.length <= 5, "the short list of the same network");
  eq(JSON.parse(String(rt(r.calls)!.init!.body)), { tenant_id: TENANT });
  const save = r.calls.find((c) => c.url.endsWith("/rpc/update_onboarding_item"))!;
  eq(JSON.parse(String(save.init!.body)), { p_id: ITEM, p_status: null, p_data: { lookup: { line_type: "mobile", carrier_name: "Verizon Wireless", at: "2026-12-01T15:00:00.000Z" } } });
});
Deno.test("forwarding lookup: a saved answer or the flag off never calls the runtime", async () => {
  const saved = await call({ action: "lookup", item_id: ITEM }, { item: [{ id: ITEM, key: "forward_calls", client_id: "c1", data: { lookup: { line_type: "mobile", carrier_name: "T-Mobile USA, Inc." } } }] });
  eq(saved.body.carrier, "tmobile"); eq(saved.body.source, "saved"); assert(!rt(saved.calls));
  const off = await call({ action: "lookup", item_id: ITEM }, { env: { lookupOn: false } });
  eq(off.body.found, false); eq(off.body.source, "off"); assert(!rt(off.calls));
  assert(off.body.options.length >= 4 && off.body.options.length <= 5, "the short list to ask with");
  const notMine = await call({ action: "lookup", item_id: ITEM }, { item: [] });
  eq(notMine.status, 403);
});
Deno.test("forwarding lookup: unsure answers fall back to a short list, never to a guess", async () => {
  eq(lookupAnswer("mobile", "Some Regional Wireless").found, false);
  eq(lookupAnswer("mobile", "").found, false);
  eq(lookupAnswer("tollFree", "Verizon").found, false, "a toll-free number is not a line with forwarding codes");
  const voip = lookupAnswer("nonFixedVoip", "Bandwidth");
  assert(voip.options.some((x) => x.key === "ringcentral"), "a virtual number asks which phone system");
  const land = lookupAnswer("landline", "Comcast");
  eq(land.carrier, "comcast"); assert(land.options.some((x) => x.key === "spectrum_business"));
  eq(lookupAnswer("mobile", "Comcast").carrier, "xfinity_mobile", "the same company's mobile brand for a mobile line");
  eq(lookupAnswer("mobile", "AT&T Wireless").carrier, "att");
  const none = await call({ action: "lookup", item_id: ITEM }, { runtime: { ok: true, found: false, source: "error" } });
  eq(none.body.found, false); eq(none.body.source, "none");
});
