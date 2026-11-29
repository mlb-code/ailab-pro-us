-- Apple iCloud Calendar (2026-11-29): the credential provider value. Its own file on purpose: Postgres cannot use an enum
-- value in the same transaction that added it (the next migration, 20261202100100_us_apple_calendar.sql, is the one whose
-- functions meet it at run time). Additive and idempotent; no existing row changes.
alter type public.cred_provider add value if not exists 'apple';
