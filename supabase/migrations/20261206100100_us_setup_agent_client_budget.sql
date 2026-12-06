-- Setup assistant: a daily budget per account (security review 2026-12-06). On top of 20261201100000_us_setup_agent.sql.
-- Before, only the global daily budget (private.settings.setup_agent_daily_budget_usd, 30) existed, so one customer could use
-- it up and switch the assistant off for every other customer that day. Now setup_agent_begin_turn also refuses a turn that
-- needs the model once THIS conversation (one per client) has spent setup_agent_client_daily_budget_usd (default 3) today
-- (UTC): {error: 'budget', scope: 'client'}. The customer gets the same "use the forms for now" fallback as for the global
-- budget; it is not an outage, so no admin alert and no global pause. 0 = no per-account cap.
-- setup_agent_begin_turn is the 20261201100000 body plus that one check (marked below). Additive and idempotent.
-- Roll back: restore public.setup_agent_begin_turn from 20261201100000_us_setup_agent.sql, drop the column and the helper.
set check_function_bodies = off;

alter table private.settings add column if not exists setup_agent_client_daily_budget_usd numeric not null default 3
  check (setup_agent_client_daily_budget_usd >= 0);

-- today's (UTC) spend of one conversation
create or replace function private.setup_agent_conv_spent_today(p_conversation uuid) returns numeric
language sql stable security definer set search_path = '' as $$
  select coalesce(sum(m.cost_usd), 0) from public.setup_messages m
   where m.conversation_id = p_conversation and m.cost_usd is not null
     and m.created_at >= (date_trunc('day', now() at time zone 'utc') at time zone 'utc')
$$;
revoke all on function private.setup_agent_conv_spent_today(uuid) from public, anon, authenticated;

create or replace function public.setup_agent_begin_turn(p_conversation uuid, p_user uuid, p_client_turn_id text, p_role text,
                                                         p_text text, p_blocks jsonb default '[]'::jsonb,
                                                         p_needs_model boolean default true) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  cv public.setup_conversations; m public.setup_messages; sw jsonb; v_seq int; v_retry boolean := false; nxt int;
  replies jsonb; n_min int; n_hour int; n_day int; n_all int; tok uuid; oldest timestamptz; retry_s int; v_id bigint; v_at timestamptz;
  client_cap numeric;
