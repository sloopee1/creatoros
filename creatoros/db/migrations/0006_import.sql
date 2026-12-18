-- Read-only import of existing channel data (Phase 1, work package 11).
-- Sources: the channel control room (a snapshot of its database), the research vault
-- (markdown files), and public YouTube data fetched with an API key (no OAuth, read only).
-- Every imported row keeps its source and the source's own identifier, so repeat imports
-- update instead of duplicating.

alter table channel add column profile jsonb not null default '{}';
alter table channel add column source text;
alter table channel add column source_key text;
create unique index channel_source_key on channel (workspace_id, source, source_key) where source is not null;

create table import_run (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  source          text not null check (source in ('control_room', 'vault', 'youtube_api')),
  source_ref      text not null,             -- which snapshot, folder or channel was read
  snapshot_sha256 char(64),
  status          text not null default 'running' check (status in ('running', 'done', 'partial', 'failed')),
  counts          jsonb not null default '{}',
  error           text,
  finished_at     timestamptz,
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table import_failure (              -- append-only: what could not be imported, and why
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  import_run_id uuid not null references import_run (id),
  kind          text not null,
  source_key    text,
  reason        text not null,
  raw           jsonb,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table video (
  id                uuid primary key default gen_random_uuid(),
  workspace_id      uuid not null references workspace (id),
  channel_id        uuid not null,
  title             text not null check (title <> ''),
  status            text not null,
  youtube_video_id  text,
  source            text not null,
  source_key        text not null,
  data              jsonb not null,            -- the source record as it was read
  content_hash      char(64) not null,
  fetched_at        timestamptz not null default now(),  -- when the source was last read (retention clock)
  last_import_run   uuid references import_run (id),
  created_at        timestamptz not null default now(),
  author_kind       text not null check (author_kind in ('person', 'role', 'step')),
  author_ref        text not null check (author_ref <> ''),
  is_sample         boolean not null default false,
  unique (workspace_id, source, source_key),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table imported_record (               -- runs, settings, vault findings and anything else kept as found
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references workspace (id),
  kind             text not null,
  channel_id       uuid,
  title            text not null default '',
  source           text not null,
  source_key       text not null,
  data             jsonb not null,
  content_hash     char(64) not null,
  fetched_at       timestamptz not null default now(),
  last_import_run  uuid references import_run (id),
  created_at       timestamptz not null default now(),
  author_kind      text not null check (author_kind in ('person', 'role', 'step')),
  author_ref       text not null check (author_ref <> ''),
  is_sample        boolean not null default false,
  unique (workspace_id, source, kind, source_key),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table import_change (                 -- append-only history: every insert or change an import made
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  import_run_id uuid not null references import_run (id),
  kind          text not null,
  source_key    text not null,
  change        text not null check (change in ('inserted', 'updated', 'purged')),
  old_hash      char(64),
  new_hash      char(64),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

call finish_table('import_run');
call finish_table('import_failure', true);
call finish_table('video');
call finish_table('imported_record');
call finish_table('import_change', true);
