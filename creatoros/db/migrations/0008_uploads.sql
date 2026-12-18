-- Footage uploads from the owner's PC (Phase 1, requirement 11: footage goes to object storage first).
-- Resumable: a file is sent in numbered parts, each checked on arrival; the whole file is checked
-- against its declared SHA-256 before it is stored. Footage is a file plus what it is and where it belongs.

create table upload_session (
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  channel_id     uuid not null,
  user_id        uuid not null,
  filename       text not null check (filename <> ''),
  size_bytes     bigint not null check (size_bytes > 0),
  sha256         char(64) not null check (sha256 ~ '^[0-9a-f]{64}$'),
  part_size      integer not null check (part_size > 0),
  parts_total    integer not null check (parts_total > 0),
  status         text not null default 'open' check (status in ('open', 'complete', 'failed')),
  error          text,
  expires_at     timestamptz not null default now() + interval '7 days',
  finished_at    timestamptz,
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id),
  foreign key (workspace_id, user_id) references user_account (workspace_id, id)
);
create unique index upload_session_one_open on upload_session (workspace_id, channel_id, sha256) where status = 'open';

create table upload_part (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  session_id   uuid not null references upload_session (id),
  n            integer not null check (n >= 0),
  size_bytes   integer not null,
  sha256       char(64) not null,
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false,
  unique (session_id, n)
);

create table footage (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid not null,
  sha256        char(64) not null,
  filename      text not null,
  size_bytes    bigint not null,
  container     text not null,
  media         jsonb not null default '{}',   -- duration, streams, resolution, as ffprobe reported them
  rights_note   text not null,                 -- the uploader's statement that they may use this footage
  uploaded_by   uuid not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, channel_id, sha256),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id),
  foreign key (workspace_id, sha256) references stored_file (workspace_id, sha256)
);

call finish_table('upload_session');
call finish_table('upload_part');
call finish_table('footage');
