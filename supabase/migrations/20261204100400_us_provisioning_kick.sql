-- The receptionist number right after sign-up (2026-12-01, the first real customer): a new subscription queues a 'number' job
-- in public.provisioning_jobs (private.provision_client), but the number was only bought at the runtime's next cron tick
-- (POST /jobs/tick, every 10 minutes). With the short setup (about 3 minutes) every customer reached the forwarding step before
-- the number existed. Now the moment a 'number' job becomes due (queued, re-queued by "Retry" in the admin, or a held job
-- released), this trigger kicks the runtime through the Edge Function events-dispatch (task 'provision'), which calls the
-- runtime's POST /jobs/provision with RUNTIME_ADMIN_TOKEN. The kick is sent by pg_net after the transaction commits (a rolled
-- back sign-up sends nothing), never blocks or fails the write that queued the job (no Vault secrets, pg_net missing or any
-- error = no kick), and the cron tick stays the fallback and the retry. The runtime claims a job atomically before buying,
-- so a kick plus the tick, or two kicks, never buy two numbers; TWILIO_PROVISION_LIVE / dry run stay the runtime's guards.
-- Not kicked: a job waiting for its retry time (next_attempt_at in the future: the runtime's own backoff), a 'held' job
-- (duplicate trial, dry run), any status change other than into 'pending', and 'golive_sim' jobs.
-- Roll back: drop trigger if exists provisioning_jobs_kick on public.provisioning_jobs;
set check_function_bodies = off;

create or replace function private.kick_provisioning(p_job uuid) returns bigint
language plpgsql security definer set search_path = '' as $$
begin
  return private.call_edge_function('events-dispatch', jsonb_build_object('task', 'provision', 'job_id', p_job));
exception when others then
  return null;   -- never in the way of the subscription write: the runtime's cron tick picks the job up
end $$;

create or replace function private.provisioning_jobs_kick() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if new.kind = 'number' and new.status = 'pending'
     and (new.next_attempt_at is null or new.next_attempt_at <= now())
     and (tg_op = 'INSERT' or old.status is distinct from 'pending') then
    perform private.kick_provisioning(new.id);
  end if;
  return null;
end $$;

drop trigger if exists provisioning_jobs_kick on public.provisioning_jobs;
create trigger provisioning_jobs_kick after insert or update of status on public.provisioning_jobs
  for each row execute function private.provisioning_jobs_kick();

revoke all on function private.kick_provisioning(uuid), private.provisioning_jobs_kick() from public, anon, authenticated;
grant execute on function private.kick_provisioning(uuid) to service_role;
