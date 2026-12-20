-- Phase 9: derivatives, localisation and supervised autonomy.
-- A derivative or a language variant is a child production of an approved parent render, made by the same universal
-- engine; the link, the source beats and segments, the rights snapshot and every check are kept here. A variant never
-- inherits its parent's approval. Supervised runs record every step with the permissions and consent they relied on;
-- interventions say what happened, why, what is needed and what happens if nobody acts. Publishing stays locked.

create table voice_profile (                     -- a voice the engine may use, with its licence provenance
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  provider        text not null check (provider <> ''),
  voice           text not null check (voice <> ''),           -- the provider's voice name or id
  language        text not null check (language ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),
  licence         text not null default '',                    -- the licence's name, as written by its publisher
  licence_ref     text not null default '',                    -- where the licence text was read (URL or file)
  commercial_use  text not null default 'unknown' check (commercial_use in ('permitted', 'not_permitted', 'unknown')),
  speaker_consent text not null default '',                    -- for a cloned or recorded voice: the speaker's consent record
  pronunciation   jsonb not null default '{}',                 -- word -> how to say it, for this voice
  note            text not null default '',
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind = 'person'),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  check (commercial_use = 'unknown' or (licence <> '' and licence_ref <> ''))
);

create table voice_profile_decision (            -- a person checks the licence; the newest decision applies
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  voice_profile_id uuid not null references voice_profile (id),
  decision        text not null check (decision in ('verified', 'rejected')),
  note            text not null check (length(note) >= 10),
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind = 'person'),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table derivative_candidate (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  parent_production_id uuid not null references production (id),
  channel_id      uuid,
  format          text not null check (format in ('short', 'clip', 'highlight', 'alt_edit', 'extract')),
  beat_ids        text[] not null check (cardinality(beat_ids) > 0),
  source_segments jsonb not null,                              -- parent segment ids and times, in order
  seconds         numeric not null check (seconds > 0),
  evidence        jsonb not null,                              -- every signal used, with its value and basis
  context_needed  boolean not null,
  context_notes   jsonb not null default '[]',
  hook            jsonb not null,                              -- proposed opening line and why
  structure       jsonb not null,                              -- opening, body, ending
  similarity      jsonb not null default '[]',                 -- overlap with other candidates and derivatives
  status          text not null default 'proposed' check (status in ('proposed', 'rejected', 'accepted', 'produced')),
  status_reason   text not null default '',
  planner         text not null,                               -- rule set version that proposed it (no model)
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table variant (                           -- the parent-child link for derivatives and language variants
  id                  uuid primary key default gen_random_uuid(),
  workspace_id        uuid not null references workspace (id),
  kind                text not null check (kind in ('derivative', 'localisation')),
  parent_production_id uuid not null references production (id),   -- the exact approved parent render
  parent_root_id      uuid not null references production (id),
  child_production_id uuid unique references production (id),       -- set once, when the engine starts it
  candidate_id        uuid references derivative_candidate (id),
  format              text,                                          -- derivative format, or 'revoice' / 'subtitles'
  source_language     text not null check (source_language ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),
  language            text not null check (language ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),
  channel_id          uuid not null,
  parent_pipeline_id  uuid not null references pipeline_definition (id),
  pipeline_id         uuid not null references pipeline_definition (id),
  voice_profile_id    uuid references voice_profile (id),
  title               text not null check (length(title) between 1 and 100),
  source_beats        jsonb not null,            -- [{beat, parent_beat, text, source_text, sources}] in order
  source_segments     jsonb not null default '[]',
  source_asset_ids    uuid[] not null default '{}',
  rights              jsonb not null,            -- the parent's asset rights as they stood when the variant was planned
  modifications       jsonb not null default '{}',
  script              text not null,
  script_sha256       char(64) not null,
  params              jsonb not null default '{}',
  status              text not null default 'planned' check (status in ('planned', 'blocked', 'queued', 'producing',
                                                    'validating', 'in_review', 'approved', 'rejected', 'cancelled', 'failed')),
  status_reason       text not null default '',
  created_at          timestamptz not null default clock_timestamp(),
  updated_at          timestamptz not null default clock_timestamp(),
  author_kind         text not null check (author_kind in ('person', 'role', 'step')),
  author_ref          text not null check (author_ref <> ''),
  is_sample           boolean not null default false,
  check (kind <> 'derivative' or candidate_id is not null),
  check (kind <> 'localisation' or candidate_id is null),
  check (kind <> 'localisation' or language <> source_language),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
-- one live language variant per source video and language
create unique index variant_one_language on variant (workspace_id, parent_root_id, language, format)
  where kind = 'localisation' and status not in ('rejected', 'cancelled', 'failed');


create table variant_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  variant_id    uuid not null references variant (id),
  kind          text not null,
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table variant_check (                     -- each validation result, as measured; never edited
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  variant_id    uuid not null references variant (id),
  production_id uuid references production (id),
  run           uuid not null,                   -- one validation pass
  check_id      text not null,
  result        text not null check (result in ('pass', 'fail', 'warn', 'not_run')),
  severity      text not null check (severity in ('minor', 'major', 'critical')),
  finding       text not null default '',
  evidence      jsonb not null default '{}',
  beat_id       text,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table glossary_term (                     -- terminology rules for translation, set by people
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid,
  source_language text not null,
  language      text not null,
  term          text not null check (term <> ''),
  rule          text not null check (rule in ('keep', 'translate_as')),
  target        text not null default '',
  note          text not null default '',
  retired_at    timestamptz,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  check (rule <> 'translate_as' or target <> ''),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table translation_beat (                  -- each translated beat; a correction is a new revision
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  variant_id    uuid not null references variant (id),
  beat_id       text not null,
  revision      integer not null check (revision > 0),
  source_text   text not null,
  text          text not null,
  on_screen     jsonb not null default '{}',     -- translated on-screen fields: title, labels
  source        text not null check (source in ('person', 'model')),
  model         jsonb not null default '{}',     -- model and prompt version, when a model translated it
  notes         jsonb not null default '[]',     -- ambiguities, cultural references, adaptations, each with a reason
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (variant_id, beat_id, revision)
);

create table batch_consent (                     -- consent for supervised operations: scoped, time-bounded, revocable
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  channel_id      uuid not null,
  actions         text[] not null check (cardinality(actions) > 0),
  pipelines       text[] not null default '{}',   -- 'name@version'; empty means none (never "any")
  subjects        jsonb not null default '{}',    -- subject id -> fingerprint when consent was given
  max_uses        integer not null check (max_uses between 1 and 500),
  statement       text not null check (length(statement) >= 10),
  scope_hash      char(64) not null,
  expires_at      timestamptz not null,
  revoked_at      timestamptz,
  revoked_by      text,
  revoke_reason   text,
  policy_decision_id uuid not null references policy_decision (id),
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind = 'person'),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  check (expires_at > created_at),
  check (cardinality(pipelines) > 0),
  check ((revoked_at is null) = (revoked_by is null)),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create function batch_consent_guard() returns trigger language plpgsql as $$
begin
  if old.revoked_at is not null then
    raise exception 'a withdrawn consent stays withdrawn';
  end if;
  if (to_jsonb(new) - 'revoked_at' - 'revoked_by' - 'revoke_reason') <>
     (to_jsonb(old) - 'revoked_at' - 'revoked_by' - 'revoke_reason') then
    raise exception 'a consent''s scope cannot be changed; give a new consent';
  end if;
  return new;
end $$;
create trigger batch_consent_guard before update on batch_consent for each row execute function batch_consent_guard();

create table batch_consent_use (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  consent_id    uuid not null references batch_consent (id),
  action        text not null,
  subject_id    uuid not null,
  subject_fingerprint char(64) not null,
  run_id        uuid,
  policy_decision_id uuid references policy_decision (id),
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (consent_id, action, subject_id)
);

create table resource_limit (                    -- owner-set limits for supervised work, per channel; newest applies
  id                    uuid primary key default gen_random_uuid(),
  workspace_id          uuid not null references workspace (id),
  channel_id            uuid not null,
  max_active_runs       integer not null check (max_active_runs between 0 and 20),
  max_jobs_per_day      integer not null check (max_jobs_per_day between 0 and 200),
  failure_budget_per_day integer not null check (failure_budget_per_day between 0 and 50),
  max_render_minutes_per_job numeric not null check (max_render_minutes_per_job > 0),
  reason                text not null check (length(reason) >= 3),
  created_at            timestamptz not null default clock_timestamp(),
  author_kind           text not null check (author_kind in ('person', 'step')),
  author_ref            text not null check (author_ref <> ''),
  is_sample             boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table autonomy_run (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid not null,
  kind          text not null check (kind in ('derivative', 'localisation')),
  mode          text not null,                   -- the channel's operating mode when the run started
  consent_id    uuid references batch_consent (id),
  variant_ids   uuid[] not null check (cardinality(variant_ids) > 0),
  status        text not null default 'running' check (status in ('running', 'waiting_human', 'stopped', 'completed',
                                                                   'partially_completed', 'failed', 'cancelled')),
  status_reason text not null default '',
  started_by    text not null,
  created_at    timestamptz not null default clock_timestamp(),
  updated_at    timestamptz not null default clock_timestamp(),
  finished_at   timestamptz,
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table autonomy_step (                     -- one row per step of a run; the key makes every step happen once
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  run_id        uuid not null references autonomy_run (id),
  step_key      text not null,
  seq           integer not null,
  action        text not null,
  subject_id    uuid,
  status        text not null check (status in ('started', 'done', 'failed_retryable', 'failed', 'refused', 'skipped',
                                                'waiting_human', 'held')),
  attempts      integer not null default 1,
  external      boolean not null default false,  -- reaches outside CreatorOS; never retried before reconciling
  idempotency_key text,
  permissions   jsonb not null default '[]',     -- policy decision ids and outcomes
  consent       jsonb not null default '{}',     -- the consent and use it relied on
  inputs        jsonb not null default '{}',
  outputs       jsonb not null default '{}',
  validation    jsonb not null default '{}',
  models        jsonb not null default '{}',     -- model and prompt versions (none in Phase 9: rules only)
  resources     jsonb not null default '{}',
  error         text not null default '',
  created_at    timestamptz not null default clock_timestamp(),
  finished_at   timestamptz,
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (run_id, step_key)
);

create table intervention (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  run_id          uuid references autonomy_run (id),
  variant_id      uuid references variant (id),
  production_id   uuid references production (id),
  channel_id      uuid,
  kind            text not null check (kind in ('uncertain_fact', 'missing_rights', 'low_confidence', 'failed_validation',
                                                'unusual_cost', 'unusual_resources', 'channel_change', 'publishing_decision',
                                                'approved_content_change', 'new_configuration', 'external_ambiguous',
                                                'capacity', 'stop_switch', 'consent_required', 'permission_denied')),
  what_happened   text not null check (length(what_happened) >= 10),
  why             text not null check (length(why) >= 10),
  evidence        jsonb not null,
  decision_needed text not null check (length(decision_needed) >= 10),
  if_no_action    text not null check (length(if_no_action) >= 10),
  options         text[] not null check (cardinality(options) > 0),
  dedupe_key      text not null,
  status          text not null default 'open' check (status in ('open', 'resolved', 'dismissed')),
  resolution      text not null default '',
  resolved_by     text,
  resolved_at     timestamptz,
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  unique (workspace_id, dedupe_key),
  check ((status = 'open') = (resolved_by is null)),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

call finish_table('voice_profile', true);
call finish_table('voice_profile_decision', true);
call finish_table('derivative_candidate');
call finish_table('variant');
call finish_table('variant_event', true);
call finish_table('variant_check', true);
call finish_table('glossary_term');
call finish_table('translation_beat', true);
call finish_table('batch_consent');
call finish_table('batch_consent_use', true);
call finish_table('resource_limit', true);
call finish_table('autonomy_run');
call finish_table('autonomy_step');
call finish_table('intervention');
revoke delete on derivative_candidate, variant, glossary_term, batch_consent, autonomy_run, autonomy_step, intervention
  from creatoros_app;

-- A localisation's script is filled in from its translations and may be corrected until its render starts; after
-- that it is fixed like everything else about the variant.
create function variant_guard() returns trigger language plpgsql as $$
begin
  if new.parent_production_id <> old.parent_production_id or new.parent_root_id <> old.parent_root_id
     or new.kind <> old.kind or new.language <> old.language or new.rights <> old.rights
     or new.pipeline_id <> old.pipeline_id or new.channel_id <> old.channel_id then
    raise exception 'a variant''s parent, language, channel, pipeline and rights snapshot are fixed; plan a new variant';
  end if;
  if (new.script <> old.script or new.script_sha256 <> old.script_sha256 or new.source_beats <> old.source_beats)
     and (old.child_production_id is not null or old.kind <> 'localisation') then
    raise exception 'a variant''s script is fixed once planned (a localisation''s, once its render starts)';
  end if;
  if old.child_production_id is not null and new.child_production_id is distinct from old.child_production_id then
    raise exception 'a variant''s production is set once';
  end if;
  if old.status in ('approved', 'rejected', 'cancelled') and new.status <> old.status then
    raise exception 'a finished variant does not change status';
  end if;
  new.updated_at := clock_timestamp();
  return new;
end $$;
create trigger variant_guard before update on variant for each row execute function variant_guard();

create function autonomy_step_guard() returns trigger language plpgsql as $$
begin
  if old.status = 'done' and (new.status <> 'done' or new.outputs <> old.outputs) then
    raise exception 'a finished step is never redone or rewritten';
  end if;
  if new.run_id <> old.run_id or new.step_key <> old.step_key or new.action <> old.action then
    raise exception 'a step''s identity is fixed';
  end if;
  return new;
end $$;
create trigger autonomy_step_guard before update on autonomy_step for each row execute function autonomy_step_guard();

alter table approval drop constraint approval_subject_type_check;
alter table approval add constraint approval_subject_type_check check (subject_type in ('idea', 'pipeline_choice',
  'treatment_plan', 'title', 'thumbnail', 'experiment', 'distinctness_override', 'video', 'repair', 'rights_exception',
  'disclosure', 'production_warning', 'similarity_warning', 'prompt_promotion', 'check_waiver', 'publish_package',
  'translation', 'pace_exception', 'variant_title', 'language_review', 'variant_check_accept', 'subtitles'));

create or replace function approval_needs_policy() returns trigger language plpgsql as $$
declare d policy_decision;
begin
  if new.subject_type in ('video', 'rights_exception', 'prompt_promotion', 'check_waiver', 'similarity_warning',
                          'production_warning', 'repair', 'disclosure', 'publish_package', 'translation', 'pace_exception',
                          'variant_title', 'language_review', 'variant_check_accept', 'subtitles') then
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
  'publishing', 'autonomy'));
