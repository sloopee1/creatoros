"""Durable workflows (blueprint v2: DBOS on our own Postgres), with the three safeguards
Phase 0 test A asked for:

1. Steps with outside effects act once. A step may run again after a crash, so every such step
   goes through `once()`, which records its key in the same transaction as the effect.
2. One orchestrator per executor ID. `start()` takes a database lock named after the executor
   and refuses to run if another process holds it, so a second copy cannot re-run live steps.
3. Workflows left behind by a release are found. `stuck_workflows()` lists workflows still
   pending past a time limit or started under a different application version, and
   `report_stuck()` raises a notification for each, once.

Workflows never touch the database outside `db.tenant()`, and never call a provider directly:
work for a machine goes through the task broker.
"""
from __future__ import annotations

import os
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

import psycopg
from dbos import DBOS, DBOSConfig, SetWorkflowID
from psycopg.types.json import Jsonb

from . import broker, db

APP_NAME = "creatoros"
APP_VERSION = os.environ.get("CREATOROS_VERSION", "dev")
POLL_SECONDS = float(os.environ.get("CREATOROS_TASK_POLL_SECONDS", "1"))

_lock_conn: psycopg.Connection | None = None
_dsn: str | None = None


class ExecutorBusy(RuntimeError):
    pass


def system_dsn(dsn: str) -> str:
    """DBOS keeps its own tables in a sibling database, so our schema stays ours alone."""
    parts = urlsplit(dsn)
    return urlunsplit(parts._replace(path=parts.path.rstrip("/") + "_dbos"))


def start(dsn: str, executor_id: str) -> None:
    """Start the workflow engine for one executor. Recovers that executor's interrupted workflows."""
    global _lock_conn, _dsn
    lock = db.executor_lock(dsn, f"creatoros-executor:{executor_id}")
    if lock is None:
        raise ExecutorBusy(f"another orchestrator is already running as executor {executor_id}")
    _lock_conn, _dsn = lock, dsn
    if os.environ.get("CREATOROS_SCHEDULES") == "1":
        from . import jobs  # noqa: F401  registers the scheduled measurement jobs (hourly snapshots, daily ingest,
        #                    retention and health) with the engine; off unless asked, so tests and tools stay quiet
    config: DBOSConfig = {"name": APP_NAME, "system_database_url": system_dsn(dsn),
                          "application_version": APP_VERSION, "executor_id": executor_id, "log_level": "WARNING"}
    DBOS(config=config)
    DBOS.launch()
    if os.environ.get("CREATOROS_SCHEDULES") == "1":
        jobs.install_schedules()


def stop() -> None:
    global _lock_conn
    DBOS.destroy()
    if _lock_conn is not None:
        _lock_conn.close()        # releases the executor lock
        _lock_conn = None


def _conn() -> psycopg.Connection:
    return db.connect(_dsn)


# -- safeguard 1 ----------------------------------------------------------------------

def once(conn: psycopg.Connection, key: str, detail: dict | None = None) -> bool:
    """Claim an outside effect. True the first time for this key in this workspace, False after.

    Call inside the same `tenant()` block as the effect, so the claim and the effect commit
    or roll back together.
    """
    row = conn.execute(
        "insert into effect_record (workspace_id, effect_key, detail, author_kind, author_ref)"
        " values (app_workspace(), %s, %s, 'step', 'workflow') on conflict do nothing returning id",
        (key, Jsonb(detail or {}))).fetchone()
    return row is not None


# -- steps and the demonstration pipeline ------------------------------------------------

@DBOS.step()
def queue_task(workspace_id: str, kind: str, payload: dict, key: str, needs: list[str] | None = None) -> str:
    with _conn() as conn, db.tenant(conn, workspace_id):
        return str(broker.enqueue(conn, kind=kind, payload=payload, idempotency_key=key, needs=needs,
                                  actor=("step", "workflow")))


@DBOS.step()
def task_status(workspace_id: str, task_id: str) -> dict:
    with _conn() as conn, db.tenant(conn, workspace_id):
        row = broker.status(conn, task_id)
    return {"status": row["status"], "result": row["result"], "output_hash": row["output_hash"], "error": row["error"]}


@DBOS.step()
def record_result(workspace_id: str, run_id: str, result: dict) -> bool:
    """The pipeline's outside effect: one event saying the run finished. Written once, whatever happens."""
    with _conn() as conn, db.tenant(conn, workspace_id):
        if not once(conn, f"pipeline.done:{run_id}", {"result": result}):
            return False
        conn.execute("insert into event (workspace_id, kind, subject, detail, author_kind, author_ref)"
                     " values (app_workspace(), 'pipeline.done', %s, %s, 'step', 'workflow')",
                     (run_id, Jsonb(result)))
        broker.notify(conn, severity="info", kind="job.done", title=f"Pipeline {run_id} finished",
                      body=str(result)[:500], dedupe_key=f"pipeline.done:{run_id}")
        return True


