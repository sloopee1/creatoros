"""Phase 7 production methods as registered steps, renderers and treatments.

Every method here plugs into the universal engine the same way the Phase 3 methods do: a fan-out step
makes one media file per script beat (a `beat_media` artefact with its provenance and rights parents),
the universal timeline places it by treatment, and the universal segment renderer, cache, rights
registry, signal checks and cost ledger handle the rest. Nothing here is a separate engine.

- generated_video : a hero shot from a video-generation provider adapter (providers.py)
- capture_clip    : a cut from authorised capture footage, narration over it
- capture_bite    : a cut from capture footage with its own sound, as long as the cut
- rig2d_scene     : a rigged 2D scene (anim2d.py)
- scene3d         : a 3D scene (raster3d.py, or Blender when a worker has it)
"""
from __future__ import annotations

import json
import subprocess

from . import anim2d, raster3d
from .ctx import Ctx, Out
from .providers import VIDEO_PROVIDERS, ProviderUnavailable, provider_costs
from .registry import ConfigField, Treatment, renderer, step, treatment
from .render import _ff, _motion_scale, encode_args


# Which step makes the media each method's beats need. The pipeline validator uses this.
PRODUCERS = {"generated_video": "video.generate", "capture_clip": "capture.cut", "capture_bite": "capture.cut",
             "rig2d_scene": "rig2d.render", "scene3d": "scene3d.render"}

SCENE3D_RENDERERS = {
    "builtin_raster": {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware"},
    "blender": {"kind": "local_compute", "usd_per_run_estimate": "0", "basis": "own hardware (needs Blender on the worker)"},
}


def probe(path: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=index,codec_type,codec_name,width,height,r_frame_rate,channels,sample_rate:format=duration",
                        "-of", "json", path], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"not a readable media file: {r.stderr.strip()[-200:]}")
    j = json.loads(r.stdout)
    v = [s for s in j.get("streams", []) if s.get("codec_type") == "video"]
    a = [s for s in j.get("streams", []) if s.get("codec_type") == "audio"]
    out = {"duration": round(float(j.get("format", {}).get("duration", 0) or 0), 4), "audio_tracks": len(a),
           "audio": [{"codec": s.get("codec_name"), "channels": s.get("channels"), "sample_rate": s.get("sample_rate")} for s in a]}
    if v:
        num, _, den = (v[0].get("r_frame_rate") or "0/1").partition("/")
        out.update({"width": v[0].get("width"), "height": v[0].get("height"), "codec": v[0].get("codec_name"),
                    "fps": round(float(num) / float(den or 1), 3) if float(den or 1) else 0})
    out["video_tracks"] = len(v)
    return out


def _beat_seconds(ctx: Ctx, beat: dict, default: float, gap: float = 0.2) -> float:
    lines = ctx.inputs["timing"].json()["lines"] if ctx.inputs.get("timing") else {}
    if beat["id"] in lines:
        return float(lines[beat["id"]]["dur"]) + gap
    return float(beat.get("params", {}).get("seconds", default))


# -- generated video hero shots ---------------------------------------------------------------------

@step("video.generate", name="Generate a hero shot",
      description="Asks a video-generation provider adapter for one hero shot per generated_video beat and records "
                  "the request, the provider's answer and the clip's measured format. 'simulated_fixture' draws a "
                  "labelled stand-in locally; paid providers have no recorded price and are refused before any call.",
      inputs={"beats": "beats"}, outputs={"video": "beat_media", "request": "generation_request"},
      config={"provider": ConfigField(str, "simulated_fixture", choices=tuple(VIDEO_PROVIDERS)),
              "fps": ConfigField(int, 24), "width": ConfigField(int, 1280), "height": ConfigField(int, 720),
              "max_seconds": ConfigField(float, 10.0)},
      expected_runtime_s=3.0, cost={"by_config": "provider", "options": provider_costs()}, fan_out="beats",
      item_fields=("id", "text", "params"), validation=("media_format",), retry={"max_attempts": 2},
      code_files=("providers.py",))
