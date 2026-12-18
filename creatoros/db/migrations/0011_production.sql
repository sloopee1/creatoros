-- Phase 3: universal production core (blueprint v2 section 7).
-- Pipeline definitions are versioned data; productions run them; every step run and every artefact
-- is recorded with provenance; the asset registry holds the rights basis of every asset; signal
-- checks and review notes attach to renders. Media bytes live in object storage, never here.

create table pipeline_definition (            -- one row per version; never changed once saved
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  name          text not null check (name ~ '^[a-z][a-z0-9_]{1,60}$'),
  version       integer not null check (version >= 1),
  body          jsonb not null,
  body_hash     char(64) not null,
  description   text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, name, version)
);

create table asset (                          -- the asset and rights registry
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  kind            text not null check (kind in ('video', 'image', 'audio', 'generated_visual', 'narration')),
  title           text not null check (title <> ''),
  sha256          char(64) not null,
  source          text not null check (source in ('own_work', 'generated', 'stock_library', 'open_licence', 'show_footage', 'other')),
  source_ref      text not null default '',     -- URL, file name or the step run that made it
  creator         text not null default '',
  rights_basis    text not null check (rights_basis in ('own_work', 'generated', 'licensed', 'cc0', 'cc_by',
                                                         'public_domain', 'commentary_claim', 'unknown')),
  licence         text not null default '',
  permitted_usage text not null default '',
  attribution     text not null default '',
  restrictions    text not null default '',
  expires_at      timestamptz,
  verification    text not null default 'unverified' check (verification in ('unverified', 'verified', 'rejected')),
  verified_by     text,
  verified_note   text not null default '',
  placeholder     boolean not null default false,   -- stand-in content: never production quality
  meta            jsonb not null default '{}',
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  check (rights_basis <> 'cc_by' or attribution <> ''),
  check (verification <> 'verified' or verified_by is not null)
);
create index asset_sha on asset (workspace_id, sha256);

create table production (
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  channel_id         uuid,
  parent_id          uuid references production (id),      -- an earlier revision of the same video
  title              text not null check (title <> ''),
  pipeline_id        uuid not null references pipeline_definition (id),
  params             jsonb not null default '{}',
  inputs             jsonb not null default '{}',           -- input name -> artefact id
  asset_ids          uuid[] not null default '{}',
  status             text not null default 'running' check (status in ('running', 'done', 'failed', 'blocked', 'held')),
  status_reason      text not null default '',
  readiness          text not null default 'not_checked' check (readiness in ('not_checked', 'production_ready',
                                                                             'engineering_complete', 'blocked')),
  readiness_reasons  jsonb not null default '[]',
  final_artefact_id  uuid,
  created_at         timestamptz not null default now(),
  finished_at        timestamptz,
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table artefact (
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  production_id  uuid references production (id),
  type           text not null,
  version        integer not null default 1,
  sha256         char(64) not null,
  size_bytes     bigint not null check (size_bytes >= 0),
  media_type     text not null,
  node_id        text not null default '',
  slot           text not null default '',
  item           text not null default '',
  cache_key      char(64),
  meta           jsonb not null default '{}',
  provenance     jsonb not null,               -- step, version, config hash, input artefact ids, worker, run
  depends_on     uuid[] not null default '{}',
  validation     text not null default 'unchecked' check (validation in ('unchecked', 'pass', 'fail')),
  asset_id       uuid references asset (id),
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);
create index artefact_cache on artefact (workspace_id, cache_key);
create index artefact_prod on artefact (production_id, node_id);

create table step_run (
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  production_id  uuid not null references production (id),
  node_id        text not null,
  item           text not null default '',
  step_id        text not null,
  step_version   integer not null,
  cache_key      char(64) not null,
  status         text not null check (status in ('queued', 'done', 'reused', 'failed', 'refused')),
  task_id        uuid,
  reused_from    uuid references step_run (id),
  error          text,
  wall_ms        integer,
  cpu_ms         integer,
  output_bytes   bigint,
  worker_ref     text,
  cost           jsonb not null default '{}',  -- actual_micros + actual_basis, estimate_micros + estimate_basis
  created_at     timestamptz not null default now(),
  finished_at    timestamptz,
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false,
  unique (production_id, node_id, item)
);

create table check_result (                   -- append-only evidence
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  production_id  uuid not null references production (id),
  artefact_id    uuid references artefact (id),
  check_id       text not null,
  source         text not null check (source in ('signal', 'timeline', 'rights', 'provenance', 'pipeline')),
  result         text not null check (result in ('pass', 'fail')),
  severity       text not null check (severity in ('critical', 'major', 'minor')),
  location       jsonb not null default '[]',
  evidence       jsonb not null default '{}',
  repair         text not null default '',
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);

create table review_note (
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  production_id  uuid not null references production (id),
  beat_id        text,
  segment_id     text,
  at_seconds     numeric,
  kind           text not null check (kind in ('note', 'repair_request')),
  body           text not null check (length(body) between 1 and 4000),
  status         text not null default 'open' check (status in ('open', 'done')),
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);

call finish_table('pipeline_definition', true);
call finish_table('asset');
call finish_table('production');
call finish_table('artefact');
call finish_table('step_run');
call finish_table('check_result', true);
call finish_table('review_note');

-- The registry may not lose its rights evidence: an asset's basis and file never change once used.
create function asset_guard() returns trigger language plpgsql as $$
begin
  if (new.sha256 <> old.sha256 or new.rights_basis <> old.rights_basis or new.source <> old.source)
     and (exists (select 1 from artefact a where a.asset_id = old.id)
          or exists (select 1 from production p where old.id = any(p.asset_ids))) then
    raise exception 'asset % is used by a production; register a new asset instead of changing its file or rights basis', old.id;
  end if;
  return new;
end $$;
create trigger asset_guard before update on asset for each row execute function asset_guard();
