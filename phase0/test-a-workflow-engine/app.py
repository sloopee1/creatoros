"""Phase 0 test A harness: DBOS durable-workflow behaviour under failure.

This is a throwaway test harness, not CreatorOS product code.
Side effects are written to local files (not Postgres) so that the database
can be taken away during a test without the harness itself failing.
"""
import json
import os
import sys
import time

import psycopg
from dbos import DBOS, DBOSConfig, SetWorkflowID

HERE = os.path.dirname(os.path.abspath(__file__))
EFFECTS = os.path.join(HERE, "evidence", "effects.jsonl")
OUTPUTS = os.path.join(HERE, "evidence", "outputs")
SYS_DB = "postgresql://postgres@127.0.0.1:5433/p0sys"
APP_DB = "postgresql://postgres@127.0.0.1:5433/p0app"
EXECUTOR = os.environ.get("P0_EXEC", "local")


def effect(run: str, step: str, phase: str) -> None:
    """Non-idempotent side effect: one appended line per call."""
    line = json.dumps({"run": run, "step": step, "phase": phase, "pid": os.getpid(), "t": round(time.time(), 3)})
    fd = os.open(EFFECTS, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, (line + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def count_effects(run: str, step: str, phase: str) -> int:
    if not os.path.exists(EFFECTS):
        return 0
    n = 0
    with open(EFFECTS) as f:
        for ln in f:
            d = json.loads(ln)
            if d["run"] == run and d["step"] == step and d["phase"] == phase:
                n += 1
    return n


def output(run: str, step: str, value: str) -> bool:
    """Idempotent side effect: a file keyed by (run, step), created only once."""
    path = os.path.join(OUTPUTS, f"{run}__{step}".replace(":", "_"))
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return False
    os.write(fd, value.encode())
    os.close(fd)
    return True


# ---------------------------------------------------------------- steps ----
@DBOS.step()
def step_a(run: str) -> str:
    effect(run, "a", "done")
    output(run, "a", "A")
    return "A"


@DBOS.step()
def step_b(run: str, secs: float) -> str:
    effect(run, "b", "start")
    time.sleep(secs)
    effect(run, "b", "end")
    output(run, "b", "B")
    return "B"


@DBOS.step()
def step_c(run: str) -> str:
    effect(run, "c", "done")
    output(run, "c", "C")
    return "C"


@DBOS.step()
def mark(run: str, label: str) -> float:
    effect(run, "mark", label)
    return time.time()


@DBOS.step(retries_allowed=True, max_attempts=5, interval_seconds=0.2, backoff_rate=1.5)
def flaky(run: str, fail_times: int) -> int:
    n = count_effects(run, "flaky", "attempt")
    effect(run, "flaky", "attempt")
    if n < fail_times:
        raise RuntimeError(f"planned failure {n + 1}")
    return n + 1


@DBOS.step()
def enqueue_task(task_id: str, secs: float) -> None:
    with psycopg.connect(APP_DB, autocommit=True) as c:
        c.execute(
            "insert into p0_tasks(id, secs) values (%s, %s) on conflict (id) do nothing",
            (task_id, secs),
        )


@DBOS.step()
def task_state(task_id: str):
    with psycopg.connect(APP_DB, autocommit=True) as c:
        row = c.execute("select status, result from p0_tasks where id=%s", (task_id,)).fetchone()
    return list(row) if row else None


# ------------------------------------------------------------ workflows ----
@DBOS.workflow()
def pipeline(run: str, secs: float) -> str:
    a = step_a(run)
    b = step_b(run, secs)
    c = step_c(run)
    return a + b + c


@DBOS.workflow()
def retry_wf(run: str, fail_times: int) -> int:
    return flaky(run, fail_times)


@DBOS.workflow()
def sleeper(run: str, secs: float) -> float:
    t0 = mark(run, "before_sleep")
    DBOS.sleep(secs)
    t1 = mark(run, "after_sleep")
    return round(t1 - t0, 2)


@DBOS.workflow()
def gated(run: str) -> str:
    step_a(run)
    mark(run, "waiting")
    msg = DBOS.recv("approval", timeout_seconds=120)
    step_c(run)
    return str(msg)


@DBOS.workflow()
def remote_wf(run: str, secs: float) -> str:
    """Hand a task to an outside worker through a lease table, wait durably."""
    task_id = f"{run}:render"
    enqueue_task(task_id, secs)
    state = None
    for _ in range(600):
        state = task_state(task_id)
        if state and state[0] == "done":
            break
        DBOS.sleep(1)
    step_c(run)
    return str(state[1]) if state else "none"


WORKFLOWS = {"pipeline": pipeline, "retry": retry_wf, "sleeper": sleeper, "gated": gated, "remote": remote_wf}


def launch() -> None:
    cfg: DBOSConfig = {
        "name": "p0-crash-test",
        "system_database_url": SYS_DB,
        "application_version": os.environ.get("P0_VER", "p0-test"),
        "executor_id": EXECUTOR,
        "log_level": "WARNING",
    }
    DBOS(config=cfg)
    DBOS.launch()


def main() -> None:
    mode = sys.argv[1]
    os.makedirs(OUTPUTS, exist_ok=True)
    if mode == "start":
        kind, run = sys.argv[2], sys.argv[3]
        args = [float(a) if "." in a else int(a) for a in sys.argv[4:]]
        launch()
        t0 = time.time()
        try:
            with SetWorkflowID(run):
                result = WORKFLOWS[kind](run, *args)
            print(json.dumps({"run": run, "result": result, "elapsed": round(time.time() - t0, 2)}), flush=True)
        except Exception as e:  # noqa: BLE001 - the test records whatever happens
            print(json.dumps({"run": run, "error": type(e).__name__, "msg": str(e)[:200], "elapsed": round(time.time() - t0, 2)}), flush=True)
            sys.exit(3)
    elif mode == "recover":
        # Launching recovers this executor's interrupted workflows automatically.
        timeout = float(sys.argv[2]) if len(sys.argv) > 2 else 60
        launch()
        t0 = time.time()
        while time.time() - t0 < timeout:
            pending = DBOS.list_workflows(status=["PENDING", "ENQUEUED"], load_input=False, load_output=False)
            if not pending:
                break
            time.sleep(0.5)
        print(json.dumps({"recover_done": True, "elapsed": round(time.time() - t0, 2)}), flush=True)
    elif mode == "inspect":
        run = sys.argv[2]
        launch()
        h = DBOS.retrieve_workflow(run)
        st = h.get_status()
        steps = DBOS.list_workflow_steps(run)
        print(json.dumps({"run": run, "status": st.status, "result": h.get_result(), "steps": len(steps)}), flush=True)
    elif mode == "send":
        run, msg = sys.argv[2], sys.argv[3]
        launch()
        DBOS.send(run, msg, "approval")
        print(json.dumps({"sent": msg, "to": run}), flush=True)
    DBOS.destroy()


if __name__ == "__main__":
    main()
