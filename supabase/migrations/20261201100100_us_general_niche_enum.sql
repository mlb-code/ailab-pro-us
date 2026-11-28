-- General account type (2026-11-28): the new niche value. Its own file on purpose: Postgres cannot use an enum value in
-- the same transaction that added it, and the next migration (20261201100200_us_general_account.sql) inserts it into
-- private.niches. Additive and idempotent; no existing row changes.
alter type public.niche add value if not exists 'general';
