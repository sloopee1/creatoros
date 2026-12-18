"""Task broker and worker protocol. The process test at the end is the local half of a Phase 1
exit test: a task survives its worker being killed, and still finishes exactly once."""
import pathlib
import re
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from creatoros import broker, db
from creatoros.worker import runtime


@pytest.fixture()
def ws(conn, two_workspaces):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        w1, t1 = broker.register_worker(conn, name="w1", kind="cloud", actor_ref="t")
        w2, t2 = broker.register_worker(conn, name="w2", kind="rented", actor_ref="t")
        broker.record_probe(conn, w1, {}, ["cpu"])
        broker.record_probe(conn, w2, {}, ["cpu", "gpu"])
    return {"ws": a["ws"], "w1": w1, "w2": w2, "t1": t1, "t2": t2, "other": two_workspaces[1]["ws"]}


def test_enqueue_is_idempotent(conn, ws):
    with db.tenant(conn, ws["ws"]):
        first = broker.enqueue(conn, kind="echo", payload={"n": 1}, idempotency_key="run1:echo")
        again = broker.enqueue(conn, kind="echo", payload={"n": 2}, idempotency_key="run1:echo")
        assert first == again
        assert conn.execute("select count(*) as n, min(payload->>'n') as p from task").fetchone() == {"n": 1, "p": "1"}


def test_a_task_goes_to_one_worker_and_only_the_lease_holder_can_finish(conn, ws):
    with db.tenant(conn, ws["ws"]):
        tid = broker.enqueue(conn, kind="echo", payload={}, idempotency_key="k1")
        got = broker.lease(conn, worker_id=ws["w1"], lease_seconds=0.3)
        assert got["id"] == tid and broker.lease(conn, worker_id=ws["w2"], lease_seconds=5) is None
    time.sleep(0.5)                                     # w1 goes quiet; its lease runs out
    with db.tenant(conn, ws["ws"]):
        assert broker.heartbeat(conn, task_id=tid, lease_token=got["lease_token"], lease_seconds=5) is False
        second = broker.lease(conn, worker_id=ws["w2"], lease_seconds=5)
        assert second["id"] == tid and second["attempts"] == 2 and second["lease_token"] != got["lease_token"]
        # The first worker wakes up and reports: refused. The second finishes: accepted, and once.
        assert broker.complete(conn, task_id=tid, lease_token=got["lease_token"], result={"by": "w1"}, output_hash="h1") == "rejected"
        assert broker.complete(conn, task_id=tid, lease_token=second["lease_token"], result={"by": "w2"}, output_hash="h2") == "accepted"
        assert broker.complete(conn, task_id=tid, lease_token=second["lease_token"], result={"by": "w2"}, output_hash="h2") == "duplicate"
        assert broker.complete(conn, task_id=tid, lease_token=second["lease_token"], result={"by": "w2"}, output_hash="other") == "rejected"
        assert broker.status(conn, tid)["result"] == {"by": "w2"}
        kinds = [r["kind"] for r in conn.execute("select kind from event where subject = %s order by created_at, id", (str(tid),))]
        assert kinds.count("task.done") == 1 and kinds.count("task.leased") == 2


def test_tasks_go_only_to_workers_able_to_run_them(conn, ws):
    with db.tenant(conn, ws["ws"]):
        tid = broker.enqueue(conn, kind="echo", payload={}, idempotency_key="needs-gpu", needs=["gpu"])
        assert broker.lease(conn, worker_id=ws["w1"], lease_seconds=5) is None
        assert broker.lease(conn, worker_id=ws["w2"], lease_seconds=5)["id"] == tid


def test_attempts_run_out_and_a_person_is_told(conn, ws):
    with db.tenant(conn, ws["ws"]):
        tid = broker.enqueue(conn, kind="echo", payload={}, idempotency_key="flaky", max_attempts=2)
        one = broker.lease(conn, worker_id=ws["w1"], lease_seconds=5)
        assert broker.fail(conn, task_id=tid, lease_token=one["lease_token"], error="boom") == "queued"
        two = broker.lease(conn, worker_id=ws["w1"], lease_seconds=5)
        assert broker.fail(conn, task_id=tid, lease_token=two["lease_token"], error="boom again") == "failed"
        assert broker.lease(conn, worker_id=ws["w1"], lease_seconds=5) is None
        assert conn.execute("select count(*) as n from notification where severity = 'problem'").fetchone()["n"] == 1
        # A lease that expires on the last attempt also ends as failed, not stuck.
        t2 = broker.enqueue(conn, kind="echo", payload={}, idempotency_key="dies", max_attempts=1)
        broker.lease(conn, worker_id=ws["w1"], lease_seconds=0.2)
    time.sleep(0.4)
    with db.tenant(conn, ws["ws"]):
        assert broker.lease(conn, worker_id=ws["w2"], lease_seconds=5) is None
        assert broker.status(conn, t2)["status"] == "failed"


