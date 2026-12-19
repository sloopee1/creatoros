-- Phase 6: publishing infrastructure, locked.
-- Official facts relied on (developers.google.com/youtube/v3, read 19 Dec 2026):
--   videos.insert has its own bucket (default 100 calls a day, 1 unit a call); every other method shares 10,000
--   units a day; quotas reset at midnight Pacific time; invalid requests still cost at least one unit.
--   videos.update 50, videos.list 1, thumbnails.set 50, captions.insert 400, captions.update 450, captions.list 50,
--   playlists.list 1, playlistItems.insert 50, playlistItems.list 1, channels.list 1.
--   status.publishAt only on private videos never published; a past time publishes at once.

-- A simulated grant talks only to the built-in simulator; a real grant only to Google. Never both.
alter table youtube_grant add column simulated boolean not null default false;
drop index youtube_grant_one_live;
create unique index youtube_grant_one_live on youtube_grant (workspace_id, channel_id, access, simulated)
  where status in ('pending', 'active', 'reauth_needed', 'error');
-- A publish grant carries exactly the two scopes publishing needs, nothing broader.
alter table youtube_grant add constraint publish_grant_scopes check (access <> 'publish' or
  scopes <@ array['https://www.googleapis.com/auth/youtube.upload', 'https://www.googleapis.com/auth/youtube.force-ssl']);

