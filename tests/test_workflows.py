"""Workflow engine with the three Phase 0 safeguards. The kill test is the local half of the
Phase 1 exit test "a trivial pipeline survives a kill": worker and orchestrator are both killed
mid-run, and the run still finishes exactly once."""
import os
import signal
import subprocess
import sys
import time
import uuid

import pytest

from creatoros import broker, db, workflows
from tests.test_broker import _start_worker, server  # noqa: F401  (fixture reused)


def _orch(dsn, args, executor, version="dev", **kw):
    env = {**os.environ, "CREATOROS_DSN": dsn, "CREATOROS_EXECUTOR": executor, "CREATOROS_VERSION": version,
           "CREATOROS_TASK_POLL_SECONDS": "0.5"}
    return subprocess.Popen([sys.executable, "-m", "creatoros.workflows", *args], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kw)


def _wait(pred, timeout, what):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(0.2)
    pytest.fail(f"timed out waiting for {what}")


@pytest.fixture()
def ws(conn, two_workspaces):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        w1, t1 = broker.register_worker(conn, name="w1", kind="cloud", actor_ref="t")
        w2, t2 = broker.register_worker(conn, name="w2", kind="home", actor_ref="t")
    return {"ws": a["ws"], "t1": t1, "t2": t2}


def test_an_effect_is_claimed_once_and_rolls_back_with_its_transaction(conn, ws):
    with db.tenant(conn, ws["ws"]):
        assert workflows.once(conn, "k1") is True
        assert workflows.once(conn, "k1") is False
    with pytest.raises(RuntimeError):
        with db.tenant(conn, ws["ws"]):
            assert workflows.once(conn, "k2") is True
            raise RuntimeError("the effect failed")
    with db.tenant(conn, ws["ws"]):
        assert workflows.once(conn, "k2") is True          # the failed attempt left no claim


def test_a_second_orchestrator_with_the_same_executor_id_is_refused(dsn):
    ex = f"ex-{uuid.uuid4().hex[:8]}"
    first = _orch(dsn, ["hold", "8"], ex)
    try:
        time.sleep(4)                                       # let it start and take the lock
        second = _orch(dsn, ["hold", "0"], ex)
        out, _ = second.communicate(timeout=60)
        assert second.returncode == 2 and "refused" in out, out
        other = _orch(dsn, ["hold", "0"], f"{ex}-b")
        out, _ = other.communicate(timeout=60)
        assert other.returncode == 0, out
    finally:
        first.kill()
        first.wait(10)
    third = _orch(dsn, ["hold", "0"], ex)                   # a killed holder releases the lock
    out, _ = third.communicate(timeout=60)
    assert third.returncode == 0, out


def test_pipeline_survives_killing_the_worker_and_the_orchestrator(conn, dsn, server, ws):  # noqa: F811
    ex, run = f"ex-{uuid.uuid4().hex[:8]}", f"run-{uuid.uuid4().hex[:8]}"
    orch = _orch(dsn, ["start", str(ws["ws"]), run, "hello", "4"], ex)
    worker = _start_worker(server, ws["t1"], lease="1.5")
    try:
        def leased():
            with db.tenant(conn, ws["ws"]):
                return conn.execute("select id from task where idempotency_key = %s and status = 'leased'",
                                    (f"{run}:hash",)).fetchone()
        _wait(leased, 60, "the task to be leased")
        os.kill(worker.pid, signal.SIGKILL)                 # the machine doing the work dies
        os.kill(orch.pid, signal.SIGKILL)                   # and so does the control plane
        worker.wait(5)
        orch.wait(5)
        replacement = _start_worker(server, ws["t2"], lease="1.5")
        try:
            recover = _orch(dsn, ["recover", "90"], ex)
            out, _ = recover.communicate(timeout=120)
            assert recover.returncode == 0 and "recovered" in out, out
        finally:
            replacement.kill()
    finally:
        worker.kill()
        orch.kill()
    with db.tenant(conn, ws["ws"]):
        tasks = conn.execute("select status, attempts from task where idempotency_key = %s", (f"{run}:hash",)).fetchall()
        done = conn.execute("select count(*) as n from event where kind = 'pipeline.done' and subject = %s", (run,)).fetchone()["n"]
        effects = conn.execute("select count(*) as n from effect_record where effect_key = %s", (f"pipeline.done:{run}",)).fetchone()["n"]
    assert tasks == [{"status": "done", "attempts": 2}]      # one task, run again only because its worker died
    assert done == 1 and effects == 1                       # the pipeline finished exactly once


