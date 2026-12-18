"""Read-only import of existing channel data (Phase 1, work package 11).

Three sources, each read and never written to:
  * the channel control room, from a snapshot of its database (one JSON object per line);
  * the research vault, from a folder of markdown files;
  * public YouTube data, from a snapshot written by tools/youtube_fetch.py, which reads with an
    API key only (no OAuth, no write scopes). The control plane never holds that key.

Every row keeps its source and the source's own identifier. Importing the same source again
changes nothing; a changed record is updated in place and the change is logged. Records that
cannot be imported are logged as failures and the rest carry on.

YouTube API data is kept no longer than 30 days without being refreshed (YouTube API
Developer Policies); purge_stale_youtube() enforces that.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import uuid

import psycopg
from psycopg.types.json import Jsonb

from . import audit
from .db import tenant

YOUTUBE_RETENTION_DAYS = 30
CHANNEL_STATUS = {"live": "active", "not-created": "planned", "paused": "paused", "retired": "retired"}


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


class _Run:
    def __init__(self, conn, workspace_id, source, source_ref, snapshot_sha, actor):
        self.conn, self.ws, self.actor = conn, workspace_id, actor
        self.counts = {"inserted": 0, "updated": 0, "unchanged": 0, "failed": 0}
        with tenant(conn, workspace_id):
            self.id = conn.execute(
                "insert into import_run (workspace_id, source, source_ref, snapshot_sha256, author_kind, author_ref)"
                " values (app_workspace(), %s, %s, %s, 'person', %s) returning id",
                (source, source_ref, snapshot_sha, actor)).fetchone()["id"]
        self.source = source

    def fail(self, kind, key, reason, raw=None):
        self.counts["failed"] += 1
        self.conn.execute(
            "insert into import_failure (workspace_id, import_run_id, kind, source_key, reason, raw, author_kind,"
            " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'step', 'importer')",
            (self.id, kind, key, reason, Jsonb(raw) if raw is not None else None))

    def changed(self, kind, key, change, old, new):
        self.counts[change] += 1
        self.conn.execute(
            "insert into import_change (workspace_id, import_run_id, kind, source_key, change, old_hash, new_hash,"
            " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, 'step', 'importer')",
            (self.id, kind, key, change, old, new))

    def finish(self, error=None):
        status = "failed" if error else ("partial" if self.counts["failed"] else "done")
        self.conn.execute("update import_run set status = %s, counts = %s, error = %s, finished_at = now() where id = %s",
                          (status, Jsonb(self.counts), error, self.id))
        audit.append(self.conn, actor_kind="person", actor_ref=self.actor, action="import.finish",
                     subject=str(self.id), detail={"source": self.source, "status": status, **self.counts})
        return {"run_id": self.id, "status": status, **self.counts}


def _guarded(run, kind, key, fn):
    """One record in its own savepoint: a bad record is logged and does not stop the rest."""
    try:
        with run.conn.transaction():
            fn()
    except (ValueError, KeyError, TypeError, psycopg.DataError, psycopg.IntegrityError) as e:
        run.fail(kind, key, f"{type(e).__name__}: {e}")


def _run_import(conn, workspace_id, source, source_ref, snapshot_sha, actor, body):
    run = _Run(conn, workspace_id, source, source_ref, snapshot_sha, actor)
    try:
        with tenant(conn, workspace_id):
            body(run)
            return run.finish()
    except Exception as e:  # anything unexpected: the run is recorded as failed, nothing half-written stays
        with tenant(conn, workspace_id):
            run.counts = {k: 0 for k in run.counts}
            run.finish(error=f"{type(e).__name__}: {e}")
        raise


# -- shared upserts -------------------------------------------------------------------

def _upsert_video(run, *, channel_id, key, title, status, youtube_video_id, data, source=None):
    source = source or run.source
    h = _hash(data)
    old = run.conn.execute("select id, content_hash from video where source = %s and source_key = %s",
                           (source, key)).fetchone()
    if old and old["content_hash"] == h:
        run.conn.execute("update video set fetched_at = now(), last_import_run = %s where id = %s", (run.id, old["id"]))
        run.counts["unchanged"] += 1
        return
    if old:
        run.conn.execute("update video set channel_id = %s, title = %s, status = %s, youtube_video_id = %s, data = %s,"
                         " content_hash = %s, fetched_at = now(), last_import_run = %s where id = %s",
                         (channel_id, title, status, youtube_video_id, Jsonb(data), h, run.id, old["id"]))
        run.changed("video", key, "updated", old["content_hash"], h)
    else:
        run.conn.execute("insert into video (workspace_id, channel_id, title, status, youtube_video_id, source, source_key,"
                         " data, content_hash, last_import_run, author_kind, author_ref) values (app_workspace(), %s, %s,"
                         " %s, %s, %s, %s, %s, %s, %s, 'step', 'importer')",
                         (channel_id, title, status, youtube_video_id, source, key, Jsonb(data), h, run.id))
        run.changed("video", key, "inserted", None, h)


def _upsert_record(run, *, kind, key, title, data, channel_id=None):
    h = _hash(data)
    old = run.conn.execute("select id, content_hash from imported_record where source = %s and kind = %s"
                           " and source_key = %s", (run.source, kind, key)).fetchone()
    if old and old["content_hash"] == h:
        run.conn.execute("update imported_record set fetched_at = now(), last_import_run = %s where id = %s",
                         (run.id, old["id"]))
        run.counts["unchanged"] += 1
        return
    if old:
        run.conn.execute("update imported_record set title = %s, data = %s, content_hash = %s, channel_id = %s,"
                         " fetched_at = now(), last_import_run = %s where id = %s",
                         (title, Jsonb(data), h, channel_id, run.id, old["id"]))
        run.changed(kind, key, "updated", old["content_hash"], h)
    else:
        run.conn.execute("insert into imported_record (workspace_id, kind, channel_id, title, source, source_key, data,"
                         " content_hash, last_import_run, author_kind, author_ref) values (app_workspace(), %s, %s, %s,"
                         " %s, %s, %s, %s, %s, 'step', 'importer')",
                         (kind, channel_id, title, run.source, key, Jsonb(data), h, run.id))
        run.changed(kind, key, "inserted", None, h)


# -- the control room -----------------------------------------------------------------

def read_snapshot(path) -> tuple[list[dict], str]:
    raw = pathlib.Path(path).read_bytes()
    docs = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    return docs, hashlib.sha256(raw).hexdigest()


def import_control_room(conn, workspace_id, snapshot_path, *, actor: str) -> dict:
    docs, sha = read_snapshot(snapshot_path)
    by_col: dict[str, list[dict]] = {}
    for d in docs:
        by_col.setdefault(d.get("collection", "?"), []).append(d)

    def body(run):
        chan: dict[str, uuid.UUID] = {}
        for d in sorted(by_col.get("channels", []), key=lambda d: d["data"].get("order", 99)):
            key = d.get("id")

            def one(d=d, key=key):
                data = d["data"]
                name = (data.get("name") or "").strip()
                if not key or not name:
                    raise ValueError("channel has no id or name")
                status = CHANNEL_STATUS.get(data.get("status"), "planned")
                profile = {k: v for k, v in data.items() if k not in ("name", "status", "id")}
                h = _hash(data)
                row = run.conn.execute("select id, profile->>'_hash' as h from channel where source = 'control_room'"
                                       " and source_key = %s", (key,)).fetchone()
                if row is None:  # adopt a channel created by hand under the same name, rather than duplicate it
                    row = run.conn.execute("select id, null as h from channel where name = %s and source is null",
                                           (name,)).fetchone()
                profile["_hash"] = h
                if row is None:
                    cid = run.conn.execute(
                        "insert into channel (workspace_id, name, status, profile, source, source_key, author_kind,"
                        " author_ref) values (app_workspace(), %s, %s, %s, 'control_room', %s, 'step', 'importer')"
                        " returning id", (name, status, Jsonb(profile), key)).fetchone()["id"]
                    run.changed("channel", key, "inserted", None, h)
                elif row["h"] == h:
                    cid = row["id"]
                    run.counts["unchanged"] += 1
                else:
                    cid = row["id"]
                    run.conn.execute("update channel set name = %s, status = %s, profile = %s, source = 'control_room',"
                                     " source_key = %s where id = %s", (name, status, Jsonb(profile), key, cid))
                    run.changed("channel", key, "updated", row["h"], h)
                chan[key] = cid
            _guarded(run, "channel", key, one)

        for d in by_col.get("episodes", []):
            key = d.get("id")

            def one(d=d, key=key):
                data = d["data"]
                if not key:
                    raise ValueError("video card has no id")
                if data.get("ch") not in chan:
                    raise KeyError(f"video card names unknown channel {data.get('ch')!r}")
                title = (data.get("title") or "").strip()
                if not title:
                    raise ValueError("video card has no title")
                _upsert_video(run, channel_id=chan[data["ch"]], key=key, title=title,
                              status=str(data.get("status") or "unknown"), youtube_video_id=data.get("ytId"), data=data)
            _guarded(run, "video", key, one)

        for col, kind in (("runs", "run"), ("meta", "setting")):
            for d in by_col.get(col, []):
                key = d.get("id")

                def one(d=d, key=key, kind=kind):
                    data = d["data"]
                    if not key:
                        raise ValueError(f"{kind} has no id")
                    ch = data.get("ch")
                    if ch is not None and ch not in chan:
                        raise KeyError(f"{kind} names unknown channel {ch!r}")
                    _upsert_record(run, kind=kind, key=key, title=str(data.get("topic") or key), data=data,
                                   channel_id=chan.get(ch))
                _guarded(run, kind, key, one)

        for col, items in by_col.items():
            if col not in ("channels", "episodes", "runs", "meta"):
                for d in items:
                    run.fail(col, d.get("id"), f"collection {col!r} has no importer yet", d.get("data"))

    return _run_import(conn, workspace_id, "control_room", str(snapshot_path), sha, actor, body)


# -- the research vault ---------------------------------------------------------------

def import_vault(conn, workspace_id, folder, *, actor: str) -> dict:
    folder = pathlib.Path(folder)
    files = sorted(folder.rglob("*.md"))
    sha = hashlib.sha256("".join(f"{p.relative_to(folder)}:{hashlib.sha256(p.read_bytes()).hexdigest()}\n"
                                 for p in files).encode()).hexdigest()

    def body(run):
        for p in files:
            key = str(p.relative_to(folder)).replace("\\", "/")

            def one(p=p, key=key):
                text = p.read_bytes().decode("utf-8")  # a file that is not UTF-8 is logged as a failure
                if not text.strip():
                    raise ValueError("empty file")
                title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), p.stem)
                _upsert_record(run, kind="finding", key=key, title=title, data={"path": key, "text": text})
            try:
                _guarded(run, "finding", key, one)
            except UnicodeDecodeError as e:
                run.fail("finding", key, f"not UTF-8 text: {e}")

    return _run_import(conn, workspace_id, "vault", str(folder), sha, actor, body)


# -- public YouTube data ----------------------------------------------------------------

def import_youtube(conn, workspace_id, snapshot_path, *, actor: str) -> dict:
    raw = pathlib.Path(snapshot_path).read_bytes()
    snap = json.loads(raw)
    sha = hashlib.sha256(raw).hexdigest()

    def body(run):
        ch = snap.get("channel") or {}
        yt_id = ch.get("id")
        row = run.conn.execute("select id from channel where youtube_channel_id = %s", (yt_id,)).fetchone() if yt_id else None
        if row is None:
            run.fail("channel", yt_id, "no CreatorOS channel carries this YouTube channel id; link it first", ch)
            return
        cid = row["id"]
        _upsert_record(run, kind="youtube_channel", key=yt_id, title=ch.get("snippet", {}).get("title", yt_id),
                       data={**ch, "_fetched_at": snap.get("fetched_at")}, channel_id=cid)
        for v in snap.get("videos", []):
            key = v.get("id")

            def one(v=v, key=key):
                title = (v.get("snippet") or {}).get("title")
                if not key or not title:
                    raise ValueError("video has no id or title")
                _upsert_video(run, channel_id=cid, key=key, title=title, status="published", youtube_video_id=key,
                              data={**v, "_fetched_at": snap.get("fetched_at"), "_source": "YouTube Data API v3"})
            _guarded(run, "video", key, one)

    return _run_import(conn, workspace_id, "youtube_api", str(snapshot_path), sha, actor, body)


def purge_stale_youtube(conn, *, days: int = YOUTUBE_RETENTION_DAYS) -> int:
    """Delete YouTube API data not refreshed within `days`. Runs inside db.tenant()."""
    run_id = conn.execute(
        "insert into import_run (workspace_id, source, source_ref, author_kind, author_ref) values"
        " (app_workspace(), 'youtube_api', 'retention purge', 'step', 'importer') returning id").fetchone()["id"]
    gone = conn.execute("delete from video where source = 'youtube_api' and fetched_at < now() - make_interval(days => %s)"
                        " returning source_key, content_hash", (days,)).fetchall()
    gone += conn.execute("delete from imported_record where source = 'youtube_api' and fetched_at < now() -"
                         " make_interval(days => %s) returning source_key, content_hash", (days,)).fetchall()
    for g in gone:
        conn.execute("insert into import_change (workspace_id, import_run_id, kind, source_key, change, old_hash,"
                     " author_kind, author_ref) values (app_workspace(), %s, 'youtube', %s, 'purged', %s, 'step',"
                     " 'importer')", (run_id, g["source_key"], g["content_hash"]))
    conn.execute("update import_run set status = 'done', counts = %s, finished_at = now() where id = %s",
                 (Jsonb({"purged": len(gone)}), run_id))
    return len(gone)


def link_youtube_channel(conn, *, channel_id, youtube_channel_id: str, actor: str) -> None:
    """Record which YouTube channel a CreatorOS channel is. Runs inside db.tenant()."""
    if not youtube_channel_id.startswith("UC") or len(youtube_channel_id) != 24:
        raise ValueError("a YouTube channel id starts with UC and is 24 characters long")
    conn.execute("update channel set youtube_channel_id = %s where id = %s", (youtube_channel_id, channel_id))
    audit.append(conn, actor_kind="person", actor_ref=actor, action="channel.link_youtube", subject=str(channel_id),
                 detail={"youtube_channel_id": youtube_channel_id})
