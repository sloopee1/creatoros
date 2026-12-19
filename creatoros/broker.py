"""Task broker (blueprint v2, section 9: our own lease protocol between broker and workers).

A task is handed to one worker at a time under a timed lease. The worker must keep the lease
alive; if it dies, the lease runs out and another worker takes the task. Each lease carries a
fresh token, and only the holder of the current token can finish the task, so a worker that
was presumed dead cannot overwrite the result of the one that replaced it.

All functions run inside `db.tenant()`. Workers never call these directly: they have no
database access and reach the broker only through the HTTP interface in `api.py`.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid

import psycopg
from psycopg.types.json import Jsonb

BROKER = ("step", "broker")


def _event(conn, kind: str, subject: str, detail: dict) -> None:
    conn.execute(
        "insert into event (workspace_id, kind, subject, detail, author_kind, author_ref)"
        " values (app_workspace(), %s, %s, %s, %s, %s)", (kind, subject, Jsonb(detail), *BROKER))


def notify(conn, *, severity: str, title: str, body: str = "", channel_id=None, kind: str = "job.failed",
           dedupe_key: str | None = None) -> None:
    from . import notifications  # late import: notifications sits above the broker
    notifications.emit(conn, kind=kind, severity=severity, title=title, body=body, channel_id=channel_id,
                       dedupe_key=dedupe_key, author=BROKER)


# -- workers -------------------------------------------------------------------

def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def register_worker(conn, *, name: str, kind: str, actor_ref: str) -> tuple[uuid.UUID, str]:
    """Create a worker and its token. The token is shown once and only its hash is kept."""
    secret = secrets.token_urlsafe(32)
    ws = conn.execute("select app_workspace() as ws").fetchone()["ws"]
    worker_id = conn.execute(
        "insert into worker (workspace_id, name, kind, token_hash, author_kind, author_ref)"
        " values (app_workspace(), %s, %s, %s, 'person', %s) returning id",
        (name, kind, hash_secret(secret), actor_ref)).fetchone()["id"]
    _event(conn, "worker.registered", str(worker_id), {"name": name, "kind": kind})
    return worker_id, f"{ws}.{secret}"


def split_token(token: str) -> tuple[uuid.UUID, str] | None:
    ws, _, secret = token.partition(".")
    try:
        return uuid.UUID(ws), secret
    except ValueError:
        return None


def worker_for_secret(conn, secret: str) -> dict | None:
    return conn.execute(
        "update worker set last_seen_at = now() where token_hash = %s and revoked_at is null"
        " returning id, name, kind, tags", (hash_secret(secret),)).fetchone()


def record_probe(conn, worker_id, capabilities: dict, tags: list[str]) -> None:
    # The worker's type (cloud, home, rented) comes from its registration, never from what it reports,
    # so a task that must run on one type of machine cannot be taken by another.
    tags = [t for t in tags if not t.startswith("kind:")]
    kind = conn.execute("select kind from worker where id = %s", (worker_id,)).fetchone()["kind"]
    tags = sorted(set(tags) | {f"kind:{kind}"})
    conn.execute("update worker set capabilities = %s, tags = %s where id = %s",
                 (Jsonb(capabilities), tags, worker_id))
    _event(conn, "worker.probe", str(worker_id), {"tags": tags})


# -- tasks ---------------------------------------------------------------------

def enqueue(conn, *, kind: str, payload: dict, idempotency_key: str, needs: list[str] | None = None,
            max_attempts: int = 3, actor: tuple[str, str] = BROKER, channel_id=None) -> uuid.UUID:
    """Queue a task once. Asking again with the same key returns the first task."""
    row = conn.execute(
        "insert into task (workspace_id, kind, payload, idempotency_key, needs, max_attempts, channel_id,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s)"
        " on conflict (workspace_id, idempotency_key) do nothing returning id",
        (kind, Jsonb(payload), idempotency_key, needs or [], max_attempts, channel_id, *actor)).fetchone()
    if row:
        _event(conn, "task.queued", str(row["id"]), {"kind": kind, "key": idempotency_key})
        return row["id"]
    return conn.execute("select id from task where idempotency_key = %s", (idempotency_key,)).fetchone()["id"]


def lease(conn, *, worker_id, lease_seconds: float) -> dict | None:
    """Give the worker one task it is able to run, or nothing."""
    # A task whose lease ran out on its last allowed attempt is finished as failed.
    for dead in conn.execute(
            "update task set status = 'failed', error = 'lease expired on the last attempt', finished_at = now(),"
            " lease_token = null where status = 'leased' and lease_until < now() and attempts >= max_attempts"
            " returning id, kind").fetchall():
        _event(conn, "task.failed", str(dead["id"]), {"reason": "lease expired on the last attempt"})
        notify(conn, severity="problem", title=f"Task {dead['kind']} failed", body="Its worker stopped responding.",
               dedupe_key=f"task.failed:{dead['id']}")
    row = conn.execute(
        """
        with pick as (
          select t.id from task t, worker w
           where w.id = %(w)s and w.revoked_at is null and t.needs <@ w.tags
             and (t.status = 'queued' or (t.status = 'leased' and t.lease_until < now()))
             and t.attempts < t.max_attempts
             and not stop_engaged(t.channel_id)          -- the stop switch: no new work leaves the queue
           order by t.created_at for update of t skip locked limit 1)
        update task t set status = 'leased', lease_worker_id = %(w)s, lease_token = gen_random_uuid(),
               lease_until = now() + make_interval(secs => %(s)s), attempts = attempts + 1
          from pick where t.id = pick.id
        returning t.id, t.kind, t.payload, t.lease_token, t.attempts, t.idempotency_key
        """, {"w": worker_id, "s": lease_seconds}).fetchone()
    if row:
        _event(conn, "task.leased", str(row["id"]), {"worker": str(worker_id), "attempt": row["attempts"]})
    return row


def heartbeat(conn, *, task_id, lease_token, lease_seconds: float) -> bool:
    """Extend the lease. False means the lease is gone and the worker must stop."""
    return conn.execute(
        "update task set lease_until = now() + make_interval(secs => %s)"
        " where id = %s and lease_token = %s and status = 'leased' and lease_until >= now()",
        (lease_seconds, task_id, lease_token)).rowcount == 1


def complete(conn, *, task_id, lease_token, result: dict, output_hash: str) -> str:
    """Finish a task. Returns 'accepted', 'duplicate' (same holder reporting again) or 'rejected'."""
    done = conn.execute(
        "update task set status = 'done', result = %s, output_hash = %s, finished_at = now()"
        " where id = %s and lease_token = %s and status = 'leased'",
        (Jsonb(result), output_hash, task_id, lease_token)).rowcount
    if done:
        _event(conn, "task.done", str(task_id), {"output_hash": output_hash})
        return "accepted"
    same = conn.execute(
        "select 1 from task where id = %s and lease_token = %s and status = 'done' and output_hash = %s",
        (task_id, lease_token, output_hash)).fetchone()
    if same:
        return "duplicate"
    _event(conn, "task.completion_rejected", str(task_id), {"reason": "not the current lease"})
    return "rejected"


def fail(conn, *, task_id, lease_token, error: str) -> str:
    """Report a failed attempt. The task is queued again unless its attempts are used up."""
    row = conn.execute(
        "update task set status = case when attempts >= max_attempts then 'failed' else 'queued' end,"
        " error = %s, lease_token = null, lease_until = null,"
        " finished_at = case when attempts >= max_attempts then now() end"
        " where id = %s and lease_token = %s and status = 'leased' returning status, kind",
        (error[:2000], task_id, lease_token)).fetchone()
    if not row:
        return "rejected"
    _event(conn, "task.attempt_failed", str(task_id), {"error": error[:300], "now": row["status"]})
    if row["status"] == "failed":
        notify(conn, severity="problem", title=f"Task {row['kind']} failed", body=error[:500],
               dedupe_key=f"task.failed:{task_id}")
    return row["status"]


def status(conn, task_id) -> dict | None:
    return conn.execute(
        "select id, kind, status, attempts, result, output_hash, error from task where id = %s", (task_id,)).fetchone()
