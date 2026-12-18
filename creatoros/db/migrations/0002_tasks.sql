-- CreatorOS foundation, slice 2: task broker, workers, events, notifications (platform group).
-- Same conventions as 0001. `event` is partitioned by month, as blueprint section 10 requires.

create table _c (
  created_at  timestamptz not null default now(),
  author_kind text not null check (author_kind in ('person', 'role', 'step')),
  author_ref  text not null check (author_ref <> ''),
  is_sample   boolean not null default false
);

create table worker (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  name          text not null check (name <> ''),
  kind          text not null check (kind in ('cloud', 'home', 'rented')),
  token_hash    char(64) not null unique,   -- the token itself is never stored
  capabilities  jsonb not null default '{}',-- what the worker reported about itself at start-up
  tags          text[] not null default '{}',
  last_seen_at  timestamptz,
  revoked_at    timestamptz,
  like _c including all,
  unique (workspace_id, name),
  unique (workspace_id, id)
);

create table task (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  kind            text not null check (kind <> ''),        -- name of a registered step
  payload         jsonb not null default '{}',
  idempotency_key text not null check (idempotency_key <> ''),
  needs           text[] not null default '{}',            -- tags a worker must have
  status          text not null default 'queued' check (status in ('queued', 'leased', 'done', 'failed')),
  attempts        integer not null default 0,
  max_attempts    integer not null default 3 check (max_attempts > 0),
  lease_worker_id uuid,
  lease_token     uuid,                                    -- fencing: only the current holder may finish
  lease_until     timestamptz,
  result          jsonb,
  output_hash     text,
  error           text,
  finished_at     timestamptz,
  channel_id      uuid,
  like _c including all,
  unique (workspace_id, idempotency_key),
  foreign key (workspace_id, lease_worker_id) references worker (workspace_id, id),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create index task_ready on task (workspace_id, status, lease_until);

create table notification (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  severity     text not null check (severity in ('info', 'action', 'problem')),
  title        text not null check (title <> ''),
  body         text not null default '',
  channel_id   uuid,
  read_at      timestamptz,
  like _c including all,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table event (
  id           uuid not null default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  kind         text not null check (kind <> ''),
  subject      text not null,
  detail       jsonb not null default '{}',
  like _c including all,
  primary key (id, created_at)
) partition by range (created_at);

-- Partitions are reached only through the parent: isolated, and with no rights for the app role.
create procedure add_event_partition(month_start date) language plpgsql as $$
declare
  part text := 'event_' || to_char(month_start, 'YYYY_MM');
begin
  if to_regclass(part) is not null then return; end if;
  execute format('create table %I partition of event for values from (%L) to (%L)',
                 part, month_start, (month_start + interval '1 month')::date);
  execute format('alter table %I enable row level security', part);
  execute format('alter table %I force row level security', part);
  execute format('create policy tenant_isolation on %I using (workspace_id = app_workspace()) with check (workspace_id = app_workspace())', part);
end $$;

do $$
declare m date := date_trunc('month', now())::date;
begin
  for i in 0..23 loop
    call add_event_partition((m + make_interval(months => i))::date);
  end loop;
end $$;

call finish_table('worker');
call finish_table('task');
call finish_table('notification');
call finish_table('event', true);

drop table _c;