def wait_for_task(workspace_id: str, task_id: str, timeout_s: float) -> dict:
    """Wait durably: the clock survives a restart of this process."""
    deadline = time.time() + timeout_s
    while True:
        state = task_status(workspace_id, task_id)
        if state["status"] in ("done", "failed"):
            return state
        if time.time() > deadline:
            return {**state, "status": "timed_out"}
        DBOS.sleep(POLL_SECONDS)


@DBOS.workflow()
def demo_pipeline(workspace_id: str, run_id: str, text: str, seconds: float = 3.0, on: str | None = None) -> dict:
    """A trivial pipeline: hand one step to a worker (of one type, if `on` is given), wait, record the result."""
    task_id = queue_task(workspace_id, "sleep_then_hash", {"text": text, "seconds": seconds}, f"{run_id}:hash",
                         [f"kind:{on}"] if on else None)
    state = wait_for_task(workspace_id, task_id, timeout_s=300)
    if state["status"] != "done":
        return {"run": run_id, "status": state["status"], "error": state.get("error")}
    record_result(workspace_id, run_id, state["result"])
    return {"run": run_id, "status": "done", "digest": state["result"]["digest"]}


def run_pipeline(workspace_id, run_id: str, text: str, seconds: float = 3.0, on: str | None = None) -> dict:
    with SetWorkflowID(run_id):
        return demo_pipeline(str(workspace_id), run_id, text, seconds, on)


# -- safeguard 3 ----------------------------------------------------------------------

def stuck_workflows(max_age_s: float) -> list[dict]:
    """Pending workflows older than the limit, or started under another application version."""
    now_ms = time.time() * 1000
    out = []
    for w in DBOS.list_workflows(status=["PENDING", "ENQUEUED"], load_input=False, load_output=False):
        old = w.created_at is not None and now_ms - w.created_at > max_age_s * 1000
        other_version = w.app_version not in (None, APP_VERSION)
        if old or other_version:
            out.append({"workflow_id": w.workflow_id, "name": w.name, "app_version": w.app_version,
                        "executor_id": w.executor_id, "age_s": round((now_ms - (w.created_at or now_ms)) / 1000),
                        "reason": "other version" if other_version else "pending too long"})
    return out


def report_stuck(conn: psycopg.Connection, max_age_s: float) -> int:
    """Notify a person about each stuck workflow, once per workflow. Call inside `tenant()`."""
    raised = 0
    for w in stuck_workflows(max_age_s):
        if once(conn, f"stuck:{w['workflow_id']}", w):
            broker.notify(conn, severity="problem", kind="system.warning", dedupe_key=f"stuck:{w['workflow_id']}",
                          title=f"Workflow {w['name']} is stuck",
                          body=f"{w['workflow_id']}: {w['reason']}, started under version {w['app_version']}, {w['age_s']} s old.")
            raised += 1
    return raised


# -- command line, used by the kill test ------------------------------------------------

def main(argv: list[str]) -> int:
    """python -m creatoros.workflows start <workspace> <run_id> <text> | recover"""
    dsn, executor = os.environ["CREATOROS_DSN"], os.environ.get("CREATOROS_EXECUTOR", "local")
    try:
        start(dsn, executor)
    except ExecutorBusy as e:
        print(f"refused: {e}", flush=True)
        return 2
    try:
        if argv[0] == "start":
            print(run_pipeline(argv[1], argv[2], argv[3], float(argv[4]) if len(argv) > 4 else 3.0,
                               argv[5] if len(argv) > 5 else None), flush=True)
        elif argv[0] == "serve":     # long-running orchestrator: recovers work, runs the schedules, moves productions
            from .production import driver
            store = driver.store_from_env()
            if store is not None:
                import threading                   # sourcing downloads files, so it must not hold up productions
                from .acquisition import health
                threading.Thread(target=health.loop, args=(dsn, store), name="sourcing", daemon=True).start()
            while True:
                if store is not None:
                    try:
                        driver.tick(dsn, store)
                    except Exception as e:  # noqa: BLE001 - one bad tick must not stop the orchestrator
                        print(f"production tick failed: {type(e).__name__}: {e}", flush=True)
                time.sleep(2)
        elif argv[0] == "recover":
            deadline = time.time() + float(argv[1] if len(argv) > 1 else 120)
            while time.time() < deadline and DBOS.list_workflows(status=["PENDING", "ENQUEUED"], executor_id=executor,
                                                                   load_input=False, load_output=False):
                time.sleep(0.5)
            print("recovered", flush=True)
        elif argv[0] == "report":
            with _conn() as conn, db.tenant(conn, argv[1]):
                print(f"raised {report_stuck(conn, float(argv[2]))}", flush=True)
        elif argv[0] == "hold":
            time.sleep(float(argv[1]))
    finally:
        stop()
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
