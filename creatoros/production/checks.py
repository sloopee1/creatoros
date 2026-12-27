"""Deterministic signal checks on a rendered video (no AI judgement anywhere in here).

Each check returns: id, result (pass / fail), severity (critical / major / minor), where (seconds or
segment ids), evidence (the measured numbers) and a repair recommendation. A critical failure stops
a video from being marked production-ready, and nothing can overrule it.
"""
from __future__ import annotations

import json
import re
import subprocess

import numpy as np

from . import framescan

LUFS_TARGET, LUFS_TOL = -14.0, 1.5


def _probe(path: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                       capture_output=True, text=True)
    if r.returncode:
        raise ValueError(r.stderr.strip()[-200:] or "unreadable")
    return json.loads(r.stdout)


def _inside(t: float, ranges, pad: float = 0.25) -> bool:
    return any(a - pad <= t <= b + pad for a, b in ranges)


def _seg_at(plan, t):
    for s in plan["segments"]:
        if s["t0"] - 1e-6 <= t < s["t1"]:
            return s
    return plan["segments"][-1] if plan["segments"] else None


def result(cid, ok, severity, where, evidence, repair):
    return {"check": cid, "result": "pass" if ok else "fail", "severity": severity, "where": where,
            "evidence": evidence, "repair": "" if ok else repair}


def _source_still(path: str, a: float, b: float) -> bool:
    """True when the source itself shows a still picture for most of a..b (same detector settings)."""
    log = subprocess.run(["ffmpeg", "-nostats", "-ss", f"{max(0, a - 0.05):.3f}", "-t", f"{b - a + 0.1:.3f}", "-i", path,
                          "-an", "-vf", "freezedetect=n=0.002:d=0.3", "-f", "null", "-"], capture_output=True, text=True).stderr
    st = [float(x) for x in re.findall(r"freeze_start: ([\d.]+)", log)]
    en = [float(x) for x in re.findall(r"freeze_end: ([\d.]+)", log)] + [b - a + 0.1] * 5
    still = sum(max(0.0, e - s0) for s0, e in zip(st, en))
    return still >= 0.8 * (b - a)


