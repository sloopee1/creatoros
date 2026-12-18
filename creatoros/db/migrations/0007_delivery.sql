-- Notification delivery (Phase 1, work package 7: notifications that reach a person).
-- A notification is written once; one delivery row per destination carries it out, with
-- retries, back-off and a record of every attempt. The unique (notification, destination)
-- pair stops the same notice being queued twice; a dedupe key stops it being raised twice.

alter table notification add column kind text not null default 'system.warning'
  check (kind in ('job.done', 'job.failed', 'system.warning', 'budget.warning', 'security', 'delivery.failing'));
alter table notification add column dedupe_key text;
create unique index notification_dedupe on notification (workspace_id, dedupe_key) where dedupe_key is not null;

create table notify_destination (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  name          text not null check (name <> ''),
  kind          text not null check (kind in ('ntfy', 'webhook')),
  target        text not null,          -- server address; never a secret
  secret_env    text,                   -- name of the environment variable that holds the topic or token
  min_severity  text not null default 'info' check (min_severity in ('info', 'action', 'problem')),
  enabled       boolean not null default true,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  unique (workspace_id, name)
);

create table notification_delivery (
  id              uuid primary key default gen_random_uuid(),
  workspace_id    uuid not null references workspace (id),
  notification_id uuid not null references notification (id),
  destination_id  uuid not null references notify_destination (id),
  status          text not null default 'pending' check (status in ('pending', 'sending', 'delivered', 'dead')),
  attempts        integer not null default 0,
  next_attempt_at timestamptz not null default now(),
  lease_until     timestamptz,
  last_error      text,
  delivered_at    timestamptz,
  created_at      timestamptz not null default now(),
  author_kind     text not null check (author_kind in ('person', 'role', 'step')),
  author_ref      text not null check (author_ref <> ''),
  is_sample       boolean not null default false,
  unique (notification_id, destination_id)
);
create index notification_delivery_due on notification_delivery (workspace_id, status, next_attempt_at);

create table delivery_attempt (       -- append-only: every try, its outcome and what came back
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  delivery_id  uuid not null references notification_delivery (id),
  attempt      integer not null,
  ok           boolean not null,
  http_status  integer,
  error        text,
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false
);

call finish_table('notify_destination');
call finish_table('notification_delivery');
call finish_table('delivery_attempt', true);
