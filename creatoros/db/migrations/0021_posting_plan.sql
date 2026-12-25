-- The posting plan, each channel's weekly winning template, and the independent checker's ("stand-in") verdicts.
-- The stand-in runs outside CreatorOS. Its verdict can hold a video back; it can never approve one.

create table planned_slot (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid not null references channel (id),
  publish_at    timestamptz not null,
  title         text not null check (title <> ''),
  slug          text,                                        -- the episode that fills it, once there is one
  footage       text not null default '',
  note          text not null default '',
  outside       boolean not null default false,              -- the video was made outside CreatorOS
  dropped       boolean not null default false,              -- no longer in the plan
  updated_at    timestamptz not null default clock_timestamp(),
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, channel_id, publish_at)
);

create table winning_template (                              -- our own written breakdown of the week's winning video; kept
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid not null references channel (id),
  week_of       date not null,
  source_url    text not null,
  body          jsonb not null,                              -- structure, craft, packaging, not measured
  body_hash     char(64) not null,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, channel_id, week_of, body_hash)
);

create table winning_template_figures (                      -- numbers read from YouTube: gone within 30 days
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  template_id   uuid not null unique references winning_template (id),
  figures       jsonb not null,
  read_at       timestamptz not null,
  expires_at    timestamptz not null,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  check (expires_at <= read_at + interval '29 days')
);

create table standin_review (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  gate          text not null check (gate in ('topic', 'script', 'cut', 'package')),
  subject_sha   char(64) not null,                           -- the exact script text or video file it looked at
  verdict       text not null check (verdict in ('GO', 'FIX', 'STOP')),
  summary       text not null check (summary <> ''),
  findings      jsonb not null default '[]',
  not_checked   text not null default '',
  reviewer      text not null check (reviewer <> ''),
  reviewed_at   timestamptz not null,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, gate, subject_sha, reviewed_at)
);
create index standin_review_subject on standin_review (workspace_id, subject_sha, gate, reviewed_at desc);

call finish_table('planned_slot');
call finish_table('winning_template', true);
call finish_table('winning_template_figures');
call finish_table('standin_review', true);
revoke delete on planned_slot from creatoros_app;
revoke update on winning_template_figures from creatoros_app;
