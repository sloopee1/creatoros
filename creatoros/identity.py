"""Workspaces, people and roles (blueprint v2, section 10, identity and access).

Sign-in itself is a managed service chosen later; this module only holds who belongs to
which workspace and in what role.
"""
from __future__ import annotations

import uuid

import psycopg

from . import audit, policy
from .db import tenant

ROLE_RANK = {"viewer": 1, "reviewer": 2, "editor": 3, "owner": 4}


class NotAllowed(PermissionError):
    pass


def create_workspace(conn: psycopg.Connection, *, name: str, owner_email: str, owner_name: str,
                     is_sample: bool = False) -> tuple[uuid.UUID, uuid.UUID]:
    """Create a workspace with its first owner, its rule records and the first audit entry."""
    workspace_id = uuid.uuid4()
    author = ("step", "identity.create_workspace")
    with tenant(conn, workspace_id):
        conn.execute(
            "insert into workspace (id, name, author_kind, author_ref, is_sample) values (%s, %s, %s, %s, %s)",
            (workspace_id, name, *author, is_sample),
        )
        user_id = conn.execute(
            "insert into user_account (workspace_id, email, display_name, author_kind, author_ref, is_sample)"
            " values (%s, %s, %s, %s, %s, %s) returning id",
            (workspace_id, owner_email.lower(), owner_name, *author, is_sample),
        ).fetchone()["id"]
        conn.execute(
            "insert into membership (workspace_id, user_id, role, author_kind, author_ref, is_sample)"
            " values (%s, %s, 'owner', %s, %s, %s)",
            (workspace_id, user_id, *author, is_sample),
        )
        policy.seed_rules(conn, author_kind=author[0], author_ref=author[1])
        audit.append(conn, actor_kind=author[0], actor_ref=author[1], action="workspace.create",
                     subject=str(workspace_id), detail={"name": name, "owner": owner_email.lower()})
    return workspace_id, user_id


def role_of(conn: psycopg.Connection, user_id: uuid.UUID) -> str | None:
    row = conn.execute(
        "select role from membership where user_id = %s and revoked_at is null", (user_id,)
    ).fetchone()
    return row["role"] if row else None


def require_role(conn: psycopg.Connection, user_id: uuid.UUID, at_least: str) -> str:
    role = role_of(conn, user_id)
    if role is None or ROLE_RANK[role] < ROLE_RANK[at_least]:
        raise NotAllowed(f"needs the {at_least} role")
    return role


def create_channel(conn: psycopg.Connection, *, name: str, actor_ref: str, is_sample: bool = False) -> uuid.UUID:
    channel_id = conn.execute(
        "insert into channel (workspace_id, name, author_kind, author_ref, is_sample)"
        " values (app_workspace(), %s, 'person', %s, %s) returning id",
        (name, actor_ref, is_sample),
    ).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=actor_ref, action="channel.create",
                 subject=str(channel_id), detail={"name": name})
    return channel_id
