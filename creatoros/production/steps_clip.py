"""Clip-commentary steps, ported from the Character Trial engine (v5/v7, 15 Dec 2026).

What the old engine did, and where it lives now:
- glog.py (Gemini shot and dialogue log): replaced by footage.index, which finds shots with code.
  The description model failed Phase 0 test E, so nothing here asks a model what a shot shows.
- bites.py / cutbites.py (show lines as source ranges): B: beats with from= and at=, cut by clip.select.
- vo.py (line clips and word timings): narration.line + narration.collect (shared steps).
- pick.py (Gemini shot picks per line): clip.select, a deterministic picker that follows the script's
  shot hints and the engine's learned rules (no cut inside one shot, no shot under 0.45 s, no reuse,
  skip near-black shots).
- plan.py (timeline): timeline.build (shared), with treatments instead of hard-coded kinds.
- render.py (hash-cached segments), mix.py, validate.py: segment.render, audio.mix, qc.signal (shared).
- the December wipe and stray-frame tools: framescan.py finds logo wipes in code; clip.select keeps them out.
Not ported: Gemini watch (gqc.py), thumbnails,
the map collage (mapseg.py, a one-off), the music bed (no rights-cleared music in the registry).
"""
from __future__ import annotations

import re
import subprocess

from . import framescan
from .ctx import Ctx, Out
from .registry import ConfigField, step


@step("footage.index", name="Index a source video",
      description="Finds shot boundaries, shot brightness and streaming-logo wipes with code. Runs once per "
                  "source video, so adding a source does not re-index the others.",
      inputs={"manifest": "asset_manifest"}, outputs={"index": "footage_index"},
      config={"threshold": ConfigField(float, 0.30, description="scene-change score that counts as a cut")},
      resources={"tags": ["cpu", "ffmpeg"]}, expected_runtime_s=20.0, fan_out="assets", item_fields=("sha",))
