-- Autonomous footage sourcing and recovery. A run belongs to a script (or a production that failed over its footage);
-- each beat that needs a picture is a requirement with one status; every candidate, rights verdict, comparison, request
-- and status change is recorded. Nothing here holds or asks for YouTube material.

create table acquisition_run (
  id                  uuid primary key default gen_random_uuid(),
  workspace_id        uuid not null references workspace (id),
  run_key             char(64) not null,                     -- the same request asked twice is one run
  kind                text not null check (kind in ('script', 'recovery', 'plan')),
  title               text not null check (title <> ''),
  channel_id          uuid,
  pipeline            text not null,
  params              jsonb not null default '{}',
  script              text not null,
  assets              jsonb not null default '{}',           -- the script's asset keys -> asset ids
  status              text not null default 'sourcing' check (status in ('sourcing', 'producing', 'done', 'blocked')),
  reason              text not null default '',
  production_id       uuid references production (id),       -- the newest revision
  plan_id             uuid references treatment_plan (id),
  recoveries          integer not null default 0,
  report              jsonb not null default '{}',
  authorised_by       text not null check (authorised_by <> ''),   -- the person whose request this continues
  created_at          timestamptz not null default clock_timestamp(),
  updated_at          timestamptz not null default clock_timestamp(),
  author_kind         text not null check (author_kind in ('person', 'role', 'step')),
  author_ref          text not null check (author_ref <> ''),
  is_sample           boolean not null default false,
  unique (workspace_id, run_key)
);

create table footage_requirement (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  run_id        uuid not null references acquisition_run (id),
  beat_id       text not null,
  round         integer not null default 1,                  -- a later round replaces an asset that failed
  spec          jsonb not null,                              -- subject, scene, seconds, aspect, purpose, media
  status        text not null default 'not_started' check (status in ('not_started', 'searching', 'candidate_found',
                  'rights_verification', 'approved', 'acquiring', 'acquired', 'validating', 'ready', 'rejected',
                  'unavailable', 'alternative_generated', 'blocked')),
  asset_id      uuid references asset (id),
  candidate_id  uuid,
  alternative   jsonb,
  excluded      jsonb not null default '[]',                 -- asset ids that already failed for this beat
  tries         integer not null default 0,
  next_at       timestamptz,
  reason        text not null default '',
  created_at    timestamptz not null default clock_timestamp(),
  updated_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, run_id, beat_id, round)
);

create table requirement_event (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  requirement_id  uuid not null references footage_requirement (id),
  from_status     text not null,
  to_status       text not null,
  detail          jsonb not null default '{}',
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table footage_candidate (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  requirement_id  uuid not null references footage_requirement (id),
  source          text not null,
  source_ref      text not null,
  title           text not null,
  facts           jsonb not null,                            -- what the source said, unaltered
  rights          jsonb not null,                            -- the verdict and why
  eligible        boolean not null,
  reason          text not null default '',
  outcome         text not null default 'considered' check (outcome in ('considered', 'selected', 'failed', 'used')),
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  unique (workspace_id, requirement_id, source, source_ref)
);
alter table footage_requirement add foreign key (candidate_id) references footage_candidate (id);

create table candidate_comparison (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  requirement_id  uuid not null references footage_requirement (id),
  winner_id       uuid not null references footage_candidate (id),
  loser_id        uuid not null references footage_candidate (id),
  decided_by      text not null,
  evidence        jsonb not null,
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table footage_fetch (                                 -- one row per outside file, whoever asked for it
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  source        text not null,
  source_ref    text not null,
  status        text not null default 'fetching' check (status in ('fetching', 'done', 'failed')),
  attempts      integer not null default 0,
  error_class   text,
  error         text,
  asset_id      uuid references asset (id),
  bytes         bigint,
  created_at    timestamptz not null default clock_timestamp(),
  updated_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, source, source_ref)
);

create table source_request (                                -- every request made to an outside source
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  source          text not null,
  operation       text not null check (operation in ('search', 'fetch')),
  target          text not null,
  outcome         text not null,                             -- 'ok' or an error class
  detail          text not null default '',
  requirement_id  uuid references footage_requirement (id),
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);
create index source_request_recent on source_request (workspace_id, source, created_at desc);

create table source_state (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  source        text not null,
  state         text not null default 'open' check (state in ('open', 'cooldown', 'tripped')),   -- open = usable
  refusals      integer not null default 0,
  until         timestamptz,
  reason        text not null default '',
  updated_at    timestamptz not null default clock_timestamp(),
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, source)
);

create table asset_rights_record (                           -- the evidence behind an acquired asset's rights basis
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  asset_id           uuid not null references asset (id),
  original_source    text not null,
  source_owner       text not null,
  acquisition_method text not null,
  licence_type       text not null,
  licence_url        text not null,
  commercial_use     boolean not null,
  modification       boolean not null,
  attribution_required boolean not null,
  attribution        text not null default '',
  expires_at         timestamptz,
  geography          text not null default '',
  evidence           jsonb not null,
  rule               text not null,
  acquired_at        timestamptz not null default clock_timestamp(),
  created_at         timestamptz not null default clock_timestamp(),
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false
);

create table downloader_health (                             -- status reported by the separate PC clip fetcher
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  reported_at   timestamptz not null,
  report        jsonb not null,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, reported_at)
);

create function requirement_guard() returns trigger language plpgsql as $$
begin
  if new.run_id <> old.run_id or new.beat_id <> old.beat_id or new.round <> old.round or new.spec <> old.spec then
    raise exception 'what a requirement asks for is fixed; open a new round instead';
  end if;
  if old.status in ('ready', 'alternative_generated', 'blocked') and new.status <> old.status then
    raise exception 'a finished requirement does not change; open a new round instead';
  end if;
  new.updated_at := clock_timestamp();
  return new;
end $$;
create trigger requirement_guard before update on footage_requirement for each row execute function requirement_guard();

call finish_table('acquisition_run');
call finish_table('footage_requirement');
call finish_table('requirement_event', true);
call finish_table('footage_candidate');
call finish_table('candidate_comparison', true);
call finish_table('footage_fetch');
call finish_table('source_request', true);
call finish_table('source_state');
call finish_table('asset_rights_record', true);
call finish_table('downloader_health', true);
revoke delete on acquisition_run, footage_requirement, footage_candidate, footage_fetch, source_state from creatoros_app;
