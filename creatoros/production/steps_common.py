"""Steps every pipeline can use: script, narration, timeline, segment render, mix, captions, assembly, checks."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess

import numpy as np

from . import checks, timeline, voice
from .ctx import Ctx, Out
from .registry import TREATMENTS, ConfigField, RENDERERS, step

SR = 48000
# Even out speech peaks first: without it the true-peak ceiling stops loudness normalisation short of -14 LUFS.
COMP = "acompressor=threshold=0.08:ratio=4:attack=5:release=150"

# -- script ----------------------------------------------------------------------------------

LINE = re.compile(r"^([NBC])(?:\[(.*?)\])?:\s*(.*)$")


def parse_script(text: str, default_narration: str) -> dict:
    meta, beats, errors = {}, [], []
    for no, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("TITLE:"):
            meta["title"] = s[6:].strip()
            continue
        m = LINE.match(s)
        if not m:
            errors.append(f"line {no}: not a beat (expected N:, B: or C:)")
            continue
        kind, opts, body = m.groups()
        toks = shlex.split(opts or "")
        tr = {"N": default_narration, "B": "bite", "C": "title_card"}[kind]
        params = {}
        for tok in toks:
            if "=" in tok:
                k, v = tok.split("=", 1)
                params[k] = v
            else:
                tr = tok
        if tr not in TREATMENTS:
            errors.append(f"line {no}: unknown treatment '{tr}'")
            continue
        sources = [x for x in params.pop("src", "").split(",") if x] if kind == "N" else []
        if "data" in params:
            params["data"] = [[a, float(b)] for a, b in (p.split(":") for p in params["data"].split(","))]
        if "seconds" in params:
            params["seconds"] = float(params["seconds"])
        if kind == "C":
            params.setdefault("text", body)
        beats.append({"id": params.pop("id", None) or f"b{len(beats) + 1:02d}", "kind": kind, "text": body,
                      "treatment": tr, "params": params, "sources": sources, "line": no})
    if errors:
        raise ValueError("; ".join(errors))
    if len({b["id"] for b in beats}) != len(beats):
        raise ValueError("two beats share an id")
    narration = [{"id": b["id"], "text": b["text"]} for b in beats if TREATMENTS[b["treatment"]].timing == "narration"]
    return {"meta": meta, "beats": beats, "narration_items": narration}


@step("script.parse", name="Split the script into beats",
      description="Reads the beat syntax (N:, B:, C: lines with a treatment in brackets) into typed beats.",
      inputs={"script": "script"}, outputs={"beats": "beats"},
      config={"default_narration": ConfigField(str, "footage", description="treatment for N: lines without one")},
      expected_runtime_s=0.2, validation=("json_keys",), retry={"max_attempts": 1})
def s_parse(ctx: Ctx):
    return {"beats": Out(json=parse_script(ctx.inputs["script"].text(), ctx.config["default_narration"]))}


# -- narration -------------------------------------------------------------------------------

@step("narration.line", name="Voice one line",
      description="Synthesises one narration line with the configured voice provider. Runs once per line, so a "
                  "changed line is the only one voiced again.",
      inputs={"beats": "beats"}, outputs={"audio": "narration"},
      config={"provider": ConfigField(str, "placeholder_espeak", choices=tuple(voice.PROVIDERS)),
              "voice": ConfigField(str, "en-us+m3"), "wpm": ConfigField(int, 165)},
      expected_runtime_s=1.0, cost={"by_config": "provider", "options": {k: v["cost"] for k, v in voice.PROVIDERS.items()}},
      validation=("audio_nonempty",), fan_out="narration_items", item_fields=("text",))
def s_voice(ctx: Ctx):
    out = ctx.out("line.wav")
    info = voice.synthesize(ctx.config["provider"], ctx.item["text"], ctx.config["voice"], out, ctx.config["wpm"])
    dur = _wav_seconds(out)
    if dur < 0.2:
        raise RuntimeError("voice produced no usable audio")
    return {"audio": Out(path=out, meta={"item": ctx.item["id"], "seconds": round(dur, 4), **info})}


def _wav_seconds(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


@step("narration.collect", name="Line timings",
      description="Gathers the voiced lines into one timing table. Word times are estimated from letter counts "
                  "unless the provider returns real alignment.",
      inputs={"beats": "beats", "lines": "narration[]"}, outputs={"timing": "narration_timing"},
      expected_runtime_s=0.2, retry={"max_attempts": 1})
def s_collect(ctx: Ctx):
    by = {x.meta["item"]: x for x in ctx.inputs["lines"]}
    out = {}
    for it in ctx.inputs["beats"].json()["narration_items"]:
        x = by.get(it["id"])
        if x is None:
            raise RuntimeError(f"no voiced audio for line {it['id']}")
        dur = float(x.meta["seconds"])
        words = it["text"].split()
        total = sum(len(w) + 1 for w in words) or 1
        t, wt = 0.08, []
        speak = max(0.1, dur - 0.16)
        for w in words:
            d = speak * (len(w) + 1) / total
            wt.append([w, round(t, 3), round(t + d, 3)])
            t += d
        real = x.meta.get("word_times")
        if real:                                  # the provider returned real alignment: use it
            wt = [[w, float(a), float(b)] for w, a, b in real]
        out[it["id"]] = {"dur": round(dur, 4), "sha": x.sha, "words": wt, "word_times": "provider" if real else "estimated",
                         "placeholder": bool(x.meta.get("placeholder"))}
    return {"timing": Out(json={"lines": out})}


# -- timeline --------------------------------------------------------------------------------

@step("timeline.build", name="Build the timeline",
      description="Turns beats, line timings and chosen media into an OpenTimelineIO timeline and a render plan "
                  "of independent segments. Universal: every treatment comes from the registry.",
      inputs={"beats": "beats", "timing": "narration_timing", "manifest": "asset_manifest",
              "picks": "footage_ref?", "visuals": "generated_visual[]?", "media": "beat_media[]?"},
      outputs={"timeline": "timeline", "plan": "render_plan"},
      config={"fps": ConfigField(int, 24), "width": ConfigField(int, 1280), "height": ConfigField(int, 720),
              "gap_after_narration": ConfigField(float, 0.2), "captions": ConfigField(bool, True)},
      expected_runtime_s=0.5, retry={"max_attempts": 1}, validation=("timeline_structure",))
def s_timeline(ctx: Ctx):
    b = ctx.inputs["beats"].json()
    picks = ctx.inputs["picks"].json()["picks"] if ctx.inputs.get("picks") else {}
    visuals = {x.meta["item"]: {"sha": x.sha, "asset": "generated:" + x.sha[:12]} for x in ctx.inputs.get("visuals") or []}
    cfg = {"fps": ctx.config["fps"], "size": [ctx.config["width"], ctx.config["height"]],
           "gap_after_narration": ctx.config["gap_after_narration"], "captions": ctx.config["captions"],
           "title": b["meta"].get("title", "CreatorOS production")}
    media = {x.meta["item"]: {"sha": x.sha, "meta": x.meta} for x in ctx.inputs.get("media") or []}
    otio_text, plan = timeline.build(b["beats"], ctx.inputs["timing"].json()["lines"] if ctx.inputs.get("timing") else {},
                                     picks, visuals, ctx.inputs["manifest"].json(), cfg, media)
    return {"timeline": Out(text=otio_text, meta={"format": "otio_json"}), "plan": Out(json=plan)}


# -- rendering -------------------------------------------------------------------------------

@step("segment.render", name="Render one segment",
      description="Renders one segment of the render plan, picture only, with exactly its planned frame count.",
      inputs={"plan": "render_plan"}, outputs={"video": "segment_render"},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=4.0, validation=("frame_count",),
      retry={"max_attempts": 3}, fan_out="segments",
      item_fields=("renderer", "frames", "fps", "size", "media", "params"))
def s_segment(ctx: Ctx):
    spec = ctx.item
    fn = RENDERERS.get(spec["renderer"])
    if fn is None:
        raise RuntimeError(f"renderer {spec['renderer']} is not registered")
    out = ctx.out("seg.mp4")
    fn(spec, {role: ctx.file(sha) for role, sha in spec["media"].items()}, out, ctx.work)
    n = frame_count(out)
    if n != spec["frames"]:
        raise RuntimeError(f"segment {spec['id']} has {n} frames, planned {spec['frames']}")
    return {"video": Out(path=out, meta={"item": spec["id"], "frames": n, "segment_key": spec["key"]})}


def frame_count(path) -> int:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    try:
        return int(r.stdout.strip())
    except ValueError:
        return -1


def _pcm(path, start=None, dur=None) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{start:.4f}"] if start is not None else []) + ["-i", path] + \
          (["-t", f"{dur:.4f}"] if dur else []) + ["-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.float32).copy()


def card_hit() -> np.ndarray:
    """The sound under a card: a low thump that rings out over 1.5 s. Made here from sine waves and seeded noise, so nobody else owns it."""
    t = np.arange(int(1.5 * SR)) / SR
    thump = np.sin(2 * np.pi * (52 * t + 38 * (1 - np.exp(-t * 18)) / 18)) * np.exp(-t * 3.2)
    air = np.convolve(np.random.default_rng(4).standard_normal(len(t)), np.ones(24) / 24, "same") * np.exp(-t * 9)
    tail = np.sin(2 * np.pi * 104 * t) * np.exp(-t * 2.6) * .25
    x = (thump + .35 * air + tail) * np.minimum(1, t / .004) * np.minimum(1, (1.5 - t) / .2)
    return (x / np.abs(x).max()).astype(np.float32)


@step("audio.mix", name="Mix the sound",
      description="Places narration lines and source sound on one track, matches source sound to the voice, "
                  "normalises to -14 LUFS with a -1 dB ceiling.",
      inputs={"plan": "render_plan"}, outputs={"mix": "audio_mix"},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=3.0, retry={"max_attempts": 2})
def s_mix(ctx: Ctx):
    plan = ctx.inputs["plan"].json()
    n = int(round(plan["duration"] * SR))
    vo, bi = np.zeros(n, np.float32), np.zeros(n, np.float32)

    def put(buf, sig, t):
        i = int(round(t * SR))
        j = min(n, i + len(sig))
        if 0 <= i < n:
            buf[i:j] += sig[: j - i]
    for a in plan["audio"]:
        if a["kind"] == "vo":
            put(vo, _pcm(ctx.file(a["sha"])), a["t"])
        elif a["kind"] == "bite":
            s = _pcm(ctx.file(a["sha"]), a["in"], a["dur"])
            for x, y in a.get("mute") or []:              # a word the script asks to silence, in source time
                i, j = (max(0, min(len(s), int(round((z - a["in"]) * SR)))) for z in (x, y))
                s[i:j] = 0
            f = min(len(s) // 4, int(0.03 * SR))
            if f:
                s[:f] *= np.linspace(0, 1, f)
                s[-f:] *= np.linspace(1, 0, f)
            put(bi, s, a["t"])

    def rms(x):
        m = np.abs(x) > 0.005
        return float(np.sqrt(np.mean(x[m] ** 2))) if m.any() else 0.0
    vr, br = rms(vo), rms(bi)
    if vr and br:
        bi *= min(4.0, vr / br * 0.92)
    hit = np.zeros(n, np.float32)
    for h in plan.get("hits") or []:
        put(hit, card_hit(), h["t"])
    mix = np.clip(vo + bi + hit * (1.6 * vr or 0.2), -1, 1).astype(np.float32)
    raw = ctx.out("mix.f32")
    mix.tofile(raw)
    out = ctx.out("mix.wav")
    # two-pass loudness: measure, then apply the measured correction (one pass falls short on speech with pauses)
    m = subprocess.run(["ffmpeg", "-nostats", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", raw, "-af",
                        COMP + ",loudnorm=I=-14:TP=-1.0:LRA=11:print_format=json", "-f", "null", "-"], capture_output=True, text=True)
    mj = json.loads(m.stderr[m.stderr.rindex("{"):m.stderr.rindex("}") + 1])
    ln = (f"{COMP},loudnorm=I=-14:TP=-1.0:LRA=11:measured_I={mj['input_i']}:measured_TP={mj['input_tp']}"
          f":measured_LRA={mj['input_lra']}:measured_thresh={mj['input_thresh']}:offset={mj['target_offset']}:linear=true")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", raw, "-af",
                        ln + ",alimiter=limit=0.89:level=false", "-ar", str(SR), "-ac", "2",
                        "-t", f"{plan['duration']:.4f}", "-c:a", "pcm_s16le", out], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("mix failed: " + r.stderr[-300:])
    return {"mix": Out(path=out, meta={"seconds": plan["duration"]})}


def _ts(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


@step("captions.make", name="Make captions",
      description="Captions from the narration text and line timings, at most 42 characters a cue.",
      inputs={"plan": "render_plan", "timing": "narration_timing"}, outputs={"captions": "captions"},
      expected_runtime_s=0.2, retry={"max_attempts": 1})
def s_captions(ctx: Ctx):
    plan = ctx.inputs["plan"].json()
    lines = ctx.inputs["timing"].json()["lines"]
    starts = {a["beat"]: a["t"] for a in plan["audio"] if a["kind"] == "vo"}
    cues = []
    for bid, t0 in sorted(starts.items(), key=lambda x: x[1]):
        cur, a = [], None
        for w, s, e in lines[bid]["words"]:
            if a is None:
                a = s
            if len(" ".join(cur + [w])) > 42 and cur:
                cues.append((t0 + a, t0 + prev_e, " ".join(cur)))
                cur, a = [], s
            cur.append(w)
            prev_e = e
        if cur:
            cues.append((t0 + a, t0 + prev_e, " ".join(cur)))
    srt = "\n".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n{txt}\n" for i, (a, b, txt) in enumerate(cues, 1))
    return {"captions": Out(text=srt)}


@step("video.assemble", name="Assemble the video",
      description="Joins the segment renders in plan order without re-encoding, adds the mix and the captions.",
      inputs={"plan": "render_plan", "segments": "segment_render[]", "mix": "audio_mix", "captions": "captions?"},
      outputs={"video": "video_render"}, resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=5.0,
      retry={"max_attempts": 2}, validation=("output_valid",))
def s_assemble(ctx: Ctx):
    plan = ctx.inputs["plan"].json()
    by = {x.meta["item"]: x for x in ctx.inputs["segments"]}
    lst = ctx.out("list.txt")
    order = []
    with open(lst, "w") as f:
        for s in plan["segments"]:
            x = by.get(s["id"])
            if x is None:
                raise RuntimeError(f"segment {s['id']} has no render")
            if x.meta.get("segment_key") != s["key"]:
                raise RuntimeError(f"segment {s['id']}: render is for different content (stale)")
            f.write(f"file '{x.path}'\n")
            order.append([s["id"], int(x.meta["frames"])])
    out = ctx.out("video.mp4")
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-i", ctx.inputs["mix"].path]
    maps = ["-map", "0:v", "-map", "1:a"]
    cap = ctx.inputs.get("captions")
    if cap is not None and os.path.getsize(cap.path) > 0:
        cmd += ["-i", cap.path]
        maps += ["-map", "2:s", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]
    cmd += maps + ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out + ".part.mp4"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("assembly failed: " + r.stderr[-300:])
    os.replace(out + ".part.mp4", out)
    return {"video": Out(path=out, meta={"assembled_order": order, "frames": frame_count(out)})}


@step("qc.signal", name="Signal checks",
      description="Deterministic checks on the rendered video: valid file, duration, black, frozen, silence, "
                  "clipping, loudness, captions, repeated shots, segment order.",
      inputs={"video": "video_render", "plan": "render_plan", "captions": "captions?", "cut": "video_render?"},
      outputs={"report": "quality_report"}, resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=6.0,
      retry={"max_attempts": 2})
def s_qc(ctx: Ctx):
    v = ctx.inputs["video"]
    cap = ctx.inputs.get("captions")
    seg = {sid: n for sid, n in v.meta.get("assembled_order", [])} or None
    plan, text = ctx.inputs["plan"].json(), cap.text() if cap else None
    done = ctx.inputs.get("cut") is not None and v.meta.get("finished")
    res = checks.run(ctx.inputs["cut"].path if done else v.path, plan, text, seg, ctx.files)
    if done:
        res = checks.finished(v.path, plan, text, res, v.meta.get("finish", {}))
    return {"report": Out(json={"checks": res, "video_sha": v.sha})}


__all__ = ["parse_script", "frame_count", "json"]