def run(video: str, plan: dict, captions_text: str | None, segment_frames: dict | None = None,
        files: dict | None = None) -> list[dict]:
    out = []
    # 1. a valid file with picture and sound
    try:
        pr = _probe(video)
    except ValueError as e:
        return [result("output_valid", False, "critical", [], {"error": str(e)}, "Render the video again")]
    vs = [s for s in pr["streams"] if s["codec_type"] == "video"]
    aus = [s for s in pr["streams"] if s["codec_type"] == "audio"]
    dur = float(pr["format"].get("duration", 0))
    ok = bool(vs) and bool(aus) and dur > 0
    out.append(result("output_valid", ok, "critical", [], {"video_streams": len(vs), "audio_streams": len(aus),
                                                           "duration_s": round(dur, 3)}, "Render the video again"))
    if not ok:
        return out
    v = vs[0]
    w, h = v["width"], v["height"]
    out.append(result("output_format", [w, h] == list(plan["size"]), "major", [],
                      {"size": [w, h], "planned": plan["size"], "codec": v["codec_name"]}, "Check the render settings"))

    # 2. duration against the plan
    frames = int(v.get("nb_frames") or 0) or round(float(v.get("duration", dur)) * plan["fps"])
    out.append(result("duration", abs(frames - plan["frames"]) <= 1, "critical", [],
                      {"frames": frames, "planned_frames": plan["frames"], "seconds": round(dur, 3)},
                      "A segment has the wrong length; render the timeline again"))

    # 3. picture and sound detectors in one pass
    log = subprocess.run(["ffmpeg", "-nostats", "-i", video, "-vf",
                          "blackdetect=d=0.12:pix_th=0.06,freezedetect=n=0.002:d=0.6",
                          "-af", "silencedetect=n=-45dB:d=0.9,astats=metadata=0:reset=0,ebur128=peak=true",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    blacks = [(float(a), float(b)) for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", log)]
    out.append(result("black_frames", not blacks, "critical",
                      [{"t": round(a, 2), "segment": (_seg_at(plan, a) or {}).get("id")} for a, _ in blacks],
                      {"black_runs": [[round(a, 2), round(b, 2)] for a, b in blacks]},
                      "Re-pick or re-render the segment shown at that time"))
    starts = [float(x) for x in re.findall(r"freeze_start: ([\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"freeze_end: ([\d.]+)", log)] + [dur] * 5
    frozen = [(a, b) for a, b in zip(starts, ends) if not _inside(a, plan["static_ranges"]) or
              not _inside(min(b, dur) - 0.01, plan["static_ranges"])]
    # A still picture is a render fault only if the source moves there. Compare with the source itself.
    render_fault, static_source, static_bite = [], [], []
    for a, b in frozen:
        seg = _seg_at(plan, a + 0.01)
        src = (seg or {}).get("media", {}).get("src")
        if src and files and src in files:
            sa = float(seg["params"]["in"]) + (a - seg["t0"])
            sb = float(seg["params"]["in"]) + (min(b, seg["t1"]) - seg["t0"])
            if _source_still(files[src], sa, sb):
                (static_bite if seg["treatment"] == "bite" else static_source).append((a, b, seg["id"]))
                continue
        render_fault.append((a, b, (seg or {}).get("id")))
    out.append(result("frozen_frames", not render_fault, "critical",
                      [{"t": round(a, 2), "segment": sid} for a, _, sid in render_fault],
                      {"frozen_by_render": [[round(a, 2), round(b, 2)] for a, b, _ in render_fault],
                       "still_in_source_under_bites": [[round(a, 2), round(b, 2)] for a, b, _ in static_bite],
                       "allowed_static": len(plan["static_ranges"])},
                      "The picture stops although the source moves (it ran out or the render stalled): re-pick the range"))
    out.append(result("static_shots", not static_source, "major",
                      [{"t": round(a, 2), "segment": sid} for a, _, sid in static_source],
                      {"still_source_under_narration": [[round(a, 2), round(b, 2)] for a, b, _ in static_source]},
                      "A shot with no movement sits under narration: pick a moving shot or give it a push-in"))
    sil = [(float(a), float(b)) for a, b in re.findall(r"silence_start: ([\d.]+)[\s\S]*?silence_end: ([\d.]+)", log)]
    bad_sil = [(a, b) for a, b in sil if not (_inside(a, plan["planned_silence"], 0.4) and _inside(b, plan["planned_silence"], 0.4))]
    out.append(result("audio_silence", not bad_sil, "critical",
                      [{"t": round(a, 2), "segment": (_seg_at(plan, a) or {}).get("id")} for a, _ in bad_sil],
                      {"silent_runs": [[round(a, 2), round(b, 2)] for a, b in bad_sil]},
                      "Narration or source sound is missing there; check the mix"))
    pk = re.findall(r"Peak level dB:\s*(-?[\d.]+|-inf)", log)
    peak = max((float(x) for x in pk if x != "-inf"), default=-99.0)
    clipped = _clipped_samples(video)
    out.append(result("audio_clipping", clipped == 0 and peak < -0.05, "critical", [],
                      {"peak_dbfs": peak, "clipped_samples": clipped}, "Lower the mix gain or limiter ceiling"))
    li = re.findall(r"I:\s+(-?[\d.]+) LUFS", log)
    lufs = float(li[-1]) if li else -99.0
    out.append(result("loudness", abs(lufs - LUFS_TARGET) <= LUFS_TOL, "major", [],
                      {"integrated_lufs": lufs, "target": LUFS_TARGET}, "Normalise the mix to -14 LUFS"))

    # 4. captions
    subs = [s for s in pr["streams"] if s["codec_type"] == "subtitle"]
    cues = len(re.findall(r"-->", captions_text or ""))
    need = plan.get("captions_required", False)
    narrated = sum(1 for a in plan["audio"] if a["kind"] == "vo")
    ok = (not need) or (bool(subs) and cues >= narrated and narrated > 0) or (need and narrated == 0)
    out.append(result("captions", ok, "critical" if need else "minor", [],
                      {"required": need, "subtitle_streams": len(subs), "cues": cues, "narrated_lines": narrated},
                      "Make the captions and assemble again"))

    # 5. repeated shots: the same source range used twice (by plan), and look-alike pictures (by frames)
    used, repeats = [], []
    for s in plan["segments"]:
        if "src" in s["media"]:
            a = float(s["params"]["in"])
            b = a + (1 if s["params"].get("freeze") else s["frames"]) / s["fps"]      # a freeze shows one frame of its source
            for (src, x, y, sid) in used:
                if src == s["media"]["src"] and a < y - 0.05 and b > x + 0.05:
                    repeats.append({"segment": s["id"], "repeats": sid, "range": [round(a, 2), round(b, 2)]})
            used.append((s["media"]["src"], a, b, s["id"]))
    out.append(result("repeated_shots", not repeats, "critical", repeats, {"overlapping_uses": len(repeats)},
                      "Pick an unused range for the later segment"))
    dups = _lookalike_segments(video, plan)
    out.append(result("lookalike_pictures", not dups, "major", dups, {"pairs": len(dups)},
                      "Two non-adjacent segments look the same; vary one"))

    # 6. every frame, not samples: leftovers of another shot, flashes and a streaming-logo wipe
    out += every_frame(video, plan)

    # 7. segment order and lengths as assembled
    if segment_frames is not None:
        wrong = [sid for sid, n in segment_frames.items()
                 if n != next((s["frames"] for s in plan["segments"] if s["id"] == sid), -1)]
        order_ok = list(segment_frames) == [s["id"] for s in plan["segments"]]
        out.append(result("segment_order", order_ok and not wrong, "critical", [{"segment": x} for x in wrong],
                          {"assembled_order_matches": order_ok, "wrong_length": wrong},
                          "Assemble again from the render plan"))
    return out


def every_frame(video: str, plan: dict) -> list[dict]:
    """Two results from one look at every frame. A person can wave either through after looking (a real lightning flash,
    a blue sky), so they are major, not critical. If the frames cannot all be read, both fail."""
    fps, segs, c = plan["fps"], [], 0
    for s in plan["segments"]:
        if s["renderer"] == "footage" and not s["params"].get("freeze"):
            segs.append((c, c + s["frames"], s["id"]))
        c += s["frames"]
    seg_at = lambda f: next((s for a, b, s in segs if a <= f < b), None)  # noqa: E731
    try:
        r = framescan.scan(video, segs)
    except (RuntimeError, OSError) as e:
        r = {"frames": 0, "found": [], "inside": 0, "logo": [], "error": str(e)[:300]}
    seen = {"frames_looked_at": r["frames"], "planned_frames": plan["frames"], **({"error": r["error"]} if "error" in r else {})}
    all_ = abs(r["frames"] - plan["frames"]) <= 1
    where = [{"t": round(x["frame"] / fps, 2), "frames": x["frames"], "what": x["kind"], "segment": x.get("segment") or seg_at(x["frame"]),
              **({"edge": x["edge"]} if "edge" in x else {})} for x in r["found"]]
    logos = [{"t": round(a / fps, 2), "until": round(b / fps, 2), "segment": seg_at(a)} for a, b in r["logo"]]
    return [result("stray_frames", all_ and not where, "major", where, {**seen, "quick_changes_inside_shots": r["inside"]},
                   "Look at each one. Start that shot later, end it sooner, or freeze its last frames (~6 on a range, hold_frames=6 on a show line)"),
            result("streaming_logo", all_ and not logos, "major", logos, seen,
                   "A streaming service's logo is on screen there; choose another range or freeze the shot before it")]


def _clipped_samples(video: str) -> int:
    # every channel as stored: a mixdown would add channels together and invent overshoots
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", video, "-vn", "-f", "f32le", "-"],
                         capture_output=True).stdout
    a = np.frombuffer(raw, np.float32)
    return int((np.abs(a) >= 0.999).sum())


def finished(video: str, plan: dict, captions_text: str | None, cut: list[dict], report: dict) -> list[dict]:
    """The checks for a video that went through the finishing edit. What only the plain cut can show (a stalled or
    repeated shot, leftover frames, a missing line of sound under the music) keeps its result from the cut; what a viewer receives
    (file, size, length, black, clipping, loudness, captions) is measured on the finished file."""
    own = {"output_valid", "output_format", "duration", "black_frames", "audio_clipping", "loudness", "captions"}
    mine = {r["check"]: r for r in run(video, {**plan, "segments": [s for s in plan["segments"] if s["renderer"] != "footage"]}, captions_text)}
    out = [mine.get(r["check"], r) if r["check"] in own else r for r in cut]
    if mine.get("streaming_logo", {}).get("result") == "fail":           # a clean cut does not excuse a logo in the file viewers get
        out = [mine["streaming_logo"] if r["check"] == "streaming_logo" and r["result"] == "pass" else r for r in out]
    # A dark shot sliding into a dark card is a few near-black frames by design; the cut's own check stays strict.
    for r in out:
        if r["check"] == "black_frames" and r["result"] == "fail" and next(c for c in cut if c["check"] == "black_frames")["result"] == "pass" \
                and all(b - a < 0.25 for a, b in r["evidence"]["black_runs"]):
            r.update(result="pass", repair="", where=[])
    miss = report.get("show_lines_without_captions", [])
    out.append(result("show_line_captions", not miss, "major", [{"beat": b} for b in miss], {"captions": report.get("captions", 0)},
                      "Write what is said in that show line (say=\"...\"), or say_none=1 when nobody speaks"))
    return out


def _lookalike_segments(video: str, plan: dict) -> list[dict]:
    """Tiny grey thumbnails from the middle of each footage segment; near-identical non-neighbours are flagged."""
    segs = [s for s in plan["segments"] if s["renderer"] == "footage"]
    if len(segs) < 3:
        return []
    thumbs = []
    for s in segs:
        t = (s["t0"] + s["t1"]) / 2
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", video, "-frames:v", "1",
                              "-vf", "scale=16:9,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
        if len(raw) == 144:
            thumbs.append((s, np.frombuffer(raw, np.uint8).astype(np.int16)))
    order = {s["id"]: i for i, s in enumerate(plan["segments"])}
    dups = []
    for i in range(len(thumbs)):
        for j in range(i + 1, len(thumbs)):
            a, b = thumbs[i], thumbs[j]
            if abs(order[a[0]["id"]] - order[b[0]["id"]]) <= 1:
                continue
            if a[1].std() < 4:      # flat frames say nothing about repetition
                continue
            if np.abs(a[1] - b[1]).mean() < 2.0:
                dups.append({"segment": b[0]["id"], "looks_like": a[0]["id"]})
    return dups
