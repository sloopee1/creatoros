-- Phase 4: planning and packaging. Ideas with typed evidence, pairwise comparisons, a capacity calendar,
-- per-beat treatment plans, a title and thumbnail lab, A/B experiment records and lessons.
-- Every decision a person owns is an append-only approval row written by a person.

create table idea (
  id                uuid primary key default gen_random_uuid(),
  workspace_id      uuid not null references workspace (id),
  channel_id        uuid,
  working_title     text not null check (length(working_title) between 3 and 200),
  description       text not null default '',
  audience          text not null default '',
  topic             text not null default '',
  format            text not null default 'other' check (format in ('commentary', 'explainer', 'story', 'data', 'other')),
  viewer_interest   text not null default '',
  needs_show_footage boolean not null default false,
  target_minutes    numeric check (target_minutes is null or target_minutes > 0),
  rights_notes      text not null default '',
  status            text not null default 'inbox' check (status in ('inbox', 'researching', 'ready', 'shortlisted', 'approved',
                                                                  'planned', 'in_production', 'published', 'rejected', 'archived')),
  production_id     uuid references production (id),
  publication_id    uuid,
  updated_at        timestamptz not null default now(),
  created_at        timestamptz not null default now(),
  author_kind       text not null check (author_kind in ('person', 'role', 'step')),
  author_ref        text not null check (author_ref <> ''),
  is_sample         boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table idea_event (                    -- the idea's whole history; never edited
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  idea_id       uuid not null references idea (id),
  kind          text not null check (kind in ('created', 'edited', 'status', 'claim', 'evidence', 'evidence_removed',
                                             'approval', 'link', 'plan', 'packaging', 'experiment', 'lesson')),
  before        jsonb,
  after         jsonb,
  note          text not null default '',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table idea_claim (                    -- what the idea depends on being true
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  idea_id       uuid not null references idea (id),
  statement     text not null check (length(statement) between 3 and 500),
  important     boolean not null default true,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table evidence (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  idea_id       uuid not null references idea (id),
  claim_id      uuid references idea_claim (id),
  type          text not null check (type in ('observed_fact', 'first_party_analytics', 'public_info', 'competitor_observation',
                                               'research_finding', 'ai_hypothesis', 'human_judgement', 'estimate')),
  statement     text not null check (length(statement) between 3 and 1000),
  source        text not null default '',
  source_ref    text not null default '',
  collected_at  timestamptz not null default now(),
  verification  text not null check (verification in ('verified', 'unverified', 'not_verifiable')),
  confidence    text check (confidence in ('low', 'medium', 'high')),
  retention     text not null default 'keep' check (retention in ('keep', 'competitor_stat_29d')),
  expires_at    timestamptz,
  provenance    jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  -- a judgement, a hypothesis or an estimate is never a verified fact
  check (type not in ('ai_hypothesis', 'human_judgement', 'estimate') or verification = 'not_verifiable'),
  check (verification <> 'verified' or source_ref <> ''),
  -- written competitor observations hold no figures (same rule as competitor_observation in 0009)
  check (type <> 'competitor_observation' or (statement !~* '[0-9][0-9.,]*\s*(k|m|b|views?|subs|subscribers|likes|comments|%|x|score|ctr|per\s+(day|hour))(?![[:alpha:]])'
         and statement !~* '(views?|subs|subscribers|likes|comments|ctr|score)\s*:?\s*[0-9]')),
  check (retention <> 'competitor_stat_29d' or (expires_at is not null and expires_at <= collected_at + interval '29 days'))
);

create table comparison (                    -- append-only judgement history
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  idea_a             uuid not null references idea (id),
  idea_b             uuid not null references idea (id),
  outcome            text not null check (outcome in ('a', 'b', 'tie')),
  judge_kind         text not null check (judge_kind in ('person', 'assistant')),
  judge_ref          text not null,
  accepted_from      uuid references comparison (id),    -- a person's call that adopted an assistant suggestion
  reasoning          text not null check (length(reasoning) >= 10),
  factors            jsonb not null default '{}',
  evidence_snapshot  jsonb not null default '{}',
  created_at         timestamptz not null default now(),
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  check (idea_a <> idea_b),
  check (judge_kind <> 'person' or author_kind = 'person'),
  check (judge_kind <> 'assistant' or author_kind <> 'person')
);

create table comparison_outcome (            -- what real results later said about a comparison
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  comparison_id  uuid not null references comparison (id),
  verdict        text not null check (verdict in ('agrees', 'disagrees')),
  source         text not null check (source in ('experiment', 'published_results')),
  basis          jsonb not null,
  created_at     timestamptz not null default now(),
  author_kind    text not null check (author_kind in ('person', 'role', 'step')),
  author_ref     text not null check (author_ref <> ''),
  is_sample      boolean not null default false
);

create table approval (                      -- only people approve; nothing here is ever edited
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  subject_type  text not null check (subject_type in ('idea', 'pipeline_choice', 'treatment_plan', 'title', 'thumbnail',
                                                      'experiment', 'distinctness_override')),
  subject_id    uuid not null,
  decision      text not null check (decision in ('approved', 'rejected', 'revoked')),
  note          text not null default '',
  detail        jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind = 'person'),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table channel_target (
  id               uuid primary key default gen_random_uuid(),
  workspace_id     uuid not null references workspace (id),
  channel_id       uuid not null,
  uploads_per_week integer not null default 3 check (uploads_per_week between 0 and 21),
  created_at       timestamptz not null default now(),
  author_kind      text not null check (author_kind in ('person', 'role', 'step')),
  author_ref       text not null check (author_ref <> ''),
  is_sample        boolean not null default false,
  unique (workspace_id, channel_id),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table capacity_setting (              -- what the people and machines can do in a week (owner's numbers)
  id                     uuid primary key default gen_random_uuid(),
  workspace_id           uuid not null references workspace (id) unique,
  render_hours_per_day   numeric not null default 6 check (render_hours_per_day between 0 and 24),
  review_hours_per_week  numeric not null default 4 check (review_hours_per_week >= 0),
  writing_hours_per_week numeric not null default 6 check (writing_hours_per_week >= 0),
  per_video              jsonb not null default '{"research_h": 0.5, "script_h": 0.5, "review_h": 0.25}',
  basis                  text not null default 'estimate: defaults set by CreatorOS, not measured',
  created_at             timestamptz not null default now(),
  author_kind            text not null check (author_kind in ('person', 'role', 'step')),
  author_ref             text not null check (author_ref <> ''),
  is_sample              boolean not null default false
);

create table calendar_slot (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  idea_id       uuid not null references idea (id),
  channel_id    uuid not null,
  publish_date  date not null,
  status        text not null default 'planned' check (status in ('planned', 'done', 'cancelled')),
  workload      jsonb not null,               -- hours per stage with the basis of each figure
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create unique index calendar_one_live_slot on calendar_slot (workspace_id, idea_id) where status = 'planned';

create table treatment_plan (
  id                uuid primary key default gen_random_uuid(),
  workspace_id      uuid not null references workspace (id),
  idea_id           uuid not null references idea (id),
  version           integer not null,
  pipeline          text not null,
  script            text not null,
  assets            jsonb not null default '{}',      -- script asset key -> registered asset id
  status            text not null default 'draft' check (status in ('draft', 'approved', 'superseded')),
  created_at        timestamptz not null default now(),
  author_kind       text not null check (author_kind in ('person', 'role', 'step')),
  author_ref        text not null check (author_ref <> ''),
  is_sample         boolean not null default false,
  unique (workspace_id, idea_id, version)
);

create table treatment_plan_beat (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  plan_id         uuid not null references treatment_plan (id),
  beat_id         text not null,
  position        integer not null,
  script_text     text not null,
  viewer_effect   text not null default '',
  treatment       text not null,
  alternative     text,
  required_assets jsonb not null default '[]',
  rights          jsonb not null default '{}',
  timing_s        numeric not null,
  complexity      text not null check (complexity in ('low', 'medium', 'high')),
  cost            jsonb not null default '{}',
  problems        jsonb not null default '[]',
  approval        text not null default 'pending' check (approval in ('pending', 'approved', 'rejected')),
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  unique (plan_id, beat_id)
);

create table title_variant (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  idea_id       uuid not null references idea (id),
  text          text not null check (length(text) between 1 and 200),
  replaces      uuid references title_variant (id),
  status        text not null default 'draft' check (status in ('draft', 'approved', 'rejected', 'replaced')),
  checks        jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table thumbnail_variant (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  idea_id       uuid not null references idea (id),
  sha256        char(64),
  subject       text not null default '',
  focal_point   text not null default '',
  overlay_text  text not null default '',
  overlay_box   jsonb,                      -- [x, y, w, h] as fractions of the image
  composition   text not null default '',
  replaces      uuid references thumbnail_variant (id),
  status        text not null default 'draft' check (status in ('draft', 'approved', 'rejected', 'replaced')),
  checks        jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table packaging_check (               -- context tests and distinctness results, as run
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  idea_id       uuid not null references idea (id),
  kind          text not null check (kind in ('context', 'distinctness')),
  title_id      uuid references title_variant (id),
  thumbnail_id  uuid references thumbnail_variant (id),
  results       jsonb not null,
  assessed_by   text not null check (assessed_by in ('rules', 'person', 'assistant')),
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false
);

create table experiment (
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  idea_id            uuid not null references idea (id),
  channel_id         uuid,
  publication_id     uuid,
  objective          text not null check (length(objective) >= 10),
  tests              text not null check (tests in ('title', 'thumbnail', 'title_and_thumbnail')),
  variant_a          jsonb not null,
  variant_b          jsonb not null,
  start_date         date,
  end_date           date,
  status             text not null default 'planned' check (status in ('planned', 'running', 'completed', 'cancelled')),
  metrics_available  jsonb not null default '[]',
  created_at         timestamptz not null default now(),
  author_kind        text not null check (author_kind in ('person', 'role', 'step')),
  author_ref         text not null check (author_ref <> ''),
  is_sample          boolean not null default false,
  check (end_date is null or start_date is null or end_date >= start_date)
);

create table experiment_result (             -- as reported; never edited, never invented
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  experiment_id   uuid not null references experiment (id),
  source          text not null check (source in ('youtube_test_and_compare', 'first_party_analytics')),
  outcome         text not null check (outcome in ('a', 'b', 'inconclusive')),
  metrics         jsonb not null default '{}',
  evidence_ref    text not null check (evidence_ref <> ''),
  limitations     text not null check (length(limitations) >= 10),
  interpretation  text not null default '',
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

create table lesson (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  experiment_id   uuid not null references experiment (id),
  result_id       uuid not null references experiment_result (id),
  tested          text not null,
  statement       text not null check (length(statement) >= 10),
  scope           text not null check (scope in ('this_video', 'this_channel')),
  strength        text not null check (strength in ('one_experiment', 'repeated')),
  factor          text not null,
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false
);

call finish_table('idea');
call finish_table('idea_event', true);
call finish_table('idea_claim');
call finish_table('evidence');
call finish_table('comparison', true);
call finish_table('comparison_outcome', true);
call finish_table('approval', true);
call finish_table('channel_target');
call finish_table('capacity_setting');
call finish_table('calendar_slot');
call finish_table('treatment_plan');
call finish_table('treatment_plan_beat');
call finish_table('title_variant');
call finish_table('thumbnail_variant');
call finish_table('packaging_check', true);
call finish_table('experiment');
call finish_table('experiment_result', true);
call finish_table('lesson', true);

-- A result can name a winner only when it carries the evidence that decided it.
create function result_needs_evidence() returns trigger language plpgsql as $$
begin
  if new.outcome in ('a', 'b') then
    if new.source = 'youtube_test_and_compare' and coalesce(new.metrics->>'youtube_verdict', '') not in ('a', 'b') then
      raise exception 'a winner from YouTube Test & Compare needs YouTube''s own verdict in metrics.youtube_verdict';
    end if;
    if new.source = 'youtube_test_and_compare' and new.metrics->>'youtube_verdict' <> new.outcome then
      raise exception 'the recorded winner differs from YouTube''s verdict';
    end if;
    if new.source = 'first_party_analytics' then
      raise exception 'first-party analytics alone cannot name an A/B winner here; record it as inconclusive with the figures';
    end if;
  end if;
  return new;
end $$;
create trigger result_needs_evidence before insert on experiment_result for each row execute function result_needs_evidence();
