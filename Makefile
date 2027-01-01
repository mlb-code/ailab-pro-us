# AI Lab Pro (US) — dev + QA entry points. Run from the repo root.
#   make install   npm dev deps (Playwright + Puppeteer, no browser download)
#   make serve     static site on http://localhost:8787 (site/ + /__fixture__/)
#   make assets    re-stamp ?v=<content hash> on every local script/stylesheet + JS asset maps (after editing site JS/CSS/JSON)
#   make qa-fast   static checks only (no browsers): secrets, hard-coded values, config sync, price book, Paddle publish gate (report),
#                  us_setup self-test, generated pages/fixtures up to date, asset ?v= hashes current, sign-in helper unit tests, SQL lint, video VO length,
#                  the Facebook post bank (lint + poster tests on a fake page). CI runs this.
#   make qa        EVERYTHING: qa-fast + browsers (3 engines) + Deno tests + offline Postgres (PGlite) suites.
#                  Every browser suite gets its own server on a free port (no port clashes). Prefer serial `make qa`:
#                  under heavy CPU load `-j` causes Playwright launch/click timeouts.
PY ?= python3
NODE ?= node
DENO ?= deno
PORT ?= 8787
FREE = $$($(PY) tools/free_port.py)
DENO_RUN = $(DENO) run -A --node-modules-dir=none


install:
	PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install --no-audit --no-fund
	@echo "Browsers: Playwright 1.63 browsers must be in the cache; if not, run: npx playwright install chromium webkit firefox"

serve:
	PORT=$(PORT) sh tools/serve.sh

assets:
	$(PY) tools/asset_version.py

secrets:
	$(PY) tools/check_secrets.py --self-test >/dev/null
	$(PY) tools/check_secrets.py .

# ---------- static (no browser) ----------
qa-fast: secrets
	$(PY) tools/check_hardcoded.py --self-test >/dev/null
	$(PY) tools/check_hardcoded.py
	$(PY) tools/sync_config.py --check
	$(PY) tools/pricebook_test.py
	$(PY) tools/paddle_gate.py --self-test
	$(PY) tools/paddle_gate.py --report
	$(PY) tools/carriers_test.py
	$(PY) tools/us_setup.py --self-test
	$(PY) tools/build_landing.py --check
	$(PY) tools/asset_version.py --check
	$(PY) tools/landing_test.py >/dev/null
	$(NODE) tools/signin_test.mjs >/dev/null
	$(DENO_RUN) tools/build_quote_fixtures.ts --check
	$(PY) tools/sql_lint.py --self-test >/dev/null
	$(PY) tools/sql_lint.py supabase/migrations
	$(PY) videos/vo_length.py
	$(PY) social/bank/render.py --self-test >/dev/null
	$(PY) social/bank/render.py --check
	$(PY) social/fb_post_test.py


# ---------- browsers ----------
# overflow gate self-test + landing pages, legal, quote fixtures, demo website, styleguide (3 engines x 4 widths)
qa-browser:
	$(NODE) tools/overflow.mjs --self-test
	$(PY) tools/build_landing.py --articles-preview tools/fixtures/_preview
	sh tools/with_server.sh 'node tools/overflow.mjs $$(sed "s#^http://localhost:8787#$$BASE#" tools/urls-landing.txt) $$(sed "s#^/#$$BASE/#" tools/urls-extra.txt) $$(sed "s#^/#$$BASE/#" tools/urls-articles.txt)'

# scripted chat demo: every path in every engine
qa-demo:
	sh tools/with_server.sh 'for e in chromium webkit firefox; do node tools/demo_test.mjs "$$BASE" --engine $$e || exit 1; done'

qa-start:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_start.mjs
	E2E_PORT=$(FREE) $(NODE) tools/overflow_start.mjs

# Sign-in screen with Google / Apple mocked (order, wording, errors, one-person-one-account, Apple relay e-mail)
qa-signin:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_signin.mjs

qa-admin:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_admin.mjs
	E2E_PORT=$(FREE) $(NODE) tools/overflow_admin.mjs

# Portal phase B (B7): E2E + overflow on the mock backend, and the B7 SQL test (PGlite, offline).
# ADD-DISPATCH portal section (on-call editor + urgent call log) on the mock backend
qa-dispatch:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_dispatch.mjs

qa-portal-b7:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_portal_b7.mjs
	E2E_PORT=$(FREE) $(NODE) tools/overflow_portal_b7.mjs
	$(DENO_RUN) supabase/tests/offline/portal_b7_run.ts

# Appointment manager (2026-10-23): portal Results tab E2E on the mock backend + the SQL test (PGlite, offline).
qa-appointments:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_appointments.mjs
	$(DENO_RUN) supabase/tests/offline/appointments_run.ts

