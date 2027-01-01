# tools/

QA and build tooling. Run everything from the repo root. Python tools are stdlib-only unless noted;
Node tools need `npm install` once (Playwright 1.63.0 uses the browsers already in `~/Library/Caches/ms-playwright`;
Puppeteer is configured never to download Chrome, see `.puppeteerrc.cjs`).

| Tool | What it does |
|---|---|
| `serve.sh` / `serve.py` | `make serve`: static server on http://localhost:8787 for `site/`, plus `tools/fixtures/` at `/__fixture__/`. |
| `overflow.mjs` | Loads URLs at 375/390/414/1280 in Chromium, WebKit, Firefox. Fails on `scrollWidth > innerWidth` or any console error. `--self-test` proves pass + fail paths with its own server. Options: `--engines`, `--widths`, `--allow-console <regex>`, `--json`. |
| `check_secrets.py` | Secrets scan (Anthropic, Supabase, Resend, Twilio, private keys, …). Masks findings, never opens `.secrets.env`/`.env*`/`*.p8`. `--self-test`. |
| `check_hardcoded.py` | Flags brand values (from `config/brand.json`) and price-book dollar amounts typed into source files. Generated files (`generated-by: tools/` marker) and `.md` only get warnings for amounts not in the price book. Pragma: `hardcoded-ok`. `--self-test`. |
| `sync_config.py` | Validates `config/` and copies `brand.json` + `pricebook.json` to `site/assets/`, `supabase/functions/_shared/`, `runtime/app/`. `--check` = drift report. |
| `asset_version.py` | Cache busting (GitHub Pages caches every file 10 min): every local `<script src>` / `<link rel=stylesheet>` in `site/**/*.html` gets `?v=<sha256[:10]>` of the file, and JS that fetches/imports site files carries a `/*asset-v*/{"/assets/brand.json":"…"}/*/asset-v*/` map filled with the same hashes. `make assets` (also run by `sync_config.py` and `build_landing.py`) stamps; `--check` (in `make qa-fast`) fails on any stale reference. After editing site JS/CSS by hand: `make assets`. |
| `pricebook_test.py` | Parses `docs/PRICEBOOK.md` tables and rules, diffs them against `config/pricebook.json`, validates the schema, checks integrations/niches. |
| `paddle_gate.py` | Paddle publish gate (2026-11-29): with `brand.json payments.paddle.enabled` true, every plan the price book sells needs Paddle price ids (`prices.<CODE>.trial` / `.paid`, per env: production block or `sandbox`) made for the price book's numbers (`monthly_cents`, `trial_days`; `annual` too while yearly billing is on). Strict (no flag) in the Pages deploy (`.github/workflows/pages.yml`): fails with the list of prices to create. `--report` in `make qa-fast` prints the same list and passes; `--self-test` checks the rule. The sign-up (`signup.js paddleOn`) and the Edge Functions (`paddle.ts paddleReady` / `priceId`) apply the same rule, so an id made for an older price is never used. |
| `landing_test.py` | Reviews rule (in `make qa-fast`): renders the landing pages with 0, 1 and 2 reviews; the "What clients say" section appears only with >= 2 approved (`consent: true`) reviews in `site/_content/reviews.json`; the "What a call sounds like" sample strip always shows; no "your review here" placeholders. |
| `schema_lite.py` | Tiny JSON Schema subset validator used by the two scripts above. |
| `cdp-shots.mjs` | Headless Chrome screenshots with real mouse-wheel scrolling: `node tools/cdp-shots.mjs <url> qa-shots/x/d 1440 900 0 9333 '[0,900,1800]'` (mobile: `390 844 1`). Exit 1 on console errors. |
| `cdp-eval.mjs` / `cdp-eval-m.mjs` | Load a page (desktop / 390px touch) and print the JSON result of a JS expression. |
| `e2e_start.mjs` | Client portal E2E on the mock backend (Puppeteer, own server on `E2E_PORT`, default 8931): sign-in, branches, autosave/resume, submit lock, isolation between clients, portal tabs. |
| `overflow_start.mjs` | Overflow + console gate for every signed-in portal screen and questionnaire step (5 paths) in Chromium/WebKit/Firefox at 375/390/414/1280 (own server, default 8932). |
| `e2e_admin.mjs` | Owner admin (`/start/admin/`, Hebrew RTL) E2E on the mock backend (Puppeteer, default port 8941): access control, quote editing via price-book codes only, FOUNDING, manual-price gate, approve-and-send, clients/payments, retainer queue, notes never reach the client, overflow. |
| `overflow_admin.mjs` | Overflow + console gate for every admin tab and detail in Chromium/WebKit/Firefox at 375/390/414/1280 (default port 8942). |
| `e2e_phase_a.mjs` | A10 phase-A gate (`make qa-phase-a`): full RCP sale journey on the mock backend at 390 + 1280 (landing → sign-in → questionnaire → admin draft/send → quote page accept → deposit → 7-step checklist → go-live gate → final payment), plus WEB (deposit link, no quote) and real-estate branches. Fails on console errors, overflow or any live Supabase/Anthropic/Resend call. Own server on `E2E_PORT` (default: free port). |
| `e2e_paypal_portal.mjs` | Card / PayPal checkout after the quote page (`make qa-paypal`): `brand.json` served with `payments.paypal` on, PayPal's JS SDK faked locally (any other paypal.com request fails): portal final payment (go-live step + Billing), admin PayPal ids, refund button + Hebrew confirm, 7-day rule, pay-method default. The quote page's PayPal step is tested in `e2e_quote.mjs`. |
| `e2e_setup_agent.mjs` | Setup assistant chat (`make qa-setup-agent`): the Setup tab's chat on the mock backend (`brand.json` served with `setup_agent.enabled` on; `site/start/assets/mock/setup-script.js` answers like the `setup-agent` Edge Function): whole home-services journey, corrections, calendar OAuth return, forwarding test + self-confirm, go-live, every failure (`?mock_setup_fail=`), offline, keyboard-only, on-screen keyboard (visualViewport), contract v1 (JSON Schema from `site/assets/setup_contract.json` or `SETUP_CONTRACT=<file>`), flag off and quote clients unchanged, overflow 320-1280 in Chromium/WebKit/Firefox. `SHOTS_DIR=<dir>` saves screenshots. |
| `e2e_setup_agent_engine.mjs` | Setup assistant chat against the REAL `setup-agent` Edge Function (`make qa-setup-agent`, second step): `tools/setup_agent_browser.ts` (handler, turn engine, in-memory store, scripted model) is bundled with `deno bundle` and runs in the page behind `Backend.setupChat`, through backend.js's own Supabase adapter; settings are written through the mock's `update_onboarding_item`. Chromium (wire `compact`): journey from the greeting to live, a correction, a refused save, "Edit manually" + `forms_saved`, Google OAuth return, the number arriving later and the line going live (resume), Try again with the same `client_turn_id`, 400 / 403 / 429 as the page sees them, the server's kill switch = the plain checklist. WebKit (wire `json`): card, typed yes, reload. Every request and answer is checked against `setup_contract.json`. |
| `us_setup.py` | A2: one-command Supabase setup for `ailab-us` (create in a Free org, us-east-1; migrations; remote RLS test; auth; Vault + function secrets; functions; cron; writes `site/assets/config.js`). `--dry-run` (no network), `--plan` (read-only), `--create`, `--ref`, `--org`, `--only a,b`, `--self-test`. Secrets only from `.secrets.env`. Runbook: `docs/runbooks/supabase-us-setup.he.md`. Opt-in `--only paypal [--paypal-env sandbox\|live] [--paypal-enable \| --paypal-disable]`: PayPal keys check, webhook, the 4 `PAYPAL_*` function secrets, `config/brand.json payments.paypal`. |
| `us_setup_check.py` | Verifies the real project: RLS everywhere, no anon grants, `ping()`, cron jobs, `delete from auth.users` from a pg_cron job. |
| `us_setup_test.py` | Offline tests for both (fake Management API): `python3 tools/us_setup.py --self-test`. |
| `grid.py` | Tile screenshots into one sheet: `python3 tools/grid.py qa-shots/x/d 3 qa-shots/x/grid.png` (needs Pillow). |