def s_video_generate(ctx: Ctx):
    b = ctx.item
    p = b.get("params", {})
    prov = VIDEO_PROVIDERS[ctx.config["provider"]]
    secs = float(p.get("seconds", 4))
    if not 0.5 <= secs <= ctx.config["max_seconds"]:
        raise RuntimeError(f"beat {b['id']}: a hero shot must last 0.5-{ctx.config['max_seconds']} s, asked {secs}")
    w, h = ctx.config["width"], ctx.config["height"]
    req = {"provider": prov.id, "prompt": p.get("prompt") or b["text"], "seconds": secs, "width": w, "height": h,
           "fps": ctx.config["fps"], "aspect": f"{w}:{h}", "beat": b["id"]}
    out = ctx.out("hero.mp4")
    try:
        answer = prov.generate(req, out)
    except ProviderUnavailable as e:
        raise RuntimeError(str(e)) from None
    got = probe(out)
    problems = []
    if abs(got["duration"] - secs) > 1.5 / ctx.config["fps"] + 0.05:
        problems.append(f"lasts {got['duration']} s, asked {secs} s")
    if (got.get("width"), got.get("height")) != (w, h):
        problems.append(f"is {got.get('width')}x{got.get('height')}, asked {w}x{h}")
    if abs(got.get("fps", 0) - ctx.config["fps"]) > 0.01:
        problems.append(f"runs at {got.get('fps')} fps, asked {ctx.config['fps']}")
    if problems:
        raise RuntimeError(f"hero shot for {b['id']} " + "; ".join(problems))
    sim = bool(answer.get("simulated"))
    meta = {"item": b["id"], "provider": prov.id, "simulated": sim, "placeholder": sim, "prompt": req["prompt"],
            "duration": got["duration"], "width": got["width"], "height": got["height"], "fps": got["fps"],
            "aspect": req["aspect"], "rights": {"basis": "generated", "simulated": sim, "parents": []}}
    return {"video": Out(path=out, meta=meta),
            "request": Out(json={**req, "answer": answer, "measured": got}, meta={"item": b["id"], "simulated": sim})}


# -- capture intake ---------------------------------------------------------------------------------

@step("capture.cut", name="Cut a capture segment",
      description="Cuts the named segment of an authorised capture asset (gameplay, screen, camera) for one beat. "
                  "The cut keeps its parent asset as its rights source.",
      inputs={"beats": "beats", "manifest": "asset_manifest"}, outputs={"video": "beat_media"},
      config={"keep_audio": ConfigField(bool, True)},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=2.0, fan_out="beats", item_fields=("id", "params"),
      validation=("media_format",), retry={"max_attempts": 2})
