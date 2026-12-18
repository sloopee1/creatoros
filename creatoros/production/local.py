"""Run productions to the end on this machine: the orchestrator loop plus an in-process worker.

The in-process worker goes through the same broker leases and the same step executor as a remote
worker; only file transport differs (it reads and writes the store directly instead of through
signed links). Remote workers use creatoros.worker.runtime.
"""
from __future__ import annotations

import time

from .. import broker, db
from . import engine
from .execute import run_step
from .registry import digest


def local_worker(conn, ws, name="local-worker", tags=("cpu", "ffmpeg")):
    with db.tenant(conn, ws):
        wid, _ = broker.register_worker(conn, name=name, kind="home", actor_ref="production.local")
        conn.execute("update worker set tags = %s where id = %s", (list(tags), wid))
    return wid


def work_one(conn, store, ws, worker_id, *, lease_seconds=120, crash=None) -> str | None:
    """Lease one production task and run it. `crash(payload)` lets tests kill the work midway."""
    with db.tenant(conn, ws):
        t = broker.lease(conn, worker_id=worker_id, lease_seconds=lease_seconds)
    if t is None:
        return None
    p = t["payload"]

    def fetch(sha):
        return str(store._path(ws, sha)) if hasattr(store, "_path") else _download(store, ws, sha)

    def put(path):
        return store.put_file(ws, path)
    try:
        if crash:
            crash(p)
        res = run_step(p, fetch, put)
        res["worker"] = f"local:{worker_id}"
    except Exception as e:  # noqa: BLE001 - reported to the broker, which decides on retry
        with db.tenant(conn, ws):
            return broker.fail(conn, task_id=t["id"], lease_token=t["lease_token"], error=f"{type(e).__name__}: {e}")
    with db.tenant(conn, ws):
        return broker.complete(conn, task_id=t["id"], lease_token=t["lease_token"], result=res,
                               output_hash=digest(res["outputs"]))


def _download(store, ws, sha):
    import tempfile
    f = tempfile.NamedTemporaryFile(delete=False)
    with store.open(ws, sha) as src:
        f.write(src.read())
    f.close()
    return f.name


def run(conn, store, ws, prod_id, worker_id, *, max_seconds=1800, link=None) -> dict:
    """Advance and work until the production stops moving."""
    t0 = time.time()
    while time.time() - t0 < max_seconds:
        with db.tenant(conn, ws):
            st = engine.advance(conn, store, ws, prod_id, link=link)
        if st["status"] != "running":
            return st
        did = False
        while work_one(conn, store, ws, worker_id):
            did = True
        if not did:
            time.sleep(0.05)
    raise TimeoutError("production did not finish in time")
