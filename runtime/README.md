# runtime/ — שירות Python (FastAPI) רב-לקוחות ב-Railway: Twilio קול+SMS ↔ Claude ↔ Google Calendar/Apple iCloud Calendar/Zapier, כולל סימולטור מקומי.

Setup (once): `uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e '.[dev]'`

| Command (from `runtime/`) | What |
|---|---|
| `.venv/bin/python -m pytest -q` | **all tests, one command**, offline (Claude mocked/replayed, Twilio faked) |
| `.venv/bin/python -m pytest -q tests/test_guard.py tests/test_scenarios.py tests/test_review_fixes.py --cov=app.guard --cov-branch --cov-fail-under=100` | guard branch coverage gate (all three files are needed for 100%) |
| `.venv/bin/python -m sim selftest` | offline smoke checks |
| `.venv/bin/python -m sim serve --port 8000` | run locally with fake Twilio token + JSON store |
| `.venv/bin/python -m sim run --all [--mode mock]` | the scenarios in `sim/scenarios/` (default: replay). `kind: flow` scenarios (31+) drive whole calls/threads through HTTP + the relay WebSocket; voice flows run in both voice modes |
| `.venv/bin/python -m sim run --channel voice\|sms [--voice-mode stream\|gather]` | only voice or SMS scenarios |
| `.venv/bin/python -m sim sms --text "my ac is broken"` / `sim call --say ... [--voice-mode gather]` | talk to the demo tenant (call prints per-turn latency and outbound SMS) |
| `.venv/bin/python -m sim call --tenant demo-salon --say "I'd like a haircut"` | talk to a general-account demo tenant (`sim/tenants/general/`: `demo-salon`, `demo-bookkeeper`, `demo-photographer`, `demo-insurance`, `demo-groomer`, `demo-itsupport`) |
| `.venv/bin/python -m sim validate FILE.json` | validate a tenant config |
| `.venv/bin/python -m sim record --all --source mock` | refresh `sim/replays/` (`--source live --yes` spends API credit) |
| `.venv/bin/python -m app.tenants --write-schema` | regenerate `app/tenant_schema.json` from the model |

Calendars (`app/calendar/`): `booking.provider` is `google` (OAuth, `oauth.py` + `google.py`) or `apple` (Apple iCloud Calendar over
CalDAV, `apple.py` + `caldav.py` + `ical.py`). Apple has no OAuth for calendars: the owner enters their Apple Account e-mail and an
**app-specific password** in the portal form (never in the setup chat); the Edge Function `calendar-apple` checks ownership and calls
`POST /calendar/apple/{connect|test|calendar|disconnect|status}` (Bearer `RUNTIME_ADMIN_TOKEN`, `apple_routes.py`). The sign-in is stored
encrypted with `CRED_KEY` like the OAuth tokens, is sent only to `*.icloud.com`, and is never logged or returned (the portal sees a
masked account). Busy time = `calendar-query` REPORT + local expansion of recurring events; a booking = one PUT with a stable UID
(retry-safe). No new environment variable. Kill switch: `brand.json` `apple_calendar.enabled` (committed true; `settings.apple_calendar_on`): off = the routes answer 404 `not_available` and a tenant whose config says `apple` has no calendar (messages are taken); the whole off state is described in `tools/apple_flag.py`. Connecting also writes and removes one named test event ("Calendar connection test (safe to delete)", dated yesterday) so a calendar we cannot write to is refused at connect (`calendar_read_only`), and nothing is stored unless every step worked. A failed step on a connected account (availability, booking, cancel) always ends in "take a message", is logged as the admin event `calendar.error` (step, HTTP status, kind; no credentials, no calendar content) and e-mails the admin once per tenant per day (`calendar_error`); a refused sign-in keeps its own reconnect alert. Tests: `tests/test_apple_calendar.py` on the fake server `tests/fake_caldav.py`; nothing has
run against the real iCloud service yet. Calendly was retired on 2026-11-29: `calendly.py` stays dormant (built only if
`CALENDLY_CLIENT_ID` is set, and it is not); a stored config that still says `calendly` has no calendar and the assistant takes a message.

