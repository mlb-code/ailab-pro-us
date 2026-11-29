# Zapier webhook payloads (runtime, task B6)

One outgoing webhook per tenant (`config.zapier.webhook_url`, https only, no private/loopback IPs).
The tenant picks events in `config.zapier.events`: `lead.created`, `booking.created`, `call.completed`,
`booking.rescheduled`, `booking.cancelled` (the last two only happen with `booking.self_service` on).
The admin "send test" button sends `test.ping`.

## Delivery
- `POST` JSON, `Content-Type: application/json`.
- Headers: `X-Event`, `X-Timestamp` (unix seconds), `X-Idempotency-Key` (= payload `id`),
  `X-Signature: sha256=<hex HMAC-SHA256(secret, X-Timestamp + "." + raw body)>`.
- Secret: per tenant, from `GET /zapier/{slug}/secret` (admin). Verify with a 5-minute window.
- Exactly once per key (call SID, conversation id, or calendar event id). 1 try + 3 retries
  (2 s, 8 s, 30 s) on network errors, 408, 429, 5xx. Other 4xx: no retry. After that: an
  `events` row `zapier.dead_letter` with the payload (shown in admin_daily).

## Envelope
```json
{"id": "lead.created:SM8f2c...", "event": "lead.created", "created_at": "2026-10-12T14:05:00+00:00",
 "tenant": {"slug": "demo-hvac", "business": "Cool Breeze HVAC"}, "data": { }}
```

## `lead.created` (once per conversation, when it has an outcome)
```json
"data": {"channel": "sms", "convo_id": "SM8f2c...", "contact": "+17135550123", "outcome": "message", "urgency": "normal"}
```

## `booking.created` (once per calendar event)
```json
"data": {"channel": "voice", "convo_id": "CA91d...", "contact": "+17135550123", "name": "Dana Miller",
         "address": "2100 Rice Blvd, Houston, TX 77005", "job_type": "AC repair", "urgency": "normal",
         "start": "2026-10-13T08:00:00-05:00", "end": "2026-10-13T12:00:00-05:00",
         "event_id": "frbooking-5f2c9a1e7b3d4c8fa0e1d2c3b4a59687"}
```
`start`/`end` = the arrival window the customer was told.

## `booking.rescheduled` / `booking.cancelled` (once per change; appointment manager, 2026-10-23)
The customer moved or cancelled a visit we booked (by phone or text). Key: `<bookings row id>:<kind>`.
```json
"data": {"channel": "voice", "convo_id": "CA91d...", "contact": "+17135550123", "name": "Tess Brown",
         "job_type": "Maintenance",
         "previous": {"start": "2026-10-13T08:00:00-05:00", "end": "2026-10-13T12:00:00-05:00",
                      "label": "Tuesday Oct 13, 8 AM to 12 PM"},
         "new": {"start": "2026-10-16T12:00:00-05:00", "end": "2026-10-16T16:00:00-05:00",
                 "label": "Friday Oct 16, 12 PM to 4 PM", "event_id": "frbooking-0a1b2c3d4e5f60718293a4b5c6d7e8f9"}}
```
`new` is `null` for `booking.cancelled`. A move is a new calendar event and the removal of the old one, so `event_id`
changes. `event_id` is the calendar's own id: a Google Calendar event id, or for Apple Calendar (iCloud) the event UID
the receptionist wrote (`frbooking-…`).

## `call.completed` (once per call SID)
```json
"data": {"call_sid": "CA91d...", "outcome": "booked", "duration_s": 142, "summary": "AC repair booked for Tue 8-12"}
```
`outcome` is one of `booked`, `message`, `handoff`, `emergency`, `spam`, `abandoned`.

## `test.ping`
```json
"data": {"message": "Test event from your AI receptionist"}
```

Follow Up Boss / Jobber / HubSpot via Zapier: "Webhooks by Zapier → Catch Hook", then map `data.*` fields.

## Real-estate tenants: `qualification` (added 2026-10-23)
When the business is a real-estate tenant, `lead.created` and `booking.created` carry the screening answers the
assistant collected (`qualify_lead`), only the ones the caller gave:
```json
"data": {"channel": "voice", "convo_id": "CA91d...", "contact": "+15125550182", "outcome": "booked", "name": "Chris Kim",
         "qualification": {"intent": "buyer", "area": "East Austin", "timeline": "next 3 months", "price_range": "450k to 700k",
                           "pre_approval": "pre_approved", "has_agent": "no"}}
```
Keys: `intent` (buyer | seller | renter), `area`, `timeline`, `price_range`, `pre_approval` (pre_approved | cash | not_yet),
`property_address`, `has_agent` (yes | no), `email`. `lead.created` also carries `name`, `address`,
`job_type` and `email` when known. Web-chat visitors (ADD-CHAT) have no caller id: `contact` is the phone number (or
e-mail) they typed, `channel` is `"chat"`.

### Follow Up Boss through Zapier
"Webhooks by Zapier -> Catch Hook", then "Follow Up Boss -> Create or Update Contact / Create Event": map
`data.name` -> name, `data.contact` -> phone, `data.qualification.email` -> email, `data.qualification.intent` -> tag,
`data.qualification.*` -> the event message/description, `data.start` (booking) -> appointment. The direct Follow Up
Boss link (no Zapier) is described in docs/follow-up-boss.md.
