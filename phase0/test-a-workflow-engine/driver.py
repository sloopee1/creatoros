"""Phase 0 test A driver: runs every failure scenario and records measured results.

Throwaway test code. Writes evidence/results.json and logs/*.log.
"""
import json
import os
import signal
import subprocess
import sys
import time

import psycopg

HERE = os.path.dirname(os.path.abspath(__file__))
EFFECTS = os.path.join(HERE, "evidence", "effects.jsonl")
OUTPUTS = os.path.join(HERE, "evidence", "outputs")
SYS_DB = "postgresql://postgres@127.0.0.1:5433/p0sys"
APP_DB = "postgresql://postgres@127.0.0.1:5433/p0app"
RESULTS = []


def spawn(log, argv, env=None):
    e = dict(os.environ)
    e.update(env or {})
    f = open(os.path.join(HERE, "logs", log + ".log"), "w")
    return subprocess.Popen([sys.executable] + argv, cwd=HERE, stdout=f, stderr=subprocess.STDOUT, env=e)


def last_json(log):
    out = None
    with open(os.path.join(HERE, "logs", log + ".log")) as f:
        for ln in f:
            ln = ln.strip()
            if ln.startswith("{"):
                try:
                    out = json.loads(ln)
                except ValueError:
                    pass
    return out


def effects():
    rows = []
    if os.path.exists(EFFECTS):
        with open(EFFECTS) as f:
            rows = [json.loads(x) for x in f if x.strip()]
    return rows


def eff(run, step, phase):
    return sum(1 for d in effects() if d["run"] == run and d["step"] == step and d["phase"] == phase)


def eff_times(run, step, phase):
    return [d["t"] for d in effects() if d["run"] == run and d["step"] == step and d["phase"] == phase]


def wait_effect(run, step, phase, n=1, timeout=40):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if eff(run, step, phase) >= n:
            return True
        time.sleep(0.1)
    return False


def wf_row(run):
    try:
        with psycopg.connect(SYS_DB, autocommit=True, connect_timeout=3) as c:
            r = c.execute(
                "select status, recovery_attempts, executor_id from dbos.workflow_status where workflow_uuid=%s", (run,)
            ).fetchone()
        return {"status": r[0], "recovery_attempts": r[1], "executor": r[2]} if r else None
    except Exception as e:  # noqa: BLE001
        return {"status": "DB_UNREACHABLE", "err": type(e).__name__}


def app_sql(q, args=()):
    with psycopg.connect(APP_DB, autocommit=True) as c:
        cur = c.execute(q, args or None)
        try:
            return cur.fetchall()
        except psycopg.ProgrammingError:
            return cur.rowcount


def pg(cmd):
    return subprocess.run([os.path.join(HERE, "pg.sh"), cmd], capture_output=True, text=True).stdout.strip()


def check(test, what, expected, actual):
    ok = expected == actual if not callable(expected) else bool(expected(actual))
    exp = expected if not callable(expected) else getattr(expected, "desc", "predicate")
    RESULTS.append({"test": test, "check": what, "expected": exp, "actual": actual, "ok": ok})
    print(f"[{'ok  ' if ok else 'FAIL'}] {test} | {what} | expected {exp} | actual {actual}", flush=True)


def between(lo, hi):
    f = lambda v: v is not None and lo <= v <= hi  # noqa: E731
    f.desc = f"{lo}..{hi}"
    return f