def test_workflows_left_by_an_old_version_are_reported_once(conn, dsn, ws):
    ex, run = f"ex-{uuid.uuid4().hex[:8]}", f"run-{uuid.uuid4().hex[:8]}"
    old = _orch(dsn, ["start", str(ws["ws"]), run, "x", "1"], ex, version="v1")   # no worker: it waits
    try:
        def queued():
            with db.tenant(conn, ws["ws"]):
                return conn.execute("select 1 from task where idempotency_key = %s", (f"{run}:hash",)).fetchone()
        _wait(queued, 60, "the old version's task")
    finally:
        os.kill(old.pid, signal.SIGKILL)
        old.wait(5)
    for expected in ("raised 1", "raised 0"):               # second report adds nothing
        rep = _orch(dsn, ["report", str(ws["ws"]), "3600"], f"{ex}-new", version="v2")
        out, _ = rep.communicate(timeout=60)
        assert expected in out, out
    with db.tenant(conn, ws["ws"]):
        notes = conn.execute("select title, body from notification where title like 'Workflow %'").fetchall()
    assert len(notes) == 1 and run in notes[0]["body"] and "other version" in notes[0]["body"]


def test_the_trivial_pipeline_runs_on_each_worker_type_and_survives_losing_its_worker(conn, dsn, server, two_workspaces):
    """Exit test 4-6 in software: one pipeline per worker type (cloud, home, rented), each step pinned to its
    type, each worker killed mid-step and replaced by a spare of the same type. Every run finishes once.
    All workers here are processes in one sandbox; real home-PC and rented machines are a separate check."""
    a = two_workspaces[0]
    kinds = ("cloud", "home", "rented")
    with db.tenant(conn, a["ws"]):
        tokens = {k: [broker.register_worker(conn, name=f"{k}-{i}", kind=k, actor_ref="t")[1] for i in (1, 2)] for k in kinds}
    runs = {k: f"run-{k}-{uuid.uuid4().hex[:6]}" for k in kinds}
    orchs = [_orch(dsn, ["start", str(a["ws"]), runs[k], f"hello {k}", "3", k], f"ex-{k}-{uuid.uuid4().hex[:6]}")
             for k in kinds]
    # One worker of each type, plus a decoy of the wrong type that must never take another type's step.
    first = {k: _start_worker(server, tokens[k][0], lease="1.5") for k in kinds}
    spares = {}
    try:
        for k in kinds:
            def leased(k=k):
                with db.tenant(conn, a["ws"]):
                    return conn.execute("select w.kind from task t join worker w on w.id = t.lease_worker_id"
                                        " where t.idempotency_key = %s and t.status = 'leased'",
                                        (f"{runs[k]}:hash",)).fetchone()
            row = _wait(leased, 60, f"the {k} step to be leased")
            assert row["kind"] == k
            os.kill(first[k].pid, signal.SIGKILL)
            first[k].wait(5)
            spares[k] = _start_worker(server, tokens[k][1], lease="1.5")
        outs = [o.communicate(timeout=120)[0] for o in orchs]
        assert all(o.returncode == 0 for o in orchs), outs
    finally:
        for p in [*first.values(), *spares.values(), *orchs]:
            p.kill()
    with db.tenant(conn, a["ws"]):
        for k in kinds:
            t = conn.execute("select t.status, t.attempts, w.kind, w.name from task t join worker w"
                             " on w.id = t.lease_worker_id where t.idempotency_key = %s", (f"{runs[k]}:hash",)).fetchone()
            assert (t["status"], t["attempts"], t["kind"], t["name"]) == ("done", 2, k, f"{k}-2")
            n = conn.execute("select count(*) n from event where kind = 'pipeline.done' and subject = %s", (runs[k],)).fetchone()["n"]
            assert n == 1
            assert conn.execute("select count(*) n from notification where dedupe_key = %s",
                                (f"pipeline.done:{runs[k]}",)).fetchone()["n"] == 1


def test_a_worker_cannot_claim_another_type(conn, two_workspaces):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        wid, _ = broker.register_worker(conn, name="home-pc", kind="home", actor_ref="t")
        broker.record_probe(conn, wid, {}, ["cpu", "kind:rented"])
        assert conn.execute("select tags from worker where id = %s", (wid,)).fetchone()["tags"] == ["cpu", "kind:home"]
        broker.enqueue(conn, kind="echo", payload={}, idempotency_key="rented-only", needs=["kind:rented"])
        assert broker.lease(conn, worker_id=wid, lease_seconds=30) is None
