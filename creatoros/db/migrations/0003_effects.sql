-- CreatorOS foundation, slice 2b: a record of outside effects, so a step that runs twice acts once.
-- Phase 0 test A showed an interrupted step runs again on recovery. Every step with an effect
-- outside its own workflow writes its key here in the same transaction as the effect.

create table _c (
  created_at  timestamptz not null default now(),
  author_kind text not null check (author_kind in ('person', 'role', 'step')),
  author_ref  text not null check (author_ref <> ''),
  is_sample   boolean not null default false
);

create table effect_record (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  effect_key   text not null check (effect_key <> ''),
  detail       jsonb not null default '{}',
  like _c including all,
  unique (workspace_id, effect_key)
);

call finish_table('effect_record', true);

drop table _c;
