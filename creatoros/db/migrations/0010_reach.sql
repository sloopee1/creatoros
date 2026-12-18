-- Phase 2 addition (18 Dec 2026, approved by Hamdan): thumbnail impressions and impressions CTR.
-- The Analytics API does not serve them; YouTube's Reporting API does, as daily CSV files from a
-- reporting job created on the channel. Creating that job is the first call CreatorOS makes to
-- Google that is not a GET. It needs no extra permission (yt-analytics.readonly covers it) and it
-- is reversible: switching it off deletes the job at Google.

alter table quota_use drop constraint quota_use_api_check;
alter table quota_use add constraint quota_use_api_check check (api in ('data', 'analytics', 'reporting'));

create table reach_job (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid not null,
  report_type   text not null check (report_type = 'channel_reach_basic_a1'),
  google_job_id text not null check (google_job_id <> ''),
  status        text not null default 'on' check (status in ('on', 'off')),
  switched_off_at timestamptz,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create unique index reach_job_one_on on reach_job (workspace_id, channel_id) where status = 'on';

create table reach_report (                     -- each daily file, imported once
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references workspace (id),
  reach_job_id     uuid not null references reach_job (id) on delete cascade,
  google_report_id text not null,
  start_time       timestamptz not null,
  end_time         timestamptz not null,
  google_created   timestamptz not null,
  rows_stored      integer not null default 0,
  rows_skipped     integer not null default 0,
  created_at       timestamptz not null default now(),
  author_kind      text not null check (author_kind in ('person', 'role', 'step')),
  author_ref       text not null check (author_ref <> ''),
  is_sample        boolean not null default false,
  unique (workspace_id, reach_job_id, google_report_id)
);

call finish_table('reach_job');
call finish_table('reach_report');
