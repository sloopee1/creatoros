"""Hash-chained audit log (blueprint v2, sections 10 and 15).

Each entry stores the hash of the entry before it. Changing or removing any past
entry breaks every hash after it, and `verify` reports the first entry that no
longer matches. The table itself refuses updates and deletes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

import psycopg
from psycopg.types.json import Jsonb

GENESIS = "0" * 64


def _canonical(seq: int, at: dt.datetime, actor_kind: str, actor_ref: str, action: str, subject: str, detail) -> str:
    body = {
        "seq": seq,
        "at": at.astimezone(dt.timezone.utc).isoformat(),
        "actor_kind": actor_kind,
        "actor_ref": actor_ref,
        "action": action,
        "subject": subject,
        "detail": detail,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(prev_hash: str, canonical: str) -> str:
    return hashlib.sha256((prev_hash + canonical).encode()).hexdigest()


def append(conn: psycopg.Connection, *, actor_kind: str, actor_ref: str, action: str, subject: str,
           detail: dict | None = None) -> str:
    """Add one entry for the current workspace. Call inside `tenant()`. Returns the entry's hash.

    `detail` must hold only strings, whole numbers, booleans, lists and dicts, so that it
    reads back from the database exactly as it was written.
    """
    detail = detail or {}
    # One writer at a time per workspace, so sequence numbers and the chain cannot fork.
    conn.execute("select pg_advisory_xact_lock(hashtextextended(app_workspace()::text, 7001))")
    last = conn.execute("select seq, hash from audit_log order by seq desc limit 1").fetchone()
    seq = (last["seq"] if last else 0) + 1
    prev = last["hash"] if last else GENESIS
    at = conn.execute("select clock_timestamp() as t").fetchone()["t"]
    digest = _hash(prev, _canonical(seq, at, actor_kind, actor_ref, action, subject, detail))
    conn.execute(
        "insert into audit_log (workspace_id, seq, at, action, subject, detail, prev_hash, hash, author_kind, author_ref)"
        " values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (seq, at, action, subject, Jsonb(detail), prev, digest, actor_kind, actor_ref),
    )
    return digest


def verify(conn: psycopg.Connection) -> tuple[bool, int | None]:
    """Recompute the chain for the current workspace. Returns (intact, first bad sequence number)."""
    prev = GENESIS
    expected_seq = 1
    rows = conn.execute(
        "select seq, at, author_kind, author_ref, action, subject, detail, prev_hash, hash"
        " from audit_log order by seq"
    )
    for row in rows:
        if row["seq"] != expected_seq:
            return False, expected_seq
        canonical = _canonical(row["seq"], row["at"], row["author_kind"], row["author_ref"],
                               row["action"], row["subject"], row["detail"])
        if row["prev_hash"] != prev or row["hash"] != _hash(prev, canonical):
            return False, row["seq"]
        prev = row["hash"]
        expected_seq += 1
    return True, None
