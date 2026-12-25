"""The finishing edit as a registered step. The work is in finish.py."""
from __future__ import annotations


import os
import shutil
import subprocess

from . import finish
from .ctx import Ctx, Out
from .registry import ConfigField, step
from .steps_common import frame_count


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
    finish.paint(v.path, lay, {k: cfg[k] for k in ("accent", "second", "paper", "theme", "ground", "highlight", "edge")}, ctx.work, pic, min(4, os.cpu_count() or 1))   # each needs about half a gigabyte
    finish.sound(v.path, lay, ctx.work, snd, music=cfg["music"], music_db=cfg["music_db"], moves=cfg["moves"])
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", pic, "-i", snd]
    maps = ["-map", "0:v", "-map", "1:a"]
    cap = ctx.inputs.get("captions")
    if cap is not None and os.path.getsize(cap.path) > 0:
        cmd += ["-i", cap.path]
        maps += ["-map", "2:s", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]
    r = subprocess.run(cmd + maps + ["-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", out], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("the finished video could not be written: " + r.stderr[-300:])
    n = frame_count(out)
    if n != plan["frames"]:
        raise RuntimeError(f"the finished video has {n} frames, planned {plan['frames']}")
    return {"video": Out(path=out, meta={**v.meta, "frames": n, "finished": True, "finish": finish.report(lay)})}



