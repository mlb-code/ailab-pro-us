-- Appointment manager migrations (20261023100000/100 us_appointments*). One DO block; ALWAYS ends with an error so it rolls back.
-- Success = message starts with APPOINTMENTS_TESTS_PASSED. Offline: deno run -A --node-modules-dir=none supabase/tests/offline/appointments_run.ts
do $$
declare
  ua uuid := gen_random_uuid(); ub uuid := gen_random_uuid(); um uuid := gen_random_uuid();
  ca uuid; cb uuid; ta uuid; tb uuid; tc uuid; td uuid; bpast uuid; bfuture uuid; bmoved uuid; bnew uuid; bb uuid;
  j jsonb; n int; c int := 0; st text;
  cfg jsonb := '{"business":{"timezone":"America/Chicago"},"hours":{"mon":["08:00","17:00"],"tue":["08:00","17:00"],"wed":["08:00","17:00"],"thu":["08:00","17:00"],"fri":["08:00","17:00"],"sat":null,"sun":null}}';
begin
  update private.settings set admin_email = 'appt-admin@example.com' where id = 1;
  insert into auth.users (id, email) values (ua, 'appt-a@example.com'), (ub, 'appt-b@example.com'), (um, 'appt-admin@example.com');
  insert into public.clients (user_id, products, status) values (ua, '{RCP}', 'live') returning id into ca;
  insert into public.clients (user_id, products, status) values (ub, '{RCP}', 'live') returning id into cb;
  insert into public.tenants (client_id, slug, config) values (ca, 'appt-a', cfg) returning id into ta;
  insert into public.tenants (client_id, slug, config) values (cb, 'appt-b', cfg) returning id into tb;

  -- data for October 2026 (America/Chicago) and September (the month before)
  insert into public.calls (tenant_id, call_sid, from_e164, started_at, outcome, job_type, summary) values
    (ta, 'CA1', '+17135550101', '2026-10-05 15:00:00+00', 'booked', 'AC repair', 'booked'),           -- Mon 10:00 local: in hours
    (ta, 'CA2', '+17135550102', '2026-10-06 03:00:00+00', 'message', 'AC repair', 'wants a quote'),   -- Mon 22:00 local: after hours
    (ta, 'CA3', '+17135550103', '2026-10-10 16:00:00+00', 'message', 'Maintenance', 'tune-up'),       -- Saturday: after hours
    (ta, 'CA4', '+17135550104', '2026-10-07 16:00:00+00', 'message', null, 'no job type'),            -- no job type: not listed
    (ta, 'CA5', '+17135550105', '2026-10-08 16:00:00+00', 'message', 'AC repair', 'booked later'),    -- booked later: not listed
    (ta, 'CA6', '+17135550106', '2026-10-08 17:00:00+00', 'spam', 'AC repair', 'x'),
    (ta, 'CA7', '+17135550107', '2026-09-15 15:00:00+00', 'message', 'AC repair', 'september');
  insert into public.bookings (tenant_id, contact_e164, customer_name, job_type, start_at, end_at, status, created_at, confirmed_at) values
    (ta, '+17135550101', 'Mike Smith', 'AC repair', '2026-10-06 13:00:00+00', '2026-10-06 17:00:00+00', 'confirmed', '2026-10-05 15:01:00+00', '2026-10-05 20:00:00+00')
    returning id into bpast;
  insert into public.bookings (tenant_id, contact_e164, customer_name, job_type, start_at, end_at, status, created_at) values
    (ta, '+17135550105', 'Late Booker', 'AC repair', now() + interval '3 days', now() + interval '3 days 4 hours', 'confirmed', '2026-10-09 15:00:00+00')
    returning id into bfuture;
  insert into public.bookings (tenant_id, contact_e164, customer_name, job_type, start_at, end_at, status, created_at) values
    (ta, '+17135550109', 'Moved Twice', 'Maintenance', '2026-10-20 13:00:00+00', '2026-10-20 17:00:00+00', 'rescheduled', '2026-10-12 15:00:00+00')
    returning id into bmoved;
  insert into public.bookings (tenant_id, contact_e164, customer_name, job_type, start_at, end_at, status, created_at, rescheduled_from_id) values
    (ta, '+17135550109', 'Moved Twice', 'Maintenance', '2026-10-22 13:00:00+00', '2026-10-22 17:00:00+00', 'confirmed', '2026-10-13 15:00:00+00', bmoved)
    returning id into bnew;
  insert into public.bookings (tenant_id, contact_e164, customer_name, start_at, status, created_at) values
    (ta, '+17135550110', 'Cancelled', '2026-10-21 13:00:00+00', 'cancelled', '2026-10-14 15:00:00+00'),
    (ta, '+17135550111', 'September', '2026-09-21 13:00:00+00', 'confirmed', '2026-09-14 15:00:00+00');
  insert into public.bookings (tenant_id, contact_e164, customer_name, start_at, status, created_at) values
    (tb, '+17135550199', 'Other tenant', now() - interval '1 day', 'confirmed', now() - interval '2 days') returning id into bb;
  insert into public.events (actor, entity, entity_id, type, created_at) values
    ('runtime', 'tenant', ta, 'appointment.rescheduled', '2026-10-13 15:00:00+00'),
    ('runtime', 'tenant', ta, 'appointment.cancelled', '2026-10-14 15:00:00+00'),
    ('runtime', 'tenant', ta, 'appointment.confirmed', '2026-10-05 20:00:00+00'),
    ('runtime', 'tenant', tb, 'appointment.cancelled', '2026-10-14 15:00:00+00');

  -- new statuses exist; columns exist
  select count(*) into n from pg_enum e join pg_type t on t.oid = e.enumtypid where t.typname = 'booking_status' and e.enumlabel in ('rescheduled', 'no_show');
  if n <> 2 then raise exception 'FAIL booking_status values (%)', n; end if; c := c + 1;

  -- ---------------------------------------------------------------- call-back list: last 30 days (20261204100600)
  -- tenant C (client A), fixed dates; the list is read at 04:00 Chicago on Dec 1 2026 (2026-12-01 10:00 UTC)
  insert into public.tenants (client_id, slug, config) values (ca, 'appt-c', cfg) returning id into tc;
  insert into public.calls (tenant_id, call_sid, from_e164, started_at, outcome, job_type, summary) values
    (tc, 'CC1', '+17135550201', '2026-12-01 05:30:00+00', 'message', 'AC repair', 'last day of November'),   -- Nov 30 23:30 local
    (tc, 'CC2', '+17135550202', '2026-10-31 15:00:00+00', 'message', 'AC repair', 'older than 30 days'),     -- Oct 31 10:00 local
    (tc, 'CC3', '+17135550203', '2026-11-01 15:00:00+00', 'message', 'Maintenance', 'within 30 days'),       -- Nov 1 09:00 local
    (tc, 'CC4', '+17135550204', '2026-11-30 16:00:00+00', 'message', 'AC repair', 'booked later'),           -- Nov 30, booked Dec 1
    (tc, 'CC5', '+17135550205', '2026-11-20 16:00:00+00', 'message', null, 'no job type'),
    (tc, 'CC6', '+17135550206', '2026-11-25 16:00:00+00', 'handoff', 'AC repair', 'handoff, not a message'),
    (tc, 'CC7', '+17135550207', '2026-12-01 11:00:00+00', 'message', 'AC repair', 'after the reading time');  -- Dec 1 05:00 local
  insert into public.bookings (tenant_id, contact_e164, customer_name, start_at, status, created_at) values
    (tc, '+17135550204', 'Came back', '2026-12-03 15:00:00+00', 'confirmed', '2026-12-01 08:00:00+00');
  j := private.results_call_back(tc, '2026-12-01 10:00:00+00');
  if (select array_agg(x ->> 'phone' order by o) from jsonb_array_elements(j) with ordinality a(x, o)) <> array['+17135550201', '+17135550203'] then
    raise exception 'FAIL rolling call-back list on the 1st %', j; end if; c := c + 1;
  -- the window is 30 days on the local clock: Nov 1 04:00 local (10:00 UTC) is in, a minute before is out
  insert into public.calls (tenant_id, call_sid, from_e164, started_at, outcome, job_type, summary) values
    (tc, 'CC8', '+17135550208', '2026-11-01 10:00:00+00', 'message', 'AC repair', 'exactly 30 days'),
    (tc, 'CC9', '+17135550209', '2026-11-01 09:59:00+00', 'message', 'AC repair', '30 days and a minute');
  j := private.results_call_back(tc, '2026-12-01 10:00:00+00');
  if not (j @> '[{"phone": "+17135550208"}]') or j @> '[{"phone": "+17135550209"}]' or jsonb_array_length(j) <> 3 then
    raise exception 'FAIL 30-day boundary %', j; end if; c := c + 1;
  -- a past month (p_month) reads the 30 days before the end of that month
  j := private.results_call_back(tc, '2026-11-01 05:00:00+00');   -- Nov 1 00:00 local = end of October
  if (select array_agg(x ->> 'phone') from jsonb_array_elements(j) x) <> array['+17135550202'] then
    raise exception 'FAIL call-back list at the end of October %', j; end if; c := c + 1;
  -- tenant D (client A): the same through client_results on the real clock; a message 29 days ago is listed even
  -- when it falls in the previous month, one 31 days ago is not
  insert into public.tenants (client_id, slug, config) values (ca, 'appt-d', cfg) returning id into td;
  insert into public.calls (tenant_id, call_sid, from_e164, started_at, outcome, job_type, summary) values
    (td, 'CD1', '+17135550301', now() - interval '29 days', 'message', 'AC repair', '29 days ago'),
    (td, 'CD2', '+17135550302', now() - interval '31 days', 'message', 'AC repair', '31 days ago'),
    (td, 'CD3', '+17135550303', now() - interval '1 hour', 'message', 'AC repair', 'an hour ago');

  -- ---------------------------------------------------------------- client A
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object('sub', ua, 'role', 'authenticated')::text, true);
  j := public.client_results(ta, '2026-10');
  if (j ->> 'calls_answered')::int <> 5 then raise exception 'FAIL calls_answered %', j; end if; c := c + 1;
  if (j ->> 'after_hours_calls')::int <> 2 then raise exception 'FAIL after_hours_calls %', j; end if; c := c + 1;
  -- booked: Mike + Late Booker + the original of the moved one (replacement not double counted); cancelled excluded
  if (j ->> 'booked')::int <> 3 then raise exception 'FAIL booked %', j; end if; c := c + 1;
  if (j ->> 'messages')::int <> 4 then raise exception 'FAIL messages %', j; end if; c := c + 1;
  if (j ->> 'confirmations')::int <> 1 or (j ->> 'reschedules')::int <> 1 or (j ->> 'cancellations')::int <> 1 then
    raise exception 'FAIL appointment counts %', j; end if; c := c + 1;
  if (j -> 'previous' ->> 'month') <> '2026-09' or (j -> 'previous' ->> 'booked')::int <> 1 or (j -> 'previous' ->> 'messages')::int <> 1 then
    raise exception 'FAIL previous month %', j -> 'previous'; end if; c := c + 1;
  if jsonb_array_length(j -> 'worth_calling_back') <> 2 then raise exception 'FAIL worth_calling_back %', j -> 'worth_calling_back'; end if; c := c + 1;
  if (j -> 'worth_calling_back' -> 0 ->> 'phone') <> '+17135550103' then raise exception 'FAIL newest first %', j -> 'worth_calling_back'; end if; c := c + 1;
  if j -> 'est_value_usd' <> 'null'::jsonb then raise exception 'FAIL est value without avg %', j; end if; c := c + 1;
  -- average job value -> estimated value; range checked; stored under the runtime's key
  j := public.client_set_avg_job_value(ta, 350);
  j := public.client_results(ta, '2026-10');
  if (j ->> 'est_value_usd')::numeric <> 1050 then raise exception 'FAIL est value %', j; end if; c := c + 1;
  begin perform public.client_set_avg_job_value(ta, 0); raise exception 'FAIL avg 0 accepted';
  exception when others then if sqlerrm <> 'avg_job_value_range' then raise; end if; end; c := c + 1;
  begin perform public.client_set_avg_job_value(tb, 100); raise exception 'FAIL set B avg';
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform public.client_results(tb, null); raise exception 'FAIL A read B results';
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform public.client_results(ta, 'oct'); raise exception 'FAIL bad month accepted';
  exception when others then if sqlerrm <> 'bad_month' then raise; end if; end; c := c + 1;
  -- no-show: past visit only, own tenant only, undo
  j := public.client_mark_no_show(bpast, true);
  select status::text into st from public.bookings where id = bpast;
  if st <> 'no_show' then raise exception 'FAIL no_show not set (%)', st; end if; c := c + 1;
  j := public.client_results(ta, '2026-10');
  if (j ->> 'no_shows')::int <> 1 or (j ->> 'booked')::int <> 3 then raise exception 'FAIL no_show counts %', j; end if; c := c + 1;
  j := public.client_mark_no_show(bpast, false);
  select status::text into st from public.bookings where id = bpast;
  if st <> 'confirmed' then raise exception 'FAIL no_show undo (%)', st; end if; c := c + 1;
  begin perform public.client_mark_no_show(bfuture, true); raise exception 'FAIL future visit marked';
  exception when others then if sqlerrm <> 'visit_not_started' then raise; end if; end; c := c + 1;
  begin perform public.client_mark_no_show(bmoved, true); raise exception 'FAIL moved visit marked';
  exception when others then if sqlerrm <> 'bad_status' then raise; end if; end; c := c + 1;
  begin perform public.client_mark_no_show(bb, true); raise exception 'FAIL marked B booking';
  exception when insufficient_privilege then null; end; c := c + 1;
  select count(*) into n from public.events where entity_id = ta and type in ('booking_no_show', 'booking_no_show_undone') and client_visible;
  if n <> 2 then raise exception 'FAIL no-show events (%)', n; end if; c := c + 1;
  -- clients still cannot write bookings or read runtime_state directly
  begin update public.bookings set status = 'no_show' where id = bpast; get diagnostics n = row_count;
    if n > 0 then raise exception 'FAIL direct booking update'; end if;
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform 1 from public.runtime_state; raise exception 'FAIL client reads runtime_state';
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform private.results_month(ta, now(), now()); raise exception 'FAIL client ran private.results_month';
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform private.results_call_back(ta, now()); raise exception 'FAIL client ran private.results_call_back';
  exception when insufficient_privilege then null; end; c := c + 1;
  -- call-back list through client_results (current month, real clock): last 30 days, across the month boundary
  j := public.client_results(td, null);
  if not (j -> 'worth_calling_back' @> '[{"phone": "+17135550301"}]') or not (j -> 'worth_calling_back' @> '[{"phone": "+17135550303"}]')
     or j -> 'worth_calling_back' @> '[{"phone": "+17135550302"}]' or jsonb_array_length(j -> 'worth_calling_back') <> 2 then
    raise exception 'FAIL client_results rolling call-back list %', j -> 'worth_calling_back'; end if; c := c + 1;
  if (j -> 'worth_calling_back' -> 0 ->> 'phone') <> '+17135550303' then raise exception 'FAIL rolling list newest first %', j -> 'worth_calling_back'; end if; c := c + 1;
  -- the month numbers stay calendar-month: December has only the 05:00 call of Dec 1; Nov 30 23:30 local counts in November
  j := public.client_results(tc, '2026-12');
  if (j ->> 'messages')::int <> 1 or (j -> 'previous' ->> 'month') <> '2026-11' or (j -> 'previous' ->> 'messages')::int <> 7 then
    raise exception 'FAIL month numbers with the rolling list %', j; end if; c := c + 1;

  -- ---------------------------------------------------------------- admin: may read any tenant
  perform set_config('request.jwt.claims', json_build_object('sub', um, 'role', 'authenticated')::text, true);
  j := public.client_results(tb, '2026-10');
  if (j ->> 'cancellations')::int <> 1 then raise exception 'FAIL admin results B %', j; end if; c := c + 1;

  -- ---------------------------------------------------------------- anon: nothing
  perform set_config('role', 'anon', true);
  perform set_config('request.jwt.claims', json_build_object('role', 'anon')::text, true);
  begin perform public.client_results(ta, null); raise exception 'FAIL anon ran client_results';
  exception when insufficient_privilege then null; end; c := c + 1;
  begin perform public.client_mark_no_show(bpast, true); raise exception 'FAIL anon ran client_mark_no_show';
  exception when insufficient_privilege then null; end; c := c + 1;

  raise exception 'APPOINTMENTS_TESTS_PASSED (% checks)', c;
end $$;
