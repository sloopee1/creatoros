"""Capture and gameplay intake: footage the user recorded or is licensed to use.

Files come from the user's own disk or the PC upload path; there is no platform fetching here. Every file
is validated by decoding it, its format is measured (duration, size, frame rate, audio tracks), a preview
contact sheet is stored, and it enters the asset registry with its rights basis and evidence. A person
still verifies the rights before anything made from it can be production-ready. Named segments mark the
usable ranges; a script beat uses one with `N[capture_clip seg=<name>]`.
"""
from __future__ import annotations

import os
import subprocess
import tempfile

from psycopg.types.json import Jsonb

from .. import audit, policy, storage
from .steps_methods import probe

KINDS = ("gameplay", "screen_recording", "demonstration", "desktop_capture", "camera")
BASES = ("own_work", "licensed", "cc0", "cc_by", "public_domain")     # no 'unknown', no unverified commentary claim


class CaptureError(ValueError):
    pass


def _ask(conn, action, actor, **ctx):
    policy.enforce(conn, action=action, actor_kind=actor[0], actor_ref=actor[1], context=ctx)


def ingest(conn, store, ws, path: str, *, title: str, capture_kind: str, rights_basis: str, evidence: str,
           actor, creator: str = "", licence: str = "", attribution: str = "", channel_id=None) -> dict:
    _ask(conn, "capture.ingest", actor, channel_id=channel_id)
    if "://" in path:
        raise CaptureError("capture intake takes a file you hold, not a web address; CreatorOS does not fetch footage")
    if capture_kind not in KINDS:
        raise CaptureError(f"capture kind must be one of {list(KINDS)}")
    if rights_basis not in BASES:
        raise CaptureError(f"rights basis must be one of {list(BASES)}; footage without a known right to use it is refused")
    if not evidence or len(evidence.strip()) < 10:
        raise CaptureError("say what shows you may use this footage (who recorded it, the licence, or the permission)")
    if rights_basis == "cc_by" and not attribution:
        raise CaptureError("CC BY footage needs its attribution")
    if not os.path.isfile(path):
        raise CaptureError("no such file")
    meta = probe(path)
    if not meta.get("video_tracks"):
        raise CaptureError("the file has no video track")
    if meta["duration"] <= 0:
        raise CaptureError("the file has no measurable duration")
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "null", "-"], capture_output=True, text=True)
    if r.returncode != 0 or r.stderr.strip():
        raise CaptureError("the file does not decode cleanly: " + (r.stderr.strip()[-200:] or "ffmpeg failed"))
    # preview: a contact sheet of six frames across the file
    with tempfile.TemporaryDirectory() as tmp:
        sheet = os.path.join(tmp, "preview.png")
        step = max(meta["duration"] / 6, 0.04)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-vf",
                        f"fps=1/{step:.4f},scale=240:-2,tile=3x2", "-frames:v", "1", sheet], check=True, capture_output=True)
        prev_sha, _ = store.put_file(ws, sheet)
        storage.register(conn, store, ws, prev_sha, "image/png", actor=actor)
    sha, size = store.put_file(ws, path)
    storage.register(conn, store, ws, sha, "video/mp4", actor=actor)
    meta.update({"capture_kind": capture_kind, "preview_sha256": prev_sha, "bytes": size, "evidence": evidence.strip()})
    aid = conn.execute(
        "insert into asset (workspace_id, kind, title, sha256, source, source_ref, creator, rights_basis, licence,"
        " attribution, verification, meta, author_kind, author_ref) values (app_workspace(), 'video', %s, %s, 'user_capture',"
        " %s, %s, %s, %s, %s, 'unverified', %s, %s, %s) returning id",
        (title, sha, os.path.basename(path), creator, rights_basis, licence, attribution, Jsonb(meta), *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="capture.ingested", subject=str(aid),
                 detail={"kind": capture_kind, "duration": meta["duration"], "basis": rights_basis})
    return {"asset_id": aid, "sha256": sha, "meta": meta}


def add_segment(conn, asset_id, name: str, t_in: float, t_out: float, *, actor, note: str = "") -> dict:
    _ask(conn, "capture.segment", actor)
    a = conn.execute("select * from asset where id = %s", (asset_id,)).fetchone()
    if a is None or a["source"] != "user_capture":
        raise CaptureError("segments are marked on capture assets")
    dur = float(a["meta"].get("duration") or 0)
    if not 0 <= t_in < t_out <= dur + 1e-3:
        raise CaptureError(f"a segment must sit inside the file (0-{dur:.2f} s) and end after it starts")
    row = conn.execute("insert into capture_segment (workspace_id, asset_id, name, t_in, t_out, note, author_kind, author_ref)"
                       " values (app_workspace(), %s, %s, %s, %s, %s, %s, %s) returning *",
                       (asset_id, name, t_in, t_out, note, *actor)).fetchone()
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="capture.segment_marked", subject=str(asset_id),
                 detail={"name": name, "in": t_in, "out": t_out})
    return dict(row)


def segments(conn, asset_id) -> list[dict]:
    return [dict(r) for r in conn.execute("select * from capture_segment where asset_id = %s order by t_in", (asset_id,))]