begin
  perform private.require_service();
  cv := private.setup_agent_conv(p_conversation, p_user);
  if p_role is null or p_role not in ('user', 'note', 'none') then raise exception 'bad_input' using errcode = 'P0001'; end if;
  if p_role <> 'none' and (p_client_turn_id is null or p_client_turn_id !~ '^[A-Za-z0-9_-]{8,64}$') then
    raise exception 'bad_input' using errcode = 'P0001'; end if;
  if length(coalesce(p_text, '')) > 1000 or jsonb_typeof(coalesce(p_blocks, '[]'::jsonb)) <> 'array' then
    raise exception 'bad_input' using errcode = 'P0001'; end if;
  sw := private.setup_agent_switches();
  if not coalesce((sw ->> 'enabled')::boolean, false) then return jsonb_build_object('error', 'disabled'); end if;

  -- idempotency: a known client_turn_id returns the stored reply; a stored input without a reply is a retry
  if p_role <> 'none' then
    select * into m from public.setup_messages x where x.conversation_id = cv.id and x.client_turn_id = p_client_turn_id;
    if found then
      select min(x.seq) into nxt from public.setup_messages x
       where x.conversation_id = cv.id and x.seq > m.seq and x.client_turn_id is not null;
      select jsonb_agg(jsonb_build_object('id', x.id, 'seq', x.seq, 'role', x.role, 'text', x.text, 'blocks', x.blocks,
                                          'created_at', x.created_at) order by x.seq) into replies
        from public.setup_messages x
       where x.conversation_id = cv.id and x.seq > m.seq and (nxt is null or x.seq < nxt) and x.client_turn_id is null;
      if replies is not null or m.role = 'note' then
        return jsonb_build_object('replay', true, 'seq', m.seq, 'messages', coalesce(replies, '[]'::jsonb));
      end if;
      v_retry := true; v_seq := m.seq; v_id := m.id; v_at := m.created_at;
    end if;
  end if;
  if cv.lock_until is not null and cv.lock_until > now() then return jsonb_build_object('error', 'turn_in_progress'); end if;

  if p_needs_model then
    if (sw ->> 'paused_until') is not null and (sw ->> 'paused_until')::timestamptz > now() then
      return jsonb_build_object('error', 'paused',
        'retry_after_s', ceil(extract(epoch from (sw ->> 'paused_until')::timestamptz - now()))::int);
    end if;
    if (sw ->> 'spent_today_usd')::numeric >= (sw ->> 'budget_usd')::numeric then
      return jsonb_build_object('error', 'budget', 'retry_after_s',
        ceil(extract(epoch from (date_trunc('day', now() at time zone 'utc') + interval '1 day') at time zone 'utc' - now()))::int);
    end if;
    -- this account's own daily budget (one conversation per client): one customer can never use up everyone's budget
    select s.setup_agent_client_daily_budget_usd into client_cap from private.settings s where s.id = 1;
    if coalesce(client_cap, 0) > 0 and private.setup_agent_conv_spent_today(cv.id) >= client_cap then
      return jsonb_build_object('error', 'budget', 'scope', 'client', 'retry_after_s',
        ceil(extract(epoch from (date_trunc('day', now() at time zone 'utc') + interval '1 day') at time zone 'utc' - now()))::int);
    end if;
  end if;

  if p_role <> 'none' and not v_retry then
    -- per-user limits (one conversation per client): 12 a minute, 60 an hour, 150 a day, 600 in total
    n_all := (select count(*)::int from public.setup_messages x where x.conversation_id = cv.id and x.client_turn_id is not null);
    if n_all >= 600 then return jsonb_build_object('error', 'limit'); end if;
    n_min := private.setup_agent_inputs(cv.id, interval '1 minute');
    n_hour := private.setup_agent_inputs(cv.id, interval '1 hour');
    n_day := private.setup_agent_inputs(cv.id, interval '24 hours');
    if n_min >= 12 or n_hour >= 60 or n_day >= 150 then
      select min(x.created_at) into oldest from (select y.created_at from public.setup_messages y
        where y.conversation_id = cv.id and y.client_turn_id is not null
          and y.created_at > now() - case when n_day >= 150 then interval '24 hours' when n_hour >= 60 then interval '1 hour' else interval '1 minute' end
        order by y.created_at desc limit case when n_day >= 150 then 150 when n_hour >= 60 then 60 else 12 end) x;
      retry_s := greatest(1, ceil(extract(epoch from oldest + case when n_day >= 150 then interval '24 hours'
                                    when n_hour >= 60 then interval '1 hour' else interval '1 minute' end - now()))::int);
      return jsonb_build_object('error', 'rate_limited', 'retry_after_s', retry_s);
    end if;
    select coalesce(max(x.seq), 0) + 1 into v_seq from public.setup_messages x where x.conversation_id = cv.id;
    insert into public.setup_messages (conversation_id, seq, role, text, blocks, client_turn_id)
    values (cv.id, v_seq, p_role, coalesce(p_text, ''), coalesce(p_blocks, '[]'::jsonb), p_client_turn_id)
    returning id, created_at into v_id, v_at;
  end if;

  tok := gen_random_uuid();
  update public.setup_conversations c set lock_until = now() + interval '90 seconds', lock_token = tok, last_activity_at = now()
   where c.id = cv.id;
  return jsonb_build_object('ok', true, 'seq', v_seq, 'retry', v_retry, 'lock', tok, 'input_id', v_id, 'input_at', v_at,
    'input_text', (select x.text from public.setup_messages x where x.id = v_id),
    'state', cv.state, 'topic', cv.topic, 'status', cv.status, 'turns', cv.turns,
    'message_count', (select count(*)::int from public.setup_messages x where x.conversation_id = cv.id),
    'pending', coalesce((select jsonb_agg(jsonb_build_object('id', p.id, 'topic', p.topic, 'item_key', p.item_key, 'data', p.data,
                           'base_hash', p.base_hash, 'shown_seq', p.shown_seq) order by p.created_at)
                         from public.setup_proposals p where p.conversation_id = cv.id and p.status = 'pending'), '[]'::jsonb),
    'history', coalesce((select jsonb_agg(jsonb_build_object('seq', x.seq, 'role', x.role, 'text', x.text, 'model_json', x.model_json,
                           'input', x.client_turn_id is not null) order by x.seq)
                         from (select * from public.setup_messages y where y.conversation_id = cv.id
                                  and (v_seq is null or y.seq < v_seq) order by y.seq desc limit 60) x), '[]'::jsonb),
    'limits', jsonb_build_object('messages_left_today', greatest(0, 150 - private.setup_agent_inputs(cv.id, interval '24 hours'))));
end $$;

revoke all on function public.setup_agent_begin_turn(uuid, uuid, text, text, text, jsonb, boolean) from public, anon, authenticated;
grant execute on function public.setup_agent_begin_turn(uuid, uuid, text, text, text, jsonb, boolean) to service_role;
