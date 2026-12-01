// The call-forwarding steps module and its e-mails: one implementation for the portal, the setup chat and the mails
// (forwarding_steps.mjs over config/carriers.json). Offline.
import carriers from "./carriers.json" with { type: "json" };
import { BRAND } from "./config.ts";
import type { EmailBrand } from "./email/layout.ts";
import { type EmailCtx, TEMPLATES } from "./email/templates.ts";
import * as steps from "./forwarding_steps.mjs";
// deno-lint-ignore no-explicit-any
const { carrierFromLookup, carrierOf, emailParts, fmtPhone, offSentence, plan, shortList, statusLine, statusOf, telHref } = steps as any;
import { assert, eq } from "./test_util.ts";

const B = BRAND as EmailBrand;
const NUM = "+17135550142", BIZ = "+17135550100";
const MAIN = ["verizon", "att", "tmobile", "xfinity_mobile", "spectrum_mobile", "metro", "mint", "cricket"];
const BANNED = /\bconditional\b|\bproviders?\b|\bcarriers?\b|unconditional|\bCFU\b|\bCFNR/i;
const ctxFor = (carrier: string, mode = "missed", extra: Partial<NonNullable<EmailCtx["forwarding"]>> = {}): EmailCtx => ({
  to: "dani@example.com", profile: { full_name: "Dani Levin", company: "Cool Breeze HVAC", email: "dani@example.com" },
  client: { id: "c1", status: "testing", products: ["RCP"], monthly_cents: null, business_name: "Cool Breeze HVAC", go_live_at: null, next_bill_on: null, billing_mode: "subscription" },
  tenant_number: NUM, forwarding: { carrier, mode, business_phone: BIZ, state: "not_connected", ...extra } });
const render = (k: string, ctx: EmailCtx) => TEMPLATES[k].render(ctx, { brand: B, now: new Date("2026-12-01T15:00:00Z"),
  unsubUrl: TEMPLATES[k].transactional ? undefined : "https://ref.supabase.co/functions/v1/email-unsubscribe?u=" + "a".repeat(64) });

