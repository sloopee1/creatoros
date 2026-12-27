-- What the owner asks for from the Morning page (phase 14). The words and the target of a request are never changed; only its
-- answer is filled in, once by CreatorOS for what it does itself, or by one of Claude's runs for the rest.

create table control_request (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  action        text not null check (action in ('pause', 'resume', 'retry', 'move', 'swap', 'skip', 'refuse_topic', 'first', 'change',
                                                'uploaded', 'not_uploaded', 'voice_on', 'voice_off')),
  channel_id    uuid references channel (id),                -- null: every channel
  slug          text,                                        -- the video, when it is about one that has a name
  target        jsonb not null default '{}',                 -- the slot as it was: channel, at, title, slug; and the new time or other slot
  words         text not null default '' check (length(words) <= 4000),       -- his own words
  for_claude    boolean not null,                            -- one of Claude's runs has to carry it out
  status        text not null check (status in ('open', 'working', 'done', 'refused', 'taken_back')),
  result        text not null default '',
  answered_at   timestamptz,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create index control_request_recent on control_request (workspace_id, created_at desc);

call finish_table('control_request');
revoke update, delete on control_request from creatoros_app;
grant update (status, result, answered_at) on control_request to creatoros_app;
