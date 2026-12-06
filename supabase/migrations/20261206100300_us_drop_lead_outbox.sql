-- The public `lead` Edge Function is removed (security review 2026-12-06): it ran without a JWT, could send the
-- "fixed-quote link" e-mail to any address as a transactional message, and its rate limit trusted a client-supplied
-- header. No page used it and public.leads never had a row. This drops the trigger that turned a leads row into that
-- e-mail, and its function (nothing else calls it). The table public.leads and its policies stay (no data is dropped).
-- Deleting the deployed function itself is a separate deploy step (supabase functions delete lead, or the dashboard).
-- Roll back: recreate private.leads_to_outbox() and the trigger from 20261011100500_us_email_events.sql.
set check_function_bodies = off;

drop trigger if exists leads_to_outbox on public.leads;
drop function if exists private.leads_to_outbox();
