-- CreatorOS foundation, slice 1 (Phase 1).
-- Conventions from blueprint v2, section 10:
--   every table carries id, workspace_id, created_at, author (kind + ref) and is_sample;
--   row-level security is enabled and forced on every table;
--   money is whole micro-dollars with a currency; times are UTC;
--   costs, policy decisions and the audit log are append-only;
--   rules, prices, budgets and modes are versioned by adding rows, never by overwriting.

do $$ begin
  if not exists (select from pg_roles where rolname = 'creatoros_app') then
    create role creatoros_app nologin;
  end if;
end $$;

create function app_workspace() returns uuid language sql stable
  as $$ select nullif(current_setting('app.workspace_id', true), '')::uuid $$;

create function refuse_change() returns trigger language plpgsql as $$
begin
  raise exception 'table % is append-only', tg_table_name using errcode = '42501';
end $$;

-- Turns on isolation for a table and hands the app role the least it needs.
create procedure finish_table(tbl regclass, append_only boolean default false) language plpgsql as $$
begin
  execute format('alter table %s enable row level security', tbl);
  execute format('alter table %s force row level security', tbl);
  execute format('create policy tenant_isolation on %s using (workspace_id = app_workspace()) with check (workspace_id = app_workspace())', tbl);
  if append_only then
    execute format('grant select, insert on %s to creatoros_app', tbl);
    execute format('create trigger append_only_guard before update or delete on %s for each row execute function refuse_change()', tbl);
    execute format('create trigger append_only_truncate before truncate on %s for each statement execute function refuse_change()', tbl);
  else
    execute format('grant select, insert, update, delete on %s to creatoros_app', tbl);
  end if;
end $$;

-- Template for the shared columns. Dropped at the end of this file.
create table _c (
  created_at  timestamptz not null default now(),
  author_kind text not null check (author_kind in ('person', 'role', 'step')),
  author_ref  text not null check (author_ref <> ''),
  is_sample   boolean not null default false
);

-- Identity and access ------------------------------------------------------

create table workspace (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid generated always as (id) stored,
  name         text not null check (name <> ''),
  like _c including all
);

create table user_account (            -- blueprint name: user (a reserved word in SQL)
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  email        text not null check (email = lower(email) and email like '%@%'),
  display_name text not null,
  like _c including all,
  unique (workspace_id, email),
  unique (workspace_id, id)
);

create table membership (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  user_id      uuid not null,
  role         text not null check (role in ('owner', 'editor', 'reviewer', 'viewer')),
  revoked_at   timestamptz,
  like _c including all,
  foreign key (workspace_id, user_id) references user_account (workspace_id, id)
);
create unique index membership_one_live on membership (workspace_id, user_id) where revoked_at is null;

create table api_token (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  user_id      uuid not null,
  name         text not null,
  token_hash   text not null unique,     -- the token itself is never stored
  scopes       text[] not null,
  expires_at   timestamptz not null,
  revoked_at   timestamptz,
  last_used_at timestamptz,
  like _c including all,
  foreign key (workspace_id, user_id) references user_account (workspace_id, id)
);

-- Channels -----------------------------------------------------------------

create table channel (
  id                 uuid primary key default gen_random_uuid(),
  workspace_id       uuid not null references workspace (id),
  name               text not null check (name <> ''),
  youtube_channel_id text,
  status             text not null default 'planned' check (status in ('planned', 'active', 'paused', 'retired')),
  like _c including all,
  unique (workspace_id, name),
  unique (workspace_id, id)
);

create table channel_mode (            -- versioned: the newest row per channel and action type applies
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  channel_id     uuid not null,
  action_type    text not null check (action_type <> ''),
  mode           text not null check (mode <> ''),
  effective_from timestamptz not null default now(),
  like _c including all,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

create table consent_record (          -- append-only: a revocation is a new row
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  kind         text not null check (kind in ('grant', 'revoke')),
  action_class text not null check (action_class <> ''),
  channel_id   uuid,
  user_id      uuid not null,
  batch_ref    text,
  expires_at   timestamptz,
  like _c including all,
  foreign key (workspace_id, user_id) references user_account (workspace_id, id),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

-- Review and compliance ----------------------------------------------------

create table policy_rule (             -- versioned record of which rules are in force
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  rule_key     text not null,
  version      integer not null check (version > 0),
  summary      text not null,
  enabled      boolean not null default true,
  like _c including all,
  unique (workspace_id, rule_key, version)
);

create table policy_decision (         -- every decision, with the inputs it was made from
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  action       text not null,
  outcome      text not null check (outcome in ('allow', 'deny', 'needs_approval')),
  reasons      text[] not null,
  rule_keys    text[] not null,
  inputs       jsonb not null,
  channel_id   uuid,
  like _c including all,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create index policy_decision_recent on policy_decision (workspace_id, created_at desc);

create table stop_switch (             -- append-only: the newest row per scope is the current state
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  channel_id   uuid,                   -- null means the whole workspace
  state        text not null check (state in ('engaged', 'released')),
  reason       text not null,
  like _c including all,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);

-- Finance ------------------------------------------------------------------

create table cost_entry (
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  provider      text not null check (provider <> ''),
  item          text not null check (item <> ''),
  amount_micros bigint not null check (amount_micros >= 0),
  currency      char(3) not null check (currency = upper(currency)),
  basis         text not null check (basis in ('measured', 'estimated')),
  channel_id    uuid,
  run_ref       text,
  occurred_at   timestamptz not null default now(),
  like _c including all,
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create index cost_entry_month on cost_entry (workspace_id, currency, occurred_at);

create table provider_price (
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  provider       text not null,
  item           text not null,
  unit           text not null,
  price_micros   bigint not null check (price_micros >= 0),
  currency       char(3) not null check (currency = upper(currency)),
  source_url     text,
  read_on        date not null,
  effective_from timestamptz not null default now(),
  like _c including all
);

create table budget (                  -- versioned: the newest effective row applies
  id             uuid primary key default gen_random_uuid(),
  workspace_id   uuid not null references workspace (id),
  period         text not null check (period in ('month')),
  cap_micros     bigint not null check (cap_micros >= 0),
  currency       char(3) not null check (currency = upper(currency)),
  effective_from timestamptz not null default now(),
  like _c including all
);

-- Platform -----------------------------------------------------------------

create table audit_log (               -- hash-chained per workspace; author_* is the actor
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  seq          bigint not null check (seq > 0),
  at           timestamptz not null,
  action       text not null check (action <> ''),
  subject      text not null,
  detail       jsonb not null,
  prev_hash    char(64) not null,
  hash         char(64) not null,
  like _c including all,
  unique (workspace_id, seq)
);

call finish_table('workspace');
call finish_table('user_account');
call finish_table('membership');
call finish_table('api_token');
call finish_table('channel');
call finish_table('channel_mode', true);
call finish_table('consent_record', true);
call finish_table('policy_rule', true);
call finish_table('policy_decision', true);
call finish_table('stop_switch', true);
call finish_table('cost_entry', true);
call finish_table('provider_price', true);
call finish_table('budget', true);
call finish_table('audit_log', true);

drop table _c;
