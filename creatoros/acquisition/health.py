"""Keeping an eye on sourcing: the loop that runs it, the figures behind it, and the separate PC fetcher's own report.

The clip fetcher is another program. CreatorOS only reads the status file it writes; it sends it nothing.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import time

from psycopg.types.json import Jsonb

from .. import db, notifications
from . import runs, sources


def loop(dsn, store, every: float = 10.0):
    from ..jobs import _workspaces
    while True:
        try:
            with db.connect(dsn) as conn:
                for ws in _workspaces(dsn):
                    with db.tenant(conn, ws):
                        read_downloader(conn)
                    runs.tick(conn, store, ws)
        except Exception as e:  # noqa: BLE001 - one bad pass must not stop sourcing
            print(f"sourcing tick failed: {type(e).__name__}: {e}", flush=True)
        time.sleep(every)


def read_downloader(conn, folder: str | None = None) -> bool:
    """Record the fetcher's newest status report, if it wrote one."""
    f = pathlib.Path(folder or os.environ.get("CREATOROS_DOWNLOADER_HEALTH", "/downloader-health")) / "health.json"
    try:
        r = json.loads(f.read_text(encoding="utf-8-sig"))
        at = dt.datetime.fromisoformat(r["at"].replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
    if not isinstance(r.get("tool"), dict):
        return False
    last = conn.execute("select report from downloader_health order by reported_at desc limit 1").fetchone()
    keep = lambda x: {k: v for k, v in x.items() if k not in ("at", "doing")}  # noqa: E731
    recent = conn.execute("select 1 from downloader_health where reported_at > %s - interval '1 hour'", (at,)).fetchone()
    if last and recent and keep(last["report"]) == keep(r):
        return False                               # nothing changed: one row an hour is enough
    new = conn.execute("insert into downloader_health (workspace_id, reported_at, report, author_kind, author_ref) values (app_workspace(), %s, %s, 'step',"
                       " 'clip-fetcher') on conflict do nothing returning id", (at, Jsonb(r))).fetchone()
    if new and r.get("breaker") == "open":
        notifications.emit(conn, kind="system.warning", severity="info", title="The clip fetcher is paused: YouTube keeps refusing it",
                           body="Nothing is needed from you. CreatorOS does not depend on it; sourcing uses permitted sources and original visuals.",
                           dedupe_key=f"clip-fetcher:{r.get('paused_until')}", author=runs.ACTOR)
    return new is not None


def _rate(a, b):
    return None if not b else round(100 * a / b)


def figures(conn, days: int = 30) -> dict:
    one = lambda q, *a: conn.execute(q, a).fetchone()  # noqa: E731
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    req = {r["outcome"]: r["n"] for r in conn.execute("select outcome, count(*) as n from source_request where created_at > %s group by 1", (since,))}
    q = {r["status"]: r["n"] for r in conn.execute("select status, count(*) as n from footage_requirement where created_at > %s group by 1", (since,))}
    ev = {r["to_status"]: r["n"] for r in conn.execute("select to_status, count(*) as n from requirement_event where created_at > %s group by 1", (since,))}
    c = one("select count(*) as n, count(*) filter (where source <> 'library') as outside, count(*) filter (where source <> 'library' and not (rights->>'allowed')::boolean)"
            " as refused from footage_candidate where created_at > %s", since)
    rec = one("select count(*) as n, count(*) filter (where status = 'done') as ok from acquisition_run where recoveries > 0 and kind <> 'plan' and status in ('done', 'blocked')"
              " and created_at > %s", since)
    seg = one("select count(*) filter (where s.status = 'done') as made, count(*) filter (where s.status = 'reused') as kept from step_run s join production p on"
              " p.id = s.production_id join acquisition_run r on p.author_ref = 'acquisition' and (r.production_id = p.id or r.production_id = p.parent_id)"
              " where s.node_id = 'render' and p.parent_id is not null and s.created_at > %s", since)
    f = one("select coalesce(sum(bytes), 0)::bigint as bytes, count(*) filter (where status = 'done') as done, count(*) filter (where status = 'failed') as failed"
            " from footage_fetch where created_at > %s", since)
    settled = q.get("ready", 0) + q.get("alternative_generated", 0) + q.get("blocked", 0)
    return {"requests": sum(req.values()), "requests_failed": {k: v for k, v in req.items() if k != "ok"}, "requirements": q, "settled": settled,
            "footage_found_pct": _rate(q.get("ready", 0), settled), "fetch_ok": f["done"], "fetch_failed": f["failed"], "bytes": f["bytes"],
            "candidates": c["n"], "outside": c["outside"], "rights_refused": c["refused"], "rights_refused_pct": _rate(c["refused"], c["outside"]),
            "validation_failures": conn.execute("select count(*) as n from requirement_event where from_status = 'validating' and to_status = 'rejected' and created_at > %s",
                                                (since,)).fetchone()["n"], "rejected": ev.get("rejected", 0),
            "recoveries": rec["n"], "recovered": rec["ok"], "segments_made": seg["made"], "segments_kept": seg["kept"], "days": days}


def source_rows(conn) -> list[dict]:
    st = {r["source"]: r for r in conn.execute("select * from source_state")}
    out = []
    for s in sources.SOURCES.values():
        r = st.get(s.id)
        n = conn.execute("select count(*) as n, count(*) filter (where outcome = 'ok') as ok, max(created_at) as last from source_request where source = %s"
                         " and created_at > now() - interval '30 days'", (s.id,)).fetchone()
        ready = runs.source_ready(conn, s.id)
        out.append({"id": s.id, "label": s.label, "media": s.media, "state": "usable" if ready else "paused", "until": None if ready or not r else r["until"],
                    "reason": "" if ready or not r else r["reason"], "requests": n["n"], "ok": n["ok"], "last": n["last"]})
    return out


def downloader(conn) -> dict | None:
    r = conn.execute("select * from downloader_health order by reported_at desc limit 1").fetchone()
    return None if r is None else {**r["report"], "reported_at": r["reported_at"]}
