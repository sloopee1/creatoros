"""Schema migrations kept in code: numbered SQL files, applied once, in order.

A file that has been applied must never change. The runner stores each file's hash
and refuses to continue if an applied file no longer matches.

    python -m creatoros.db.migrate "<owner connection string>"
"""
from __future__ import annotations

import hashlib
import pathlib
import sys

import psycopg

MIGRATIONS = pathlib.Path(__file__).parent / "migrations"


class MigrationError(RuntimeError):
    pass


def migrate(dsn: str, directory: pathlib.Path = MIGRATIONS) -> list[str]:
    """Apply pending migrations. Returns the names applied in this call."""
    applied_now: list[str] = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "create table if not exists schema_migration ("
            " name text primary key, sha256 char(64) not null,"
            " applied_at timestamptz not null default now())"
        )
        done = dict(conn.execute("select name, sha256 from schema_migration").fetchall())
        for path in sorted(directory.glob("[0-9]*.sql")):
            sql = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(sql.encode()).hexdigest()
            if path.name in done:
                if done[path.name] != digest:
                    raise MigrationError(f"{path.name} was changed after it was applied")
                continue
            with conn.transaction():
                conn.execute(sql)
                conn.execute(
                    "insert into schema_migration (name, sha256) values (%s, %s)", (path.name, digest)
                )
            applied_now.append(path.name)
    return applied_now


if __name__ == "__main__":
    print("applied:", migrate(sys.argv[1]) or "nothing new")
