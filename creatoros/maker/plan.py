"""From the voice as it was really spoken and the shots the job chose, to a plan that is exact to the frame.

Every line gets its place in time. A spoken line's shots start on the words the job names, share the time between them
within what each shot can fill, and spare shots come in where the voice ran longer. Nothing is stretched or invented: a
line that cannot be filled stops the job and says how many seconds are missing."""
from __future__ import annotations

import subprocess
import wave
import zlib

import numpy as np

from ..production import finish
from .job import STYLE, JobError, find_phrase

FPS, SR = 24, 48000
FIX_MAX = 6                    # leftover frames a freeze may cover without being seen


def read_wav(path) -> np.ndarray:
    with wave.open(str(path)) as w:
        if w.getframerate() != SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise JobError(f"{path} is not 48 kHz mono sound")
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def level(x: np.ndarray, to: float) -> np.ndarray:
    """Bring speech to the same loudness, judged on the loud parts only."""
    c = np.concatenate([[0.0], np.cumsum(x.astype(np.float64) ** 2)])
    k = 4800
    e = np.sqrt(np.maximum(0, c[np.minimum(len(x), np.arange(len(x)) + k // 2)] - c[np.maximum(0, np.arange(len(x)) - k // 2)]) / k)
    v = x[e > e.max() * .18]
    if not len(v):
        return x
    r = 20 * np.log10(np.sqrt((v * v).mean()) + 1e-9)
    return np.clip(x * 10 ** (min(16, to - r) / 20), -.95, .95)


def spoken_line(wav, info: dict, tempo: float, out) -> tuple[np.ndarray, list]:
    """One voiced line at the channel's tempo, without the silence around it: (sound, [[word, from, to]])."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-af", f"atempo={tempo}", "-ar", str(SR), "-ac", "1", str(out)], check=True)
    y = read_wav(out)
    loud = np.flatnonzero(np.abs(y) > .012)
    if not len(loud):
        raise JobError(f"the voice file {wav} is silent")
    off = max(0, loud[0] - 1400)
    y = y[off:loud[-1] + 3000]
    return y, [[w, max(0.0, a / tempo - off / SR), e / tempo - off / SR] for w, a, e in info["word_times"]]


def show_sound(clip, ranges, out, mute=()) -> np.ndarray:
    """A show line's own sound, its ranges one after the other."""
    cmd, g = ["ffmpeg", "-v", "error", "-y"], ""
    for a, b in ranges:
        cmd += ["-ss", f"{a}", "-t", f"{b - a:.3f}", "-i", str(clip)]
    for j, (a, b) in enumerate(ranges):
        d = b - a
        g += (f"[{j}:a:0]aresample={SR},aformat=channel_layouts=mono,afade=t=in:d=0.03,afade=t=out:st={d - .05:.3f}:d=0.05,"
              f"apad=whole_dur={d:.3f},atrim=0:{d:.3f}[a{j}];")
    g += "".join(f"[a{j}]" for j in range(len(ranges))) + f"concat=n={len(ranges)}:v=0:a=1[o]"
    r = subprocess.run(cmd + ["-filter_complex", g, "-map", "[o]", "-ar", str(SR), "-ac", "1", str(out)], capture_output=True, text=True)
    if r.returncode:
        raise JobError(f"the sound of {clip.name} could not be read: {r.stderr[-200:]}")
    y = level(read_wav(out), -19.5)
    for a, b in mute:
        y[int(a * SR):int(b * SR)] = 0
    return y


# -- filling a line with its shots ----------------------------------------------------------------------

def _room(s) -> float:
    return s["seconds"] if "seconds" in s else 99.0 if "picture" in s else s["to"] - s["from"]


def _share(shots, need):
    """Seconds for each shot: the same for all, as far as each can go; what one cannot take, the others do."""
    d = [min(_room(s), s.get("seconds", need / len(shots))) for s in shots]
    for _ in range(20):
        left, free = need - sum(d), [k for k, s in enumerate(shots) if "seconds" not in s]
        if abs(left) < .002 or not free:
            break
        if left > 0:
            free = [k for k in free if d[k] < _room(shots[k]) - .001]
            if not free:
                break
            for k in free:
                d[k] = min(_room(shots[k]), d[k] + left / len(free))
        else:
            for k in free:
                d[k] = max(.04, d[k] + left / len(free))
    return d


def fill(line_id: str, shots: list, spare: list, need: float, words: list) -> list[tuple[dict, float]]:
    """[(shot, seconds)] that fill `need` seconds exactly. `spare` is used up as it is needed."""
    groups, p = [], 0
    for k, s in enumerate(shots):
        if s.get("on") and k:
            p = find_phrase([w for w, _, _ in words], s["on"], p)
            groups.append((max(0.0, words[p][1] + .06), [s]))
        elif not groups:
            groups.append((0.0, [s]))
        else:
            groups[-1][1].append(s)
    out = []
    for q, (t, g) in enumerate(groups):
        end = groups[q + 1][0] if q + 1 < len(groups) else need
        d, g = end - t, list(g)
        if d < .04:
            continue
        while len(g) > 1 and "seconds" not in g[-1] and d / len(g) < .5:      # too many to be seen: the last ones go
            spare.insert(0, g.pop())
        while sum(map(_room, g)) < d - .002 and spare and not any("seconds" in s for s in g):
            g.append(spare.pop(0))
        got = _share(g, d)
        short = d - sum(got)
        if short > .15:
            raise JobError(f"line {line_id} needs {short:.1f} more seconds of pictures" + (f" after \"{g[0]['on']}\"" if g[0].get("on") else "")
                           + ". Give it longer shots or spare ones. The voice is kept")
        if short > .002:                            # under four frames: the last one is held
            got[-1] += short
        out += list(zip(g, got))
    return out


def segment(line_id, n, s, frames, d, bite=False) -> dict:
    """One shot as the cutter needs it. How it moves comes from the line, so a change in one line leaves the others as they are."""
    z = {"n": frames, "bite": bite, "id": line_id, "push": s.get("push") or ("in" if (zlib.crc32(line_id.encode()) + n) % 2 else "out")}
    if s.get("freeze"):
        z["hold"] = s["freeze"]
    if s.get("lift") is False:
        z["lift"] = False
    if "picture" in s:
        return {**z, "img": s["picture"]}
    room = s["to"] - s["from"] + (.08 if bite else 0)       # a show line's picture runs on for its last two frames
    if frames / FPS > room + .02:                   # held rather than run past the end that was chosen
        z["hold"] = max(z.get("hold", 0), min(frames - 1, round((frames / FPS - room) * FPS)))
    return {**z, "src": s["clip"], "a": round(s["from"] + (0.0 if bite else max(0.0, (room - d) * .4)), 3)}


def lengths(job, ch, voice: dict) -> list[dict]:
    """Every line with its first and last frame. `voice` is {line id: (sound, words)}."""
    v = {**{k: ch[k] for k in ("tempo", "gap")}, **job["voice"]}
    L, out, t = job["lines"], [], 0.0
    for k, x in enumerate(L):
        last = k + 1 == len(L) or "card" in L[k + 1]
        if "card" in x:
            d = x.get("seconds", job.get("card_seconds", ch["card"]))
        elif "picture" in x:
            d = x.get("seconds", 1.6)
        elif "show" in x:
            d = sum(b - a for a, b in x["show"]["ranges"]) + .06
        else:
            d = len(voice[x["id"]][0]) / SR + v["gap"] + x.get("hold", 0) + (.25 if last else 0)
        if d == 0:
            continue
        f0, f1 = round(t * FPS), round((t + d) * FPS)
        out.append({"x": x, "id": x["id"], "f0": f0, "f1": f1})
        t = f1 / FPS
    return out


def build(job: dict, ch: dict, voice: dict, sounds: dict, fixes: dict | None = None) -> tuple[list, dict, dict, np.ndarray]:
    """(the cut's shots, the finishing layout, the look, the mixed voices). `fixes` are what the look at every frame found."""
    B = lengths(job, ch, voice)
    end = B[-1]["f1"]
    base, segs, plan_beats, beats, audio, timing = [], [], [], [], [], {}
    mix = np.zeros((end * SR) // FPS + SR, np.float32)

    def put(t, y):
        a = int(t * SR)
        mix[a:a + len(y)] += y[:max(0, len(mix) - a)]
    for b in B:
        x, i, n = b["x"], b["id"], b["f1"] - b["f0"]
        t0, t1 = b["f0"] / FPS, b["f1"] / FPS
        p = {k: str(x[k]) for k in STYLE & set(x)}
        text = ""
        if "card" in x:
            kind, text = "title_card", x["card"]["title"]
            p["label"] = x["card"].get("label", "")
            shots = None
        elif "picture" in x:
            kind = "footage"
            p["look"] = "full"
            p.setdefault("trans", "cut")
            shots = [({"picture": x["picture"], "push": x.get("push")}, n / FPS)]
        elif "show" in x:
            kind = "bite"
            r = x["show"]["ranges"]
            shots = [({"clip": x["show"]["clip"], "from": a, "to": e}, e - a) for a, e in r]
            if x.get("shots"):                      # other pictures over the show's own sound
                shots = fill(i, x["shots"], [], n / FPS, [])
            if x["show"].get("freeze"):
                shots[-1] = ({**shots[-1][0], "freeze": x["show"]["freeze"]}, shots[-1][1])
            p["say"] = "|".join(f"{w}@{max(0, a):.2f}-{min(e, n / FPS):.2f}" for w, a, e in x.get("captions") or [])
            p.setdefault("look", "full")
            put(t0, sounds[i])
        else:
            kind, text = "footage", x["say"]
            y, words = voice[i]
            timing[i] = {"words": words}
            shots = fill(i, x["shots"], list(x.get("spare") or []), n / FPS, words)
            audio.append({"kind": "vo", "beat": i, "t": t0 + .06})
            put(t0 + .06, level(y, -19.0))
        plan_beats.append({"id": i, "t0": t0, "t1": t1, "treatment": kind})
        beats.append({"id": i, "text": text, "params": p})
        if shots is None:
            base.append({"card": 1, "n": n, "id": i})
            segs.append({"t0": t0, "t1": t1, "beat": i, "renderer": "card", "frames": n, "params": {}, "media": {"src": "card"}})
            continue
        m, acc = 0, 0.0
        for q, (s, d) in enumerate(shots):
            acc += d
            e = n if q == len(shots) - 1 else min(n, round(acc * FPS))
            if e <= m:
                continue
            z = segment(i, q, s, e - m, d, kind == "bite")
            f = (fixes or {}).get(f"{z.get('src')}@{z.get('a')}+{z['n']}")
            if f:
                z["skip"], z["hold"] = f.get("start", 0), max(z.get("hold", 0), f.get("end", 0))
            base.append(z)
            segs.append({"t0": (b["f0"] + m) / FPS, "t1": (b["f0"] + e) / FPS, "beat": i, "renderer": "footage", "frames": e - m, "params": {},
                         "media": {"src": s.get("clip") or s.get("picture")}})
            m = e
    if sum(z["n"] for z in base) != end:
        raise JobError(f"the plan holds {sum(z['n'] for z in base)} frames where {end} are needed")
    plan = {"fps": FPS, "frames": end, "size": [1920, 1080], "duration": end / FPS, "audio": audio, "beats": plan_beats, "segments": segs}
    look = {**ch["look"], **{k: v for k, v in job.get("look", {}).items() if k != "counter"}}
    lay = finish.layout(plan, beats, timing, {"board": True, "counter": job.get("look", {}).get("counter", "")})
    return base, lay, look, mix[:int(end / FPS * SR)]


def spans(base: list) -> list[tuple[int, int, str]]:
    """Every shot of footage as (first frame, one past the last, its key), for the look at every frame."""
    out, a = [], 0
    for z in base:
        if "src" in z:
            out.append((a, a + z["n"], f"{z['src']}@{z['a']}+{z['n']}"))
        a += z["n"]
    return out


def fixes_for(found: list, base: list, have: dict) -> tuple[dict, list]:
    """What a short freeze can cover, and what a person has to look at. A show line's first frames carry its lips, so those are left."""
    by, new, look = {f"{z['src']}@{z['a']}+{z['n']}": z for z in base if "src" in z}, dict(have), []
    for x in found:
        z = by.get(x.get("segment"))
        if x["kind"] == "leftover" and z and x["frames"] <= FIX_MAX and z["n"] >= 20 and not (z["bite"] and x["edge"] == "start"):
            new[x["segment"]] = {**new.get(x["segment"], {}), x["edge"]: x["frames"]}
        else:
            look.append(x)
    return new, look
