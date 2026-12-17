"""The single query layer for channel scope (blueprint v2, section 10).

Workspace isolation is the database's job. Channel isolation is this module's job:
a table whose rows belong to one channel can only be read through a scope that names
that channel. Asking for such a table without a channel is refused, and a scope for
one channel can never return another channel's rows.
"""
from __future__ import annotations

import dataclasses
import uuid

import psycopg
from psycopg import sql

from . import current_workspace


class ScopeError(PermissionError):
    pass


@dataclasses.dataclass(frozen=True)
class Scope:
    workspace_id: uuid.UUID
    channel_id: uuid.UUID | None = None


def channel_scoped_tables(conn: psycopg.Connection) -> set[str]:
    """Tables where channel_id is required. A nullable channel_id is only attribution."""
    rows = conn.execute(
        "select table_name from information_schema.columns"
        " where table_schema = current_schema() and column_name = 'channel_id' and is_nullable = 'NO'"
    ).fetchall()
    return {r["table_name"] for r in rows}


def known_tables(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "select table_name from information_schema.columns"
        " where table_schema = current_schema() and column_name = 'workspace_id'"
    ).fetchall()
    return {r["table_name"] for r in rows}


def select(conn: psycopg.Connection, scope: Scope, table: str, where: sql.Composable | None = None,
           params: tuple = (), order_by: str | None = None) -> list[dict]:
    """Read rows of one table inside the scope. Must run inside `tenant()` for the same workspace."""
    if current_workspace(conn) != scope.workspace_id:
        raise ScopeError("the connection is not inside this scope's workspace")
    if table not in known_tables(conn):
        raise ScopeError(f"unknown table: {table}")
    clauses: list[sql.Composable] = []
    args: list = []
    if table in channel_scoped_tables(conn):
        if scope.channel_id is None:
            raise ScopeError(f"{table} holds channel records and needs a channel scope")
        clauses.append(sql.SQL("channel_id = %s"))
        args.append(scope.channel_id)
    if where is not None:
        clauses.append(sql.SQL("(") + where + sql.SQL(")"))
        args.extend(params)
    query = sql.SQL("select * from {}").format(sql.Identifier(table))
    if clauses:
        query += sql.SQL(" where ") + sql.SQL(" and ").join(clauses)
    if order_by:
        query += sql.SQL(" order by {}").format(sql.Identifier(order_by))
    return conn.execute(query, args).fetchall()
