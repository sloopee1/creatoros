"""Keep running productions moving: called every few seconds by the orchestrator process.

`advance()` is idempotent, so a restart of this loop (or two copies of it) cannot double any work:
tasks are queued under fixed idempotency keys and results are collected once.
"""
from __future__ import annotations

import os

from .. import db, storage
from ..jobs import _workspaces
from . import engine


def store_from_env():
    if os.environ.get("CREATOROS_FILES_DIR"):
        return storage.LocalStore(os.environ["CREATOROS_FILES_DIR"], os.environ["CREATOROS_FILES_SECRET"].encode())
    return None


def tick(dsn: str, store) -> dict:
    moved = {}
    with db.connect(dsn) as conn:
        for ws in _workspaces(dsn):
            with db.tenant(conn, ws):
                ids = [r["id"] for r in conn.execute("select id from production where status in ('running', 'held')")]
            for pid in ids:
                with db.tenant(conn, ws):
                    st = engine.advance(conn, store, ws, pid, link=lambda sha, ws=ws: store.download_url(ws, sha))
                moved[str(pid)] = st["status"]
    return moved