-- The publishing lock: locked unless the newest row says unlocked. No row at all means locked.
create table publishing_lock (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  state         text not null check (state in ('locked', 'unlocked')),
  reason        text not null check (length(reason) >= 3),
  conditions    jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create function publishing_locked() returns boolean language sql stable as $$
  select coalesce((select state <> 'unlocked' from publishing_lock order by created_at desc, id desc limit 1), true)
$$;

-- Configured quota: the owner copies the figures from the Google Cloud console; defaults are Google's documented ones.
create table quota_config (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  bucket        text not null check (bucket in ('default', 'video_uploads')),
  daily_limit   integer not null check (daily_limit >= 0),
  unit          text not null check (unit in ('units', 'calls')),
  source        text not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table quota_call (                     -- one row per API request actually sent, append-only
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  day_pt        date not null,
  channel_id    uuid,
  job_id        uuid,
  method        text not null,
  bucket        text not null check (bucket in ('default', 'video_uploads')),
  units         integer not null check (units >= 0),
  basis         text not null check (basis in ('documented_cost', 'no_quota_cost')),
  target        text not null check (target in ('youtube', 'simulator')),
  outcome       text not null check (outcome in ('ok', 'error', 'quota_error', 'network_error')),
  http_status   integer,
  retry_of      uuid,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create index quota_call_day on quota_call (workspace_id, day_pt, target, bucket);

-- Publish packages: everything that goes to YouTube for one render, versioned, never edited.
create table publish_package (
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references workspace (id),
  production_id    uuid not null references production (id),      -- the exact render version
  video_root_id    uuid not null references production (id),
  channel_id       uuid not null,
  version          integer not null check (version > 0),
  title            text not null check (length(title) between 1 and 100 and title !~ '[<>]'),
  description      text not null check (length(description) <= 5000 and description !~ '[<>]'),
  tags             text[] not null default '{}',
  category_id      text not null default '27',
  default_language text not null check (default_language ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),
  made_for_kids    boolean not null,                              -- set by a person; never defaulted
  visibility       text not null check (visibility in ('private', 'unlisted', 'public', 'scheduled')),
  publish_at       timestamptz,
  display_timezone text not null default 'Australia/Sydney',
  playlist_yt_id   text,
  thumbnail_id     uuid references thumbnail_variant (id),
  thumbnail_sha256 char(64),
  caption_artefact_id uuid references artefact (id),
  caption_language text,
  caption_name     text not null default '',
  disclosure       jsonb not null,                                -- derived from Phase 5 decisions, with their ids
  localizations    jsonb not null default '{}',                   -- lang -> {title, description, translation_id}
  fingerprint      char(64) not null,
  status           text not null default 'draft' check (status in ('draft', 'approved', 'superseded')),
  created_at       timestamptz not null default now(),
  author_kind      text not null check (author_kind in ('person', 'role', 'step')),
  author_ref       text not null check (author_ref <> ''),
  is_sample        boolean not null default false,
  unique (workspace_id, video_root_id, version),
  check ((visibility = 'scheduled') = (publish_at is not null)),
  check (thumbnail_sha256 is not null or thumbnail_id is null),
  check (caption_artefact_id is null or caption_language is not null),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create function package_guard() returns trigger language plpgsql as $$
begin
  if row(new.production_id, new.channel_id, new.version, new.title, new.description, new.tags, new.default_language,
         new.made_for_kids, new.visibility, new.publish_at, new.playlist_yt_id, new.thumbnail_sha256,
         new.caption_artefact_id, new.disclosure, new.localizations, new.fingerprint)
     is distinct from
     row(old.production_id, old.channel_id, old.version, old.title, old.description, old.tags, old.default_language,
         old.made_for_kids, old.visibility, old.publish_at, old.playlist_yt_id, old.thumbnail_sha256,
         old.caption_artefact_id, old.disclosure, old.localizations, old.fingerprint) then
    raise exception 'a publish package is never edited; make a new version';
  end if;
  return new;
end $$;
create trigger package_guard before update on publish_package for each row execute function package_guard();

create table translation (                    -- a localised title and description, reviewed before use
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  video_root_id  uuid not null references production (id),
  language       text not null check (language ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),
  title          text not null check (length(title) between 1 and 100 and title !~ '[<>]'),
  description    text not null check (length(description) <= 5000 and description !~ '[<>]'),
  source         text not null check (source in ('person', 'model')),
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);

-- Consent: a person approves one batch of exact packages, each pinned by its fingerprint.
create table publish_consent (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  statement     text not null check (length(statement) >= 10),
  expires_at    timestamptz not null,
  revoked_at    timestamptz,
  policy_decision_id uuid not null references policy_decision (id),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);
create table publish_consent_item (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  consent_id    uuid not null references publish_consent (id),
  package_id    uuid not null references publish_package (id),
  fingerprint   char(64) not null,
  scope         jsonb not null,                -- what was shown: render, channel, title, visibility, time, thumbnail...
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- The upload queue.
create table upload_job (
  id                uuid primary key default gen_random_uuid(),
  workspace_id      uuid not null references workspace (id),
  package_id        uuid not null references publish_package (id),
  production_id     uuid not null references production (id),
  channel_id        uuid not null,
  consent_item_id   uuid references publish_consent_item (id),
  target            text not null check (target in ('youtube', 'simulator')),
  status            text not null default 'draft' check (status in ('draft', 'awaiting_approval', 'approved', 'queued',
                      'uploading', 'uploaded', 'verifying', 'scheduled', 'published', 'needs_attention', 'failed',
                      'cancelled')),
  status_reason     text not null default '',
  expected_youtube_channel text not null,     -- the channel id the person consented to
  marker            text not null,             -- a tag carried by the uploaded video, used to find it again
  session_ciphertext bytea,                    -- the resumable session URI, sealed like a token
  session_nonce     bytea,
  bytes_total       bigint,
  bytes_confirmed   bigint not null default 0,
  yt_video_id       text,
  steps             jsonb not null default '{}',   -- thumbnail, captions, playlist, localizations, disclosure: status+evidence
  attempts          integer not null default 0,
  next_attempt_at   timestamptz,
  task_id           uuid,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  author_kind       text not null check (author_kind in ('person', 'role', 'step')),
  author_ref        text not null check (author_ref <> ''),
  is_sample         boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
-- One live job per package and target: asking twice gives the same job, never a second upload.
create unique index upload_job_one_live on upload_job (workspace_id, package_id, target)
  where status not in ('failed', 'cancelled');
create unique index upload_job_marker on upload_job (workspace_id, marker);

create table upload_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  job_id        uuid not null references upload_job (id),
  from_status   text not null,
  to_status     text not null,
  note          text not null default '',
  evidence      jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create function upload_job_guard() returns trigger language plpgsql as $$
begin
  if (new.package_id, new.production_id, new.channel_id, new.target, new.expected_youtube_channel, new.marker)
     is distinct from (old.package_id, old.production_id, old.channel_id, old.target, old.expected_youtube_channel, old.marker) then
    raise exception 'an upload job keeps its package, render, channel, target and marker';
  end if;
  if old.yt_video_id is not null and new.yt_video_id is distinct from old.yt_video_id then
    raise exception 'an upload job never changes the YouTube video it made';
  end if;
  if new.status <> old.status and not exists (select 1 from upload_event where job_id = new.id and to_status = new.status
                                              and created_at = now()) then
    raise exception 'an upload job status change must be recorded as an event in the same step';
  end if;
  if old.status in ('published', 'scheduled', 'cancelled') and new.status <> old.status then
    raise exception 'a % job is final', old.status;
  end if;
  new.updated_at := now();
  return new;
end $$;
create trigger upload_job_guard before update on upload_job for each row execute function upload_job_guard();

create table caption_upload (                  -- every caption track sent, kept with its source artefact
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  job_id        uuid not null references upload_job (id),
  artefact_id   uuid not null references artefact (id),
  sha256        char(64) not null,
  language      text not null,
  name          text not null default '',
  yt_caption_id text,
  operation     text not null check (operation in ('insert', 'update')),
  outcome       text not null check (outcome in ('ok', 'failed')),
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Manual steps: what a person must do that CreatorOS cannot do safely.
create table manual_step (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  task          text not null check (length(task) >= 5),
  kind          text not null check (kind in ('user_verification', 'metadata_confirmation', 'platform_setting',
                                            'final_review', 'account_action', 'permission_troubleshooting')),
  production_id uuid references production (id),
  job_id        uuid references upload_job (id),
  channel_id    uuid,
  reason        text not null check (length(reason) >= 5),
  instructions  text not null check (length(instructions) >= 10),
  assigned_to   text,
  status        text not null default 'open' check (status in ('open', 'in_progress', 'done', 'cannot_do')),
  evidence      text,
  completed_at  timestamptz,
  dedupe_key    text,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  check (status <> 'done' or (evidence is not null and length(evidence) >= 5 and completed_at is not null)),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create unique index manual_step_dedupe on manual_step (workspace_id, dedupe_key) where dedupe_key is not null and status in ('open', 'in_progress');

create table manual_step_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  step_id       uuid not null references manual_step (id),
  from_status   text not null,
  to_status     text not null,
  note          text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create function manual_step_guard() returns trigger language plpgsql as $$
begin
  if new.status in ('done', 'cannot_do') and new.status <> old.status and
     not exists (select 1 from manual_step_event e where e.step_id = new.id and e.to_status = new.status
                 and e.author_kind = 'person' and e.created_at = now()) then
    raise exception 'only a person closes a manual step';
  end if;
  return new;
end $$;
create trigger manual_step_guard before update on manual_step for each row execute function manual_step_guard();

-- Pace: the owner's own limits per channel. Not YouTube rules.
create table pace_limit (
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  channel_id         uuid not null,
  max_per_week       integer not null check (max_per_week between 0 and 50),
  max_per_day        integer not null check (max_per_day between 0 and 20),
  min_gap_hours      numeric not null check (min_gap_hours between 0 and 168),
  created_at         timestamptz not null default now(),
  author_kind        text not null check (author_kind = 'person'),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

alter table approval drop constraint approval_subject_type_check;
alter table approval add constraint approval_subject_type_check check (subject_type in ('idea', 'pipeline_choice',
  'treatment_plan', 'title', 'thumbnail', 'experiment', 'distinctness_override', 'video', 'repair', 'rights_exception',
  'disclosure', 'production_warning', 'similarity_warning', 'prompt_promotion', 'check_waiver', 'publish_package',
  'translation', 'pace_exception'));

create or replace function approval_needs_policy() returns trigger language plpgsql as $$
declare d policy_decision;
begin
  if new.subject_type in ('video', 'rights_exception', 'prompt_promotion', 'check_waiver', 'similarity_warning',
                          'production_warning', 'repair', 'disclosure', 'publish_package', 'translation', 'pace_exception') then
    select * into d from policy_decision where id = new.policy_decision_id;
    if d.id is null or d.outcome <> 'allow' or d.inputs->>'subject_id' is distinct from new.subject_id::text
       or d.author_ref <> new.author_ref or d.created_at < now() - interval '5 minutes' then
      raise exception 'a % decision needs an allowed policy decision about the same subject by the same person', new.subject_type;
    end if;
  end if;
  return new;
end $$;

alter table notification drop constraint notification_kind_check;
alter table notification add constraint notification_kind_check check (kind in ('job.done', 'job.failed', 'system.warning',
  'budget.warning', 'security', 'delivery.failing', 'risk.threshold', 'stop_switch', 'review.decision_needed',
  'publishing'));

call finish_table('publishing_lock', true);
call finish_table('quota_config', true);
call finish_table('quota_call', true);
call finish_table('publish_package');
call finish_table('translation', true);
call finish_table('publish_consent');
call finish_table('publish_consent_item', true);
call finish_table('upload_job');
call finish_table('upload_event', true);
call finish_table('caption_upload', true);
call finish_table('manual_step');
call finish_table('manual_step_event', true);
call finish_table('pace_limit', true);
revoke delete on publish_package, publish_consent, upload_job, manual_step from creatoros_app;
grant execute on function publishing_locked() to creatoros_app;

-- Consent can only be withdrawn, never rewritten.
create function consent_guard() returns trigger language plpgsql as $$
begin
  if (new.statement, new.expires_at, new.policy_decision_id, new.author_ref) is distinct from
     (old.statement, old.expires_at, old.policy_decision_id, old.author_ref)
     or (old.revoked_at is not null and new.revoked_at is distinct from old.revoked_at) then
    raise exception 'consent can only be withdrawn, never rewritten';
  end if;
  return new;
end $$;
create trigger consent_guard before update on publish_consent for each row execute function consent_guard();