# Phase-A gate (A10): the whole sale journey on the mock backend at 390 + 1280 (landing -> sign-in -> RCP questionnaire ->
# admin draft/send -> quote page accept -> deposit -> checklist -> go-live), plus WEB and real-estate paths; quote page E2E.
qa-phase-a:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_phase_a.mjs
	PORT=$(FREE) $(NODE) tools/e2e_quote.mjs

# FirstRing monthly plans (2026-11-25): sign-up -> automatic setup -> checklist into the live config -> forwarding test via the
# business line -> automatic go-live -> Billing minutes / upgrade / cancel -> message mode -> admin "מנויים" (mock backend).
# SHOTS_DIR=<dir> also saves screenshots (usage meter, message mode, admin) at 1440 and 390.
qa-subscription:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_subscription.mjs

# Monthly-plan sign-up + Paddle (2026-11-26): /start/?plan=FR_X -> your business (plan switch, consent) -> your card (demo box
# with Paddle off; with brand.json served ON, Paddle.js FAKED locally) -> portal; one trial per phone; Paddle billing actions;
# admin Paddle ids + 30-day refund; an ended Paddle plan (number kept / released): one primary restart, receipts apart.
# SHOTS_DIR=<dir> saves screenshots. The webhook + API side: qa-deno (paddle_test.ts), qa-sql.
qa-signup:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_signup.mjs

# FirstRing phase 2 (2026-11-25): "Answer in Spanish too" by plan (remembered choice), number release after the service
# ended (admin postpone / release now, dry-run tick, resubscribe cancels), go-live live AI check result in the admin (mock).
# SHOTS_DIR=<dir> also saves p2-* screenshots at 1440 and 390. Phase 3 (2026-11-25): the customer's Billing card and home status
# show the date the number is kept until (client_billing.number_release), gone after the restart (p3-portal-release-*).
qa-firstring-p2:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_firstring_p2.mjs

# Setup assistant (2026-11-27, docs/setup-agent-design-2026-11-27.md): the chat in the Setup tab on the mock backend (brand.json served
# with setup_agent.enabled on; mock/setup-script.js answers): the whole journey, every block type, corrections, calendar OAuth return,
# forwarding test + self-confirm, every failure path, keyboard-only, on-screen keyboard, contract v1 (the server's JSON Schema when
# site/assets/setup_contract.json exists, or SETUP_CONTRACT=<file>), flag off / quote clients unchanged, 3 engines, 320-1280 px.
# SHOTS_DIR=<dir> saves sa-* screenshots at 390 and 1280.
# Then the same chat against the REAL setup-agent handler + engine (tools/setup_agent_browser.ts, bundled by `deno bundle` and
# run in the page; settings go through the mock's update_onboarding_item; only the model is scripted): journey to live, the
# number arriving later, the line going live, Try again, HTTP errors, the server's kill switch = the plain checklist.
qa-setup-agent:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_setup_agent.mjs
	E2E_PORT=$(FREE) DENO=$(DENO) $(NODE) tools/e2e_setup_agent_engine.mjs

# Card / PayPal checkout on the mock backend with brand.json payments.paypal served ON and PayPal's SDK faked locally (nothing
# reaches paypal.com): the portal's final payment + the admin refund. The quote page's PayPal step is in tools/e2e_quote.mjs.
qa-paypal:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_paypal_portal.mjs

# ---------- runtime (Python): pytest + the simulator scenarios (replay) ----------
qa-runtime:
	cd runtime && .venv/bin/python -m pytest -q
	cd runtime && .venv/bin/python -m sim run --all

# ---------- Deno + offline Postgres ----------
qa-deno:
	cd supabase/functions && $(DENO) test -A --node-modules-dir=none .

