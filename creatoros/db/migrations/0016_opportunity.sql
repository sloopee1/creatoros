-- Phase 8: opportunity intelligence and experiments.
-- Everything here is planning data. Nothing creates a channel, spends money or touches a live video.
-- Evidence keeps its source, timestamp, classification and provenance; competitor statistics keep their
-- 29-day expiry; revenue figures cannot be saved without a source; decisions are append-only events.

create table opportunity (
  id                  uuid primary key default gen_random_uuid(),
  workspace_id        uuid not null references workspace (id),
  channel_id          uuid,                                   -- an existing channel, or null for a workspace-level idea
  kind                text not null check (kind in ('existing_channel', 'new_channel', 'niche', 'emerging_topic',
                                                    'audience_need', 'format', 'production_advantage', 'performance_gap',
                                                    'from_lesson')),
  name                text not null check (length(name) between 3 and 160),
  description         text not null check (length(description) >= 10),
  target_audience     text not null check (length(target_audience) >= 3),
  direction           text not null check (length(direction) >= 3),   -- proposed niche or content direction
  assumptions         jsonb not null default '[]',
  risks               jsonb not null default '[]',
  pipelines           text[] not null default '{}',
  production_estimate jsonb not null default '{}',
  next_validation     text not null default '',
  status              text not null default 'hypothesis' check (status in ('hypothesis', 'evidence_backed', 'validating',
                                                                           'recommended', 'paused', 'stopped', 'archived')),
  origin              jsonb not null default '{}',            -- who or what proposed it: person, rule set, model and prompt
  created_at          timestamptz not null default clock_timestamp(),
  updated_at          timestamptz not null default now(),
  author_kind         text not null check (author_kind in ('person', 'role', 'step')),
  author_ref          text not null check (author_ref <> ''),
  is_sample           boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table opportunity_event (                 -- every change and decision, never edited
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  opportunity_id  uuid not null references opportunity (id),
  kind            text not null,
  before          jsonb,
  after           jsonb,
  note            text not null default '',
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table opportunity_evidence (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  opportunity_id  uuid not null references opportunity (id),
  type            text not null check (type in ('observed_fact', 'first_party_analytics', 'calculated', 'public_info',
                                                'competitor_observation', 'competitor_current', 'research_finding',
                                                'ai_hypothesis', 'human_judgement', 'prediction', 'estimate',
                                                'experiment_result', 'lesson')),
  classification  text not null check (classification in ('observed', 'calculated', 'qualitative', 'hypothesis',
                                                          'prediction', 'confirmed_result')),
  component       text,                            -- which evaluation component it speaks to
  stance          text not null default 'supports' check (stance in ('supports', 'against', 'neutral')),
  statement       text not null check (length(statement) between 3 and 1000),
  source          text not null check (source <> ''),
  source_ref      text not null default '',
  observed_at     timestamptz not null,            -- when the evidence was true or seen (its timestamp)
  verification    text not null check (verification in ('verified', 'unverified', 'not_verifiable')),
  confidence      text check (confidence in ('low', 'medium', 'high')),
  retention       text not null default 'keep' check (retention in ('keep', 'competitor_stat_29d')),
  expires_at      timestamptz,
  provenance      jsonb not null,
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  check (provenance <> '{}'::jsonb),
  -- a hypothesis, judgement, prediction or estimate is never verified
  check (type not in ('ai_hypothesis', 'human_judgement', 'prediction', 'estimate') or verification = 'not_verifiable'),
  check (classification not in ('hypothesis', 'prediction') or verification = 'not_verifiable'),
  check (verification <> 'verified' or source_ref <> ''),
  check (type <> 'competitor_observation' or (statement !~* '[0-9][0-9.,]*\s*(k|m|b|views?|subs|subscribers|likes|comments|%|x|score|ctr|per\s+(day|hour))(?![[:alpha:]])'
         and statement !~* '(views?|subs|subscribers|likes|comments|ctr|score)\s*:?\s*[0-9]')),
  -- current competitor figures may be shown, held for 29 days at most, never used to calculate anything kept
  check (type <> 'competitor_current' or (retention = 'competitor_stat_29d' and expires_at is not null)),
  check (retention <> 'competitor_stat_29d' or (expires_at is not null and expires_at <= observed_at + interval '29 days')),
  check (type <> 'calculated' or provenance ? 'calculation')
);

create table revenue_figure (                    -- no figure without a source; classification says what kind of number it is
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  subject_type    text not null check (subject_type in ('channel', 'opportunity', 'proposal', 'competitor', 'niche')),
  subject_id      uuid,
  subject_label   text not null default '',
  amount_micros   bigint not null check (amount_micros >= 0),
  currency        char(3) not null check (currency = upper(currency)),
  period_start    date not null,
  period_end      date not null,
  scope           text not null check (length(scope) >= 5),          -- what the figure covers (e.g. ad revenue, one channel)
  classification  text not null check (classification in ('actual', 'externally_reported', 'estimate', 'hypothetical')),
  source          text not null check (length(source) >= 3),
  source_ref      text not null default '',
  evidence_date   date not null,
  basis           text not null default '',
  provenance      jsonb not null default '{}',
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  check (period_end >= period_start),
  check (classification not in ('actual', 'externally_reported') or source_ref <> ''),
  check (classification not in ('estimate', 'hypothetical') or length(basis) >= 10),
  check (subject_type <> 'competitor' or classification <> 'actual'),            -- nobody's revenue but ours is verified
  check (not (provenance ? 'competitor_stat_id'))                               -- never calculated from competitor API data
);

create table opportunity_evaluation (            -- each evaluation kept as run; components, never one score
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  opportunity_id  uuid not null references opportunity (id),
  method          text not null,
  components      jsonb not null,
  summary         jsonb not null,
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table opportunity_comparison (            -- a person's pairwise judgement, as in Phase 4
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  opp_a              uuid not null references opportunity (id),
  opp_b              uuid not null references opportunity (id),
  outcome            text not null check (outcome in ('a', 'b', 'tie')),
  reasoning          text not null check (length(reasoning) >= 10),
  factors            jsonb not null default '{}',
  confidence         text check (confidence in ('low', 'medium', 'high')),
  evaluation_ids     jsonb not null default '[]',
  created_at         timestamptz not null default clock_timestamp(),
  author_kind        text not null check (author_kind = 'person'),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  check (opp_a <> opp_b)
);

create table channel_proposal (                  -- a planning artefact; it has no channel and can never create one
  id                     uuid primary key default gen_random_uuid(),
  workspace_id           uuid not null references workspace (id),
  opportunity_id         uuid not null references opportunity (id),
  concept                text not null check (length(concept) >= 10),
  target_audience        text not null check (length(target_audience) >= 3),
  positioning            text not null check (length(positioning) >= 10),
  demand_evidence        jsonb not null default '[]',     -- opportunity_evidence ids
  differentiation        text not null check (length(differentiation) >= 10),
  formats                jsonb not null default '[]',
  pipelines              text[] not null default '{}',
  example_concepts       jsonb not null default '[]',
  workload               jsonb not null default '{}',
  resources              jsonb not null default '{}',
  risks                  jsonb not null default '[]',
  uncertainties          jsonb not null default '[]',
  validation_experiments jsonb not null default '[]',     -- trial ids
  launch_conditions      jsonb not null default '[]',
  reasons_not_to_launch  jsonb not null default '[]',
  status                 text not null default 'draft' check (status in ('draft', 'in_review', 'approved_for_validation',
                                                                        'rejected', 'archived')),
  created_at             timestamptz not null default clock_timestamp(),
  updated_at             timestamptz not null default now(),
  author_kind            text not null check (author_kind in ('person', 'role', 'step')),
  author_ref             text not null check (author_ref <> ''),
  is_sample              boolean not null default false,
  check (jsonb_array_length(reasons_not_to_launch) >= 1),
  check (jsonb_array_length(launch_conditions) >= 1)
);

create table proposal_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  proposal_id   uuid not null references channel_proposal (id),
  kind          text not null,
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table rule_set (                          -- launch and stop rules, versioned; every rule says why it exists
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  name          text not null check (name ~ '^[a-z][a-z0-9_]{1,60}$'),
  version       integer not null check (version >= 1),
  rules         jsonb not null,
  review_days   integer not null check (review_days between 1 and 365),
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, name, version)
);

create table rule_decision (                     -- every evaluation of a subject against a rule set, as it came out
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  rule_set_id     uuid not null references rule_set (id),
  subject_type    text not null check (subject_type in ('opportunity', 'proposal')),
  subject_id      uuid not null,
  results         jsonb not null,
  recommendation  text not null check (recommendation in ('launch_candidate', 'continue', 'pause', 'stop',
                                                          'insufficient_evidence')),
  explanation     text not null check (length(explanation) >= 10),
  review_by       date not null,
  person_decision text check (person_decision in ('accepted', 'rejected')),
  decided_by      text,
  decision_note   text not null default '',
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

-- A rule decision's findings never change; a person's verdict is added once.
create function rule_decision_guard() returns trigger language plpgsql as $$
begin
  if new.results is distinct from old.results or new.recommendation is distinct from old.recommendation
     or new.explanation is distinct from old.explanation or new.rule_set_id is distinct from old.rule_set_id then
    raise exception 'a rule decision is never rewritten';
  end if;
  if old.person_decision is not null and new.person_decision is distinct from old.person_decision then
    raise exception 'a person''s decision on a recommendation is recorded once';
  end if;
  return new;
end $$;
create trigger rule_decision_guard before update on rule_decision for each row execute function rule_decision_guard();

create table trial (                             -- the experiment registry (Phase 4 A/B records are linked, not copied)
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  name               text not null check (length(name) between 3 and 160),
  hypothesis         text not null check (length(hypothesis) >= 10),
  reason             text not null check (length(reason) >= 10),
  changing           text not null check (length(changing) >= 3),
  held_constant      jsonb not null default '[]',
  channel_id         uuid,
  context            text not null default '',
  opportunity_id     uuid references opportunity (id),
  idea_id            uuid references idea (id),
  publication_ids    jsonb not null default '[]',
  packaging          jsonb not null default '{}',     -- title/thumbnail variant ids under test
  ab_experiment_id   uuid references experiment (id),
  pipeline           text,
  informed_by        jsonb not null default '[]',     -- lesson ids
  prediction_ids     jsonb not null default '[]',
  rule_key           text,                            -- the rule whose confidence this trial tests
  success            jsonb not null,                  -- {metric, op, value, basis}
  failure            jsonb not null,
  min_observations   integer not null check (min_observations >= 1),
  observation_days   integer not null check (observation_days >= 1),
  start_condition    text not null check (length(start_condition) >= 5),
  end_condition      text not null check (length(end_condition) >= 5),
  evidence_sources   jsonb not null default '[]',
  predicted_outcome  text not null check (predicted_outcome in ('success', 'failure', 'unknown')),
  prediction_basis   text not null default '',
  status             text not null default 'proposed' check (status in ('proposed', 'awaiting_approval', 'approved',
                                                                       'running', 'completed', 'inconclusive', 'failed',
                                                                       'cancelled')),
  started_at         timestamptz,
  ended_at           timestamptz,
  actual             jsonb,                           -- what was observed, with the cited records
  outcome            text check (outcome in ('success', 'failure', 'inconclusive')),
  interpretation     text not null default '',
  confidence         text check (confidence in ('low', 'medium', 'high')),
  created_at         timestamptz not null default clock_timestamp(),
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id),
  check (predicted_outcome = 'unknown' or length(prediction_basis) >= 5)
);

create table trial_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  trial_id      uuid not null references trial (id),
  from_status   text,
  to_status     text not null,
  note          text not null default '',
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

-- A status change happens only with its event in the same transaction; finished trials stay finished.
create function trial_guard() returns trigger language plpgsql as $$
begin
  if new.status is distinct from old.status then
    if old.status in ('completed', 'inconclusive', 'failed', 'cancelled') then
      raise exception 'a finished trial does not change status';
    end if;
    if not exists (select 1 from trial_event where trial_id = new.id and to_status = new.status
                   and created_at >= now()) then        -- an event written in this same transaction
      raise exception 'a trial status change needs its trial_event';
    end if;
  end if;
  if old.actual is not null and new.actual is distinct from old.actual then
    raise exception 'a recorded result is never rewritten';
  end if;
  return new;
end $$;
create trigger trial_guard before update on trial for each row execute function trial_guard();

create table rule_confidence_event (            -- how a trial (or a resolved comparison) moved a rule's confidence
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  rule_key      text not null check (rule_key <> ''),
  source_type   text not null check (source_type in ('trial', 'comparison', 'prior')),
  source_id     uuid,
  effect        text not null check (effect in ('supports', 'contradicts', 'no_change')),
  before        jsonb not null,
  after         jsonb not null,
  reason        text not null check (length(reason) >= 5),
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table lesson_card (                       -- reusable lessons, with the evidence that made them
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  statement       text not null check (length(statement) >= 10),
  kind            text not null check (kind in ('confirmed', 'tentative', 'rejected_hypothesis', 'context_observation')),
  scope           text not null check (scope in ('this_video', 'this_channel', 'workspace')),
  channel_id      uuid,
  factor          text not null check (factor <> ''),
  trial_ids       jsonb not null default '[]',
  legacy_lesson_ids jsonb not null default '[]',   -- Phase 4 lesson rows it builds on
  evidence        jsonb not null default '[]',
  confidence      text not null check (confidence in ('low', 'medium', 'high')),
  status          text not null default 'proposed' check (status in ('proposed', 'in_review', 'approved', 'rejected',
                                                                     'adopted', 'retired')),
  adopted_into    jsonb not null default '[]',     -- recommendation keys that use it
  supersedes      uuid references lesson_card (id),
  created_at      timestamptz not null default clock_timestamp(),
  updated_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id),
  check (jsonb_array_length(trial_ids) + jsonb_array_length(legacy_lesson_ids) >= 1),
  check (scope = 'workspace' or channel_id is not null or scope = 'this_video'),
  -- one trial never makes a confirmed or workspace-wide lesson
  check (kind <> 'confirmed' or jsonb_array_length(trial_ids) + jsonb_array_length(legacy_lesson_ids) >= 2),
  check (scope <> 'workspace' or (kind = 'confirmed' and jsonb_array_length(trial_ids) >= 3))
);

create table lesson_event (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  lesson_id     uuid not null references lesson_card (id),
  kind          text not null,
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table lesson_use (                        -- each time a recommendation drew on a lesson, and how it turned out
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  lesson_id       uuid not null references lesson_card (id),
  used_in         text not null,                   -- e.g. "opportunity_evaluation:<id>"
  outcome         text not null default 'unknown' check (outcome in ('unknown', 'helped', 'did_not_help')),
  outcome_source  uuid,                            -- the trial that told us
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

-- Comparer accuracy: a resolved comparison may now also be inconclusive, and a judge may state confidence.
alter table comparison_outcome drop constraint comparison_outcome_verdict_check;
alter table comparison_outcome add constraint comparison_outcome_verdict_check check (verdict in ('agrees', 'disagrees', 'inconclusive'));
alter table comparison add column confidence text check (confidence in ('low', 'medium', 'high'));

create table comparer_calibration (              -- each accuracy run kept, with its sample and what it recommended
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  report        jsonb not null,
  created_at    timestamptz not null default clock_timestamp(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table comparer_rule_change (              -- a changed weight in the assistant comparer, with its evidence
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  factor          text not null,
  weight_before   double precision not null,
  weight_after    double precision not null check (weight_after between 0 and 3),
  calibration_id  uuid not null references comparer_calibration (id),
  reason          text not null check (length(reason) >= 10),
  created_at      timestamptz not null default clock_timestamp(),
  author_kind     text not null check (author_kind = 'person'),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

call finish_table('opportunity');
call finish_table('opportunity_event', true);
call finish_table('opportunity_evidence');
call finish_table('revenue_figure', true);
call finish_table('opportunity_evaluation', true);
call finish_table('opportunity_comparison', true);
call finish_table('channel_proposal');
call finish_table('proposal_event', true);
call finish_table('rule_set', true);
call finish_table('rule_decision');
call finish_table('trial');
call finish_table('trial_event', true);
call finish_table('rule_confidence_event', true);
call finish_table('lesson_card');
call finish_table('lesson_event', true);
call finish_table('lesson_use');
call finish_table('comparer_calibration', true);
call finish_table('comparer_rule_change', true);
-- Nothing in Phase 8 is deleted by the app except expired competitor evidence (retention) ...
revoke delete on opportunity, channel_proposal, rule_decision, trial, lesson_card, lesson_use from creatoros_app;
-- ... which keeps delete on opportunity_evidence for that job only.
