-- CreatorOS foundation, slice 3: files in object storage, addressed by content hash.
-- The database holds the hash, size and type. Rights arrive with the asset tables in Phase 3.

create table _c (
  created_at  timestamptz not null default now(),
  author_kind text not null check (author_kind in ('person', 'role', 'step')),
  author_ref  text not null check (author_ref <> ''),
  is_sample   boolean not null default false
);

create table stored_file (
  id           uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references workspace (id),
  sha256       char(64) not null check (sha256 ~ '^[0-9a-f]{64}$'),
  size_bytes   bigint not null check (size_bytes >= 0),
  content_type text not null default 'application/octet-stream',
  backend      text not null check (backend in ('local', 's3')),
  like _c including all,
  unique (workspace_id, sha256)
);

call finish_table('stored_file', true);

drop table _c;