def run_test(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        RESULTS.append({"test": fn.__name__, "check": "harness", "expected": "no exception", "actual": f"{type(e).__name__}: {e}", "ok": False})
        print(f"[FAIL] {fn.__name__} | harness exception {type(e).__name__}: {e}", flush=True)


# ------------------------------------------------------------------ tests --
def t1_process_kill():
    """Kill -9 the orchestrating process in the middle of a step, then restart."""
    p = spawn("t1_start", ["app.py", "start", "pipeline", "t1", "8.0"])
    assert wait_effect("t1", "b", "start")
    time.sleep(1.0)
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    check("T1", "status right after kill", "PENDING", wf_row("t1")["status"])
    t0 = time.time()
    r = spawn("t1_recover", ["app.py", "recover", "60"])
    r.wait(timeout=90)
    row = wf_row("t1")
    check("T1", "status after restart", "SUCCESS", row["status"])
    check("T1", "recovery seconds (step is 8 s)", between(8, 20), round(time.time() - t0, 1))
    check("T1", "completed step a ran once (not repeated)", 1, eff("t1", "a", "done"))
    check("T1", "interrupted step b started twice (at-least-once)", 2, eff("t1", "b", "start"))
    check("T1", "step b finished once", 1, eff("t1", "b", "end"))
    check("T1", "step c ran once", 1, eff("t1", "c", "done"))
    check("T1", "idempotent outputs a,b,c exist once each", 3, len([f for f in os.listdir(OUTPUTS) if f.startswith("t1__")]))
    check("T1", "recovery_attempts recorded", between(2, 2), row["recovery_attempts"])


def t3a_db_outage_inside_step():
    """Database crashes and returns while a step is still running."""
    p = spawn("t3a_start", ["app.py", "start", "pipeline", "t3a", "12.0"])
    assert wait_effect("t3a", "b", "start")
    time.sleep(1.0)
    pg("kill")
    time.sleep(5.0)
    pg("start")
    try:
        rc = p.wait(timeout=90)
    except subprocess.TimeoutExpired:
        p.kill()
        rc = "timeout"
    check("T3a", "process exit code (0 = rode through)", 0, rc)
    check("T3a", "result", "ABC", (last_json("t3a_start") or {}).get("result"))
    check("T3a", "status", "SUCCESS", wf_row("t3a")["status"])
    check("T3a", "step b started once", 1, eff("t3a", "b", "start"))
    check("T3a", "step c ran once", 1, eff("t3a", "c", "done"))


def t3b_db_outage_spanning_checkpoint():
    """Database is down at the moment a step finishes and must be checkpointed."""
    p = spawn("t3b_start", ["app.py", "start", "pipeline", "t3b", "4.0"])
    assert wait_effect("t3b", "b", "start")
    time.sleep(0.5)
    pg("kill")
    assert wait_effect("t3b", "b", "end", timeout=20)  # step finishes while DB is down
    time.sleep(6.0)
    pg("start")
    try:
        rc = p.wait(timeout=120)
    except subprocess.TimeoutExpired:
        p.kill()
        rc = "timeout"
    j = last_json("t3b_start") or {}
    check("T3b", "process exit code (0 = rode through)", 0, rc)
    check("T3b", "result", "ABC", j.get("result"))
    row = wf_row("t3b")
    if row["status"] != "SUCCESS":
        r = spawn("t3b_recover", ["app.py", "recover", "60"])
        r.wait(timeout=90)
        row = wf_row("t3b")
        check("T3b", "status after a manual restart", "SUCCESS", row["status"])
    else:
        check("T3b", "status", "SUCCESS", row["status"])
    check("T3b", "step b started (1 = no repeat)", 1, eff("t3b", "b", "start"))
    check("T3b", "step b finished", 1, eff("t3b", "b", "end"))
    check("T3b", "step c ran once", 1, eff("t3b", "c", "done"))


def t5_retries():
    p = spawn("t5_ok", ["app.py", "start", "retry", "t5", "2"])
    p.wait(timeout=60)
    check("T5", "step fails twice then succeeds: attempts", 3, eff("t5", "flaky", "attempt"))
    check("T5", "status", "SUCCESS", wf_row("t5")["status"])
    p = spawn("t5_exhaust", ["app.py", "start", "retry", "t5x", "99"])
    rc = p.wait(timeout=60)
    check("T5", "always-failing step: attempts made (max 5)", 5, eff("t5x", "flaky", "attempt"))
    check("T5", "status persisted as ERROR", "ERROR", wf_row("t5x")["status"])
    check("T5", "error type surfaced", "DBOSMaxStepRetriesExceeded", (last_json("t5_exhaust") or {}).get("error"))
    check("T5", "process exit code", 3, rc)


def t6_idempotency():
    p = spawn("t6_first", ["app.py", "start", "pipeline", "t6", "1.0"])
    p.wait(timeout=60)
    p = spawn("t6_second", ["app.py", "start", "pipeline", "t6", "1.0"], {"P0_EXEC": "e2"})
    p.wait(timeout=60)
    check("T6", "same ID started twice in sequence: step b runs", 1, eff("t6", "b", "start"))
    check("T6", "second call returns stored result", "ABC", (last_json("t6_second") or {}).get("result"))
    check("T6", "second call is fast (no re-run), seconds", between(0, 0.9), (last_json("t6_second") or {}).get("elapsed"))
    a = spawn("t6c_a", ["app.py", "start", "pipeline", "t6c", "4.0"], {"P0_EXEC": "e1"})
    b = spawn("t6c_b", ["app.py", "start", "pipeline", "t6c", "4.0"], {"P0_EXEC": "e2"})
    a.wait(timeout=90)
    b.wait(timeout=90)
    check("T6", "same ID started by two live processes at once: step b runs", 1, eff("t6c", "b", "start"))
    check("T6", "both callers got the result", ["ABC", "ABC"], [(last_json("t6c_a") or {}).get("result"), (last_json("t6c_b") or {}).get("result")])


def t6h_executor_identity():
    """A second process starting up while the first is alive."""
    a = spawn("t6i_a", ["app.py", "start", "pipeline", "t6i", "6.0"])
    assert wait_effect("t6i", "b", "start")
    b = spawn("t6i_other", ["app.py", "recover", "3"], {"P0_EXEC": "other"})
    b.wait(timeout=60)
    a.wait(timeout=60)
    check("T6x", "second process with its own executor ID: step b runs", 1, eff("t6i", "b", "start"))
    a = spawn("t6h_a", ["app.py", "start", "pipeline", "t6h", "6.0"])
    assert wait_effect("t6h", "b", "start")
    b = spawn("t6h_same", ["app.py", "recover", "30"])
    b.wait(timeout=90)
    a.wait(timeout=90)
    RESULTS.append({"test": "T6x", "check": "second process sharing the executor ID while first is alive: step b runs (2 = double execution)", "expected": "observe", "actual": eff("t6h", "b", "start"), "ok": True})
    print(f"[obs ] T6x | shared executor ID: step b ran {eff('t6h', 'b', 'start')} time(s)", flush=True)


def t9_durable_sleep():
    p = spawn("t9_start", ["app.py", "start", "sleeper", "t9", "12.0"])
    assert wait_effect("t9", "mark", "before_sleep")
    time.sleep(3.0)
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    time.sleep(1.0)
    r = spawn("t9_recover", ["app.py", "recover", "60"])
    r.wait(timeout=90)
    before = eff_times("t9", "mark", "before_sleep")
    after = eff_times("t9", "mark", "after_sleep")
    check("T9", "status", "SUCCESS", wf_row("t9")["status"])
    check("T9", "pre-sleep step not repeated", 1, len(before))
    check("T9", "woke at the original deadline: seconds from first start (12 = kept, ~16+ = restarted)", between(11.5, 14.5), round(after[-1] - before[0], 1) if after else None)


def t10_approval_gate():
    p = spawn("t10_start", ["app.py", "start", "gated", "t10"])
    assert wait_effect("t10", "mark", "waiting")
    time.sleep(1.0)
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    r = spawn("t10_recover", ["app.py", "recover", "60"])
    time.sleep(5.0)
    check("T10", "still waiting after restart", "PENDING", wf_row("t10")["status"])
    s = spawn("t10_send", ["app.py", "send", "t10", "approved"], {"P0_EXEC": "sender"})
    s.wait(timeout=60)
    r.wait(timeout=90)
    check("T10", "status after approval", "SUCCESS", wf_row("t10")["status"])
    check("T10", "step before the gate ran once", 1, eff("t10", "a", "done"))
    check("T10", "step after the gate ran once", 1, eff("t10", "c", "done"))
    i = spawn("t10_inspect", ["app.py", "inspect", "t10"], {"P0_EXEC": "inspector"})
    i.wait(timeout=60)
    check("T10", "approval message delivered as the workflow result", "approved", (last_json("t10_inspect") or {}).get("result"))


def t2_worker_kill():
    """A remote worker dies mid-task; the lease expires and another worker finishes."""
    p = spawn("t2_wf", ["app.py", "start", "remote", "t2", "6.0"])
    w1 = spawn("t2_w1", ["worker.py", "w1", "3"])
    assert wait_effect("t2:render", "work", "start")
    time.sleep(1.5)
    os.kill(w1.pid, signal.SIGKILL)
    w1.wait()
    t0 = time.time()
    w2 = spawn("t2_w2", ["worker.py", "w2", "3", "--idle-exit", "4"])
    rc = p.wait(timeout=90)
    w2.wait(timeout=60)
    row = app_sql("select status, attempts, result from p0_tasks where id='t2:render'")[0]
    check("T2", "workflow exit code", 0, rc)
    check("T2", "task finished by the second worker", ("done", 2, "rendered-by-w2"), tuple(row))
    check("T2", "task work started twice (one per lease)", 2, eff("t2:render", "work", "start"))
    check("T2", "task work finished once", 1, eff("t2:render", "work", "end"))
    check("T2", "seconds from worker restart to workflow done (lease 3 s + task 6 s)", between(6, 16), round(time.time() - t0, 1))
    n = app_sql("update p0_tasks set status='done', result='late-w1' where id='t2:render' and lease_owner='w1' and status='leased'")
    check("T2", "late completion from the dead worker rejected (rows changed)", 0, n)
    check("T2", "workflow status", "SUCCESS", wf_row("t2")["status"])


def t2b_orchestrator_kill_during_remote_task():
    p = spawn("t2b_wf", ["app.py", "start", "remote", "t2b", "6.0"])
    w = spawn("t2b_w3", ["worker.py", "w3", "3", "--idle-exit", "5"])
    assert wait_effect("t2b:render", "work", "start")
    time.sleep(1.0)
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    w.wait(timeout=60)
    r = spawn("t2b_recover", ["app.py", "recover", "60"])
    r.wait(timeout=90)
    rows = app_sql("select status, attempts from p0_tasks where id like 't2b:%'")
    check("T2b", "task not re-queued after orchestrator restart (rows, status, attempts)", [("done", 1)], [tuple(x) for x in rows])
    check("T2b", "task work ran once", 1, eff("t2b:render", "work", "start"))
    check("T2b", "workflow status", "SUCCESS", wf_row("t2b")["status"])
    check("T2b", "final step ran once", 1, eff("t2b", "c", "done"))


def t4_duplicate_delivery():
    for i in range(5):
        for _ in range(2):  # each task is submitted twice
            app_sql("insert into p0_tasks(id, secs) values (%s, 1.0) on conflict (id) do nothing", (f"t4:{i}",))
    check("T4", "5 tasks each submitted twice: rows stored", 5, app_sql("select count(*) from p0_tasks where id like 't4:%'")[0][0])
    ws = [spawn(f"t4_w{n}", ["worker.py", f"w4{n}", "5", "--idle-exit", "3"]) for n in range(3)]
    for w in ws:
        w.wait(timeout=90)
    starts = [eff(f"t4:{i}", "work", "start") for i in range(5)]
    ends = [eff(f"t4:{i}", "work", "end") for i in range(5)]
    check("T4", "three workers racing: each task started exactly once", [1] * 5, starts)
    check("T4", "each task finished exactly once", [1] * 5, ends)
    check("T4", "all done", 5, app_sql("select count(*) from p0_tasks where id like 't4:%' and status='done'")[0][0])
    # zombie: a worker that stops heartbeating but keeps working past its lease
    app_sql("insert into p0_tasks(id, secs) values ('t4z:0', 6.0) on conflict (id) do nothing")
    z = spawn("t4z_zombie", ["worker.py", "zomb", "2", "--no-heartbeat", "--idle-exit", "1"])
    assert wait_effect("t4z:0", "work", "start")
    w = spawn("t4z_w7", ["worker.py", "w7", "10", "--idle-exit", "4"])
    z.wait(timeout=60)
    w.wait(timeout=60)
    check("T4z", "zombie worker: work started twice", 2, eff("t4z:0", "work", "start"))
    check("T4z", "zombie worker: non-idempotent work finished twice (duplicate side effect)", 2, eff("t4z:0", "work", "end"))
    check("T4z", "zombie's completion rejected by the lease check", 1, eff("t4z:0", "complete", "rejected"))
    check("T4z", "one completion accepted", 1, eff("t4z:0", "complete", "accepted"))
    check("T4z", "recorded result is the lease holder's", "rendered-by-w7", app_sql("select result from p0_tasks where id='t4z:0'")[0][0])
    check("T4z", "idempotent output written once", 1, len([f for f in os.listdir(OUTPUTS) if f.startswith("t4z_0__")]))


def t7_persistence():
    pg("stop")
    time.sleep(1.0)
    pg("start")
    p = spawn("t7_inspect", ["app.py", "inspect", "t1"], {"P0_EXEC": "inspector"})
    p.wait(timeout=60)
    j = last_json("t7_inspect") or {}
    check("T7", "after a full database restart and a new process: status", "SUCCESS", j.get("status"))
    check("T7", "stored result", "ABC", j.get("result"))
    check("T7", "stored step records", 3, j.get("steps"))
    with psycopg.connect(SYS_DB, autocommit=True) as c:
        counts = dict(c.execute("select status, count(*) from dbos.workflow_status group by 1").fetchall())
    RESULTS.append({"test": "T7", "check": "workflow rows by status at end of run", "expected": "observe", "actual": counts, "ok": True})
    print(f"[obs ] T7 | workflow rows by status: {counts}", flush=True)


if __name__ == "__main__":
    t_start = time.time()
    for t in [t1_process_kill, t5_retries, t6_idempotency, t6h_executor_identity, t9_durable_sleep, t10_approval_gate,
              t2_worker_kill, t2b_orchestrator_kill_during_remote_task, t4_duplicate_delivery,
              t3a_db_outage_inside_step, t3b_db_outage_spanning_checkpoint, t7_persistence]:
        print(f"--- {t.__name__}", flush=True)
        run_test(t)
    summary = {
        "ran_at": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "duration_s": round(time.time() - t_start, 1),
        "checks": len(RESULTS),
        "failed": [r for r in RESULTS if not r["ok"]],
        "results": RESULTS,
    }
    with open(os.path.join(HERE, "evidence", "results.json"), "w") as f:
        json.dump(summary, f, indent=1, default=str)
    print(f"=== {len(RESULTS)} checks, {len(summary['failed'])} failed, {summary['duration_s']} s", flush=True)
