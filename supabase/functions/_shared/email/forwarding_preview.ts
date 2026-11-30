// Renders the call-forwarding e-mails for a list of phone companies (forwarding_steps), plus the reminder and the two quiet
// notices (forwarding_reminder, forwarding_quiet), HTML and plain text,
// so the copy can be read before anything is sent. Offline: no network, no database. The mails are built from
// config/carriers.json and the sample customer's own number by the same module the portal uses (forwarding_steps.mjs).
//   deno run -A --node-modules-dir=none supabase/functions/_shared/email/forwarding_preview.ts --out <folder> [--mode missed|all]
import { BRAND } from "../config.ts";
import type { EmailBrand } from "./layout.ts";
import { type EmailCtx, TEMPLATES } from "./templates.ts";

// the six companies that matter most (the last three are one family) and the generic mail
export const PREVIEWS: Array<[string, string]> = [["01-verizon", "verizon"], ["02-att", "att"], ["03-tmobile", "tmobile"], ["04-xfinity-mobile", "xfinity_mobile"],
  ["05-spectrum-mobile", "spectrum_mobile"], ["06-metro", "metro"], ["06b-mint", "mint"], ["06c-cricket", "cricket"], ["07-generic", "other"]];
const NUMBER = "+17135550142";   // a fictional receptionist number (555-01xx)

export function renderPreview(carrier: string, mode = "missed", template = "forwarding_steps", extra: Record<string, string> = {}) {
  const ctx: EmailCtx = { to: "dani@example.com", profile: { full_name: "Dani Levin", company: "Cool Breeze HVAC", email: "dani@example.com" },
    client: { id: "6f1c2a0e-1b7d-4d55-9a51-3c2b9a0e7d11", status: "testing", products: ["RCP"], monthly_cents: null, business_name: "Cool Breeze HVAC", go_live_at: null,
      next_bill_on: null, billing_mode: "subscription" },
    tenant_number: NUMBER, forwarding: { carrier, mode, business_phone: "+17135550100", state: "not_connected", ...extra } };
  const tpl = TEMPLATES[template];
  return tpl.render(ctx, { brand: BRAND as EmailBrand, now: new Date("2026-12-01T15:00:00Z"),
    unsubUrl: tpl.transactional ? undefined : "https://example.invalid/email-unsubscribe" });
}
// the automatic mails: the one reminder (same steps) and the two "no calls reached your receptionist" notices
export const AUTOMATIC: Array<[string, string, string, Record<string, string>]> = [
  ["08-reminder-tmobile", "tmobile", "forwarding_reminder", {}],
  ["09-quiet", "verizon", "forwarding_quiet", { state: "connected", reason: "quiet", since: "2026-11-24T17:00:00Z" }],
  ["09b-quiet-check-failed", "verizon", "forwarding_quiet", { state: "not_connected", reason: "check_failed" }]];

if (import.meta.main) {
  const arg = (k: string) => { const i = Deno.args.indexOf(k); return i === -1 ? "" : Deno.args[i + 1] ?? ""; };
  const out = arg("--out"), mode = arg("--mode") === "all" ? "all" : "missed";
  if (!out) { console.log("usage: forwarding_preview.ts --out <folder> [--mode missed|all]"); Deno.exit(2); }
  await Deno.mkdir(out, { recursive: true });
  const rows: string[] = [];
  const all: Array<[string, string, string, Record<string, string>]> = [...PREVIEWS.map(([n, c]) => [n, c, "forwarding_steps", {}] as [string, string, string, Record<string, string>]), ...AUTOMATIC];
  for (const [name, carrier, template, extra] of all) {
    const r = renderPreview(carrier, mode, template, extra);
    await Deno.writeTextFile(`${out}/${name}.html`, r.html);
    await Deno.writeTextFile(`${out}/${name}.txt`, `Subject: ${r.subject}\n\n${r.text}`);
    rows.push(`<tr><td><a href="${name}.html">${name}</a> · <a href="${name}.txt">text</a></td><td>${r.subject.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</td></tr>`);
  }
  await Deno.writeTextFile(`${out}/index.html`, `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Call-forwarding e-mail previews</title><style>body{font:15px/1.5 Arial,sans-serif;margin:16px;color:#0F1A26;background:#fff}table{border-collapse:collapse;width:100%}
td,th{border-bottom:1px solid #ddd;padding:8px;text-align:left;vertical-align:top;word-break:break-word}</style></head><body>
<h1>Call-forwarding e-mail previews</h1><p>Sample customer, sample number ${NUMBER}. Mode: ${mode === "all" ? "Every call" : "Only calls I miss"}. Rendered from config/carriers.json.</p>
<table><tr><th>file</th><th>subject</th></tr>${rows.join("")}</table></body></html>`);
  console.log(`wrote ${all.length} previews (html + txt) + index.html to ${out}`);
}