Deno.test("codes carry the customer's own number; a tel link keeps * and encodes #", () => {
  eq(plan(carriers, "verizon", "missed", NUM, "ios").code.dial, "*717135550142");
  eq(plan(carriers, "verizon", "all", NUM, "ios").code.dial, "*727135550142");
  eq(plan(carriers, "tmobile", "missed", NUM, "ios").code.dial, "**61*17135550142#");
  eq(plan(carriers, "tmobile", "missed", NUM, "ios").code.tel, "tel:**61*17135550142%23");
  eq(telHref("*717135550142"), "tel:*717135550142");
  eq(plan(carriers, "att_landline", "missed", NUM, "").code.dial, "*927135550142#");
  eq(fmtPhone(NUM), "(713) 555-0142");
  eq(offSentence(plan(carriers, "verizon", "missed", NUM, "")), "To turn it off later, dial *73.");
  eq(offSentence(plan(carriers, "mint", "missed", NUM, "")), "To turn it off later, dial ##61#, then ##67#, then ##62#.");
  eq(offSentence(plan(carriers, "other", "missed", NUM, "")), "To turn it off later: Dial *73. If nothing happens, dial ##004#.");
});
Deno.test("certainty follows the grade: official codes are stated, unpublished or unconfirmable ones are 'try this'", () => {
  // copy review 2026-12-01: T-Mobile, Mint and Spectrum Business were seen only in search snippets of their pages: "try this"
  for (const [k, sure] of [["verizon", true], ["xfinity_mobile", true], ["att_landline", true], ["tmobile", false], ["mint", false],
    ["spectrum_business", false], ["spectrum_mobile", false], ["att", false], ["cricket", false], ["metro", false], ["other", false]] as const) {
    eq(plan(carriers, k, "missed", NUM, "ios").certain, sure, k);
    const steps = emailParts(carriers, k, "missed", NUM, { check: "u", help: "u" }).steps.join(" ");
    assert(sure ? /Type this code exactly: /.test(steps) : /Try this code: /.test(steps), `${k}: wording`);
  }
});
Deno.test("'doesn't publish a code' only where the company publishes none; Cricket's every-call code is 'try this'", () => {
  eq(["att", "cricket", "metro"].map((k) => plan(carriers, k, "missed", NUM, "ios").silent), [true, true, true]);
  eq(["tmobile", "mint", "spectrum_business", "comcast"].map((k) => plan(carriers, k, "missed", NUM, "ios").silent), [false, false, false, false]);
  const cr = plan(carriers, "cricket", "all", NUM, "ios");
  eq([cr.code.dial, cr.certain], ["*21*7135550142#", false]);
  assert(/Try this code: /.test(emailParts(carriers, "cricket", "all", NUM, { check: "u", help: "u" }).steps.join(" ")), "cricket every call: try this");
  for (const k of ["googlevoice", "dialpad", "ooma"]) {
    const p = plan(carriers, k, "all", NUM, "ios");
    assert(p.kind === "none" && !/Only calls I miss/.test(p.why), `${k}: every call does not point to a missing option`);
  }
});
Deno.test("AT&T: the iPhone gets the code to try, Android gets AT&T's own menu, every call is the phone's own switch", () => {
  eq(plan(carriers, "att", "missed", NUM, "ios").kind, "code");
  const android = plan(carriers, "att", "missed", NUM, "android");
  eq(android.kind, "steps"); assert(android.steps.some((s: string) => s.includes("When unanswered") && s.includes("(713) 555-0142")));
  const all = plan(carriers, "att", "all", NUM, "ios");
  eq(all.kind, "steps"); assert(all.steps[0].includes("Settings") && all.steps.some((s: string) => s.includes("Forward To")));
});
Deno.test("a company that cannot send only missed calls says so and offers every call", () => {
  const fi = plan(carriers, "google_fi", "missed", NUM, "ios");
  eq(fi.kind, "none"); assert(fi.why.length > 10);
  const m = emailParts(carriers, "google_fi", "missed", NUM, { check: "u", help: "u" });
  eq(m.mode, "all"); assert(m.intro[1].startsWith("Google Fi can’t send only the calls you miss.")); eq(m.link.url, "https://fi.google.com/");
  const help = emailParts(carriers, "dialpad", "missed", NUM, { check: "u", help: "u" });
  eq(help.steps.length, 3); assert(help.steps[2].includes("Do it with me"));
});
Deno.test("Live Voicemail help only where it can matter: a mobile line, missed-calls mode", () => {
  eq(plan(carriers, "verizon", "missed", NUM, "ios").liveVoicemail, true);
  eq(plan(carriers, "verizon", "all", NUM, "ios").liveVoicemail, false);
  eq(plan(carriers, "att_landline", "missed", NUM, "").liveVoicemail, false);
  eq(plan(carriers, "ringcentral", "missed", NUM, "").liveVoicemail, false);
});
Deno.test("lookup names -> the company, short lists by network", () => {
  eq(carrierFromLookup(carriers, "Verizon Wireless", "mobile"), "verizon");
  eq(carrierFromLookup(carriers, "T-Mobile USA, Inc.", "mobile"), "tmobile");
  eq(carrierFromLookup(carriers, "New Cingular Wireless PCS, LLC", "mobile"), "att");
  eq(carrierFromLookup(carriers, "Nobody Telecom", "mobile"), "");
  eq(carrierFromLookup(carriers, "Verizon", "tollFree"), "");
  eq(shortList(carriers, "tmobile", "mobile").map((x: { key: string }) => x.key), ["tmobile", "metro", "mint", "google_fi", "us_mobile"]);
  assert(shortList(carriers, "", "mobile").length === 5 && !shortList(carriers, "", "mobile").some((x: { key: string }) => x.key === "other"));
  eq(carrierOf(carriers, "no-such-company").key, "other");
});
Deno.test("status: green only with proof, amber when the owner says so, red otherwise", () => {
  const it = (status: string, data: Record<string, unknown>) => ({ status, data });
  eq(statusOf(it("done", { verified: "probe" })), "connected");
  eq(statusOf(it("done", { verified: "forwarded_from" })), "connected");
  eq(statusOf(it("done", { verified: "own_number" })), "connected");
  eq(statusOf(it("done", { verified: "self_confirmed", unverified: true })), "unconfirmed");
  eq(statusOf(it("done", { verified: "owner_said" })), "unconfirmed");
  eq(statusOf(it("done", {})), "unconfirmed", "an old 'done' without any proof is not shown as working");
  eq(statusOf(it("done", { verified: "probe", lost_at: "2026-12-01T00:00:00Z" })), "not_connected");
  eq(statusOf(it("todo", { verified: "probe" })), "not_connected");
  eq(statusOf(it("need_help", {})), "not_connected");
  eq(statusOf(null), "not_connected");
  assert(statusLine(it("done", { verified: "probe" }), BIZ).includes("(713) 555-0100"));
  assert(!/works/i.test(statusLine(it("done", { verified: "owner_said" }), BIZ)), "never 'works' without proof");
});
Deno.test("the steps mail, per company: subject, two-line intro, 3-5 numbered steps, the code with the number inside, off, trouble, nothing else", () => {
  for (const k of [...MAIN, "other"]) {
    for (const mode of ["missed", "all"]) {
      const r = render("forwarding_steps", ctxFor(k, mode));
      const p = plan(carriers, k, mode, NUM, "");
      const m = emailParts(carriers, k, mode, NUM, { check: "u", help: "u" });
      assert(m.steps.length >= 3 && m.steps.length <= 5, `${k}/${mode}: ${m.steps.length} steps`);
      eq(m.intro.length, 2);
      if (k !== "other") assert(r.subject.startsWith(carrierOf(carriers, k).label + ": "), `${k}: subject names the company`);
      assert(r.subject.length <= 70, `${k}: short subject`);
      for (let i = 1; i <= m.steps.length; i++) assert(r.text.includes(`\n${i}. `), `${k}/${mode}: step ${i} numbered in the text part`);
      if (p.kind === "code") {
        assert(r.html.includes(`white-space:nowrap">${p.code.dial}</strong>`) && r.text.includes(": " + p.code.dial + "\n"), `${k}/${mode}: the exact code`);
        assert(p.code.dial.includes("7135550142"), `${k}/${mode}: the customer's number is inside the code`);
        assert(r.text.includes(p.offText ? "To turn it off later: " + p.offText : "To turn it off later, dial " + p.off[0].dial), `${k}/${mode}: how to turn it off`);
      }
      assert(r.text.includes("If it doesn’t work") && r.text.includes("Do it with me"), `${k}/${mode}: what to do if it does not work`);
      assert(r.html.includes(`href="${B.site_url.replace(/\/$/, "")}/start/?step=forward_calls#onboarding"`) && /Check it now/.test(r.html), `${k}/${mode}: the check link`);
      assert(!BANNED.test(r.subject + r.text), `${k}/${mode}: jargon in the mail: ${(r.subject + r.text).match(BANNED)}`);
      assert(r.text.split("\n").length < 40, `${k}/${mode}: short`);
      assert(!/Unsubscribe/i.test(r.html) && r.text.includes(B.physical_address || B.name), `${k}/${mode}: the usual account footer`);
    }
  }
});
Deno.test("the steps mail and the portal say the same thing: the mail's code is the plan's code", () => {
  for (const c of (carriers as { carriers: Array<{ key: string }> }).carriers) {
    for (const mode of ["missed", "all"]) {
      const p = plan(carriers, c.key, mode, NUM, ""), m = emailParts(carriers, c.key, mode, NUM, { check: "u", help: "u" });
      if (p.kind === "code") eq(m.code, p.code.dial, `${c.key}/${mode}`);
      assert(m.steps.length >= 3 && m.steps.length <= 5, `${c.key}/${mode}: ${m.steps.length} steps`);
      assert(!BANNED.test(m.subject + m.intro.join(" ") + m.steps.join(" ") + m.off + m.trouble.join(" ")), `${c.key}/${mode}: jargon`);
    }
  }
});
Deno.test("sent to the account owner: says who asked, no first name of the sender's profile", () => {
  const r = render("forwarding_steps", ctxFor("verizon", "missed", { asked_by: "Dani Levin" }));
  assert(r.text.includes("Hi, Dani Levin asked us to send you these steps.") && !r.text.includes("Hi Dani,"));
});
Deno.test("the reminder: the same steps, a reminder footer with unsubscribe; the quiet notice: one tap to check", () => {
  const rem = render("forwarding_reminder", ctxFor("tmobile"));
  eq(TEMPLATES.forwarding_reminder.transactional, false);
  assert(/Unsubscribe/.test(rem.html) && rem.text.includes("your calls are not reaching it yet") && rem.text.includes("**61*17135550142#"));
  const q = render("forwarding_quiet", ctxFor("verizon", "missed", { state: "connected", reason: "quiet", since: "2026-12-01T17:00:00Z" }));
  eq(q.subject, "No calls reached your receptionist since December 1, 2026");
  assert(q.text.includes("It may just be quiet.") && /Check it now/.test(q.html) && !BANNED.test(q.text));
  const failed = render("forwarding_quiet", ctxFor("verizon", "all", { state: "not_connected", reason: "check_failed" }));
  eq(failed.subject, "Your calls are not reaching your receptionist"); assert(failed.text.includes("(713) 555-0100"));
  // automatic mails follow the client e-mail switch and unsubscribe; the steps the owner asked for are transactional
  eq(TEMPLATES.forwarding_quiet.transactional, false); eq(TEMPLATES.forwarding_steps.transactional, true);
  assert(/Unsubscribe/.test(q.html));
});