Make targets: `make serve`, `make secrets`, `make qa-start`, `make qa` (static checks + browser checks; later tasks add their suites).
Chrome binary for the CDP tools: `CHROME_PATH` env or the standard macOS/Linux locations. Screenshots go to `qa-shots/` (gitignored).

## Articles

`tools/build_landing.py` builds one page per file in `site/_content/articles/<slug>.json` at `/articles/<slug>/`, and the
list at `/articles/`. While the folder has no article, nothing is built: no list page, no footer link ("Articles" in
`_shared.json` is hidden), nothing in the sitemap. An article goes in only after the founder approved its text.
The sample that shows every field is `tools/fixtures/articles/sample-article.json`; it is a test fixture and is never
published (`make qa-browser` writes its pages to `tools/fixtures/_preview/`, which git ignores).

Every text is filled from config through the tokens listed in `site/_content/_shared.json` (`{product}`, `{brand}`,
`{from_price}`, `{price:FR_PRO.monthly}`, `{minutes:FR_PRO}`, `{plan:FR_PRO}`, `{trial_days}`, `{trial_minutes}` ...).
An outside figure (a market price, a pay statistic) is typed as it is, next to its source mark; only when it equals one
of our own prices does it go into `config/article_figures.json` with its source and come back as `{fig_<key>}`.
Never type the product name, a price of ours or a plan limit: `check_hardcoded.py` and the build reject it. An unknown
token, a link to a page that does not exist, or the product name written as two words stops the build.