def s_capture_cut(ctx: Ctx):
    b = ctx.item
    name = b.get("params", {}).get("seg")
    segs = {s["name"]: s for s in ctx.inputs["manifest"].json().get("segments", [])}
    seg = segs.get(name)
    if seg is None:
        raise RuntimeError(f"beat {b['id']}: capture segment '{name}' is not in this production's assets")
    src = ctx.file(seg["sha"])
    dur = float(seg["t_out"]) - float(seg["t_in"])
    out = ctx.out("cut.mp4")
    audio = ["-c:a", "aac", "-b:a", "160k"] if ctx.config["keep_audio"] and seg.get("audio_tracks") else ["-an"]
    _ff(["-ss", f"{float(seg['t_in']):.3f}", "-t", f"{dur:.3f}", "-i", src, "-map", "0:v:0"] +
        (["-map", "0:a:0"] if audio[0] != "-an" else []) +
        ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", *audio, out])
    got = probe(out)
    if abs(got["duration"] - dur) > 0.25:
        raise RuntimeError(f"cut of {name} lasts {got['duration']} s, segment is {dur:.3f} s")
    return {"video": Out(path=out, meta={"item": b["id"], "segment": name, "asset_key": seg["asset_key"],
                                         "source_range": [float(seg["t_in"]), float(seg["t_out"])],
                                         "duration": got["duration"], "has_audio": got["audio_tracks"] > 0,
                                         "rights": {"parents": [seg["sha"]]}})}


# -- rigged 2D ---------------------------------------------------------------------------------------

@step("rig2d.render", name="Render a rigged 2D scene",
      description="Renders one rig2d_scene beat from the scene set: rig poses, sequence, camera, props, background, "
                  "and lip sync from the line's word timings. Lasts as long as the line (or the scene's seconds).",
      inputs={"beats": "beats", "scenes": "scene_set", "timing": "narration_timing?", "manifest": "asset_manifest?"},
      outputs={"video": "beat_media"},
      config={"fps": ConfigField(int, 24), "width": ConfigField(int, 1280), "height": ConfigField(int, 720),
              "renderer": ConfigField(str, "builtin_rig2d", choices=("builtin_rig2d",))},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=4.0, fan_out="beats", item_fields=("id", "params"),
      validation=("media_format",), retry={"max_attempts": 2}, code_files=("anim2d.py",))
def s_rig2d(ctx: Ctx):
    b = ctx.item
    scenes = ctx.inputs["scenes"].json()
    name = b.get("params", {}).get("scene", "")
    try:
        sc = anim2d.check_scene(scenes, name)
    except anim2d.SceneError as e:
        raise RuntimeError(str(e)) from None
    secs = _beat_seconds(ctx, b, float(sc.get("seconds", 3)))
    lines = ctx.inputs["timing"].json()["lines"] if ctx.inputs.get("timing") else {}
    words = lines.get(b["id"], {}).get("words")
    parents, bg = [], None
    key = sc.get("background", {}).get("image")
    if key:
        assets = {a["key"]: a for a in (ctx.inputs["manifest"].json()["assets"] if ctx.inputs.get("manifest") else [])}
        if key not in assets:
            raise RuntimeError(f"scene '{name}': background image '{key}' is not in this production's assets")
        bg = ctx.file(assets[key]["sha"])
        parents.append(assets[key]["sha"])
    out = ctx.out("rig2d.mp4")
    info = anim2d.render(scenes, name, (ctx.config["width"], ctx.config["height"]), ctx.config["fps"], secs, out,
                         words=words, background_image=bg)
    return {"video": Out(path=out, meta={"item": b["id"], "scene": name, "renderer": ctx.config["renderer"], **info,
                                         "duration": info["seconds"], "rights": {"basis": "generated", "parents": parents}})}


# -- 3D scenes ---------------------------------------------------------------------------------------

@step("scene3d.render", name="Render a 3D scene",
      description="Renders one scene3d beat: meshes, materials, lights, camera and keyframed animation from the scene "
                  "set. 'builtin_raster' renders locally in numpy; 'blender' needs Blender on the worker.",
      inputs={"beats": "beats", "scenes": "scene_set", "timing": "narration_timing?"}, outputs={"video": "beat_media"},
      config={"fps": ConfigField(int, 24), "width": ConfigField(int, 1280), "height": ConfigField(int, 720),
              "renderer": ConfigField(str, "builtin_raster", choices=tuple(SCENE3D_RENDERERS))},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=8.0, fan_out="beats", item_fields=("id", "params"),
      cost={"by_config": "renderer", "options": SCENE3D_RENDERERS}, validation=("media_format",),
      retry={"max_attempts": 2}, code_files=("raster3d.py",))
def s_scene3d(ctx: Ctx):
    b = ctx.item
    scenes = ctx.inputs["scenes"].json()
    name = b.get("params", {}).get("scene", "")
    try:
        sc = raster3d.check_scene(scenes, name)
    except raster3d.SceneError as e:
        raise RuntimeError(str(e)) from None
    if ctx.config["renderer"] == "blender":
        import shutil
        if shutil.which("blender") is None:
            raise RuntimeError("Blender is not installed on this worker; use builtin_raster or a worker with Blender")
        raise RuntimeError("the Blender adapter is defined but not yet proven; no Blender worker has run it")
    secs = _beat_seconds(ctx, b, float(sc.get("seconds", 3)))
    out = ctx.out("scene3d.mp4")
    info = raster3d.render(scenes, name, (ctx.config["width"], ctx.config["height"]), ctx.config["fps"], secs, out)
    return {"video": Out(path=out, meta={"item": b["id"], "scene": name, **info, "duration": info["seconds"],
                                         "rights": {"basis": "generated", "parents": []}})}


# -- renderers and treatments ------------------------------------------------------------------------

@renderer("beat_clip")
def r_beat_clip(spec, media, out, work):
    """A beat's own media file, fitted to the frame; holds its last frame if the beat runs longer."""
    w, h = spec["size"]
    vf = f"fps={spec['fps']},{_motion_scale(spec, w, h)},tpad=stop=-1:stop_mode=clone,setsar=1,format=yuv420p"
    _ff(["-i", media["src"], "-vf", vf, *encode_args(spec), out])


@renderer("segment_trim")
def r_segment_trim(spec, media, out, work):
    """Part of an already-rendered segment (used when a desktop editor trimmed a clip)."""
    vf = (f"trim=start_frame={int(spec['params']['in_frames'])},setpts=PTS-STARTPTS,"
          f"tpad=stop=-1:stop_mode=clone,setsar=1,format=yuv420p")
    _ff(["-i", media["src"], "-vf", vf, *encode_args(spec), out])


for _t in [
    Treatment("generated_video", "Generated video hero shot under narration", ("beat_media",), "narration",
              ("none", "push"), ("cut",), "narration_over", "beat_clip", "asset_rights", ()),
    Treatment("capture_clip", "Capture footage (gameplay, screen, camera) under narration", ("beat_media",), "narration",
              ("none", "push"), ("cut",), "narration_over", "beat_clip", "asset_rights", ()),
    Treatment("capture_bite", "Capture footage with its own sound, as long as the cut", ("beat_media",), "media",
              ("none",), ("cut",), "source_audio", "beat_clip", "asset_rights", ()),
    Treatment("rig2d_scene", "Rigged 2D animated scene under narration", ("beat_media",), "narration",
              ("none",), ("cut",), "narration_over", "beat_clip", "asset_rights", ()),
    Treatment("scene3d", "3D rendered scene under narration", ("beat_media",), "narration",
              ("none",), ("cut",), "narration_over", "beat_clip", "asset_rights", ()),
]:
    treatment(_t)
