-- The chat with Claude inside CreatorOS (phase 18). Numbered 0030 so that it cannot clash with a phase built at the same time.
-- What was said is never changed afterwards; only an answer that is still being written is filled in, once.

create table chat_talk (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  title         text not null check (title <> '' and length(title) <= 120),
  session       uuid not null default gen_random_uuid(),     -- Claude Code's own number for this conversation
  has_session   boolean not null default false,              -- it has answered there at least once, so it can be resumed
  last_at       timestamptz not null default clock_timestamp(),
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create index chat_talk_recent on chat_talk (workspace_id, last_at desc);

create table chat_message (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  talk_id       uuid not null references chat_talk (id),
  seq           bigint generated always as identity,
  who           text not null check (who in ('him', 'claude')),
  state         text not null check (state in ('done', 'waiting', 'working', 'stopped', 'failed')),
  body          text not null default '' check (length(body) <= 200000),
  handover      uuid,                                        -- the name of the files that carry this answer over
  tries         int not null default 1,
  problem       text not null default '',                    -- why there is no answer, in his words
  page          text not null default '',                    -- where he was when he asked
  finished_at   timestamptz,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create index chat_message_talk on chat_message (talk_id, seq);
create unique index chat_message_one_at_a_time on chat_message (workspace_id) where state in ('waiting', 'working');

create table chat_card (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  message_id    uuid not null references chat_message (id),
  position      int not null,
  kind          text not null check (kind in ('request', 'note', 'bad')),
  asks          jsonb not null default '{}',                 -- exactly what is sent when he presses the button
  target        jsonb not null default '{}',                 -- the slot as it was when Claude wrote the card
  says          text not null,                               -- what the card does, in CreatorOS's words, never Claude's
  state         text not null check (state in ('open', 'pressed', 'no', 'refused', 'kept', 'bad')),
  answer        text not null default '',
  request_id    uuid references control_request (id),
  decided_at    timestamptz,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create index chat_card_message on chat_card (message_id, position);

call finish_table('chat_talk');
call finish_table('chat_message');
call finish_table('chat_card');
revoke update, delete on chat_talk, chat_message, chat_card from creatoros_app;
grant update (session, has_session, last_at) on chat_talk to creatoros_app;
grant update (state, body, handover, tries, problem, finished_at) on chat_message to creatoros_app;
grant update (state, answer, request_id, decided_at) on chat_card to creatoros_app;
