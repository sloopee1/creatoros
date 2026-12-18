-- Sign-in (Phase 1, work package 9).
-- People sign in at an OpenID Connect provider that uses passkeys (blueprint v2: a sign-in
-- service with passkeys; CreatorOS never stores passwords). CreatorOS keeps who is linked to
-- which provider identity, its own sessions, and which channels each person may reach.

create table user_identity (           -- one provider identity linked to one person in one workspace
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  user_id      uuid not null,
  issuer       text not null check (issuer <> ''),
  subject      text not null check (subject <> ''),
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false,
  unique (workspace_id, issuer, subject),
  unique (workspace_id, user_id, issuer),
  foreign key (workspace_id, user_id) references user_account (workspace_id, id)
);

create table user_session (            -- the cookie holds "<workspace>.<secret>"; only the hash is kept
  id            uuid primary key default gen_random_uuid(),
  workspace_id  uuid not null references workspace (id),
  user_id       uuid not null,
  token_hash    char(64) not null unique,
  expires_at    timestamptz not null,
  idle_seconds  integer not null check (idle_seconds > 0),
  last_seen_at  timestamptz not null default now(),
  revoked_at    timestamptz,
  revoke_reason text,
  created_at    timestamptz not null default now(),
  author_kind   text not null check (author_kind in ('person', 'role', 'step')),
  author_ref    text not null check (author_ref <> ''),
  is_sample     boolean not null default false,
  foreign key (workspace_id, user_id) references user_account (workspace_id, id)
);

create table channel_access (          -- owners reach every channel; everyone else only what is granted here
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  user_id      uuid not null,
  channel_id   uuid not null,
  revoked_at   timestamptz,
  created_at   timestamptz not null default now(),
  author_kind  text not null check (author_kind in ('person', 'role', 'step')),
  author_ref   text not null check (author_ref <> ''),
  is_sample    boolean not null default false,
  foreign key (workspace_id, user_id) references user_account (workspace_id, id),
  foreign key (workspace_id, channel_id) references channel (workspace_id, id)
);
create unique index channel_access_one_live on channel_access (workspace_id, user_id, channel_id) where revoked_at is null;

call finish_table('user_identity');
call finish_table('user_session');
call finish_table('channel_access');

-- The one question asked before a workspace is known: "which workspaces does this signed-in
-- person belong to?". It answers that and nothing else. Linked identities match on issuer and
-- subject; a person not yet linked matches on a verified email, only while their membership is
-- live and no other identity from the same issuer is linked to them.
create function signin_candidates(p_issuer text, p_subject text, p_email text)
returns table (workspace_id uuid, user_id uuid, linked boolean)
language sql stable security definer set search_path = public as $$
  select i.workspace_id, i.user_id, true
    from user_identity i
    join membership m on m.workspace_id = i.workspace_id and m.user_id = i.user_id and m.revoked_at is null
   where i.issuer = p_issuer and i.subject = p_subject
  union all
  select u.workspace_id, u.id, false
    from user_account u
    join membership m on m.workspace_id = u.workspace_id and m.user_id = u.id and m.revoked_at is null
   where p_email is not null and u.email = lower(p_email)
     and not exists (select 1 from user_identity i
                      where i.workspace_id = u.workspace_id and i.user_id = u.id and i.issuer = p_issuer)
$$;
revoke all on function signin_candidates(text, text, text) from public;
grant execute on function signin_candidates(text, text, text) to creatoros_app;