Env: `RUNTIME_MODE` (prod|sim), `STORE_BACKEND` (json|supabase), `DATA_DIR`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (a Supabase
**secret key**, `sb_secret_…`, made by `tools/us_setup.py --only supabase-keys`; the variable name is historical, the legacy service_role JWT is no longer used),
`TWILIO_AUTH_TOKEN`, `PUBLIC_BASE_URL`, `OAUTH_BASE_URL` (optional: calendar OAuth connect link + redirect URI on our own domain, e.g. `https://rt.ailabpro.co`, needed for Google verification; empty = `PUBLIC_BASE_URL`), `CRED_KEY` (base64 32 bytes), `BRAIN_MODE` (mock|replay|record|live), `GLOBAL_DAILY_BUDGET_USD`, `TWILIO_DAILY_CAP_USD_TENANT`, `TWILIO_DAILY_CAP_USD_GLOBAL`, `MESSAGE_MODE_CALLS_PER_DAY`, `MAX_CONCURRENT_CALLS_PER_TENANT` (5), `DEMO_LINE_TWILIO_CAP_USD` (3), `DEMO_LINE_MAX_CONCURRENT_CALLS` (2), `DEMO_LINE_E164` (default brand.json `demo.phone_e164`; every AI-answered call reserves its worst-case Twilio cost until its status callback, `app/cost_caps.py`), `CHAT_DAILY_BUDGET_USD` (2), `CHAT_GLOBAL_DAILY_BUDGET_USD` (10), `CHAT_SESSIONS_PER_TENANT_DAY` (150; web chat has its own Claude budgets, never shared with calls), `MAX_WEBHOOK_BODY_BYTES` (64 KB), `MAX_REQUEST_BODY_BYTES` (1 MB; `app/body_limit.py`),
`VOICE_MODE` (stream = ConversationRelay, production default | gather = turn-based fallback), `VOICE_SILENCE_SECONDS` (7),
`VOICE_TTS_WPS` (2.5), `TWILIO_ACCOUNT_SID` (outbound SMS + Lookup), `RUNTIME_ADMIN_TOKEN` (Bearer for the single cron `POST /jobs/tick`: SMS jobs + delivery queue + reports; `JOBS_TOKEN` accepted as alias), `JOBS_LOOP_SECONDS` (optional in-process SMS jobs, 0 = off), `SMS_ENABLED` (master switch, **off by default in production**, on in the simulator: off = no outbound SMS at all, no texting-consent question or text promise on calls, owner alerts by e-mail only, inbound texts logged + opt-outs recorded but never answered; `/health` shows `sms_enabled`), `SMS_BOOKING_REPLIES` (0 = off until 10DLC: booking texts ask for C/R/X replies, see `app/appointments.py`), `WEEKLY_REPORT` (0 = off: weekly results e-mail to owners), `VOICE_RELAY_GRACE_SECONDS` (20), `VOICE_RELAY_ATTRS` (empty = off: optional end-of-turn attributes for `<ConversationRelay>` as a JSON object, e.g. `{"speechTimeout": 600}`; only the names in `app/voice_stream.py` `RELAY_TUNING` pass, with checked values; not verified on a live call yet), `VOICE_STATE_CACHE` (1 = on: the state of a call in progress is also kept in the runtime process so a voice turn does not read it back from the database; every change is still written to the database; needs ONE runtime process, set 0 with more than one worker or replica), `VOICE_FRAGMENT_HOLD_SECONDS` (0 = off; about 0.9 holds a short caller prompt that stops mid-sentence, such as "How long is", and joins it with the next one before the turn runs; words about danger are never held; `app/voice_stream.py`).

