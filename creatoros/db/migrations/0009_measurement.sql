-- Phase 2: the measurement loop.
-- Own channels: read-only YouTube grants (OAuth), analytics, hourly launch snapshots, publications,
-- the prediction ledger and autopsies. Competitors: tracked channels, API statistics that expire
-- within 30 days, and written observations that do not.
--
-- YouTube API Developer Policies (read 18 Dec 2026):
--   III.E.4.b  statistics from Non-Authorized Data: not stored for more than 30 days;
--              statistics from Authorized Data may be kept longer, but authorization is re-checked every 30 days;
--   III.D.2    after a revocation made through CreatorOS, its Authorized Data is deleted within 7 days.

-- Grants: one row per channel and kind of access. Read and publish are separate rows, never one.
create table youtube_grant (
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  channel_id         uuid not null,
  access             text not null check (access in ('read', 'publish')),
  scopes             text[] not null,
  status             text not null default 'pending'
                     check (status in ('pending', 'active', 'reauth_needed', 'revoked', 'error')),
  youtube_channel_id text,
  token_ciphertext   bytea,                  -- AES-GCM; the key lives in the environment, never in the database
  token_nonce        bytea,
  access_expires_at  timestamptz,
  last_ok_at         timestamptz,
  last_authorized_at timestamptz,            -- last time Google confirmed the grant (policy: at least every 30 days)
  last_error         text,
  revoked_at         timestamptz,
  revoke_reason      text,
  data_deleted_at    timestamptz,            -- when the channel's authorized data was deleted after revocation
  created_at         timestamptz not null default now(),
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  check (status <> 'active' or token_ciphertext is not null),
  -- A read grant can never carry a scope that writes, uploads or manages.
  check (access <> 'read' or not (scopes && array['https://www.googleapis.com/auth/youtube',
         'https://www.googleapis.com/auth/youtube.upload', 'https://www.googleapis.com/auth/youtube.force-ssl',
         'https://www.googleapis.com/auth/youtubepartner', 'https://www.googleapis.com/auth/youtube.channel-memberships.creator'])),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create unique index youtube_grant_one_live on youtube_grant (workspace_id, channel_id, access)
  where status in ('pending', 'active', 'reauth_needed', 'error');

create table quota_use (                     -- YouTube's daily quota resets at midnight Pacific time
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  day_pt       date not null,
  api          text not null check (api in ('data', 'analytics')),
  units        integer not null default 0,
  calls        integer not null default 0,
  exhausted_at timestamptz,
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false,
  unique (workspace_id, day_pt, api)
);

create table ingest_run (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  channel_id   uuid,
  kind         text not null,
  status       text not null default 'running' check (status in ('running', 'done', 'partial', 'failed')),
  counts       jsonb not null default '{}',
  unavailable  text[] not null default '{}',  -- metrics YouTube would not give for this run
  error        text,
  finished_at  timestamptz,
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table ingest_error (                  -- append-only
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  ingest_run_id uuid not null references ingest_run (id),
  what          text not null,
  http_status   integer,
  reason        text not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Own-channel analytics (Authorized Data). Long form: a metric YouTube did not give is absent, never zero.
-- grain 'day': one Pacific-time day (period_start = period_end). grain 'window': a breakdown over
-- [period_start, period_end], replaced in place as the window grows (old values kept in metric_revision).
create table metric_value (
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  channel_id         uuid not null,
  yt_video_id        text not null default '',  -- '' for channel-level figures
  grain              text not null check (grain in ('day', 'window')),
  period_start       date not null,
  period_end         date not null,
  metric             text not null,
  dimension          text not null default '',
  dim_value          text not null default '',
  value              double precision not null,
  provisional        boolean not null,          -- inside YouTube's 48-72 h processing window: may still change
  source             text not null,
  first_retrieved_at timestamptz not null default now(),
  retrieved_at       timestamptz not null default now(),
  ingest_run_id      uuid references ingest_run (id),
  created_at         timestamptz not null default now(),
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create unique index metric_value_key on metric_value
  (workspace_id, channel_id, yt_video_id, grain, period_start, metric, dimension, dim_value);
create index metric_value_video on metric_value (workspace_id, yt_video_id, metric, period_start);

create table metric_revision (               -- YouTube's later corrections, value by value; never updated
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  metric_value_id uuid not null references metric_value (id) on delete cascade,
  old_value       double precision not null,
  new_value       double precision not null,
  old_period_end  date,
  new_period_end  date,
  ingest_run_id   uuid references ingest_run (id),
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

-- Hourly launch snapshots of public counters (Data API, read with the channel's own grant).
create table stat_snapshot (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  channel_id   uuid not null,
  yt_video_id  text not null,
  taken_at     timestamptz not null,
  hour_bucket  timestamptz not null,
  views        bigint,
  likes        bigint,
  comments     bigint,
  source       text not null,
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false,
  unique (workspace_id, yt_video_id, hour_bucket),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

-- What was published, by whatever route. Most videos so far were uploaded by hand.
create table publication (
  id                  uuid primary key default gen_random_uuid(),
  workspace_id        uuid not null references workspace (id),
  channel_id          uuid not null,
  video_id            uuid references video (id),      -- the CreatorOS video card, if there is one
  yt_video_id         text,
  title               text not null check (title <> ''),
  description         text,
  thumbnail_ref       text,
  published_at        timestamptz,                      -- null while planned
  published_at_source text check (published_at_source in ('youtube_api', 'person', 'control_room_slot')),
  method              text not null check (method in ('manual', 'creatoros', 'unknown')),
  production          jsonb not null default '{}',
  tracking            text not null default 'tracking' check (tracking in ('tracking', 'awaiting_video_id', 'stopped')),
  source              text not null check (source in ('person', 'control_room', 'youtube_api')),
  created_at          timestamptz not null default now(),
  author_kind         text not null check (author_kind in ('person', 'role', 'step')),
  author_ref          text not null check (author_ref <> ''),
  is_sample           boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create unique index publication_yt on publication (workspace_id, yt_video_id) where yt_video_id is not null;

-- The prediction ledger. Append-only: a correction is a new row that names the one it replaces.
create table prediction (
  id                     uuid primary key default gen_random_uuid(),
  workspace_id           uuid not null references workspace (id),
  publication_id         uuid not null references publication (id),
  metric                 text not null,
  horizon_hours          integer not null check (horizon_hours > 0),
  kind                   text not null check (kind in ('rule', 'model', 'person')),
  value                  double precision,          -- null: no prediction could be made (unknown), and why is in evidence
  low                    double precision,
  high                   double precision,
  range_basis            text,                      -- what the range is; null means no range was claimed
  evidence               jsonb not null,
  rule_version           text not null,
  supersedes             uuid references prediction (id),
  correction_reason      text,
  made_after_publication boolean not null default false,
  created_at             timestamptz not null default now(),
  author_kind            text not null check (author_kind in ('person', 'role', 'step')),
  author_ref             text not null check (author_ref <> ''),
  is_sample              boolean not null default false,
  check ((low is null and high is null) or (low <= high and range_basis is not null)),
  check (supersedes is null or correction_reason is not null)
);

create function prediction_timing() returns trigger language plpgsql as $$
declare pub timestamptz;
begin
  select published_at into pub from publication where id = new.publication_id;
  new.created_at := now();                         -- the clock is the database's, not the caller's
  new.made_after_publication := pub is not null and pub <= now();
  if new.made_after_publication and new.supersedes is null then
    raise exception 'a prediction must be made before publication; after it, only a named correction is allowed'
      using errcode = '23514';
  end if;
  return new;
end $$;
create trigger prediction_timing before insert on prediction for each row execute function prediction_timing();

create table autopsy (                       -- append-only: each run is kept, with its data cut-off
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  publication_id uuid not null references publication (id),
  rule_version   text not null,
  data_cutoff    timestamptz not null,
  findings       jsonb not null,
  uncertainties  jsonb not null,
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);

-- Competitors. The channel id and a label of our own are kept; everything the API returns expires.
create table competitor (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  yt_channel_id text not null check (yt_channel_id ~ '^UC[A-Za-z0-9_-]{22}$'),
  label         text not null check (label <> ''),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, yt_channel_id)
);

create table competitor_stat (               -- Non-Authorized Data: deleted within 30 days, unreadable after 29
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  competitor_id uuid not null references competitor (id) on delete cascade,
  yt_video_id   text not null default '',
  fetched_at    timestamptz not null default now(),
  expires_at    timestamptz not null,
  payload       jsonb not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  check (expires_at <= fetched_at + interval '29 days')
);
create index competitor_stat_expiry on competitor_stat (expires_at);

create table competitor_derived (            -- anything calculated from a competitor statistic dies with it
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  competitor_stat_id uuid not null references competitor_stat (id) on delete cascade,
  kind               text not null,
  value              double precision not null,
  expires_at         timestamptz not null,
  created_at         timestamptz not null default now(),
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false
);

create function derived_expiry() returns trigger language plpgsql as $$
begin
  select expires_at into new.expires_at from competitor_stat where id = new.competitor_stat_id;
  return new;
end $$;
create trigger derived_expiry before insert or update on competitor_derived for each row execute function derived_expiry();

create table competitor_observation (        -- our own written notes: kept; API figures may not hide in them
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  competitor_id uuid not null references competitor (id) on delete cascade,
  yt_video_id   text,
  aspect        text not null check (aspect in ('title', 'thumbnail', 'format', 'hook', 'other')),
  body          text not null check (length(body) between 3 and 4000),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  check (body !~* '[0-9][0-9.,]*\s*(k|m|b|views?|subs|subscribers|likes|comments|%|x|score|ctr|per\s+(day|hour))(?![[:alpha:]])'
     and body !~* '\m(views?|subs|subscribers|likes|comments|ctr|score|impressions)\M\W{0,3}[0-9]')
);

create table retention_run (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  status       text not null default 'running' check (status in ('running', 'done', 'failed')),
  counts       jsonb not null default '{}',
  verified     jsonb not null default '{}',
  error        text,
  finished_at  timestamptz,
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false
);

call finish_table('youtube_grant');
call finish_table('quota_use');
call finish_table('ingest_run');
call finish_table('ingest_error', true);
call finish_table('metric_value');
call finish_table('metric_revision');
-- Never changed; deleted only with its value when a channel's authorization ends (policy III.D.2).
create trigger metric_revision_no_update before update on metric_revision for each row execute function refuse_change();
call finish_table('stat_snapshot');
call finish_table('publication');
call finish_table('prediction', true);
call finish_table('autopsy', true);
call finish_table('competitor');
call finish_table('competitor_stat');
call finish_table('competitor_derived');
call finish_table('competitor_observation');
call finish_table('retention_run');
