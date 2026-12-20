-- Phase 7: pipeline editor (drafts, version states, templates), capture intake, burst workers,
-- desktop-editor interchange, and measured resource use per step run.
-- Saved pipeline versions stay append-only: a version's body never changes. Its state (validated,
-- active, archived) is a separate append-only event stream, so rollback is a new event, not an edit.

alter table pipeline_definition add column role text not null default 'pipeline' check (role in ('pipeline', 'template'));
alter table pipeline_definition add column change_summary text not null default '';
alter table pipeline_definition add column validation jsonb not null default '{}';
alter table pipeline_definition add column derived_from text not null default '';   -- "name@version" it was copied from

create table pipeline_draft (                     -- the one editable working copy of a pipeline
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  name          text not null check (name ~ '^[a-z][a-z0-9_]{1,60}$'),
  title         text not null default '',
  body          jsonb not null,
  base_version  integer,                          -- the saved version it started from (null for a new pipeline)
  derived_from  text not null default '',
  updated_at    timestamptz not null default now(),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, name)
);

create table pipeline_draft_event (               -- every edit to a draft, so its history survives
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  name          text not null,
  op            text not null check (op <> ''),
  detail        jsonb not null default '{}',
  body_hash     char(64) not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table pipeline_state_event (               -- validated -> active -> archived, and rollbacks
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  name          text not null,
  version       integer not null,
  state         text not null check (state in ('validated', 'active', 'archived')),
  reason        text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  foreign key (workspace_id, name, version) references pipeline_definition (workspace_id, name, version)
);
-- Only a person makes a version active or archives it.
alter table pipeline_state_event add constraint state_by_person check (state = 'validated' or author_kind = 'person');

-- Capture intake: user-provided or otherwise authorised footage. No platform fetching exists.
alter table asset drop constraint asset_source_check;
alter table asset add constraint asset_source_check check (source in ('own_work', 'generated', 'stock_library',
  'open_licence', 'show_footage', 'other', 'user_capture', 'simulated_fixture'));

create table capture_segment (                    -- a named usable range of a capture asset
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  asset_id      uuid not null references asset (id),
  name          text not null check (name ~ '^[a-z][a-z0-9_]{0,40}$'),
  t_in          numeric(10, 3) not null check (t_in >= 0),
  t_out         numeric(10, 3) not null,
  note          text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  check (t_out > t_in),
  unique (workspace_id, asset_id, name)
);

-- Measured resource use per step run (worker kind, CPU, peak memory, GPU, storage, provider).
alter table step_run add column metrics jsonb not null default '{}';

-- Burst workers: temporary extra workers. Requests are refused before anything starts when they
-- would exceed the budget; with the US$0 cap only free local or simulated workers can start.
alter table worker drop constraint worker_kind_check;
alter table worker add constraint worker_kind_check check (kind in ('cloud', 'home', 'rented', 'burst'));

create table burst_request (
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references workspace (id),
  provider         text not null check (provider in ('local_process', 'simulated', 'runpod')),
  workers          integer not null check (workers between 1 and 16),
  hours            numeric(6, 2) not null check (hours > 0 and hours <= 24),
  tags             text[] not null default '{}',
  max_jobs_each    integer not null default 50 check (max_jobs_each > 0),
  estimate_micros  bigint,                       -- null when no recorded price exists
  estimate_basis   text not null default '',
  status           text not null default 'requested' check (status in ('requested', 'refused', 'running',
                                                                         'draining', 'stopped')),
  status_reason    text not null default '',
  started_at       timestamptz,
  stopped_at       timestamptz,
  created_at       timestamptz not null default now(),
  author_kind      text not null check (author_kind in ('person', 'role', 'step')),
  author_ref       text not null check (author_ref <> ''),
  is_sample        boolean not null default false
);
alter table worker add column burst_id uuid references burst_request (id);

create table burst_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  burst_id      uuid not null references burst_request (id),
  kind          text not null check (kind in ('requested', 'refused', 'started', 'worker_registered', 'unhealthy',
                                              'recovered', 'drain', 'worker_stopped', 'stopped')),
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Desktop-editor interchange: every export and import kept, originals never replaced.
create table timeline_export (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  production_id   uuid not null references production (id),
  editor          text not null,
  format          text not null,
  bundle_sha256   char(64) not null,             -- the files handed to the editor (zip)
  timeline_sha256 char(64) not null,             -- the CreatorOS timeline it was made from
  mapping         jsonb not null default '{}',   -- clip name -> segment, file -> artefact
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table timeline_import (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  export_id       uuid not null references timeline_export (id),
  format          text not null,
  file_sha256     char(64) not null,             -- the edited file exactly as received
  changes         jsonb not null default '[]',   -- supported changes, mapped to segments
  unsupported     jsonb not null default '[]',   -- everything not applied, with where and why
  missing_media   jsonb not null default '[]',
  plan_sha256     char(64),                      -- the conform plan made from the supported changes
  production_id   uuid references production (id),   -- the conform production, once applied
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

call finish_table('pipeline_draft');
call finish_table('pipeline_draft_event', true);
call finish_table('pipeline_state_event', true);
call finish_table('capture_segment', true);
call finish_table('burst_request');
call finish_table('burst_event', true);
call finish_table('timeline_export', true);
call finish_table('timeline_import');
revoke delete on burst_request, timeline_import, pipeline_draft from creatoros_app;
grant delete on pipeline_draft to creatoros_app;   -- a draft may be discarded; its events stay