def test_a_worker_token_works_only_in_its_own_workspace(conn, ws):
    workspace_id, secret = broker.split_token(ws["t1"])
    assert workspace_id == ws["ws"] and broker.split_token("not-a-token") is None
    with db.tenant(conn, ws["ws"]):
        assert broker.worker_for_secret(conn, secret)["name"] == "w1"
        assert secret not in json.dumps(conn.execute("select * from worker").fetchall(), default=str)
    with db.tenant(conn, ws["other"]):
        assert broker.worker_for_secret(conn, secret) is None
    with db.tenant(conn, ws["ws"]):
        conn.execute("update worker set revoked_at = now() where id = %s", (ws["w1"],))
        assert broker.worker_for_secret(conn, secret) is None
        broker.enqueue(conn, kind="echo", payload={}, idempotency_key="after-revoke")
        assert broker.lease(conn, worker_id=ws["w1"], lease_seconds=5) is None


def test_probe_reports_only_what_was_tried():
    caps, tags = runtime.probe()
    assert "cpu" in tags and caps["cpu_limit"] > 0
    assert ("nvenc" in tags) == (caps.get("card_encode") == "works")


# -- real processes over HTTP ----------------------------------------------------------

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _post(url, token, path, body):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, {}


@pytest.fixture()
def server(dsn):
    port = _free_port()
    env = {**os.environ, "CREATOROS_DSN": dsn}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "creatoros.api:app_from_env",
                             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"], env=env)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/healthz", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("the control plane did not start")
    yield url
    proc.terminate()
    proc.wait(10)


def _start_worker(url, token, lease="1.5"):
    env = {**os.environ, "CREATOROS_URL": url, "CREATOROS_WORKER_TOKEN": token,
           "CREATOROS_LEASE_SECONDS": lease, "CREATOROS_IDLE_EXIT": "20"}
    return subprocess.Popen([sys.executable, "-m", "creatoros.worker.runtime"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_requests_without_a_valid_token_are_refused(server, ws):
    assert _post(server, "", "/worker/v1/lease", {})[0] == 401
    assert _post(server, "garbage", "/worker/v1/lease", {})[0] == 401
    wrong_workspace = f"{ws['other']}.{broker.split_token(ws['t1'])[1]}"
    assert _post(server, wrong_workspace, "/worker/v1/lease", {})[0] == 401
    assert _post(server, ws["t1"], "/worker/v1/lease", {"lease_seconds": 5}) == (200, {"task": None})


def test_tasks_survive_a_killed_worker_and_finish_exactly_once(conn, server, ws):
    with db.tenant(conn, ws["ws"]):
        ids = [broker.enqueue(conn, kind="sleep_then_hash", payload={"seconds": 2.5, "text": f"t{i}"},
                              idempotency_key=f"kill:{i}") for i in range(3)]
    first = _start_worker(server, ws["t1"])
    try:
        for _ in range(100):                                # wait until the first worker holds a task
            with db.tenant(conn, ws["ws"]):
                held = conn.execute("select count(*) as n from task where status = 'leased'").fetchone()["n"]
            if held:
                break
            time.sleep(0.1)
        assert held == 1
        os.kill(first.pid, signal.SIGKILL)                   # no warning, no clean-up
        first.wait(5)
        second = _start_worker(server, ws["t2"])
        try:
            deadline = time.time() + 40
            while time.time() < deadline:
                with db.tenant(conn, ws["ws"]):
                    rows = conn.execute("select id, status, attempts, result, output_hash from task").fetchall()
                if all(r["status"] == "done" for r in rows):
                    break
                time.sleep(0.3)
        finally:
            second.kill()
    finally:
        first.kill()
    assert {r["id"] for r in rows} == set(ids) and all(r["status"] == "done" for r in rows), rows
    assert sorted(r["attempts"] for r in rows) == [1, 1, 2]          # only the interrupted task ran twice
    for r in rows:
        assert r["output_hash"] == runtime.output_hash(r["result"])   # the stored result is the one reported
    with db.tenant(conn, ws["ws"]):
        done = conn.execute("select subject, count(*) as n from event where kind = 'task.done' group by subject").fetchall()
        probe = conn.execute("select tags, capabilities from worker where id = %s", (ws["w2"],)).fetchone()
    assert len(done) == 3 and all(d["n"] == 1 for d in done)         # each task finished once
    assert "cpu" in probe["tags"] and "python" in probe["capabilities"]


def test_a_response_is_only_sent_after_its_writes_are_committed(conn, server, ws):
    """Under the real server, whatever a request wrote is visible the moment its response arrives."""
    with db.tenant(conn, ws["ws"]):
        for i in range(150):
            broker.enqueue(conn, kind="echo", payload={"text": str(i)}, idempotency_key=f"race-{i}")
    for i in range(150):
        code, body = _post(server, ws["t1"], "/worker/v1/lease", {"lease_seconds": 30})
        task = body["task"]
        code, out = _post(server, ws["t1"], "/worker/v1/complete", {"task_id": task["id"], "lease_token": task["lease_token"],
                                                                     "result": {}, "output_hash": "h"})
        assert out == {"outcome": "accepted"}
        with db.tenant(conn, ws["ws"]):
            assert conn.execute("select status from task where id = %s", (task["id"],)).fetchone()["status"] == "done", i


def test_every_route_commits_before_it_answers():
    src = (pathlib.Path(__file__).parent.parent / "creatoros" / "api.py").read_text()
    assert re.findall(r"Depends\((session|person|uploader)\)", src) == []
