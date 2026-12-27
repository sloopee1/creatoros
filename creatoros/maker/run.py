"""Makes the jobs that are waiting, one after the other, for as long as it runs.

Everything it knows is in files, and every piece of work is kept under a name made of what is in it. After a restart, a sleep or a
lost connection it looks at what is there and does the rest. It says where each job is in episodes/_jobs/<slug>/status.json
and that it is alive in episodes/_jobs/_maker.json. What the owner wants (paused, stopped, first in line, voice allowed) it reads from
episodes/_control/state.json, which only CreatorOS's own pages write. Without that file it makes nothing."""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import fcntl
import hashlib
import json
import logging
import multiprocessing as mp
import os
import pathlib
import re
import shutil
import subprocess
import threading
import time

from ..production import finish, framescan
from . import cards, cut, pack, places, plan, speech, thumbs
from . import job as J

log = logging.getLogger("creatoros.maker")
STAGES = [("voice", "Voicing", 12), ("cut", "Cutting", 25), ("scan", "Looking at every frame", 6), ("paint", "Painting captions and graphics", 40),
          ("sound", "Mixing the sound", 5), ("check", "Looking at every frame of the finished video", 6), ("thumbnails", "Making the thumbnails", 3), ("deliver", "Delivering", 3)]
LABEL = {k: v for k, v, _ in STAGES}
TRIES, WAIT = 3, 120           # a step that fails is tried again by itself this often, waiting longer each time
KEEP_DAYS = 14                 # how long the pieces of a delivered video are kept, for quick repairs
HOLD_WAIT = 600                # how long before it asks again whether there are enough voice characters


class Stopped(Exception):
    pass


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def wants() -> dict:
    return places.read(places.control() / "state.json")


def held(slug: str, channel: str, w: dict | None = None) -> str | None:
    """Why the owner's choices keep this video from being made now, in his words, or None."""
    w = wants() if w is None else w
    v = (w.get("videos") or {}).get(slug) or {}
    if not w:
        return "CreatorOS's own page has not said yet that videos may be made"
    if w.get("stop_switch"):
        return "the stop switch is on"
    if not w.get("making", True):
        return "you paused all video making"
    if channel in (w.get("paused_channels") or []):
        return f"you paused {channel}"
    if v.get("uploaded"):
        return "you marked this video as uploaded"
    if v.get("stopped"):
        return "you stopped this video"
    return v.get("hold") or (w.get("channel_problems") or {}).get(channel)


class Status:
    def __init__(self, folder: pathlib.Path):
        self.f = folder / "status.json"
        self.d = places.read(self.f, {})

    def set(self, **kw):
        if any(self.d.get(k) != v for k, v in kw.items()):
            if kw.get("state") and kw["state"] != self.d.get("state"):
                kw["since"] = now()
            self.d = {k: v for k, v in {**self.d, **kw}.items() if v is not None}
            self.d["updated_at"] = now()
            places.write(self.f, self.d)


