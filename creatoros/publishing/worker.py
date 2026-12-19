"""The YouTube gateway worker process: leases publishing tasks from the broker and runs them.

    python -m creatoros.publishing.worker            (CREATOROS_DSN, CREATOROS_WORKSPACE, CREATOROS_FILES_DIR,
                                                      CREATOROS_FILES_SECRET, CREATOROS_TOKEN_KEY)
It holds sealed tokens through the database and never stores files. Real uploads are only ever attempted after the
central policy engine allows them, which it does not while publishing is locked.
"""
from __future__ import annotations

import os
import time

import httpx

from .. import db, storage, youtube
from . import jobs
from .simulator import SimYouTube


def main():
    dsn, ws = os.environ["CREATOROS_DSN"], os.environ["CREATOROS_WORKSPACE"]
    store = storage.LocalStore(os.environ.get("CREATOROS_FILES_DIR", "/data/files"),
                               open(os.environ.get("CREATOROS_FILES_SECRET", "/data/files-secret"), "rb").read())
    sim = SimYouTube()
    conn = db.connect(dsn)
    with db.tenant(conn, ws):
        wid, _ = jobs.register_gateway(conn)

    def http_for(target):
        return sim.client() if target == "simulator" else httpx.Client(timeout=120)

    def app_for(target):
        if target == "simulator":
            return youtube.OAuthApp("simulator", "simulator", "http://localhost/sim", b"s" * 32, sim.client())
        return youtube.OAuthApp.from_env()

    while True:
        with db.tenant(conn, ws):
            jobs.requeue_due(conn)
        out = jobs.run_once(conn, store, ws, wid, http_for=http_for, app_for=app_for)
        if out is None:
            time.sleep(float(os.environ.get("CREATOROS_GATEWAY_POLL", "10")))


if __name__ == "__main__":
    main()
