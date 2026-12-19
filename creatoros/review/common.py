"""Shared helpers for review and compliance: which render, which video, which files, and one way to ask policy."""
from __future__ import annotations

import json
import shutil
import tempfile
import uuid

from .. import policy


class ReviewError(ValueError):
    pass


def ask(conn, action: str, actor: tuple[str, str], **ctx) -> policy.Decision:
    """Every consequential review action goes through the central policy engine. A refusal raises."""
    return policy.enforce(conn, action=action, actor_kind=actor[0], actor_ref=actor[1], context=ctx)


def production(conn, prod_id) -> dict:
    try:
        r = conn.execute("select * from production where id = %s", (str(uuid.UUID(str(prod_id))),)).fetchone()
    except ValueError:
        r = None
    if r is None:
        raise ReviewError("no such render")
    return r


def video_root(conn, prod_id) -> uuid.UUID:
    """The first render of a video. Every repair render points back to it through parent_id."""
    p = production(conn, prod_id)
    while p["parent_id"] is not None:
        p = production(conn, p["parent_id"])
    return p["id"]


def lineage(conn, prod_id) -> list[dict]:
    """Every render of this video, oldest first."""
    root = video_root(conn, prod_id)
    rows = conn.execute("with recursive t as (select * from production where id = %s union all"
                        " select p.* from production p join t on p.parent_id = t.id) select * from t order by created_at",
                        (root,)).fetchall()
    return rows


def artefact(conn, prod_id, node, slot):
    return conn.execute("select * from artefact where production_id = %s and node_id = %s and slot = %s"
                        " order by created_at desc limit 1", (prod_id, node, slot)).fetchone()


def read_bytes(store, ws, sha) -> bytes:
    with store.open(ws, sha) as f:
        return f.read()


def read_json(store, ws, row):
    return json.loads(read_bytes(store, ws, row["sha256"])) if row else None


def to_temp(store, ws, sha, suffix) -> str:
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    with store.open(ws, sha) as f:
        shutil.copyfileobj(f, tmp)
    tmp.close()
    return tmp.name


def plan(conn, store, ws, prod_id) -> dict | None:
    return read_json(store, ws, artefact(conn, prod_id, "timeline", "plan"))


def script(conn, store, ws, prod_id) -> str:
    r = artefact(conn, prod_id, "input", "script")
    return read_bytes(store, ws, r["sha256"]).decode() if r else ""


def research(conn, store, ws, prod_id) -> dict | None:
    return read_json(store, ws, artefact(conn, prod_id, "input", "research"))


def captions(conn, store, ws, prod_id) -> str | None:
    r = artefact(conn, prod_id, "captions", "captions")
    return read_bytes(store, ws, r["sha256"]).decode() if r else None


def idea_for(conn, prod_id):
    """The planning idea this video came from, if any (any render of the video may be linked)."""
    ids = [r["id"] for r in lineage(conn, prod_id)]
    return conn.execute("select * from idea where production_id = any(%s) order by updated_at desc limit 1", (ids,)).fetchone()