class Maker:
    def __init__(self):
        self._clips, self._clips_at, self._credits, self._credits_at, self._busy, self._prints = {}, 0.0, None, 0.0, "", {}

    # -- what to do next ------------------------------------------------------------------------------

    def clips(self) -> dict:
        if time.time() - self._clips_at > 120:
            self._clips, self._clips_at = places.clip_files(), time.time()
        return self._clips

    def look(self, folder: pathlib.Path) -> tuple[dict, Status] | None:
        """Decide about one job. Returns it if it can be worked on now; otherwise its status says why not."""
        st = Status(folder)
        f = folder / "job.json"
        try:
            if time.time() - f.stat().st_mtime < 5:                         # give a rename a moment, and Windows its locks
                return None
            fp = self._fingerprint(folder)
        except OSError:
            return None
        s = st.d
        if s.get("job") != fp:
            st.set(job=fp, state="new", reasons=None, stage=None, percent=None, why=None, tries=None, next_try=None, needs_claude=None, slug=folder.name)
        elif s.get("state") == "delivered":
            return None
        job, bad = J.check(folder, clips=self.clips())
        if job and not bad and (why := self._foreign(folder.name)):
            bad = [why]
        meta = {"channel": job.get("channel"), "slot": job.get("slot"), "title": job.get("title")} if isinstance(job, dict) else {}
        if bad:
            st.set(state="refused", reasons=bad, why=None, stage=None, percent=None, **meta)
            return None
        w = wants()
        v = (w.get("videos") or {}).get(folder.name) or {}
        st.set(reasons=None, characters=sum(len(t) for _, t in J.spoken(job)), **meta)
        if v.get("retry") and v["retry"] != st.d.get("retry_seen"):
            st.set(retry_seen=v["retry"], state="new", tries=None, next_try=None, needs_claude=None, why=None, repeat_ok=True)
        if why := held(folder.name, job["channel"], w):
            st.set(state="held", why=why, stage=None)
            return None
        if st.d.get("state") == "failed":
            return None
        if st.d.get("next_try", 0) > time.time() and st.d.get("allowed") == bool(w.get("voice_allowed")):
            return None
        return job, st

    def _fingerprint(self, folder) -> str:
        """The job's fingerprint, read again only when a file's size or time changed."""
        fs = [folder / "job.json", *sorted((folder / "pictures").iterdir() if (folder / "pictures").is_dir() else [])]
        stamp = [(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in fs]
        got = self._prints.get(folder.name)
        if not got or got[0] != stamp:
            got = self._prints[folder.name] = (stamp, J.fingerprint(folder))
        return got[1]

    def _foreign(self, slug) -> str | None:
        d = places.episodes() / slug
        mine = places.read(d / "CHECK.json").get("file")
        other = [f.name for f in d.glob("*_FINAL.mp4") if f.name != mine] if d.is_dir() else []
        return f"there is already a finished video in the episode's folder that CreatorOS did not make ({other[0]})" if other else None

    def queue(self) -> list[tuple[dict, Status, pathlib.Path]]:
        out, root = [], places.jobs()
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            if places.SLUG.fullmatch(d.name) and d.is_dir() and not d.is_symlink() and (d / "job.json").is_file():
                try:
                    got = self.look(d)
                except Exception as e:  # noqa: BLE001 - one strange folder must not stop the others
                    log.exception("job %s", d.name)
                    Status(d).set(state="refused", reasons=[f"this job could not be read: {type(e).__name__}: {e}"[:300]])
                    continue
                if got:
                    out.append((*got, d))
        first = wants().get("first") or []
        out.sort(key=lambda x: (first.index(x[2].name) if x[2].name in first else 10 ** 6, dt.datetime.fromisoformat(x[0]["slot"])))
        for k, (_, st, _) in enumerate(out):
            if k and st.d.get("state") not in ("failed",):
                st.set(state="queued", why=f"{k} before it in line", stage=None)
        return out

    # -- one video ------------------------------------------------------------------------------------

    def step(self) -> bool:
        """Work on the first job in line. True if there was one."""
        q = self.queue()
        if not q:
            return False
        job, st, folder = q[0]
        self._busy = folder.name
        try:
            Video(self, job, st, folder).make()
        except Stopped as e:
            st.set(state="held", why=str(e), stage=None)
        except speech.Hold as e:
            st.set(state="needs_you" if e.person else "waiting", why=str(e), stage=None, next_try=time.time() + HOLD_WAIT, allowed=bool(wants().get("voice_allowed")), repeat_ok=None)
        except J.JobError as e:                     # the job itself: only a changed job can help
            st.set(state="failed", stage=None, why=str(e), needs_claude=True)
        except Exception as e:  # noqa: BLE001 - tried again by itself, then it says what happened
            log.exception("making %s", folder.name)
            n = st.d.get("tries", 0) + 1
            what = f"{LABEL.get(st.d.get('stage'), 'Starting')}: {type(e).__name__}: {e}"[:400]
            if n >= TRIES:
                st.set(state="failed", why=what, tries=n, stage=None)
            else:
                st.set(state="waiting", why=f"It stopped and is tried again by itself ({n} of {TRIES - 1}). {what}", tries=n, next_try=time.time() + WAIT * n, allowed=bool(wants().get("voice_allowed")), stage=None)
        finally:
            self._busy = ""
        return True

    def tidy(self) -> list[str]:
        """Painted pieces of videos delivered over KEEP_DAYS ago go, so the disk does not fill. They are this program's own and can be
        painted again. The finished video, the job and the paid voice are never touched."""
        out, w = [], places.work()
        for d in sorted(w.iterdir()) if w.is_dir() else []:
            s = places.read(places.jobs() / d.name / "status.json")
            if places.SLUG.fullmatch(d.name) and d.is_dir() and not d.is_symlink() and s.get("state") == "delivered":
                if dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(s["delivered_at"]) > dt.timedelta(days=KEEP_DAYS):
                    shutil.rmtree(d, ignore_errors=True)
                    out.append(d.name)
        return out

    # -- being alive ----------------------------------------------------------------------------------

    def beat(self) -> None:
        if time.time() - self._credits_at > 900:
            self._credits_at = time.time()
            try:
                self._credits = speech.plan_left()
            except speech.Hold as e:
                self._credits = {"problem": str(e), "read_at": time.time()}
        free = shutil.disk_usage(places.work()).free if places.work().is_dir() else None
        places.write(places.jobs() / "_maker.json", {"alive_at": now(), "making": self._busy, "credits": self._credits, "held_back": places.held_back(),
                                                     "free_gb": round(free / 1e9, 1) if free is not None else None, "clips": len(self._clips)})


class Video:
    def __init__(self, maker, job, st, folder):
        self.m, self.job, self.st, self.d = maker, job, st, folder
        self.ch = places.CHANNELS[job["channel"]]
        self.w = places.work() / folder.name
        self.pics = folder / "pictures"
        self.files = maker.clips()
        self._last = 0.0
        self.painted = self.kept = 0

    def stop(self):
        if time.time() - self._last > 1:
            self._last = time.time()
            if why := held(self.d.name, self.job["channel"]):
                raise Stopped(why)

    def at(self, stage, part=0.0):
        a = 0
        for k, _, w in STAGES:
            if k == stage:
                self.st.set(state="making", stage=stage, stage_label=LABEL[k], percent=round(a + w * part), why=None, next_try=None)
                return
            a += w

    def make(self):
        self.stop()
        if self.w.parent.is_dir() and shutil.disk_usage(self.w.parent).free < places.MIN_FREE_GB * 1e9:
            raise speech.Hold(f"the PC has under {places.MIN_FREE_GB} GB of free space, and a video needs about 2 GB while it is made", person=True)
        died = self.st.d.get("died", 0) + (self.st.d.get("state") == "making")
        self.st.set(died=died or None)
        if died > 6:                                # the whole machine went down on it again and again
            self.st.set(died=None)
            raise J.JobError("CreatorOS or this PC stopped seven times while making it. Press Try again; if it happens again, Claude has to look at it")
        for x in ("cut", "paint", "tmp"):
            (self.w / x).mkdir(parents=True, exist_ok=True)
        self.st.set(started_at=self.st.d.get("started_at") or now())
        self.at("voice")
        speech.speak(self.d, self.job, allowed=bool(wants().get("voice_allowed")), allow_repeat=bool(self.st.d.get("repeat_ok")), stop=self.stop, say=lambda k, n: self.at("voice", k / n))
        self.st.set(voiced=True, repeat_ok=None, characters_bought=speech.spent(self.d))
        voice, sounds = self.voices()
        pic, snd, shown, notes, seconds = (self.drawn if self.ch["engine"] == "cards" else self.clipped)(voice, sounds)
        final = self.mux(pic, snd)
        self.at("check")
        notes += self.look(final, seconds)
        self.stop()
        self.deliver(final, seconds, shown, notes)

    # voice and the sound of show lines, each kept by what it was made from
    def voices(self):
        from ..production.voice import saved_key, tighten
        tempo, voice, sounds, t = self.job["voice"].get("tempo", self.ch["tempo"]), {}, {}, self.w / "tmp"
        for x in self.job["lines"]:
            if "say" in x:
                k = saved_key(x["say"], self.job["voice"]["voice"])
                for e in (".wav", ".json"):         # a copy: the paid take itself is never changed
                    shutil.copyfile(self.d / "voice" / (k + e), t / ("take" + e))
                tighten(str(t / "take"))
                voice[x["id"]] = plan.spoken_line(t / "take.wav", json.loads((t / "take.json").read_text()), tempo, t / "line.wav")
            elif "show" in x:
                sounds[x["id"]] = plan.show_sound(self.files[x["show"]["clip"]], x["show"]["ranges"], t / "show.wav", x.get("mute") or [])
        return voice, sounds

    def pool(self, todo: list, stage: str, base=0.0, share=1.0):
        """Run at most PAINTERS pieces at once; stops between pieces when the owner says so."""
        done, n = 0, len(todo)
        with cf.ProcessPoolExecutor(places.PAINTERS, mp_context=mp.get_context("spawn")) as x:
            live, todo = {}, list(todo)
            try:
                while todo or live:
                    while todo and len(live) < places.PAINTERS:
                        self.stop()
                        fn, args = todo.pop(0)
                        live[x.submit(_one, fn, args)] = 1
                    for f in cf.wait(live, timeout=5, return_when=cf.FIRST_COMPLETED).done:
                        live.pop(f)
                        f.result()
                        done += 1
                        self.at(stage, base + share * done / n)
            finally:
                for f in live:
                    f.cancel()

    def joined(self, parts: list[tuple[pathlib.Path, int]], out: pathlib.Path) -> str:
        k = hashlib.sha256(json.dumps([[p.name, n] for p, n in parts]).encode()).hexdigest()
        mark = out.with_suffix(".key")
        if not (out.is_file() and mark.is_file() and mark.read_text() == k):
            mark.unlink(missing_ok=True)
            t = out.with_name(out.stem + ".part.mp4")
            finish.join([str(p) for p, _ in parts], [n for _, n in parts], plan.FPS, str(self.w / "tmp"), str(t))
            os.replace(t, out)
            mark.write_text(k)
        return k

    def clipped(self, voice, sounds):
        fixes = places.read(self.w / "fixes.json", {})
        for again in range(3):
            base, lay, look, mix = plan.build(self.job, self.ch, voice, sounds, fixes)
            G = cut.groups(base)
            crop = self.job.get("crop", {})
            keys = [cut.key(g, crop, self.files, self.pics) for g in G]
            todo = {k: g for k, g in zip(keys, G) if not (self.w / "cut" / f"{k}.mp4").is_file()}
            self.at("cut")
            self.pool([(cut.paint, (g, crop, {z["src"]: self.files[z["src"]] for z in g if "src" in z}, self.pics, self.w / "cut" / f"{k}.mp4")) for k, g in todo.items()], "cut")
            plain = self.w / "cut.mp4"
            k = self.joined([(self.w / "cut" / f"{k}.mp4", sum(z["n"] for z in g)) for k, g in zip(keys, G)], plain)
            self.at("scan")
            self.stop()
            S = places.read(self.w / "scan.json", {})
            if S.get("key") != k:
                S = {"key": k, **framescan.scan(str(plain), plan.spans(base))}
                places.write(self.w / "scan.json", S)
            if S["frames"] != lay["frames"]:
                raise RuntimeError(f"the cut has {S['frames']} frames, planned {lay['frames']}")
            new, left = plan.fixes_for(S["found"], base, fixes)
            if new == fixes or again == 2:
                break
            fixes = new
            places.write(self.w / "fixes.json", fixes)
        # the finishing edit, painted in stretches
        self.at("paint")
        parts = finish.split(str(plain), lay, look)
        rows = []
        for n, p in enumerate(parts):
            self.stop()
            f, info = self.w / "paint" / f"{p['key'][:40]}.mp4", self.w / "paint" / f"{p['key'][:40]}.json"
            got = places.read(info) if f.is_file() else {}
            if got.get("picture"):
                self.kept += 1
            else:
                t = f.with_name(f.stem + ".part.mp4")
                got = finish.paint_stretch(str(plain), lay, look, p["a"], p["b"], str(self.w / "tmp"), str(t))
                os.replace(t, f)
                places.write(info, got)
                self.painted += 1
            rows.append({**got, "a": p["a"], "b": p["b"], "path": str(f)})
            self.at("paint", (n + 1) / len(parts))
        pic = self.w / "picture.mp4"
        self.joined([(pathlib.Path(r["path"]), r["b"] - r["a"]) for r in rows], pic)
        finish.prove(str(pic), rows)
        self.at("sound")
        self.stop()
        snd = self.w / "sound.wav"
        db = self.job.get("music_db", self.ch["music_db"])
        k = hashlib.sha256(mix.tobytes() + json.dumps([{**lay, "labels": [{q: v for q, v in x.items() if q != "sprite"} for x in lay["labels"]]}, db], sort_keys=True).encode()).hexdigest()
        if not (snd.is_file() and places.read(self.w / "sound.json").get("key") == k):
            import numpy as np
            finish._wav(str(self.w / "tmp" / "voices.wav"), np.repeat(mix[:, None], 2, 1))
            finish.sound(str(self.w / "tmp" / "voices.wav"), lay, str(self.w / "tmp"), str(snd), music=True, music_db=db, moves=True)
            places.write(self.w / "sound.json", {"key": k})
        at = {b["id"]: b["f0"] / plan.FPS for b in lay["beats"]}
        shown = [(c["beat"], c["title"], at[c["beat"]]) for c in lay["chapters"]]
        notes = [_note(x) for x in left] + [f"Show line {i} has no captions." for i in lay["missing_lines"]]
        return pic, snd, shown, notes, lay["frames"] / plan.FPS

    def drawn(self, voice, sounds):
        lay, mix = cards.build(self.job, self.ch, voice, sounds)
        G = cards.pieces(lay)
        if G[0][0]["f0"] != 0 or any(a[-1]["f1"] != b[0]["f0"] for a, b in zip(G, G[1:])) or G[-1][-1]["f1"] != lay["n"]:
            raise J.JobError("the scenes leave a gap: every line needs a scene from its first moment")
        keys = [cards.key(lay, g, self.files, self.pics) for g in G]
        self.at("paint")
        todo = {k: g for k, g in zip(keys, G) if not (self.w / "paint" / f"{k}.mp4").is_file()}
        self.painted, self.kept = len(todo), len(G) - len(todo)
        used = lambda g: {e["clip"]: self.files[e["clip"]] for s in g for e in s["els"] if "clip" in e}  # noqa: E731
        self.pool([(cards.paint, ({**lay, "caps": cards._caps(lay, g), "talk": []}, g, used(g), self.pics, self.w / "paint" / f"{k}.mp4")) for k, g in todo.items()], "paint")
        pic = self.w / "picture.mp4"
        self.joined([(self.w / "paint" / f"{k}.mp4", g[-1]["f1"] - g[0]["f0"]) for k, g in zip(keys, G)], pic)
        self.at("sound")
        self.stop()
        snd = self.w / "sound.wav"
        cards.sound(lay, mix, self.w / "tmp", snd, self.job.get("music_db", self.ch["music_db"]))
        return pic, snd, [(c["beat"], c["title"], c["t"]) for c in lay["chapters"]], [], lay["n"] / plan.FPS

    def mux(self, pic, snd) -> pathlib.Path:
        """The finished file: about -14.5 LUFS and never over -1 dB true peak, as every finished December video."""
        out = self.w / "final.mp4"
        lufs, _ = _loudness(snd)
        gain = -14.5 - lufs if lufs > -60 else 0.0
        for _ in range(4):
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(pic), "-i", str(snd), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", f"volume={gain:.2f}dB",
                                "-c:a", "aac", "-b:a", "224k", "-metadata:s:a:0", "language=eng", "-movflags", "+faststart", str(out)], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("the finished file could not be written: " + r.stderr[-300:])
            _, peak = _loudness(out)
            if peak <= -1.0:
                break
            gain -= peak + 1.1
        return out

    def look(self, final, seconds) -> list[str]:
        S, notes = framescan.scan(str(final)), []
        if S["frames"] != round(seconds * plan.FPS):
            raise RuntimeError(f"the finished file has {S['frames']} frames, planned {round(seconds * plan.FPS)}")
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=duration", "-of", "csv=p=0", str(final)], capture_output=True, text=True).stdout.strip()
        if abs(float(r or 0) - seconds) > .15:
            raise RuntimeError(f"the finished file's sound is {r} seconds long, its picture {seconds:.2f}")
        notes += [f"A streaming logo may be on screen from {pack.clock(a / plan.FPS)} (frames {a} to {b})." for a, b in S["logo"]]
        notes += [f"The picture is black from frame {a} to {b} ({pack.clock(a / plan.FPS)})." for a, b in S["black"] if b - a > 2]
        if not 13 * 60 <= seconds < 15 * 60:
            notes.append(f"It runs {pack.clock(seconds)}. The rule is 13:00 to 14:45.")
        return notes

    def deliver(self, final, seconds, shown, notes):
        name = self.d.name.replace("-", "_") + "_FINAL.mp4"
        self.at("thumbnails")
        t = self.w / "tmp"
        for x in self.job["thumbnails"]:
            thumbs.paint(x, self.files, self.pics, t / x["file"])
        self.at("deliver")
        sha = _sha(final)
        d = places.episodes() / self.d.name
        if d.is_symlink():
            raise RuntimeError("the episode's folder is a link")
        if why := self.m._foreign(self.d.name):
            raise J.JobError(why)
        d.mkdir(parents=True, exist_ok=True)
        old = places.read(d / "CHECK.json")
        files = {name: final, **{x["file"]: t / x["file"] for x in self.job["thumbnails"]}}
        places.write(t / "POST-PACK.md", pack.text(self.job, name, seconds, shown))
        files["POST-PACK.md"] = t / "POST-PACK.md"
        changed = [k for k, f in files.items() if not (d / k).is_file() or _sha(d / k) != (sha if f == final else _sha(f))]
        if old.get("files") and changed:            # nothing is deleted: what is replaced goes into a folder beside it
            back = d / "_earlier" / dt.datetime.now(places.tz()).strftime("%Y-%m-%d_%H%M%S")
            back.mkdir(parents=True, exist_ok=True)
            for k in {*changed, *(k for k in old["files"] if k not in files)}:
                if (d / k).is_file() and pathlib.PurePath(k).name == k:
                    os.replace(d / k, back / k)
        for k in sorted(changed, key=lambda k: k == name):          # the video last: it is what others look for
            shutil.copyfile(files[k], d / f".{k}.part")
            os.replace(d / f".{k}.part", d / k)
        if _sha(d / name) != sha:
            raise RuntimeError("the delivered file is not the one that was made")
        places.write(d / "CHECK.json", {
            "made_by": "CreatorOS", "state": "waiting for its check", "file": name, "sha256": sha, "seconds": round(seconds, 2), "files": sorted(files), "delivered_at": now(),
            "script_sha": J.script_sha(self.job), "look_at": notes, "stretches": {"painted": self.painted, "kept": self.kept},
            "how": "The stand-in checks this exact file and writes review.json here with the gates cut and package, each naming this sha256. Until then it is not ready."})
        self.st.set(state="delivered", stage=None, percent=100, why=None, sha256=sha, file=name, delivered_at=now(), tries=None, died=None, look_at=notes, painted=self.painted, kept=self.kept, reasons=None)