def s_index(ctx: Ctx):
    a = ctx.item
    path = ctx.file(a["sha"])
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                               capture_output=True, text=True).stdout.strip())
    log = subprocess.run(["ffmpeg", "-nostats", "-i", path, "-an", "-vf",
                          f"select='gt(scene,{ctx.config['threshold']})',showinfo", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    cuts = sorted(float(x) for x in re.findall(r"pts_time:([\d.]+)", log))
    edges = [0.0] + [c for c in cuts if 0.05 < c < dur - 0.05] + [dur]
    shots = []
    for i, (s, e) in enumerate(zip(edges, edges[1:])):
        if e - s < 0.04:
            continue
        mid = (s + e) / 2
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{mid:.3f}", "-i", path, "-frames:v", "1",
                              "-vf", "scale=32:18,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
        luma = round(sum(raw) / len(raw), 1) if raw else 0.0
        shots.append({"n": len(shots) + 1, "start": round(s, 3), "end": round(e, 3), "luma": luma})
    return {"index": Out(json={"sha": a["sha"], "duration": round(dur, 3), "shots": shots, "wipes": framescan.wipes(path),
                               "method": "ffmpeg scene score", "threshold": ctx.config["threshold"]},
                         meta={"item": a["key"]})}


RANGE = re.compile(r"(freeze:)?([A-Za-z0-9_]+)@([\d.]+)(?:-([\d.]+))?(?:\(([\d.]+),([\d.]+),([\d.]+)\))?(?:~(\d+))?$")
MAX_AUTO_HOLD = 1.0            # seconds a shot may be frozen by itself to keep a logo wipe off the screen


def keep_logo_out(pick: dict, wipes: list, beat: str, notes: list) -> dict:
    """A chosen range that runs into a streaming-logo wipe is frozen just before it when only its last moment is lost;
    more than that, or a wipe at its start, is refused, because choosing another picture is the script's job."""
    end = pick["in"] + (0.04 if pick.get("freeze") else pick["dur"])
    shown = min(end, pick["hold_from"]) if pick.get("hold_from") else end
    for a, b in wipes:
        if a < shown and b > pick["in"]:
            if not pick.get("freeze") and a - pick["in"] >= 0.3 and end - a <= MAX_AUTO_HOLD:
                notes.append(f"{beat}: {pick['key']} runs into a streaming-logo wipe at {a:.2f} s, so its last {end - a:.2f} s are frozen")
                return {**pick, "hold_from": round(a, 3)}
            raise RuntimeError(f"beat {beat}: {pick['key']} {pick['in']:g}-{end:g} s shows a streaming-logo wipe ({a:.2f}-{b:.2f} s)."
                               " Choose another range, or add wipe_ok=1 if you have looked and it is not a logo")
    return pick


def exact_ranges(spec: str, need: float, idx: dict, beat: str) -> list[dict]:
    """`ranges=KEY@10.2-13.4~6,KEY2@55-57,freeze:KEY@80.9-83(0.4,0.3,0.12)`: the exact pictures a person chose for a line,
    in order, from any of the production's videos. A freeze holds one frame; (x,y,r) draws a ring around that point
    (fractions of the frame). ~6 freezes the last 6 frames, for a source that cuts just before the piece ends.
    The last piece is trimmed to the line; too little picture is an error, never a filler."""
    got, rem = [], need
    for part in re.split(r",(?![^(]*\))", spec):
        m = RANGE.match(part.strip())
        if not m or (not m.group(4)):
            raise RuntimeError(f"beat {beat}: cannot read the range '{part}'")
        key, a, e = m.group(2), float(m.group(3)), float(m.group(4))
        if key not in idx:
            raise RuntimeError(f"beat {beat}: source '{key}' is not an indexed asset")
        if not 0 <= a < e or (a if m.group(1) else e) > idx[key]["duration"] + 0.05:
            raise RuntimeError(f"beat {beat}: {a}-{e} s is outside the {idx[key]['duration']} s source")
        if rem <= 1e-3:
            break
        d = min(rem, e - a)
        pick = {"key": key, "sha": idx[key]["sha"], "in": a, "dur": round(d, 4), "shot": None}
        if m.group(1):
            pick["freeze"] = True
            if m.group(5):
                pick["ring"] = [float(m.group(i)) for i in (5, 6, 7)]
        elif m.group(8):
            pick["hold_frames"] = int(m.group(8))
        got.append(pick)
        rem -= d
    if rem > 0.02:
        raise RuntimeError(f"beat {beat}: the chosen ranges are {rem:.2f} s too short for its line")
    if rem > 0:
        got[-1]["dur"] = round(got[-1]["dur"] + rem, 4)
    return got


@step("clip.select", name="Choose source ranges",
      description="Assigns source ranges to every footage and bite beat from the script's hints, then fills the "
                  "rest with the next unused, usable shots. Never cuts inside a shot, never reuses a range.",
      inputs={"beats": "beats", "timing": "narration_timing", "indexes": "footage_index[]"},
      outputs={"picks": "footage_ref"},
      config={"gap_after_narration": ConfigField(float, 0.2), "min_shot": ConfigField(float, 0.6),
              "min_piece": ConfigField(float, 0.45), "max_piece": ConfigField(float, 3.0),
              "dark_luma": ConfigField(float, 18.0), "edge_trim": ConfigField(float, 0.08)},
      expected_runtime_s=0.5, retry={"max_attempts": 1}, compatible_with=("footage.index",))
def s_select(ctx: Ctx):
    cfg = ctx.config
    idx = {x.meta["item"]: x.json() for x in ctx.inputs["indexes"]}   # keyed by the asset's key in this production
    if not idx:
        if not any(b["treatment"] in ("footage", "bite") for b in ctx.inputs["beats"].json()["beats"]):
            return {"picks": Out(json={"picks": {}, "notes": ["no beat uses source footage"]})}
        raise RuntimeError("no indexed source video")
    lines = ctx.inputs["timing"].json()["lines"]
    used: dict[str, list[tuple[float, float]]] = {k: [] for k in idx}
    picks, notes = {}, []
    wiped = lambda b, x: x if b["params"].get("wipe_ok", "0") != "0" else keep_logo_out(x, idx[x["key"]].get("wipes", []), b["id"], notes)  # noqa: E731

    def free(key, a, b):
        return all(b <= x + 1e-3 or a >= y - 1e-3 for x, y in used[key])

    beats = ctx.inputs["beats"].json()["beats"]
    shown = set()                   # shots already on screen in some beat
    hinted = {}                     # shot -> the beat whose script asked for it; other beats leave it alone
    for b in beats:
        for x in b.get("params", {}).get("shots", "").split(","):
            if x.strip().isdigit():
                hinted.setdefault((b["params"].get("from") or next(iter(idx)), int(x)), b["id"])
    # bites first: their ranges are fixed by the script, so footage must route around them
    for b in sorted(beats, key=lambda b: b["treatment"] != "bite"):
        p = b.get("params", {})
        key = p.get("from") or next(iter(idx))
        if b["treatment"] == "footage" and p.get("ranges"):
            picks[b["id"]] = [wiped(b, x) for x in exact_ranges(p["ranges"], lines[b["id"]]["dur"] + cfg["gap_after_narration"], idx, b["id"])]
            for x in picks[b["id"]]:
                used[x["key"]].append((x["in"], x["in"] + (0.04 if x.get("freeze") else x["dur"])))
            continue
        if b["treatment"] in ("footage", "bite") and key not in idx:
            raise RuntimeError(f"beat {b['id']}: source '{key}' is not an indexed asset")
        if b["treatment"] == "bite":
            m = re.fullmatch(r"([\d.]+)-([\d.]+)", p.get("at", ""))
            if not m:
                raise RuntimeError(f"beat {b['id']}: a bite needs at=START-END")
            a, e = float(m.group(1)), float(m.group(2))
            if not (0 <= a < e <= idx[key]["duration"]):
                raise RuntimeError(f"beat {b['id']}: {a}-{e} s is outside the {idx[key]['duration']} s source")
            if not free(key, a, e):
                raise RuntimeError(f"beat {b['id']}: range {a}-{e} s is already used")
            used[key].append((a, e))
            picks[b["id"]] = [{"key": key, "sha": idx[key]["sha"], "in": a, "dur": round(e - a, 4), "shot": None}]
            if p.get("hold"):              # keep this frame until the line ends: the source cuts to a slate mid-word
                h = float(p["hold"])
                if not a < h < e:
                    raise RuntimeError(f"beat {b['id']}: hold={h} is outside {a}-{e}")
                picks[b["id"]][0]["hold_from"] = h
            if p.get("hold_frames"):       # the same, counted back from the end
                if not p["hold_frames"].isdigit() or p.get("hold"):
                    raise RuntimeError(f"beat {b['id']}: hold_frames is a whole number, and cannot be used with hold")
                picks[b["id"]][0]["hold_frames"] = int(p["hold_frames"])
            picks[b["id"]][0] = wiped(b, picks[b["id"]][0])
            if p.get("mute"):
                picks[b["id"]][0]["mute"] = [[float(y) for y in x.split("-")] for x in p["mute"].split(",")]
            continue
        if b["treatment"] != "footage":
            continue
        need = lines[b["id"]]["dur"] + cfg["gap_after_narration"]
        shots = idx[key]["shots"]
        hint = [int(x) for x in p.get("shots", "").split(",") if x.strip().isdigit()]
        order = [s for n in hint for s in shots if s["n"] == n]
        last = order[-1]["n"] if order else 0
        rest = [s for s in shots if s["n"] > last] + [s for s in shots if s["n"] <= last and s not in order]
        # untouched shots before the unused remainder of shots another beat already showed
        order += [s for s in rest if (key, s["n"]) not in shown] + [s for s in rest if (key, s["n"]) in shown]
        got, rem = [], need
        for s in order:
            if rem <= 1e-3:
                break
            a, e = s["start"] + cfg["edge_trim"], s["end"] - cfg["edge_trim"]
            if s["n"] not in hint and (e - a < cfg["min_shot"] or s["luma"] < cfg["dark_luma"]
                                       or hinted.get((key, s["n"]), b["id"]) != b["id"]):
                continue
            for x, y in idx[key].get("wipes", []) if p.get("wipe_ok", "0") == "0" else ():     # keep the longer side of a logo wipe
                if x < e and y > a:
                    a, e = (a, x) if x - a >= e - y else (y, e)
            for x, y in sorted(used[key]):           # start after any earlier use inside this shot
                if x - 1e-3 <= a < y:
                    a = y
            if e - a < cfg["min_piece"] or not free(key, a, min(e, a + cfg["min_piece"])):
                if s["n"] in hint:
                    notes.append(f"{b['id']}: hinted shot {s['n']} is used or too short")
                continue
            piece = min(rem, e - a, cfg["max_piece"])
            if 1e-3 < rem - piece < cfg["min_piece"]:      # never leave a sliver for the next shot
                if e - a >= rem and rem <= cfg["max_piece"] + cfg["min_piece"]:
                    piece = rem
                elif rem - cfg["min_piece"] >= cfg["min_piece"]:
                    piece = rem - cfg["min_piece"]
            if not free(key, a, a + piece):
                continue
            got.append({"key": key, "sha": idx[key]["sha"], "in": round(a, 4), "dur": round(piece, 4), "shot": s["n"]})
            shown.add((key, s["n"]))
            used[key].append((a, a + piece))
            rem -= piece
        if rem > 1e-3:
            raise RuntimeError(f"beat {b['id']}: not enough unused footage ({rem:.2f} s short)")
        picks[b["id"]] = got
    picks = {b["id"]: picks[b["id"]] for b in beats if b["id"] in picks}
    return {"picks": Out(json={"picks": picks, "notes": notes})}
