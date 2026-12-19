-- Phase 5: review, compliance and gates.
-- Records are append-only wherever history matters: a later decision is a new row, never an edit.

-- The stop switch as one database function, so the broker, the engine and the policy engine read it the same way.
create function stop_engaged(ch uuid) returns boolean language sql stable as $$
  select coalesce((select state = 'engaged' from stop_switch where channel_id is null
                    order by created_at desc, id desc limit 1), false)
      or (ch is not null and coalesce((select state = 'engaged' from stop_switch where channel_id = ch
                                        order by created_at desc, id desc limit 1), false))
$$;

-- Review comments: timestamped, beat-level or segment-level -------------------------------------------
create table review_comment (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  production_id uuid not null references production (id),
  at_seconds    numeric check (at_seconds is null or at_seconds >= 0),
  beat_id       text,
  segment_id    text,
  severity      text not null check (severity in ('critical', 'major', 'minor', 'note')),
  body          text not null check (length(body) between 1 and 4000),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table review_status (                 -- a person starts and completes a review; newest row is current
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  production_id uuid not null references production (id),
  status        text not null check (status in ('in_review', 'complete')),
  summary       text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Frames pulled from a specific render as evidence --------------------------------------------------------
create table frame_evidence (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  production_id uuid not null references production (id),
  artefact_id   uuid not null references artefact (id),       -- the exact render the frame came from
  video_sha256  char(64) not null,
  at_seconds    numeric not null check (at_seconds >= 0),
  span_seconds  numeric not null default 0 check (span_seconds >= 0),
  frames        integer not null check (frames between 1 and 16),
  sha256        char(64) not null,                            -- the stored picture (one frame or a strip)
  measurements  jsonb not null default '{}',                  -- brightness, spread: what the picture measures
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Findings: one per problem, with the evidence that supports it --------------------------------------------
create table review_run (                    -- one analysis pass over one render, and what it actually received
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  production_id  uuid not null references production (id),
  kind           text not null check (kind in ('analysis', 'model', 'similarity', 'disclosure')),
  reviewer       text not null,                               -- analyzer set, or model id
  prompt_version_id uuid,
  inputs         jsonb not null default '{}',                 -- what was sent: script sha, frame ids, check ids
  categories     jsonb not null default '{}',                 -- category -> 'run' or 'not_run: reason'
  rejected       jsonb not null default '[]',                 -- model claims refused (no evidence, unknown frames)
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);

create table review_finding (
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  production_id  uuid not null references production (id),
  run_id         uuid references review_run (id),
  category       text not null check (category in ('script_accuracy', 'factual_accuracy', 'visual_relevance',
                   'narration_quality', 'audio_quality', 'editing_quality', 'pacing', 'repetition', 'continuity',
                   'packaging_consistency', 'rights_disclosure')),
  severity       text not null check (severity in ('critical', 'major', 'minor')),
  source         text not null check (source in ('deterministic', 'model', 'person')),
  model          text,
  prompt_version_id uuid,
  beat_id        text,
  segment_id     text,
  at_seconds     numeric check (at_seconds is null or at_seconds >= 0),
  finding        text not null check (length(finding) between 5 and 2000),
  evidence       jsonb not null,
  frame_ids      uuid[] not null default '{}',
  confidence     text not null check (confidence in ('measured', 'high', 'medium', 'low')),
  certainty      text not null check (certainty in ('measured', 'uncertain')),
  suggested_correction text not null default '',
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false,
  check (evidence <> '{}'::jsonb and evidence <> '[]'::jsonb),
  check (source <> 'model' or (model is not null and certainty = 'uncertain' and confidence <> 'measured')),
  check (source <> 'deterministic' or confidence = 'measured')
);

create table finding_decision (              -- a person confirms, rejects or leaves open a finding
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  finding_id    uuid not null references review_finding (id),
  decision      text not null check (decision in ('confirmed', 'rejected', 'unresolved')),
  note          text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- A visual finding from a model may be confirmed only against frames from that render.
create function finding_needs_frames() returns trigger language plpgsql as $$
declare f review_finding;
begin
  select * into f from review_finding where id = new.finding_id;
  if new.decision = 'confirmed' and f.source = 'model'
     and f.category in ('visual_relevance', 'editing_quality', 'continuity', 'repetition') then
    if cardinality(f.frame_ids) = 0 or exists (
         select 1 from unnest(f.frame_ids) fid where not exists (
           select 1 from frame_evidence e where e.id = fid and e.production_id = f.production_id)) then
      raise exception 'a visual claim from a model cannot be confirmed without frames from the same render';
    end if;
  end if;
  return new;
end $$;
create trigger finding_needs_frames before insert on finding_decision for each row execute function finding_needs_frames();

-- Repair requests -------------------------------------------------------------------------------------------
create table repair_request (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  video_id        uuid not null references production (id),     -- the first render of this video
  production_id   uuid not null references production (id),     -- the render version it was raised against
  target          text not null check (target in ('script_beat', 'narration', 'visual_treatment', 'asset', 'timeline',
                                                  'audio', 'captions', 'segment', 'packaging')),
  beat_id         text,
  segment_id      text,
  problem         text not null check (length(problem) >= 5),
  severity        text not null check (severity in ('critical', 'major', 'minor')),
  requested_change text not null check (length(requested_change) >= 5),
  evidence        jsonb not null default '{}',
  finding_id      uuid references review_finding (id),
  status          text not null default 'open' check (status in ('open', 'assigned', 'in_progress', 'awaiting_review',
                                                                  'resolved', 'rejected', 'reopened')),
  assigned_to     text,
  fixed_in        uuid references production (id),
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  check (beat_id is not null or segment_id is not null or target = 'packaging')
);

create table repair_event (                  -- every status change, append-only
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  repair_id     uuid not null references repair_request (id),
  from_status   text not null,
  to_status     text not null,
  note          text not null default '',
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Only status, assignee and the fixing render may change on a repair request; the request itself is fixed.
create function repair_guard() returns trigger language plpgsql as $$
begin
  if (new.video_id, new.production_id, new.target, coalesce(new.beat_id, ''), coalesce(new.segment_id, ''), new.problem,
      new.severity, new.requested_change, new.evidence, new.author_kind, new.author_ref)
     is distinct from
     (old.video_id, old.production_id, old.target, coalesce(old.beat_id, ''), coalesce(old.segment_id, ''), old.problem,
      old.severity, old.requested_change, old.evidence, old.author_kind, old.author_ref) then
    raise exception 'a repair request cannot be rewritten; raise a new one';
  end if;
  if not exists (select 1 from repair_event where repair_id = new.id and to_status = new.status
                 and created_at = now()) then
    raise exception 'a repair status change must be recorded as an event in the same step';
  end if;
  return new;
end $$;
create trigger repair_guard before update on repair_request for each row execute function repair_guard();

-- Readiness ---------------------------------------------------------------------------------------------
create table readiness_record (              -- every computed state, with its reasons and inputs
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  production_id uuid not null references production (id),
  state         text not null check (state in ('not_reviewed', 'in_review', 'changes_required', 'blocked',
                                                'ready_for_approval', 'approved', 'rejected')),
  reasons       jsonb not null default '[]',
  inputs        jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Approvals: new subjects and decisions; consequential ones must point at an allowed policy decision ------
alter table approval drop constraint approval_subject_type_check;
alter table approval add constraint approval_subject_type_check check (subject_type in ('idea', 'pipeline_choice',
  'treatment_plan', 'title', 'thumbnail', 'experiment', 'distinctness_override', 'video', 'repair', 'rights_exception',
  'disclosure', 'production_warning', 'similarity_warning', 'prompt_promotion', 'check_waiver'));
alter table approval drop constraint approval_decision_check;
alter table approval add constraint approval_decision_check check (decision in ('approved', 'rejected', 'revoked',
  'changes_requested', 'deferred'));
alter table approval add column policy_decision_id uuid references policy_decision (id);

create function approval_needs_policy() returns trigger language plpgsql as $$
declare d policy_decision;
begin
  if new.subject_type in ('video', 'rights_exception', 'prompt_promotion', 'check_waiver', 'similarity_warning',
                          'production_warning', 'repair', 'disclosure') then
    select * into d from policy_decision where id = new.policy_decision_id;
    if d.id is null or d.outcome <> 'allow' or d.inputs->>'subject_id' is distinct from new.subject_id::text
       or d.author_ref <> new.author_ref or d.created_at < now() - interval '5 minutes' then
      raise exception 'a % decision needs an allowed policy decision about the same subject by the same person', new.subject_type;
    end if;
  end if;
  return new;
end $$;
create trigger approval_needs_policy before insert on approval for each row execute function approval_needs_policy();

-- Similarity ----------------------------------------------------------------------------------------------
create table similarity_finding (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  production_id   uuid not null references production (id),
  run_id          uuid references review_run (id),
  kind            text not null check (kind in ('reused_script', 'near_duplicate_script', 'repeated_sentence',
                    'repeated_sequence', 'repeated_shot', 'duplicate_segment', 'reused_thumbnail',
                    'near_identical_packaging')),
  scope           text not null check (scope in ('same_video', 'same_channel', 'other_channel')),
  other_production_id uuid references production (id),
  score           numeric,
  severity        text not null check (severity in ('critical', 'major', 'minor')),
  evidence        jsonb not null,
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

-- Disclosure ----------------------------------------------------------------------------------------------
create table disclosure_assessment (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  production_id uuid not null references production (id),
  run_id        uuid references review_run (id),
  category      text not null check (category in ('altered_or_synthetic', 'third_party_content', 'paid_promotion')),
  assessment    text not null check (assessment in ('required', 'not_required', 'uncertain')),
  evidence      jsonb not null,
  basis         text not null,                 -- the platform rule relied on, with its source and read date
  platform_setting text not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table disclosure_decision (
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  assessment_id  uuid not null references disclosure_assessment (id),
  decision       text not null check (decision in ('disclose', 'do_not_disclose')),
  platform_setting text not null,
  note           text not null check (length(note) >= 5),
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind = 'person'),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);

create function disclosure_consistent() returns trigger language plpgsql as $$
begin
  if new.decision = 'do_not_disclose' and exists (select 1 from disclosure_assessment where id = new.assessment_id
                                                   and assessment = 'required') then
    raise exception 'the assessment says this disclosure is required; it cannot be decided away';
  end if;
  return new;
end $$;
create trigger disclosure_consistent before insert on disclosure_decision for each row execute function disclosure_consistent();

-- Incidents and risk limits ------------------------------------------------------------------------------
create table compliance_incident (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  origin        text not null check (origin in ('platform', 'internal')),   -- YouTube acted, or our own warning
  kind          text not null,
  severity      text not null check (severity in ('critical', 'major', 'minor')),
  channel_id    uuid,
  production_id uuid references production (id),
  occurred_at   timestamptz not null,
  expires_at    timestamptz,                   -- platform strikes expire after 90 days per YouTube's pages
  evidence      jsonb not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  check (evidence <> '{}'::jsonb),
  check (origin <> 'platform' or author_kind = 'person'),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table incident_update (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  incident_id   uuid not null references compliance_incident (id),
  status        text not null check (status in ('open', 'appealed', 'resolved', 'expired')),
  resolution    text not null default '',
  preventive_action text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table risk_limit (                     -- internal CreatorOS limits, set by the owner; newest row per scope applies
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references workspace (id),
  channel_id       uuid,
  window_days      integer not null check (window_days between 1 and 365),
  max_platform     integer not null check (max_platform >= 0),
  max_internal     integer not null check (max_internal >= 0),
  restricted_actions text[] not null,
  created_at       timestamptz not null default now(),
  author_kind      text not null check (author_kind in ('person', 'role', 'step')),
  author_ref       text not null check (author_ref <> ''),
  is_sample        boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table risk_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid,
  kind          text not null check (kind in ('threshold_reached', 'threshold_cleared')),
  trigger       jsonb not null,
  restricted_actions text[] not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- Operating modes: supervised authorisations ----------------------------------------------------------------
create table mode_authorisation (             -- in supervised mode, which routine step may run without a person
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  channel_id    uuid not null,
  action        text not null,
  max_per_day   integer not null check (max_per_day between 0 and 1000),
  max_severity  text not null default 'minor' check (max_severity in ('minor', 'major')),
  revoked       boolean not null default false,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

-- Prompt and model evaluation gates --------------------------------------------------------------------------
create table eval_set (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  role          text not null,
  version       integer not null check (version > 0),
  cases         jsonb not null,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, role, version),
  check (jsonb_array_length(cases) >= 2)
);

create table prompt_version (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  role          text not null,
  version       integer not null check (version > 0),
  model         text not null,
  prompt_text   text not null check (prompt_text <> ''),
  prompt_sha256 char(64) not null,
  status        text not null default 'draft' check (status in ('draft', 'production', 'retired', 'refused')),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, role, version, model)
);
create unique index prompt_one_in_production on prompt_version (workspace_id, role) where status = 'production';

create table eval_run (
  id                uuid primary key default gen_random_uuid(),
  workspace_id      uuid not null references workspace (id),
  prompt_version_id uuid not null references prompt_version (id),
  eval_set_id       uuid not null references eval_set (id),
  model             text not null,
  results           jsonb not null,              -- per case: expected, output, pass, why
  passed            boolean not null,
  failures          jsonb not null default '[]',
  compared_with     uuid references prompt_version (id),
  comparison        jsonb not null default '{}',
  created_at        timestamptz not null default now(),
  author_kind       text not null check (author_kind in ('person', 'role', 'step')),
  author_ref        text not null check (author_ref <> ''),
  is_sample         boolean not null default false
);

-- Prompt text never changes, and nothing reaches production without a passing run on the newest set and a person.
create function prompt_guard() returns trigger language plpgsql as $$
declare latest uuid;
begin
  if new.prompt_text <> old.prompt_text or new.model <> old.model or new.prompt_sha256 <> old.prompt_sha256 then
    raise exception 'a prompt version is never edited; make a new version';
  end if;
  if new.status = 'production' and old.status <> 'production' then
    select id into latest from eval_set where role = new.role order by version desc limit 1;
    if latest is null or not exists (select 1 from eval_run where prompt_version_id = new.id and eval_set_id = latest
                                     and passed and model = new.model) then
      raise exception 'prompt % v% has no passing evaluation on the newest evaluation set', new.role, new.version;
    end if;
    if not exists (select 1 from approval where subject_type = 'prompt_promotion' and subject_id = new.id
                   and decision = 'approved') then
      raise exception 'promotion needs a person''s approval';
    end if;
  end if;
  return new;
end $$;
create trigger prompt_guard before update on prompt_version for each row execute function prompt_guard();

alter table notification drop constraint notification_kind_check;
alter table notification add constraint notification_kind_check check (kind in ('job.done', 'job.failed', 'system.warning',
  'budget.warning', 'security', 'delivery.failing', 'risk.threshold', 'stop_switch', 'review.decision_needed'));

call finish_table('review_comment', true);
call finish_table('review_status', true);
call finish_table('frame_evidence', true);
call finish_table('review_run', true);
call finish_table('review_finding', true);
call finish_table('finding_decision', true);
call finish_table('repair_request');
call finish_table('repair_event', true);
call finish_table('readiness_record', true);
call finish_table('similarity_finding', true);
call finish_table('disclosure_assessment', true);
call finish_table('disclosure_decision', true);
call finish_table('compliance_incident', true);
call finish_table('incident_update', true);
call finish_table('risk_limit', true);
call finish_table('risk_event', true);
call finish_table('mode_authorisation', true);
call finish_table('eval_set', true);
call finish_table('prompt_version');
call finish_table('eval_run', true);
revoke delete on repair_request, prompt_version from creatoros_app;
grant execute on function stop_engaged(uuid) to creatoros_app;

-- The production row's readiness fields belong to the engine and the readiness engine, not to ad-hoc edits:
-- an approval state never lives on the production row; it is derived from approvals and readiness records.