| Field | Required | What it is |
|---|---|---|
| `slug` | yes | The file name without `.json`: lowercase words joined by hyphens. The address is `/articles/<slug>/`. |
| `seo.title`, `seo.description` | yes | The title tag and the meta description. `seo.og_title` is optional (default: `h1`). |
| `h1` | yes | The one heading of the page; also the Article headline and the title on the list page. |
| `lead` | yes | The direct answer: one or two sentences under the heading. |
| `summary` | no | One line for the list page (default: `seo.description`). |
| `published`, `updated` | yes | `YYYY-MM-DD`. `updated` is shown only when it differs. |
| `og_image` | no | An existing image under `/assets/og/` (default: the product's). |
| `sections` | yes | A list of `{ "id", "h2", "blocks" }`. `id` is the anchor (not `main`, `faq`, `sources`, `related`). |
| `intro` | no | Blocks between the title tile and the first heading (a second opening paragraph). |
| `faq` | no | A list of `{ "q", "a" }`. Shown on the page and, word for word, in the FAQPage data. `faq_title` sets the heading (default "Questions and answers"). |
| `closing` | no | One more section `{ "id", "h2", "blocks" }`, shown after the FAQ and before the sources. |
| `sources` | no | A list of `{ "label", "url" (https), "read": "YYYY-MM-DD" }`, shown as the label linked and "Read <date>". With `"text"`, that text is shown instead, as written; it must contain the url and the date as "January 1, 2027". `[1]` in the prose links to source 1. |
| `sources_note` | no | Paragraphs under the list of sources (or alone, when the article cites none). |
| `links` | no | Related pages of this site: `{ "label", "href": "/pricing/" }`. |

A block is exactly one of:

- `{ "p": "..." }`: a paragraph.
- `{ "list": ["...", "..."] }`: bullets. `{ "steps": [...] }`: a numbered list.
- `{ "table": { "caption": "...", "head": ["A", "B"], "rows": [["a1", "b1"], ["a2", "b2"]] } }`: the first cell of a row
  is its header; every row is as wide as `head`.
- `{ "plans_table": "short" }` (or `"full"`): the plans, straight from the price book.

Inline markup in `p`, list items, table cells, `h2`, `lead` and FAQ answers: `**bold**`, `[label](/path/)` or
`[label](https://...)`, and `[n]` for source number n. A table's `caption` is its name for screen readers; it is not
shown. The approved words of every published article are pinned in `tools/fixtures/articles-expected/<slug>.txt`. Nothing else: no HTML, no headings inside a block. From a Markdown draft: the front matter
becomes `slug`, `seo`, `h1`, `lead`, the dates; each `## heading` becomes a section; paragraphs, `-` lists, `1.` lists
and the table become blocks in order; a "FAQ" section becomes `faq`, a "Sources" section `sources`; a number of ours
becomes its token. The header and footer are added by the template. An article page has no shared closing strip ("Try it free"): it ends
with its own `closing` section and its sources. The list page `/articles/` keeps the strip.

Data for search engines: Article (author and publisher are the Organization; no person), BreadcrumbList, and FAQPage when
there is a FAQ.
