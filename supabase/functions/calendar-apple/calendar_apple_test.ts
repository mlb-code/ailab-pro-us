// Offline tests for calendar-apple: Supabase Auth, PostgREST (RLS stand-in) and the runtime are mocked fetches.
import { makeHandler, publicAnswer, type Env } from "./index.ts";
import { assert, eq } from "../_shared/test_util.ts";

const T = "11111111-2222-4333-8444-555555555555";
const PW = "abcd-efgh-ijkl-mnop", ID = "dana.owner@icloud.com";
const env: Env = { supabaseUrl: "https://proj.supabase.co", anonKey: "anon", runtimeUrl: "https://rt.example", runtimeToken: "rt-secret", appleOn: true };
type Call = { url: string; init?: RequestInit };
const CONNECTED = { ok: true, connected: true, account: "d…@icloud.com", calendar: { id: "c1", name: "Home" },
  calendars: [{ id: "c1", name: "Home" }, { id: "c2", name: "Work" }], connected_at: "2026-11-29T10:00:00+00:00" };

function fakeFetch(opts: { user?: boolean; owns?: boolean; runtime?: number | "down"; answer?: unknown } = {}) {
  const calls: Call[] = [];
  const fn = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input); calls.push({ url, init });
    if (url.endsWith("/auth/v1/user")) return new Response(opts.user === false ? "{}" : '{"id":"u1"}', { status: opts.user === false ? 401 : 200 });
    if (url.includes("/rest/v1/tenants")) return new Response(JSON.stringify(opts.owns === false ? [] : [{ id: T }]), { status: 200 });
    if (url.includes("/calendar/apple/")) {
      if (opts.runtime === "down") throw new TypeError("connect refused");
      const st = typeof opts.runtime === "number" ? opts.runtime : 200;
      return new Response(JSON.stringify(opts.answer ?? CONNECTED), { status: st });
    }
    return new Response("nope", { status: 404 });
  }) as typeof fetch;
  return { fn, calls };
}
const req = (body: unknown, jwt = "user-jwt") => new Request("https://fn/calendar-apple", {
  method: "POST", headers: jwt ? { Authorization: `Bearer ${jwt}`, "Content-Type": "application/json" } : {}, body: JSON.stringify(body),
});
async function call(body: unknown, opts = {}, jwt?: string) {
  const ff = fakeFetch(opts);
  const logs: string[] = [];
  const orig = { log: console.log, error: console.error, warn: console.warn, info: console.info };
  console.log = console.error = console.warn = console.info = (...a: unknown[]) => { logs.push(a.map(String).join(" ")); };
  try {
    const res = await makeHandler({ env: () => env, fetch: ff.fn })(req(body, jwt));
    return { status: res.status, body: await res.json(), calls: ff.calls, logs: logs.join("\n") };
  } finally { Object.assign(console, orig); }
}
const runtimeCall = (calls: Call[]) => calls.find((c) => c.url.includes("/calendar/apple/"));