def _one(fn, args):
    with finish._slot():                            # shared with the painters of the Episodes page, in the same container
        fn(*args)


def _note(x) -> str:
    s = x["frame"] / plan.FPS
    return f"{'A flash' if x['kind'] == 'flash' else 'Frames of another shot'} at {pack.clock(s)} (frame {x['frame']}, {x['frames']} frames). Look at it."


def _sha(f) -> str:
    h = hashlib.sha256()
    with open(f, "rb") as s:
        while b := s.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def _loudness(f) -> tuple[float, float]:
    e = subprocess.run(["ffmpeg", "-nostats", "-i", str(f), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True).stderr
    peak = re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", e)[-1]
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", e)[-1]), -99.0 if peak == "-inf" else float(peak)


def serve(every: float = 5.0) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    places.work().mkdir(parents=True, exist_ok=True)
    lock = open(places.work() / "maker.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)                # one maker at a time, whatever starts it
    m = Maker()

    def alive():
        while True:
            try:
                m.beat()
            except Exception:  # noqa: BLE001
                log.exception("the heartbeat was not written")
            time.sleep(20)
    threading.Thread(target=alive, daemon=True).start()
    while True:
        try:
            if m.step():
                continue
            m.tidy()
        except Exception:  # noqa: BLE001
            log.exception("the maker stumbled")
        time.sleep(every)
