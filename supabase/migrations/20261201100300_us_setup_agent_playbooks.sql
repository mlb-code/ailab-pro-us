-- Setup assistant playbooks (2026-11-28): one playbook per conversation, stored on the conversation row, and the stop for
-- audiences we don't serve (health, therapy, legal, veterinary, collections).
--
--   public.setup_conversations.playbook          the playbook id (config/setup_playbooks); 'legacy' = a conversation that
--                                                existed before this migration (today's wording, nothing chosen); null = a
--                                                new conversation whose playbook is not chosen yet
--   public.setup_conversations.playbook_source   signup_niche | business_name | opening_question | fallback | correction | legacy
--   public.setup_conversations.excluded_audience  the excluded audience id once the assistant stopped (final)
--   public.setup_agent_set_playbook(conversation, lock, playbook, source, excluded)   service role only, lock holder only:
--        chosen once; ONE correction (source 'correction'); an exclusion is final, logs the admin event
--        'setup_agent_excluded' and queues one admin e-mail per client; a legacy row never changes
--
-- Additive and idempotent: three nullable columns (existing rows get 'legacy' through a column default that is dropped
-- right after, so new rows start null), one new function. No existing function, policy or row is replaced or rewritten
-- (in particular private.onboarding_patch is untouched). Applying it twice is a no-op.
set check_function_bodies = off;

alter table public.setup_conversations add column if not exists playbook text default 'legacy'
  check (playbook ~ '^[a-z_]{2,40}$');
alter table public.setup_conversations alter column playbook drop default;
alter table public.setup_conversations add column if not exists playbook_source text default 'legacy'
  check (playbook_source in ('legacy', 'signup_niche', 'business_name', 'opening_question', 'fallback', 'correction'));
alter table public.setup_conversations alter column playbook_source drop default;
alter table public.setup_conversations add column if not exists excluded_audience text check (excluded_audience ~ '^[a-z_]{2,40}$');
comment on column public.setup_conversations.playbook is 'Setup assistant playbook id (config/setup_playbooks); legacy = from before playbooks; null = not chosen yet';
comment on column public.setup_conversations.excluded_audience is 'Set when the setup assistant stopped for an audience we do not serve yet (final)';

create or replace function public.setup_agent_set_playbook(p_conversation uuid, p_lock uuid, p_playbook text, p_source text,
                                                           p_excluded text default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare cv public.setup_conversations; cl public.clients;
begin
  perform private.require_service();
  cv := private.setup_agent_held(p_conversation, p_lock);
  if p_source is null or p_source not in ('signup_niche', 'business_name', 'opening_question', 'fallback', 'correction') then
    raise exception 'bad_input' using errcode = 'P0001'; end if;
  if cv.excluded_audience is not null or cv.playbook = 'legacy' then raise exception 'playbook_final' using errcode = 'P0001'; end if;
  if p_excluded is not null then
    if p_excluded !~ '^[a-z_]{2,40}$' then raise exception 'bad_input' using errcode = 'P0001'; end if;
    update public.setup_conversations c set excluded_audience = p_excluded, last_activity_at = now() where c.id = cv.id;
    select * into cl from public.clients x where x.id = cv.client_id;
    perform private.log_event('client', cl.id, cv.user_id, 'setup_agent_excluded',
      jsonb_build_object('audience', p_excluded, 'source', p_source, 'playbook', cv.playbook), false);
    perform private.enqueue_email_safe('admin_provisioning_alert', 'admin_provisioning_alert:setup_agent:excluded:' || cl.id::text,
      'client', cl.id, cv.user_id, jsonb_build_object('step', 'setup_agent_excluded',
        'error', 'Setup assistant stopped: the business looks like "' || p_excluded || '", an audience we do not serve yet. Contact the owner about their options.'));
  else
    if p_playbook is null or p_playbook !~ '^[a-z_]{2,40}$' or p_playbook = 'legacy' then raise exception 'bad_input' using errcode = 'P0001'; end if;
    if (p_source = 'correction' and (cv.playbook is null or cv.playbook_source = 'correction'))
       or (p_source <> 'correction' and cv.playbook is not null) then
      raise exception 'playbook_final' using errcode = 'P0001';
    end if;
    update public.setup_conversations c set playbook = p_playbook, playbook_source = p_source where c.id = cv.id;
  end if;
  select * into cv from public.setup_conversations c where c.id = p_conversation;
  return jsonb_build_object('playbook', cv.playbook, 'source', cv.playbook_source, 'excluded', cv.excluded_audience);
end $$;

revoke all on function public.setup_agent_set_playbook(uuid, uuid, text, text, text) from public, anon, authenticated;
grant execute on function public.setup_agent_set_playbook(uuid, uuid, text, text, text) to service_role;