qa-sql:
	$(DENO_RUN) supabase/tests/offline/run.ts
	$(DENO_RUN) supabase/tests/offline/quote_engine_run.ts
	$(DENO_RUN) supabase/tests/offline/email_events_run.ts
	$(DENO_RUN) supabase/tests/offline/paypal_run.ts
	$(DENO_RUN) supabase/tests/offline/dispatch_run.ts
	$(DENO_RUN) supabase/tests/offline/questionnaire_utm_run.ts
	$(DENO_RUN) supabase/tests/offline/subscriptions_run.ts
	$(DENO_RUN) supabase/tests/offline/paddle_run.ts
	$(DENO_RUN) supabase/tests/offline/onboarding_parity_run.ts
	$(DENO_RUN) supabase/tests/offline/firstring_p2_run.ts
	$(DENO_RUN) supabase/tests/offline/firstring_p3_run.ts
	$(DENO_RUN) supabase/tests/offline/questionnaire_web_only_run.ts
	$(DENO_RUN) supabase/tests/offline/subscription_emails_run.ts
	$(DENO_RUN) supabase/tests/offline/subscription_cancel_yearly_emails_run.ts
	$(DENO_RUN) supabase/tests/offline/retention_runtime_state_run.ts
	$(DENO_RUN) supabase/tests/offline/consent_retention_run.ts
	$(DENO_RUN) supabase/tests/offline/forwarding_self_confirmed_run.ts
	$(DENO_RUN) supabase/tests/offline/forwarding_fast_path_run.ts
	$(DENO_RUN) supabase/tests/offline/call_notice_record_run.ts
	$(DENO_RUN) supabase/tests/offline/setup_agent_run.ts
	$(DENO_RUN) supabase/tests/offline/general_account_run.ts
	$(DENO_RUN) supabase/tests/offline/legal_call_rule_run.ts
	$(DENO_RUN) supabase/tests/offline/setup_agent_playbooks_run.ts
	$(DENO_RUN) supabase/tests/offline/meeting_type_run.ts
	$(DENO_RUN) supabase/tests/offline/apple_calendar_run.ts
	$(DENO_RUN) supabase/tests/offline/appointment_settings_run.ts
	$(DENO_RUN) supabase/tests/offline/release_compose_run.ts
	$(DENO_RUN) supabase/tests/offline/pricing_2026_12_run.ts
	$(DENO_RUN) supabase/tests/offline/pricing_forwarding_compose_run.ts
	$(DENO_RUN) supabase/tests/offline/provisioning_kick_run.ts
	$(DENO_RUN) supabase/tests/offline/number_guards_run.ts
	$(DENO_RUN) supabase/tests/offline/number_on_demand_run.ts
	$(DENO_RUN) supabase/tests/offline/forwarding_verified_number_run.ts
	$(DENO_RUN) supabase/tests/offline/setup_agent_client_budget_run.ts
	$(DENO_RUN) supabase/tests/offline/paddle_trial_guard_run.ts
	$(DENO_RUN) supabase/tests/offline/receptionist_voice_run.ts

# Call forwarding, the fast path (2026-11-29): the forwarding step on the mock backend. Who pays for the line (short list /
# detected), "Only calls I miss" / "Every call", the dial button with Copy and a QR code, the automatic check call and each
# result, Live Voicemail help, the manual test while no check number exists, Connected / Not confirmed yet / Not connected, own
# number, the steps by e-mail, skip + reminder, go-live. The data: tools/carriers_test.py (qa-fast); the check call: qa-runtime
# (test_forwarding_probe.py); the database: qa-sql (forwarding_fast_path_run.ts); the mails: qa-deno. SHOTS_DIR saves fw-* shots.
qa-forwarding:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_forwarding.mjs

# Number guards (2026-12-01, 20261204100500_us_number_guards.sql): the daily limit of automatic number purchases and a failed
# payment hold the number for the owner's approval (customer: "taking longer than usual"; admin e-mail link -> the client with
# "Approve number" focused), and the early release of a never-paid trial number (its own warning, a day of notice, a call
# cancels it), on the mock backend. The database: qa-sql (number_guards_run.ts); the runtime: qa-runtime (test_number_guards.py).
# The number on demand (20261204100700_us_number_on_demand.sql): no purchasable job at sign-up, opening call forwarding asks once,
# the admin's "Buy now", the kill switch (qa-sql: number_on_demand_run.ts; qa-deno: setup_engine_test.ts).
qa-number-guards:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_number_guards.mjs

# Measurement (2026-10-25): no tag loads with empty IDs; with IDs served (mock) GA4 + Meta Pixel load, events fire,
# GPC/DNT blocks everything, no session replay anywhere (Clarity removed 2026-11-27, even a served clarity_id loads nothing),
# the pixel maps funnel events and stays off the quote page, first-touch UTM reaches the questionnaire. Nothing reaches
# Google, Microsoft or Meta.
qa-measure:
	E2E_PORT=$(FREE) $(NODE) tools/e2e_measure.mjs

qa: qa-fast qa-deno qa-sql qa-browser qa-demo qa-start qa-signin qa-admin qa-portal-b7 qa-dispatch qa-appointments qa-phase-a qa-paypal qa-measure qa-subscription qa-firstring-p2 qa-signup qa-setup-agent qa-forwarding qa-number-guards qa-runtime
	@echo "make qa: all checks passed"

# ---------- social (Facebook post bank, social/bank/) ----------
# social-status / social-dry read the real page (needs META_ACCESS_TOKEN or the local meta-ads/.env) and never post.
# social-cards re-renders every card (fonts from Google Fonts, like the site); social-art the page's cover + profile picture;
# social-check lints the bank (offline); social-test runs the poster against a fake page (offline). qa-fast runs the last two.
.PHONY: social-status social-dry social-cards social-art social-check social-test
social-status:
	$(PY) social/fb_post.py --status --dry-run
social-dry:
	$(PY) social/fb_post.py --dry-run
social-cards:
	$(PY) social/bank/render.py
social-art:
	$(PY) social/bank/render.py --page-art
social-check:
	$(PY) social/bank/render.py --self-test
	$(PY) social/bank/render.py --check
social-test:
	$(PY) social/fb_post_test.py