Voice/SMS routes: `/voice/incoming|turn|dial-result|status|fallback|relay-end`, WebSocket `/voice/relay`, `/sms/incoming|status`; cron `/jobs/tick` (B6 routes).
ADD-DISPATCH (on-call dispatcher, `app/dispatch.py`, tenant config `dispatch`): urgent call while closed (or `daytime_too`) ->
first name + ZIP -> warm transfer `<Dial><Number url=/voice/dispatch/whisper>` (brief + press 1), up to 3 numbers, 75 s cap ->
call-back promise + staff alerts (voice call `/voice/dispatch/alert`, press 1 = connect to the caller), repeated once after 5 min
(Outbound job, needs `/jobs/tick` at least every 5 min or `JOBS_LOOP_SECONDS`). Staff SMS alerts only with `DISPATCH_SMS_ALERTS=1`
(default off, waits for A2P 10DLC) AND `dispatch.sms_alerts`; "1" by SMS acknowledges. Log: table `dispatch_events`. Needs
`PUBLIC_BASE_URL` for the alert calls. 911 line for life-safety words stays first.
Claude models (brand.json `claude.*`): realtime turns (voice, SMS, web chat) use `claude.voice_model` (Haiku; env `CLAUDE_VOICE_MODEL`),
quotes use `claude.quote_model` (Edge), `claude.model` is the general default. Voice/realtime knobs: `claude.voice.max_tokens`
(`CLAUDE_VOICE_MAX_TOKENS`), `.thinking` disabled|adaptive (`CLAUDE_VOICE_THINKING`), `.prompt_cache` (`CLAUDE_PROMPT_CACHE`, also the
call-start prewarm), `.tool_fillers` (`CLAUDE_VOICE_FILLERS`); per-model prices in `claude.price_usd_per_mtok`.
Voice replies stream sentence by sentence (`app/speech.py`): each sentence passes `guard.check_reply` before it is sent to Twilio; a
blocked sentence is replaced by the safe text and the rest of the turn is muted; gather mode gives the identical reply at the end.
Latency in the simulator: the runtime records per turn (total ms, Claude ms) and, for Claude turns, the time to the first sentence;
event `voice.latency` holds server p50/p95 (= total - Claude) and `first_sentence_*` per call; `FakeCall` measures client-side ms to
the first text frame. Target: server p95 < 150 ms (tested, scenario 45 with a live-like streaming model). Live numbers:
`docs/reports/VOICE-LATENCY.md`.
Twilio cost estimate per call: `TWILIO_VOICE_USD_PER_MIN` (default 0.0785 = inbound local minute 0.0085 + ConversationRelay
0.07, list prices assumed Oct 2026; 0.0125 when `VOICE_MODE=gather`), billed in whole minutes; SMS `TWILIO_SMS_USD_PER_SEGMENT`.
Account types (`business.niche`): `home_services`, `real_estate`, and `general` (2026-11-28) for any other business that needs a
receptionist (a salon, a bookkeeper, a photographer, an insurance agency...). A general account gets a neutral script built from its
own settings (`brain._general_voice_prompt`): the business name and `business.trade`, appointment types or messages only
(`booking.enabled`), a ZIP and an address only when appointments are at the customer's place (`booking.location_mode`; `auto` = only
with a service area; `phone` = the business calls the customer at the booked time, the receptionist reads back the number to call and the booking, the calendar event and the owner's alert say "Phone call" with that number; `video` = the business sends the link; `remote` = phone or video, kept as it was; tests: `tests/test_meeting_type.py`, scenarios 85-87), no built-in trade urgency (its own `emergency.keywords` only; an empty list = no urgent path), neutral fixed sentences (`guard.wording`) and neutral owner e-mails (`notify.templates.labels`).
`guard.rules` switches on profession rules for any account type (`guard.PROFESSION_RULES`: `fair_housing`, `lending`, `insurance`,
`tax_financial`): one prompt line, a check on every reply, and a fixed "a licensed person will call you back" sentence. Urgent words
are matched as whole words (`guard.keyword_hit`). The 911 line for danger to life runs for every account and cannot be switched
off; `emergency.life_safety` chooses when it is said: `words` (fire / smoke / gas wording; the default for home services and real
estate) or `present_danger` (only danger happening now, `guard.present_danger`; the default for a general account, so "smoky eye
makeup" or "we had a fire last month" do not trigger it). Tests: `tests/test_general_account.py`, scenarios 70-84. Deploy the runtime before
any stored config uses `general`, `booking.location_mode` or `guard.rules`: an older runtime rejects unknown fields (safe mode).
Exact appointment times (2026-11-29, `tenants.exact_times`): a general account whose `booking.location_mode` is `business_site`, `phone`, `video` or `remote` is offered and booked an exact start time ("Wednesday Dec 2 at 10 AM"), not an arrival window. Each `booking.windows` entry, clipped to the opening hours, is cut into appointments of `booking.slot_minutes` (default 30, 15-240; the owner sets it in the portal or the setup chat). A time is offered while fewer than `booking.max_parallel` (default 1, 1-20: "how many appointments at the same time") of our bookings overlap it; an event the owner put on the calendar always blocks its time (we cannot know which chair or person it occupies); `max_per_window` stays the arrival-window rule. Both are saved from the checklist's faq step (`20261203100000_us_appointment_settings.sql`). `get_availability` reads every free time and offers a morning and an afternoon one per day, or the ones nearest its `time` argument (`calendar.base.pick_exact`). Home services, real estate, `customer_site` and `auto` keep arrival windows unchanged. Video appointments: the receptionist asks for the e-mail address the link goes to, reads it back, and `book_slot(email)` keeps a well-formed one with the booking (`guard.valid_email`; a caller may decline). Tests: `tests/test_exact_times.py`, scenarios 85-87, 92-94.
911 said by the model (2026-11-29): when the fixed patterns do not match but the model tells the caller to call 911 (`guard.directs_to_911`: an instruction, never a hedged "if anyone is in danger"), the conversation is recorded as an emergency and the owner gets the same urgent alert as on the fixed path (`Engine._model_emergency`). The caller's first short answer after any 911 line ("Okay.", "No, we're fine") gets a fixed sentence that stays on the emergency (`guard.emergency_answer`), and outside the opening hours the model's context names the emergency instead of the after-hours wording. Tests: `tests/test_emergency_model_path.py`, scenarios 88-91.
Tester-call fixes (2026-12-29): a dollar amount the owner wrote in a price item's `note` is a listed price (`guard._allowed_amounts`; the prompt already showed the note to the model, so the amount was said and then replaced). The fixed "no price to give" sentence (`guard.wording(cfg).price`) is heard once per conversation: in a later reply the sentence that carries it again, written by the model or put there by the reply check, becomes `price_again` ("I don't have that price in front of me. I can take a message and have the team call you back with pricing. Would you like that?") and a booking offer right after it is dropped; the rest of the reply is said as it is (guard note `reply:price_repeat`, `guard.PriceFollowUp`). Left exactly as before: a sentence with an amount, a 911 instruction or a booking claim, any reply that sends the caller to 911, a conversation that has a booking or a change, and real estate (`conversation._follow_up_ok`). No texting-consent question is added to a reply that carries the follow-up. The very next model turn is told what the caller heard (`Engine._price_offer_note`; it expires if another reply came in between). A silence right after the greeting, before the caller has said anything, gets "I'm here." and the greeting's question, not "Sorry, I didn't catch that" (`conversation.reprompt_for(first=True)`; later silences and the `silence_policy` thresholds are unchanged). Prompt lines: `brain.PRICE_ONCE`, `brain.NAME_RULE` (general and home services), `brain.DECLINED_RULE` (a general account that books). Tests: `tests/test_tester_call_fixes.py`, `tests/test_guard.py`, `tests/test_reprompt.py`, scenarios 95-97.

Follow-ups (2026-12-29): a lead-in in front of a repeated price sentence is kept only when it ends in a comma or colon ("As I said,"); with words and no comma ("Get out our team will ..."), or in front of a second occurrence in the same reply, the reply is left as the model wrote it. A phone call that ended (the assistant closed it with `end_conversation`, or it said at most one more line that asks nothing and the caller hung up) right after the caller answered the price follow-up or the price sentence, with a plain refusal (`conversation.plain_refusal`: a short "no" with no sign of a new request), with no booking and no message (`conversation.declined_pricing`), is still reported to the owner, as what happened: summary `conversation.CLOSED_PRICE_SUMMARY`, alert "Call ended" with `notify.templates.CLOSED_INTRO`. Every other call that ends with no outcome, closed by the assistant or by a hang-up, stays "Missed call" / "Caller hung up before finishing; please call back" (`voice.finalize`): the alert is the safety net for a model that closes without taking a message. Tests: `tests/test_lead_email_2026_12_03.py`. General accounts are also told to offer a call back whenever a question cannot be answered, not only a price (`brain.CALLBACK_RULE_VOICE`, `brain.CALLBACK_RULE_TEXT`; home services and real estate prompts unchanged).
Invalid tenant config = safe mode (`app/voice_safe.py`): polite sentence + name/number message, SMS text-back, minimal SMS replies
(STOP/HELP still work), event `tenant_config_invalid` + Hebrew admin alert once a day; `/health/deep` lists `tenants_invalid`.
Consent rules (legal v1.1, SA §8; `tests/test_legal_v11.py`, scenarios 46-49; AI wording + SMS switch + objection data:
`tests/test_launch_fixes_2026_11_27.py`): every greeting carries `guard.disclosure(sms)` ("You're speaking with an AI assistant. ..."; the texting clause "and we may
text you about it" only while `SMS_ENABLED` is on, `tests/test_disclosure_sms_switch.py`; the text-back consent row stores the
variant heard, version `2026-11-27` or `2026-11-27-nosms`; a custom greeting missing any part, the AI wording included, gets it appended; nothing the caller says is transcribed or sent to the AI before the notice ends: stream mode plays it with `<Say>` before `<Connect>` and the relay only asks the closing question, a prompt said over that question is discarded and asked again, `VOICE_GREETING_HOLD`; every call row keeps `notice_version`, `notice_lang`, `notice_completed_at`, `tests/test_notice_before_relay.py`);
after a booking the assistant asks before texting (confirmation + reminder only on "yes"); a recording objection ends the call
with `calls.transcript_withheld` and keeps only name + phone (webhooks/Zapier/CRM get those plus `recording_declined: true`); opt-outs by keyword, sentence or voice; texting window in the business AND caller (area-code)
zone; locked SMS templates; every decision in `sms_consent` (5 years, `supabase/migrations/20261012100000_us_sms_consent.sql`).
B5/B6 hooks used by voice/SMS: `app/_stubs_b56.py` (`get_provider`, `owner_alert`, `emit`).
Model and brand name come from `app/brand.json` (synced from `config/brand.json`).
FirstRing monthly plans (2026-11-25; `app/plans.py`, `app/usage.py`, `app/message_mode.py`, `app/provisioning.py`, `app/golive.py`):
`config.plan` (written only by the database from `public.subscriptions`) carries plan code, status, period and service mode; minutes,
trial cap and features (Spanish, website chat, dispatch, CRM) come from the price book `plans` by code. Usage is metered per billing
period (`usage:<tenant>:p<period start>:voice_minutes`); 80%/100% e-mails go to the customer with the upgrade link + a Hebrew note to
Meir (not gated by `CLIENT_EMAILS_ENABLED`). Message mode (`/voice/message-mode`; SMS/chat one fixed reply; owner gets each message as
a lead alert; no AI, no booking): trial ended unpaid, cancelled, past due beyond grace, paused, and `USAGE_CAP_MODE=message` (default;
`keep` = full answering past 100%) once the trial's minutes (price book `rules.subscription.trial_minutes`) or the plan's minutes are used (until the trial ends / the plan starts,
or the next billing period / an upgrade). Cost caps (`app/cost_caps.py`, 2026-11-29): `TWILIO_DAILY_CAP_USD_TENANT` (default 15) and
`TWILIO_DAILY_CAP_USD_GLOBAL` (default 75), the call log's Twilio estimate per day, put any tenant (quote clients too) into message mode
(reason `twilio_budget`) with one admin alert per cap per day; `MESSAGE_MODE_CALLS_PER_DAY` (default 40) caps answered message-mode
calls per tenant per day, later ones are rejected (busy) with one admin alert; 0 = a cap is off. Calls record Twilio `ForwardedFrom` in `calls.forwarded_from` (forwarding test).
`POST /jobs/tick` also runs `provisioning_jobs`: `number` = buy a US local number near the client's area code with the 4 webhooks
(**only with `TWILIO_PROVISION_LIVE=1`**; unset = dry run: sim/`TWILIO_PROVISION_DRY_WRITE=1` writes a fictional 555-01xx number,
production holds the job and e-mails Meir), `golive_sim` = the go-live simulator checks on the real config (mock model, temp store).
`POST /admin/sim-run/{slug}` (Bearer) runs the same checks on demand. Failures: 3 tries, then `failed` + Hebrew e-mail to Meir.
`POST /jobs/provision` (Bearer, `{"job_id"}`, 2026-12-01) runs one due job right away: the database kicks it when a `number` job is
queued (trigger `provisioning_jobs_kick` -> `private.call_edge_function('events-dispatch', {task: 'provision'})` -> this route with
`RUNTIME_URL` + `RUNTIME_ADMIN_TOKEN`), so the number exists seconds after the subscription starts; the cron tick stays the fallback
and the retry. Every runner claims a job atomically (`Store.update_if` on status + attempts), so a kick plus a tick never buy twice.
Number guards (2026-12-01, `supabase/migrations/20261204100500_us_number_guards.sql`, tests `tests/test_number_guards.py`): the
database's guard on the claim can answer `held` instead of `running` (daily limit of automatic purchases, `private.settings.
number_auto_daily_cap` default 3 per UTC day; a failed payment before the number) and the runtime then buys nothing; the owner
approves in the admin. Early release (reason `payment_failed`): a never-paid trial with a failed payment and no calls; its own
warning e-mail, at least 1 day of notice (not 7), re-checked at release (a payment or any call cancels). `TWILIO_DAILY_ALERT_USD`
(default 10, 0 = off): one admin e-mail per UTC day from `POST /jobs/tick` when everyone's estimated Twilio spend today passes it.
FirstRing phase 2 (2026-11-25; `supabase/migrations/*_us_firstring_p2.sql`, tests `tests/test_firstring_p2.py`):
- Number release: the database schedules `number_releases` (service ended = cancelled after the paid month, or the trial ended
  unpaid; release 30 days later, warning 7 days before; a resubscribe cancels). `POST /jobs/tick` sends the customer's 7-day
  warning e-mail (once), re-checks the subscription, and releases the number **only with `TWILIO_RELEASE_LIVE=1`**; unset = dry run
  (row `held` + Hebrew note to Meir with the number). Admin: postpone / release now in the "מנויים" tab.
- Call forwarding, the automatic check call (`app/forwarding_probe.py`, 2026-11-29): instead of "call your business from another
  phone", the runtime calls the customer's business number from ONE fixed number of ours and watches whether the call comes back
  to the customer's own number (caller = the probe number while the check rings; `ForwardedFrom` is a second proof when the carrier
  sends it). The returning call is rejected before any call row, AI turn or usage. It dials **only with `FORWARDING_PROBE_LIVE=1`
  and `FORWARDING_PROBE_NUMBER=+1...`** (a Twilio number of this account, used for nothing else); unset = dry mode: nothing is
  dialled and the portal shows the manual test. Only US local numbers are dialled (state / DC area codes; never toll-free, premium,
  N11, Canada or the Caribbean), with a gap and a cap per tenant (`config/forwarding.json`). `POST /forwarding/probe` and
  `POST /forwarding/lookup` (admin token, called by the Edge Function `forwarding`; the probe dials only the account's verified
  business number, and only if the tenant's number still equals the `business_phone` the database checked); Twilio posts to `/voice/probe/answer` and
  `/voice/probe/status`. `POST /jobs/tick` also runs the silent re-checks for "every call" accounts (the database's list). The
  carrier lookup (Twilio Lookup, Line Type Intelligence) runs only with `config/forwarding.json` `lookup.enabled: true`.
  `FORWARDING_PROBE_DRY=drive` (simulator, tests): a dry check stays "ringing" so the webhooks can be posted by hand.
- Live AI check before go-live (**`GOLIVE_LIVE_AI_CHECK=1`**, default off): one scripted ~5-turn conversation on the real model
  through the live-call engine (voice prompt, text only). Fail -> job `failed`, client stays in testing, Hebrew e-mail with the
  transcript. Model error / timeout: `GOLIVE_AI_RETRIES` (2) retries of `GOLIVE_AI_TIMEOUT_S` (90) each, then the job is `held`
  for manual approval. Token use and the cost estimate are logged and kept in the job result (`ai_check`).
- Spanish: on for plans with the `spanish` feature unless the customer switched it off in the portal (`voice.spanish_off`,
  remembered across plan changes; the database trigger `tenants_plan_spanish` and `app.plans.apply` say the same).