Deno.test("calendar-apple: the owner connects; the sign-in goes only to the runtime, with the shared secret", async () => {
  const r = await call({ tenant_id: T, action: "connect", apple_id: ID, app_password: PW, extra: "dropped" });
  eq(r.status, 200); eq(r.body, CONNECTED);
  const rt = runtimeCall(r.calls)!;
  eq(rt.url, "https://rt.example/calendar/apple/connect");
  eq((rt.init!.headers as Record<string, string>).Authorization, "Bearer rt-secret");
  eq(JSON.parse(String(rt.init!.body)), { tenant_id: T, apple_id: ID, app_password: PW });
  const pg = r.calls.find((c) => c.url.includes("/rest/v1/tenants"))!;
  eq((pg.init!.headers as Record<string, string>).Authorization, "Bearer user-jwt", "ownership read as the caller (RLS)");
  for (const c of r.calls.filter((c) => c.url.includes("supabase"))) {
    const sent = c.url + JSON.stringify(c.init ?? {});
    assert(!sent.includes(PW) && !sent.includes(ID) && !sent.includes("rt-secret"), "nothing typed, and no secret, goes to Supabase");
  }
  assert(!JSON.stringify(r.body).includes(PW) && !JSON.stringify(r.body).includes(ID), "the answer never repeats the sign-in");
  eq(r.logs, "", "nothing is logged");
});
Deno.test("calendar-apple: each action forwards only the fields it needs", async () => {
  for (const [action, extra, sent] of [
    ["status", { apple_id: ID, app_password: PW, calendar_id: "c2" }, { tenant_id: T }],
    ["test", { app_password: PW }, { tenant_id: T }],
    ["disconnect", { app_password: PW }, { tenant_id: T }],
    ["calendar", { calendar_id: "c2", app_password: PW }, { tenant_id: T, calendar_id: "c2" }],
    ["connect", { apple_id: ID, app_password: PW, calendar_id: "c2" }, { tenant_id: T, apple_id: ID, app_password: PW, calendar_id: "c2" }],
  ] as const) {
    const r = await call({ tenant_id: T, action, ...extra });
    eq(r.status, 200, action);
    eq(new URL(runtimeCall(r.calls)!.url).pathname, `/calendar/apple/${action}`);
    eq(JSON.parse(String(runtimeCall(r.calls)!.init!.body)), sent, action);
  }
});
Deno.test("calendar-apple: not the owner -> 403, no / bad session -> 401; the runtime is never called", async () => {
  const body = { tenant_id: T, action: "connect", apple_id: ID, app_password: PW };
  const a = await call(body, { owns: false });
  eq(a.status, 403); eq(a.body.error, "not_your_tenant"); assert(!runtimeCall(a.calls));
  eq((await call(body, {}, "")).status, 401);
  const b = await call(body, { user: false });
  eq(b.status, 401); assert(!b.calls.some((c) => c.url.includes("/rest/v1/")) && !runtimeCall(b.calls));
});
Deno.test("calendar-apple: input validation", async () => {
  eq((await call({ tenant_id: "x", action: "status" })).body.error, "bad_tenant_id");
  eq((await call({ tenant_id: T, action: "steal" })).body.error, "unknown_action");
  eq((await call({ tenant_id: T })).body.error, "unknown_action");
  const big = await call({ tenant_id: T, action: "connect", app_password: "x".repeat(4000) });
  eq(big.status, 413); assert(!runtimeCall(big.calls));
});
Deno.test("calendar-apple: a refused sign-in comes back as a code, never as text from the runtime", async () => {
  for (const code of ["auth_failed", "bad_password_format", "bad_apple_id", "no_calendars", "unknown_calendar", "apple_unreachable", "too_many_attempts", "not_connected"]) {
    const r = await call({ tenant_id: T, action: "connect", apple_id: ID, app_password: PW }, { answer: { ok: false, error: code } });
    eq(r.status, 200); eq(r.body, { ok: false, error: code });
  }
  const odd = await call({ tenant_id: T, action: "connect", apple_id: ID, app_password: PW }, { answer: { ok: false, error: `wrong password ${PW}` } });
  eq(odd.body, { ok: false, error: "runtime_error" });
});
Deno.test("calendar-apple: the answer is filtered (no password, no full address, no URL, whatever the runtime says)", () => {
  const leaky = { ok: true, connected: true, account: ID, app_password: PW, apple_id: ID, calendar: { id: "c1", name: "Home", url: "https://p1-caldav.icloud.com/1/calendars/home/" },
    calendars: [{ id: "c1", name: "Home", url: "https://x" }, "junk", { id: 5, name: "bad" }], calendar_url: "https://x", events_next_7_days: 3, connected_at: "2026-11-29T10:00:00+00:00" };
  eq(publicAnswer(leaky), { ok: true, connected: true, calendar: { id: "c1", name: "Home" }, calendars: [{ id: "c1", name: "Home" }], connected_at: "2026-11-29T10:00:00+00:00", events_next_7_days: 3 });
  eq(publicAnswer({ ok: true, connected: false }), { ok: true, connected: false });
  eq(publicAnswer({ ok: true, connected: true, account: "d…@icloud.com" }).account, "d…@icloud.com");
  eq(publicAnswer({}), { ok: false, error: "runtime_error" });
});
Deno.test("calendar-apple: runtime not configured / down / bad answer", async () => {
  const body = { tenant_id: T, action: "test" };
  const a = await call(body, { runtime: 503 });
  eq(a.status, 503); assert(/not configured/.test(a.body.error));
  eq((await call(body, { runtime: "down" })).status, 503);
  eq((await call(body, { runtime: 500 })).status, 502);
  eq((await call(body, { runtime: 404 })).status, 404);
  eq((await call(body, { answer: [1] })).status, 502);
  const ff = fakeFetch();
  const res = await makeHandler({ env: () => ({ ...env, runtimeToken: "" }), fetch: ff.fn })(req(body));
  eq(res.status, 503); assert(!runtimeCall(ff.calls));
});
Deno.test("calendar-apple: GET refused", async () => {
  const res = await makeHandler({ env: () => env, fetch: fakeFetch().fn })(new Request("https://fn/x", { method: "GET" }));
  eq(res.status, 405);
});

Deno.test("calendar-apple: kill switch off (brand.json apple_calendar.enabled false) -> 404 not_available, nothing read or forwarded", async () => {
  for (const appleOn of [false, undefined]) {
    for (const action of ["connect", "test", "calendar", "disconnect", "status"]) {
      const ff = fakeFetch();
      const res = await makeHandler({ env: () => ({ ...env, appleOn }), fetch: ff.fn })(req({ tenant_id: T, action, apple_id: ID, app_password: PW }));
      eq(res.status, 404);
      eq(await res.json(), { error: "not_available" });
      eq(ff.calls.length, 0, "no call to Auth, PostgREST or the runtime");
    }
  }
});
