// Call-forwarding steps, built from config/carriers.json and the customer's own number. ONE implementation for the portal's
// forwarding step, the setup chat and the forwarding e-mails, so the three can never disagree.
// Source of truth: supabase/functions/_shared/forwarding_steps.mjs; site/assets/forwarding_steps.mjs is a copy made by
// tools/sync_config.py (never edit the copy). Pure functions, no imports, no network.
// Text marks in steps: **bold** and `code` (a dial code; it can hold * itself, so it gets its own mark).
// Customer words (design 2026-11-29): "Only calls I miss" / "Every call"; never the trade terms for either, and the phone
// company is "who you pay for this line". A code graded less than certain is worded "Try this code" and the automatic
// check decides.

/** "+17135550142" -> "7135550142" ("" when it is not a US number) */
export function digits10(e164) {
  const d = String(e164 || "").replace(/\D/g, "");
  return d.length === 11 && d[0] === "1" ? d.slice(1) : d.length === 10 ? d : "";
}
/** "+17135550142" -> "(713) 555-0142" */
export function fmtPhone(e164) {
  const d = digits10(e164);
  return d ? `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}` : String(e164 || "");
}
/** {n} = 10 digits, {fmt} = formatted */
export function fill(s, number) {
  return String(s || "").replace(/\{n\}/g, digits10(number)).replace(/\{fmt\}/g, fmtPhone(number));
}
/** A tel: link for a code. "#" must be percent-encoded or the browser cuts the link there. */
export function telHref(dial) {
  return "tel:" + String(dial || "").replace(/#/g, "%23");
}
export const MODES = ["missed", "all"];
export const MODE_LABEL = { missed: "Only calls I miss", all: "Every call" };
export const STATUS_LABEL = { connected: "Connected", unconfirmed: "Not confirmed yet", not_connected: "Not connected" };
/** What counts as proof (the database rule private.forwarding_state is the same). */
export const PROOFS = ["probe", "forwarded_from", "own_number"];

export function carrierOf(data, key) {
  const list = (data && data.carriers) || [];
  return list.find((c) => c.key === key) || list.find((c) => c.key === "other") || null;
}
/** Carrier key for a Lookup carrier name + line type ("" = no confident match). Mobile names match mobile entries only. */
export function carrierFromLookup(data, name, lineType) {
  const n = String(name || "").toLowerCase();
  if (!n) return "";
  const group = lineType === "mobile" ? ["mobile"] : lineType === "landline" || lineType === "fixedVoip" ? ["landline", "system"] : lineType === "nonFixedVoip" ? ["system"] : [];
  if (!group.length) return "";
  const hits = ((data && data.carriers) || []).filter((c) => group.includes(c.group) && (c.lookup_names || []).some((x) => n.includes(x)));
  // the big three networks carry other brands: only a name that matches exactly one entry of the group is a confident answer
  const first = hits.find((c) => ["verizon", "att", "tmobile"].includes(c.key)) || hits[0];
  return first ? first.key : "";
}
/** The short list to ask with when detection is unsure: by network family, else by line type. */
export function shortList(data, guessKey, lineType) {
  const lists = (data && data.short_lists) || {};
  const c = guessKey ? carrierOf(data, guessKey) : null;
  const keys = (c && lists[c.family]) || (lineType === "landline" || lineType === "fixedVoip" ? lists.landline : lineType === "nonFixedVoip" ? lists.voip : lists.mobile) || [];
  return keys.map((k) => carrierOf(data, k)).filter((x) => x && x.key !== "other").map((x) => ({ key: x.key, label: x.label }));
}

const codeOut = (c, number) => (c ? { dial: fill(c.dial, number), tel: telHref(fill(c.dial, number)), certain: c.certain === true, verified: c.verified, label: c.label || "" } : null);

/**
 * Everything one screen or one e-mail needs for (carrier, mode, number).
 * mode: "missed" | "all". platform: "ios" | "android" | "desktop" | "" (only used to pick AT&T's Android menu steps).
 * -> { carrier: {key, label, group, dial_from}, mode, kind: "code" | "steps" | "none", why, code, retry, more[], off[], offText,
 *      steps[], hears, portal, liveVoicemail, needsHelp, certain, silent }
 * silent: the company publishes no code for this (carriers.json official_silent), so "<company> doesn't publish a code" is true;
 * a code that is only not confirmed on the company's own page is "try this" without that sentence.
 */
export function plan(data, key, mode, number, platform) {
  const c = carrierOf(data, key);
  if (!c) return null;
  const m = c[mode === "all" ? "all" : "missed"] || { kind: "none" };
  const out = {
    carrier: { key: c.key, label: c.label, group: c.group, dial_from: c.dial_from }, mode: mode === "all" ? "all" : "missed",
    kind: m.kind, why: m.why || "", code: null, retry: null, more: [], off: [], offText: "", steps: [], hears: "",
    portal: c.portal ? { url: c.portal.url, label: c.portal.label, who: c.portal.who, path: fill(c.portal.path.text, number) } : null,
    liveVoicemail: mode !== "all" && !!(c.live_voicemail && c.live_voicemail.blocks_missed), needsHelp: c.needs_help === true, certain: true,
    silent: m.official_silent === true,
  };
  if (m.kind === "code") {
    // AT&T on Android: the phone's own menu is what AT&T documents, so it comes before the unpublished code
    if (platform === "android" && m.android_steps) {
      out.kind = "steps"; out.steps = m.android_steps.lines.map((s) => fill(s, number)); out.offText = "Turn the same options off.";
      return out;
    }
    out.code = codeOut(m.code, number); out.retry = codeOut(m.retry, number);
    out.more = (m.more || []).map((x) => codeOut(x, number)); out.off = (m.off || []).map((x) => codeOut(x, number));
    out.hears = (m.hears && m.hears.text) || ""; out.certain = out.code.certain;
    out.offText = (m.off_text && m.off_text.text) || "";   // a line that can be on either code family: one sentence, not a chain
  } else if (m.kind === "steps") {
    out.steps = m.steps.lines.map((s) => fill(s, number)); out.offText = (m.off_text && m.off_text.text) || "";
  }
  return out;
}
/** "dial *73" / "dial ##61#, then ##67#, then ##62#" */
export function offSentence(p) {
  if (!p) return "";
  if (p.offText) return "To turn it off later: " + p.offText;
  return p.off && p.off.length ? "To turn it off later, dial " + p.off.map((o) => o.dial).join(", then ") + "." : "";
}
const WHERE = { this_phone: "On the phone your customers call, open the **Phone** app and tap **Keypad**.", desk_phone: "Pick up the office phone your customers call and wait for the dial tone." };

/**
 * The forwarding e-mail (and "Send these steps to the account owner"): subject, a two-line intro, three to five numbered
 * steps with the code already holding the customer's number, the settings link where one exists, how to turn it off and
 * what to do when it does not work. urls: {check, help}. opts: {forOwner: name of the person who asked, or ""; reminder}.
 */
export function emailParts(data, key, mode, number, urls, opts) {
  const o = opts || {};
  let p = plan(data, key, mode, number, "");
  // a company that cannot do "Only calls I miss" gets its "Every call" steps, said plainly
  let switched = "";
  if (p && p.kind === "none" && p.mode === "missed") {
    const all = plan(data, key, "all", number, "");
    if (all && all.kind !== "none") { switched = p.why; p = all; }
  }
  const fmt = fmtPhone(number), label = p && p.carrier.key !== "other" ? p.carrier.label : "";
  const every = p && p.mode === "all";
  const what = every ? "every call" : "the calls you miss";
  const subject = label ? `${label}: send ${what} to your receptionist` : `Send ${what} to your receptionist`;
  const intro = [
    o.forOwner ? `${o.forOwner} asked us to send you these steps. They take about a minute.` : o.reminder ? "Your receptionist is ready, but your calls are not reaching it yet. This takes about a minute." : "Here are your steps. They take about a minute.",
    every ? `After this, every call to your business number is answered by your receptionist at ${fmt}.` : `After this, your phone still rings first. Calls you don’t answer go to your receptionist at ${fmt}.`,
  ];
  if (switched) intro[1] = `${switched} These steps send every call to your receptionist at ${fmt}.`;
  // true with and without the automatic check call (FORWARDING_PROBE_LIVE): the portal says which check it is
  const check = `Open your portal and tap **Check it now** to make sure it works. ${every ? "It takes a few seconds." : "Don’t answer. Let it ring."}`;
  let steps = [], code = "", link = null;
  if (!p || p.kind === "none" || p.needsHelp) {
    steps = ["Open your portal.", "Open **Forward your missed calls**.", "Tap **Do it with me**. We set it up together, in writing or on a call."];
  } else if (p.kind === "code") {
    code = p.code.dial;
    steps = [
      WHERE[p.carrier.dial_from] || WHERE.this_phone,
      (p.certain ? "Type this code exactly: " : "Try this code: ") + "`" + code + "`",
      (p.carrier.dial_from === "desk_phone" ? "" : "Tap the green call button. ") + (p.hears || "Wait for the confirmation, then hang up."),
      check,
    ];
  } else {
    steps = p.steps.slice(0, 4).concat([check]);
    if (p.portal) link = { label: `Open ${p.portal.label}`, url: p.portal.url };
  }
  const trouble = [];
  if (p && p.kind === "code" && !p.certain) trouble.push("This code does not work on every line. The check tells you right away.");
  if (p && p.liveVoicemail && p.kind === "code" && p.carrier.dial_from === "this_phone") {
    trouble.push("On an iPhone, turn off Live Voicemail: Settings, Apps, Phone, Live Voicemail. Then tap Check it now again.");
  }
  trouble.push("Still not working? Open your portal and tap **Do it with me**, or reply to this email.");
  return { subject, heading: every ? "Send every call to your receptionist" : "Send your missed calls to your receptionist", intro, steps, code, link,
    off: offSentence(p), trouble, checkUrl: urls.check, helpUrl: urls.help, carrierLabel: label, mode: p ? p.mode : mode };
}

/** connected | unconfirmed | not_connected for a forward_calls checklist item (same rule as private.forwarding_state). */
export function statusOf(item) {
  const d = (item && item.data) || {};
  if (!item || item.status !== "done" || d.lost_at) return "not_connected";
  return PROOFS.includes(d.verified) ? "connected" : "unconfirmed";
}
/** One plain sentence saying why the status is what it is. */
export function statusLine(item, businessPhone) {
  const d = (item && item.data) || {}, st = statusOf(item), biz = fmtPhone(businessPhone);
  if (st === "connected") {
    return d.verified === "own_number" ? "Your receptionist’s number is your business number. Every call to it is answered."
      : d.verified === "probe" ? `We called ${biz || "your business number"} and the call reached your receptionist.`
      : `A call to ${biz || "your business number"} reached your receptionist.`;
  }
  if (st === "unconfirmed") return "You told us it’s set up. We haven’t seen a call come through yet.";
  if (d.lost_at) return `Calls to ${biz || "your business number"} are not reaching your receptionist right now.`;
  return "Calls to your business number are not reaching your receptionist yet.";
}
