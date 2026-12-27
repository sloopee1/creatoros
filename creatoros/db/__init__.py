"""Database access. The only module that opens connections.

Every read and write of workspace data happens inside `tenant(conn, workspace_id)`.
That block switches to the restricted database role and names the workspace, and the
database's row-level security does the rest. Code outside this package never builds
its own connection and never talks to the database outside a tenant block.
"""
from __future__ import annotations

import contextlib
import os
import uuid

import psycopg
from psycopg.rows import dict_row

from .. import clock

APP_ROLE = "creatoros_app"


def connect(dsn: str | None = None) -> psycopg.Connection:
    """A connection whose day is the owner's day: "today" in a query and every timestamp read back follow CREATOROS_TZ, not the
    server's UTC. Moments are stored exactly the same either way."""
    conn = psycopg.connect(dsn or os.environ["CREATOROS_DSN"], row_factory=dict_row, autocommit=True)
    conn.execute("select set_config('TimeZone', %s, false)", (clock.tz().key,))
    return conn


class Refused(PermissionError):
    """Raised to abort an action. Everything the action wrote is undone.

    Whatever must survive the undo (the record that the action was refused) is written
    again by `after_rollback`, in a fresh transaction, before the error travels on.
    """

    _recorded = False

    def after_rollback(self, conn: psycopg.Connection) -> None:  # pragma: no cover - overridden
        pass


def _enter(conn: psycopg.Connection, ws: str) -> None:
    conn.execute(f"set local role {APP_ROLE}")
    conn.execute("select set_config('app.workspace_id', %s, true)", (ws,))


@contextlib.contextmanager
def tenant(conn: psycopg.Connection, workspace_id: uuid.UUID | str):
    """One transaction, as the restricted role, seeing one workspace only."""
    ws = str(uuid.UUID(str(workspace_id)))
    try:
        with conn.transaction():
            _enter(conn, ws)
            yield conn
    except Refused as refusal:
        outermost = conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        if outermost and not refusal._recorded:
            refusal._recorded = True
            with conn.transaction():
                _enter(conn, ws)
                refusal.after_rollback(conn)
        raise


def executor_lock(dsn: str, name: str) -> psycopg.Connection | None:
    """Hold a database-wide lock named `name` for as long as the returned connection stays open.

    Returns None if another process already holds it.
    """
    conn = psycopg.connect(dsn, autocommit=True)
    got = conn.execute("select pg_try_advisory_lock(hashtextextended(%s, 0))", (name,)).fetchone()[0]
    if not got:
        conn.close()
        return None
    return conn


def current_workspace(conn: psycopg.Connection) -> uuid.UUID | None:
    row = conn.execute("select app_workspace() as ws").fetchone()
    return row["ws"]


def signin_candidates(conn: psycopg.Connection, issuer: str, subject: str, email: str | None) -> list[dict]:
    """The only query made before a workspace is known: which workspaces this provider identity
    may enter. Runs as the restricted role through one narrow database function."""
    with conn.transaction():
        conn.execute(f"set local role {APP_ROLE}")
        conn.execute("select set_config('app.workspace_id', '', true)")
        return conn.execute("select * from signin_candidates(%s, %s, %s)", (issuer, subject, email)).fetchall()


def admin_connect(dsn: str, timeout: int = 10) -> psycopg.Connection:
    """A plain owner/administrator connection, for operator tools only (backup, restore).
    Application code never uses it: it runs outside row-level security."""
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=timeout)
