"""Frame evidence: pull the actual picture at a time from a specific render, store it, and measure it.

A frame is evidence only for the render it came from: the row keeps the render's artefact id and file hash.
"""
from __future__ import annotations

import os
import subprocess
import tempfile

import numpy as np
from PIL import Image

from .. import audit, storage
from . import common as C


def extract(conn, store, ws, prod_id, at_seconds: float, *, span: float = 0.0, frames: int = 1,
            actor=("step", "review.frames")) -> str:
    p = C.production(conn, prod_id)
    C.ask(conn, "frames.extract", actor, channel_id=p["channel_id"], subject_id=str(prod_id))
    video = C.artefact(conn, prod_id, "assemble", "video")
    if video is None:
        raise C.ReviewError("this render has no finished video to take frames from")
    dur = float(video["meta"].get("frames", 0)) / float(p["params"].get("fps", 24) or 24)
    at = max(0.0, min(float(at_seconds), max(0.0, dur - 0.05)))
    n = max(1, min(int(frames), 16))
    src = C.to_temp(store, ws, video["sha256"], ".mp4")
    tmpd = tempfile.mkdtemp()
    pics = []
    try:
        times = [at + (span * k / (n - 1) if n > 1 else 0) for k in range(n)]
        for k, t in enumerate(times):
            out = os.path.join(tmpd, f"f{k}.png")
            subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{min(t, max(0, dur - 0.05)):.3f}", "-i", src, "-frames:v", "1",
                            "-vf", "scale=480:-2", out], check=True)
            pics.append(Image.open(out).convert("RGB"))
        strip = Image.new("RGB", (sum(i.width for i in pics), pics[0].height))
        x = 0
        for i in pics:
            strip.paste(i, (x, 0))
            x += i.width
        path = os.path.join(tmpd, "strip.png")
        strip.save(path)
        a = np.asarray(strip.convert("L"), dtype=np.float32)
        meas = {"mean_brightness": round(float(a.mean()), 1), "brightness_spread": round(float(a.std()), 1),
                "times": [round(t, 3) for t in times], "near_black": bool(a.mean() < 16 and a.std() < 8)}
        sha, _ = store.put_file(ws, path)
        storage.register(conn, store, ws, sha, content_type="image/png", actor=actor)
    finally:
        os.unlink(src)
        for f in os.listdir(tmpd):
            os.unlink(os.path.join(tmpd, f))
        os.rmdir(tmpd)
    fid = conn.execute(
        "insert into frame_evidence (workspace_id, production_id, artefact_id, video_sha256, at_seconds, span_seconds, frames,"
        " sha256, measurements, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " returning id", (prod_id, video["id"], video["sha256"], round(at, 3), span, n, sha,
                          __import__("psycopg.types.json", fromlist=["Jsonb"]).Jsonb(meas), *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="review.frame_extracted", subject=str(prod_id),
                 detail={"frame": str(fid), "at": str(round(at, 3)), "render": video["sha256"][:16]})
    return str(fid)


def get(conn, frame_id):
    return conn.execute("select * from frame_evidence where id = %s", (frame_id,)).fetchone()
