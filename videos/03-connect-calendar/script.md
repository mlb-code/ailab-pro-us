# 03 · Connect your calendar

target_seconds: 120
status: draft, waiting for the owner's approval · narration in US English · max 120 wpm

> **Summary for the owner:** checklist step "Connect your calendar". Two calendars since 2026-11-29: Google Calendar (sign in with Google; clients are sent to it only after Google approves the app, see the runbook) and Apple Calendar on iCloud (Apple has no sign-in button for calendars: the client creates an app-specific password in their Apple Account and enters it, with their Apple Account email, in the portal form). Calendly was dropped. Two cuts: `google`, `apple`. The video says what the receptionist does in the calendar (only open times inside the set windows; an event with every detail, marked "Booked by AI receptionist"), is honest that Apple does not limit an app-specific password to the calendar, and says what happens if the connection drops (an alert, and calls become messages).

| | |
|---|---|
| Goal | The client connects one calendar in about two minutes and understands what the receptionist will do with it. |
| Plays in | Checklist item 2 "Connect your calendar"; the item text says "Google Calendar or Apple Calendar (iCloud)" |
| Products | `RCP`, `BNDL` |
| Formats | 1920×1080 MP4 per cut + captions |
| CTA | "Connect your calendar" |
| Cuts | `main` (base only, used before the client picks) · `google` · `apple` |

## What exists today (checked in the repo)
- Google: runtime OAuth `GET /oauth/google/start` → Google consent → `GET /oauth/google/callback` → 302 to `{brand.site_url}/start/?calendar=google&result=connected|cancelled|error` (`runtime/app/calendar/routes.py`); the portal shows the result in the calendar step.
- Google scope: `https://www.googleapis.com/auth/calendar.events` only. Events created with `sendUpdates=none`, marked private, text "Booked by AI receptionist" (`runtime/app/calendar/base.py`, `google.py`).
- Apple Calendar (iCloud): no OAuth. The portal form (`site/start/assets/apple-calendar.js`) takes the Apple Account email and an app-specific password, tests the sign-in and stores it encrypted (`runtime/app/calendar/apple.py`). The form shows the steps: account.apple.com → Sign-In and Security → App-Specific Passwords. After saving, the portal shows only "Connected as a…@icloud.com".
- Token refresh failure → tenant flagged `needs_reconnect`, one alert to the owner (email + SMS), bookings fall back to taking a message (report B5).

## Scenes

### S1 · 0:00–0:15 · Why (motion graphics)
- **Visual:** calendar grid; busy blocks grey; two open windows glow amber ("8–12", "12–4").
- **On-screen text:** "Reads busy times · adds new visits"

VO: Your receptionist books jobs straight into your calendar. To do that, it needs to see when you're busy and add new visits.
VO: This takes about two minutes.

### S2 · 0:15–0:28 · The checklist item `[PENDING B7]`
- **Record:** portal **Setup** → "Connect your calendar". Three choices: **Google Calendar**, **Apple Calendar (iCloud)**, **No calendar: take messages only**, under the line "Google Calendar or Apple Calendar (iCloud)".

VO: Open Connect your calendar in your checklist. Pick the calendar you already use: Google or Apple.

### S3 · 0:28–1:10 · Provider steps (one variant per cut)
- **Record (google):** a **test** Google account. Portal → **Connect Google Calendar** → Google account chooser → consent screen showing the app name from `brand.json` `name` and the permission to view and edit events → **Continue** → back on `/start/?calendar=google&result=connected` → "Connected" `[PENDING B7]`. Only after Google verification is approved (see `docs/runbooks/google-oauth-verification.he.md`); before that the consent screen shows an "unverified app" warning and must not be shown to clients.
- **Record (apple):** a **test** Apple Account with two-factor authentication on. account.apple.com → Sign-In and Security → App-Specific Passwords → Generate an app-specific password → name "Receptionist" → copy. Then portal → **Apple Calendar (iCloud)** → Apple Account email + the password → **Test and connect** → "Connected as a…@icloud.com". Blur the password on screen.
- **On-screen text (google):** "Only events: view and edit"
- **On-screen text (apple):** "An app-specific password, not your Apple password" · "Used for your calendar only · stored encrypted · delete it any time"

VO[google]: Click Connect Google Calendar, and choose the Google account that holds your work calendar.
VO[google]: Google shows what we're asking for: permission to view and edit events on your calendars. Nothing else. Click Continue.

VO[apple]: Apple has no sign-in button for calendars, so you make a special password. Open account dot apple dot com, go to Sign-In and Security, and choose App-Specific Passwords.
VO[apple]: Create one, name it Receptionist, and copy it. Back in the portal, enter your Apple Account email, paste the password, and click Test and connect.
VO[apple]: Apple doesn't limit that password to your calendar. We use it only for your calendar, we store it encrypted, and you can delete it any time.

### S4 · 1:10–1:20 · Connected `[PENDING B7]`
- **Record:** portal item 2 with the "Connected" badge and status `done`.

VO: You'll land back in your portal, and the item shows Connected.

### S5 · 1:20–1:45 · What it does with your calendar (screen + motion)
- **Record:** a booked test event in the test calendar (created by the simulator against the real provider in B12/B9, or a motion-graphics mock of the event card until then). Event card shows: customer name, phone, address, job type, notes, "Booked by AI receptionist". Blur nothing real: test data only.

VO: From now on, the receptionist only offers times that are open, inside the time windows you set.
VO: Every job it books shows up as an event with the customer's name, phone, address and job details, marked Booked by AI receptionist.

### S6 · 1:45–1:58 · If the connection drops
- **On-screen text:** "Connection lost → we alert you · calls switch to taking messages"

VO: If the connection ever stops working, we'll let you know, and calls switch to taking messages until you reconnect.

## Production notes
- Use test accounts only (a test Google Workspace user, a test Apple Account). No client calendars on screen, and never a real app-specific password in the recording.
- The same recording session also produces video 90 (Google verification demo).
