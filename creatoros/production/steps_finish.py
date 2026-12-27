"""The finishing edit as registered steps. The work is in finish.py.

finish.plan, finish.part and finish.join are what new videos use: the picture is painted in stretches, and a stretch
nothing touched is taken from the earlier render. video.finish does it all in one step; videos made before 27 Dec 2026
name it, so it stays."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess

from . import finish
from .ctx import Ctx, Out
from .registry import STEPS, ConfigField, step
from .steps_common import frame_count


def _mux(pic, snd, cap, out):
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", pic, "-i", snd]
    maps = ["-map", "0:v", "-map", "1:a"]
    if cap is not None and os.path.getsize(cap.path) > 0:
        cmd += ["-i", cap.path]
        maps += ["-map", "2:s", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]
    r = subprocess.run(cmd + maps + ["-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", out], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("the finished video could not be written: " + r.stderr[-300:])


@step("video.finish", name="Finish the edit",
      description="Turns the joined cut into the finished look: word-by-word captions, clips framed or full screen, "
                  "moving transitions, a board between chapters, name tags and stamps, movement sounds and a quiet "
                  "original music bed. Every beat keeps its place, so sound and picture stay in step. Switched off, "
                  "it passes the cut through unchanged.",
      inputs={"video": "video_render", "plan": "render_plan", "beats": "beats", "timing": "narration_timing", "captions": "captions?"},
      outputs={"video": "video_render"},
      config={"on": ConfigField(bool, True, description="off passes the cut through unchanged"),
              "accent": ConfigField(str, "#D62D28", description="the channel's colour: highlight, tags, string"),
              "second": ConfigField(str, "#285FAC", description="the colour of the other side in banners"),
              "paper": ConfigField(str, "#F4F0E8", description="frame border and board tiles"),
              "theme": ConfigField(str, "casefile", choices=("casefile", "retro"), description="the background framed clips lie on, and the lettering"),
              "ground": ConfigField(str, "", description="background colour of the retro theme"),
              "highlight": ConfigField(str, "", description="behind the spoken word; blank uses the accent"),
              "edge": ConfigField(str, "", description="the border of a framed clip; blank uses the paper colour"),
              "counter": ConfigField(str, "", description="running counts across the top, as name:WORDS:#colour with | between"),
              "board": ConfigField(bool, True, description="title cards become a board of chapter pictures"),
              "music": ConfigField(bool, True, description="the quiet original bed under the whole video"),
              "music_db": ConfigField(float, -24.5), "moves": ConfigField(bool, True, description="sounds for transitions and labels")},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=300.0, retry={"max_attempts": 2}, validation=("output_valid",),
      code_files=("finish.py",))
def s_finish(ctx: Ctx):
    v, cfg = ctx.inputs["video"], ctx.config
    out = ctx.out("video.mp4")
    if not cfg["on"]:
        shutil.copyfile(v.path, out)
        return {"video": Out(path=out, meta={**v.meta, "finished": False})}
    plan = ctx.inputs["plan"].json()
    lay = finish.layout(plan, ctx.inputs["beats"].json()["beats"], ctx.inputs["timing"].json()["lines"], {"board": cfg["board"], "counter": cfg["counter"]})
    pic, snd = ctx.out("picture.mp4"), ctx.out("sound.wav")
    finish.paint(v.path, lay, {k: cfg[k] for k in ("accent", "second", "paper", "theme", "ground", "highlight", "edge")}, ctx.work, pic)
    finish.sound(v.path, lay, ctx.work, snd, music=cfg["music"], music_db=cfg["music_db"], moves=cfg["moves"])
    _mux(pic, snd, ctx.inputs.get("captions"), out)
    n = frame_count(out)
    if n != plan["frames"]:
        raise RuntimeError(f"the finished video has {n} frames, planned {plan['frames']}")
    return {"video": Out(path=out, meta={**v.meta, "frames": n, "finished": True, "finish": finish.report(lay)})}


@step("finish.plan", name="Plan the finishing edit",
      description="Decides captions, framing, transitions and labels once, and splits the video into stretches of about 12 "
                  "seconds. Each stretch gets a key made of everything visible in it, so a repair paints only what it changed.",
      inputs={"video": "video_render", "plan": "render_plan", "beats": "beats", "timing": "narration_timing"},
      outputs={"parts": "finish_plan"},
      config={k: v for k, v in STEPS["video.finish"].config.items() if k not in ("music", "music_db", "moves")},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=60.0, retry={"max_attempts": 2}, code_files=("finish.py",))
def s_plan(ctx: Ctx):
    cfg, v = ctx.config, ctx.inputs["video"]
    if not cfg["on"]:
        return {"parts": Out(json={"on": False, "parts": [], "layout": {}, "look": {}})}
    lay = finish.layout(ctx.inputs["plan"].json(), ctx.inputs["beats"].json()["beats"], ctx.inputs["timing"].json()["lines"],
                        {"board": cfg["board"], "counter": cfg["counter"]})
    look = {k: cfg[k] for k in ("accent", "second", "paper", "theme", "ground", "highlight", "edge")}
    parts = finish.split(v.path, lay, look)
    return {"parts": Out(json={"on": True, "parts": [{**p, "sha": v.sha} for p in parts], "layout": lay, "look": look}, meta={"stretches": len(parts)})}


@step("finish.part", name="Paint one stretch",
      description="Paints one stretch of the finished picture. At most two painters run at once on a machine.",
      inputs={"plan": "finish_plan"}, outputs={"video": "segment_render"},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=30.0, retry={"max_attempts": 2},
      fan_out="parts", item_fields=("key",), code_files=("finish.py",))
def s_part(ctx: Ctx):
    p, d, out = ctx.item, ctx.inputs["plan"].json(), ctx.out("part.mp4")
    got = finish.paint_stretch(ctx.file(p["sha"]), d["layout"], d["look"], p["a"], p["b"], ctx.work, out)
    return {"video": Out(path=out, meta={**got, "item": p["id"], "key": p["key"]})}


@step("finish.join", name="Join the finished video",
      description="Joins the painted stretches without encoding them again, checks frame by frame that each one is in the "
                  "result unchanged, and adds the voice, movement sounds, quiet original music and captions.",
      inputs={"video": "video_render", "plan": "finish_plan", "parts": "segment_render[]", "captions": "captions?"},
      outputs={"video": "video_render"},
      config={"music": ConfigField(bool, True, description="the quiet original bed under the whole video"),
              "music_db": ConfigField(float, -24.5), "moves": ConfigField(bool, True, description="sounds for transitions and labels")},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=90.0, retry={"max_attempts": 2}, validation=("output_valid",), code_files=("finish.py",))
def s_join(ctx: Ctx):
    v, d, cfg, out = ctx.inputs["video"], ctx.inputs["plan"].json(), ctx.config, ctx.out("video.mp4")
    if not d["on"]:
        shutil.copyfile(v.path, out)
        return {"video": Out(path=out, meta={**v.meta, "finished": False})}
    by, lay = {x.meta["item"]: x for x in ctx.inputs["parts"]}, d["layout"]
    parts = []
    for p in d["parts"]:
        x = by.get(p["id"])
        if x is None or x.meta.get("key") != p["key"]:
            raise RuntimeError(f"stretch {p['id']} has no picture, or one painted for something else")
        parts.append({**{k: x.meta[k] for k in ("a", "b", "picture")}, "path": x.path})
    pic, snd = ctx.out("picture.mp4"), ctx.out("sound.wav")
    finish.join([p["path"] for p in parts], [p["b"] - p["a"] for p in parts], lay["fps"], ctx.work, pic)
    finish.sound(v.path, lay, ctx.work, snd, music=cfg["music"], music_db=cfg["music_db"], moves=cfg["moves"])
    _mux(pic, snd, ctx.inputs.get("captions"), out)
    finish.prove(out, parts)
    with open(snd, "rb") as f:
        sound = hashlib.sha256(f.read()).hexdigest()
    return {"video": Out(path=out, meta={**v.meta, "frames": lay["frames"], "finished": True, "finish": finish.report(lay),
                                         "stretches": [[p["a"], p["b"], p["picture"]] for p in parts], "sound": sound})}
