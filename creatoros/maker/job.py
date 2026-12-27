"""The job: one folder that holds everything a video needs, and the strict check that it is complete.

    episodes/_jobs/<slug>/job.json      written last, in one step (write job.json.part, then rename it)
    episodes/_jobs/<slug>/pictures/     rule cards, drawn cards, cut-outs for thumbnails
    episodes/_jobs/<slug>/voice/        lines already voiced, if there are any

The full format, with an example, is in phase14/JOB-FORMAT.md. `check` returns plain reasons, each saying which line and
what to do. A job with one reason or more is not started, and no voice is bought for it.

    python -m creatoros.maker check FOLDER      the same check, before handing a job over
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re

from . import places

ID = re.compile(r"[A-Za-z0-9_]{1,12}")
CLIP = re.compile(r"[\w-]{11}")
COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
PICTURE = re.compile(r"[\w-]{1,60}\.(?:png|jpe?g)", re.I)
TOP = {"format", "slug", "channel", "slot", "title", "voice", "look", "music_db", "card_seconds", "crop", "lines", "thumbnails", "post", "note", "credit", "notice"}
MUST = ("format", "slug", "channel", "slot", "title", "voice", "lines", "thumbnails", "post")
STYLE = {"look", "trans", "tag", "tag_side", "place", "banner", "pop", "pop_at", "quiet", "count", "count_show", "board"}
KINDS = {"say": {"say", "shots", "spare", "hold", "scenes", "hud", "score"}, "show": {"show", "captions", "mute", "shots", "scenes", "hud", "score"},
         "card": {"card", "seconds", "music", "scenes"}, "picture": {"picture", "seconds"}}
SHOT = {"clip", "from", "to", "picture", "on", "seconds", "freeze", "push", "lift"}
ELEMENT = {"clip": {"clip", "from", "to", "width", "tag", "tag_at", "box"}, "text": {"text", "size", "width", "colour", "highlight", "font", "align"},
           "label": {"label", "size", "colour", "align"}, "icon": {"icon", "size", "colour"}, "stamp": {"stamp", "size", "colour"},
           "panel": {"panel"}, "picture": {"picture", "height"}}
PLACE = {"x", "y", "turn", "on", "after"}
WORDS_PER_SECOND_CHARS = 15.8           # characters the narrators speak in a second, before the tempo; measured on the December videos


class JobError(ValueError):
    pass


def spoken(job: dict) -> list[tuple[str, str]]:
    return [(x["id"], x["say"]) for x in job["lines"] if "say" in x]


def script_text(job: dict) -> str:
    """The words the stand-in judges: what is said, what the show lines say and what the cards say. Choosing another shot does not
    change it; changing one word does."""
    out = []
    for x in job["lines"]:
        if "say" in x:
            out.append(f"N {x['id']}: {x['say']}")
        elif "show" in x:
            out.append(f"SHOW {x['id']}: {x['show'].get('clip')} {x['show'].get('ranges')} " + "/".join(str(c[0]) for c in x.get("captions") or []))
        elif "card" in x:
            out.append(f"CARD {x['id']}: {x['card'].get('label', '')} | {x['card'].get('title', '')}")
        elif "picture" in x:
            out.append(f"PICTURE {x['id']}: {x['picture']}")
    return "\n".join(out)


def script_sha(job: dict) -> str:
    return hashlib.sha256(script_text(job).encode()).hexdigest()


def fingerprint(folder: pathlib.Path) -> str:
    """Changes when the job or one of its pictures does."""
    h = hashlib.sha256((folder / "job.json").read_bytes())
    for f in sorted((folder / "pictures").iterdir()) if (folder / "pictures").is_dir() else []:
        if f.is_file():
            h.update(f.name.encode())
            h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def verdict(folder: pathlib.Path, gate: str, sha: str) -> dict | None:
    """The stand-in's newest word on exactly this script, from the job folder or the episode's folder."""
    got = []
    for f in (folder / "review.json", places.episodes() / folder.name / "review.json"):
        for r in (places.read(f, {}).get("reviews") or []):
            if isinstance(r, dict) and r.get("gate") == gate and r.get("sha") == sha:
                got.append(r)
    return max(got, key=lambda r: str(r.get("at", ""))) if got else None


def _num(v, lo=None, hi=None):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and (lo is None or v >= lo) and (hi is None or v <= hi)


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def find_phrase(words: list[str], phrase: str, after: int = 0) -> int | None:
    """Which word a phrase starts at, looking from word number `after`."""
    w, q = [_norm(x) for x in words], [_norm(x) for x in phrase.split() if _norm(x)]
    keep = [(k, x) for k, x in enumerate(w) if x]
    for j in range(len(keep) - len(q) + 1):
        if keep[j][0] >= after and [x for _, x in keep[j:j + len(q)]] == q:
            return keep[j][0]
    return None


def check(folder: pathlib.Path, *, clips: dict | None = None, script_must_pass: bool = True) -> tuple[dict | None, list[str]]:
    """(the job, what is wrong with it). Reads everything, starts nothing."""
    bad: list[str] = []
    try:
        job = json.loads((folder / "job.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None, ["job.json is not in the folder yet"]
    except (OSError, ValueError) as e:
        return None, [f"job.json cannot be read: {e}"[:200]]
    if not isinstance(job, dict):
        return None, ["job.json must hold one job"]
    try:
        _check(folder, job, places.clip_files() if clips is None else clips, script_must_pass, bad)
    except (KeyError, TypeError, AttributeError, ValueError, IndexError) as e:
        bad.append(f"the job is not laid out as the format says ({type(e).__name__}: {e})"[:200])
    return job, list(dict.fromkeys(bad))


def _check(folder, job, clips, script_must_pass, bad):
    gone = [k for k in MUST if job.get(k) in (None, "", [], {})]
    if gone:
        bad.append("missing: " + ", ".join(gone))
        return
    odd = sorted(set(job) - TOP)
    if odd:
        bad.append("not part of the format: " + ", ".join(odd))
    if job["format"] != 1:
        bad.append(f"it is format {job['format']}, and this CreatorOS reads format 1")
    if job["slug"] != folder.name or not places.SLUG.fullmatch(str(job["slug"])):
        bad.append(f"the slug '{job['slug']}' must be the folder's name, in small letters, digits and dashes")
    ch = places.CHANNELS.get(job["channel"])
    if ch is None:
        bad.append(f"there is no channel called '{job['channel']}'. The channels are {', '.join(places.CHANNELS)}")
        return
    try:
        at = dt.datetime.fromisoformat(job["slot"])
        if at.tzinfo is None:
            raise ValueError
    except (ValueError, TypeError):
        bad.append(f"the slot '{job['slot']}' is not a time with its time zone, like 2027-01-04T03:10+11:00")
    if len(job["title"]) > 100 or re.search("[<>]", job["title"]):
        bad.append("the title is over YouTube's 100 characters, or has < or > in it")
    _voice(job, ch, bad)
    look = job.get("look", {})
    for k, v in look.items():
        if k not in ("accent", "second", "paper", "ground", "highlight", "edge", "counter") or (k != "counter" and v and not COLOUR.fullmatch(str(v))):
            bad.append(f"look: '{k}' is not a colour of the look, like accent: #D62D28")
    if "music_db" in job and not _num(job["music_db"], -40, -12):
        bad.append("music_db must be between -40 and -12")
    if "card_seconds" in job and not _num(job["card_seconds"], .5, 6):
        bad.append("card_seconds must be between 0.5 and 6")
    for k, v in job.get("crop", {}).items():
        if not (isinstance(v, list) and len(v) == 3 and all(_num(x, 0, 1) for x in v) and v[2] > .4 and v[0] + v[2] <= 1.0001 and v[1] + v[2] <= 1.0001):
            bad.append(f"crop for {k} must be [left, top, size] as shares of the picture, like [0.1, 0, 0.855]")
    c = Check(folder, job, clips, ch, bad)
    c.lines()
    c.thumbnails()
    c.post()
    if script_must_pass:
        v = verdict(folder, "script", script_sha(job))
        if v is None:
            bad.append("the stand-in has not passed this exact script. Its review.json needs a GO for the script " + script_sha(job))
        elif v.get("verdict") != "GO":
            bad.append(f"the stand-in said {v.get('verdict')} on the script: {str(v.get('summary', ''))[:200]}")


def _voice(job, ch, bad):
    v = job["voice"]
    if not isinstance(v, dict) or set(v) - {"voice", "tempo", "gap"} or not v.get("voice"):
        bad.append("voice needs: voice, and if wanted tempo and gap")
        return
    from ..production.voice import parse_voice
    try:
        if parse_voice(v["voice"]) != parse_voice(ch["voice"]):
            bad.append(f"the voice settings are not {job['channel']}'s. They must be: {ch['voice']}")
    except ValueError:
        bad.append(f"the voice settings cannot be read. They must be: {ch['voice']}")
    if "tempo" in v and not (_num(v["tempo"]) and abs(v["tempo"] - ch["tempo"]) < 1e-6):
        bad.append(f"the tempo {v['tempo']} is not {job['channel']}'s. It must be {ch['tempo']}, or left out")
    if not _num(v.get("gap", .3), 0, 1.5):
        bad.append("gap must be between 0 and 1.5 seconds")


class Check:
    def __init__(self, folder, job, clips, ch, bad):
        self.d, self.j, self.clips, self.ch, self.bad = folder, job, clips, ch, bad
        self.tempo = job["voice"].get("tempo", ch["tempo"]) if isinstance(job["voice"], dict) else ch["tempo"]

    def no(self, what):
        self.bad.append(what)

    def clip(self, where, k):
        if not CLIP.fullmatch(str(k)):
            self.no(f"{where}: '{k}' is not a YouTube id")
        elif k not in self.clips:
            self.no(f"{where}: the clip {k} is not on this PC")

    def picture(self, where, name):
        f = self.d / "pictures" / str(name)
        if not PICTURE.fullmatch(str(name)):
            self.no(f"{where}: '{name}' is not a plain picture name like rule1.png")
        elif not f.is_file() or f.is_symlink():
            self.no(f"{where}: {name} is not in the pictures folder")
        else:
            from PIL import Image
            try:
                with Image.open(f) as im:
                    im.verify()
            except Exception:  # noqa: BLE001 - whatever is wrong with it, it does not open
                self.no(f"{where}: {name} does not open as a picture")

    def shot(self, where, s) -> float:
        """Checks one shot; returns how many seconds it can fill."""
        if not isinstance(s, dict) or set(s) - SHOT or ("clip" in s) == ("picture" in s):
            self.no(f"{where}: a shot is a clip with from and to, or a picture")
            return 0
        if "seconds" in s and not _num(s["seconds"], .04, 60):
            self.no(f"{where}: seconds must be more than 0")
        if s.get("push", "in") not in ("in", "out", "none"):
            self.no(f"{where}: push is in, out or none")
        if "freeze" in s and not (isinstance(s["freeze"], int) and 0 <= s["freeze"] <= 12):
            self.no(f"{where}: freeze is 0 to 12 frames")
        if "picture" in s:
            self.picture(where, s["picture"])
            return 99
        self.clip(where, s["clip"])
        if not _num(s.get("from"), 0) or not _num(s.get("to"), 0) or s["to"] - s["from"] < .04:
            self.no(f"{where}: a shot of {s['clip']} needs from and to in seconds, with to after from")
            return 0
        return s["to"] - s["from"]

    def lines(self):
        L, seen, chars = self.j["lines"], set(), 0
        cards = self.ch["engine"] == "cards"
        for n, x in enumerate(L, 1):
            if not isinstance(x, dict) or not ID.fullmatch(str(x.get("id", ""))):
                self.no(f"line {n} has no id of up to 12 letters and digits")
                continue
            i, w = x["id"], f"line {x['id']}"
            if i in seen:
                self.no(f"{w} is there twice")
            seen.add(i)
            kind = [k for k in KINDS if k in x]
            if len(kind) != 1:
                self.no(f"{w} must be one of: say, show, card, picture")
                continue
            odd = sorted(set(x) - {"id"} - KINDS[kind[0]] - STYLE)
            if odd:
                self.no(f"{w}: not part of the format: {', '.join(odd)}")
            for k in STYLE & set(x):
                if not isinstance(x[k], (str, int, float)):
                    self.no(f"{w}: {k} must be words, as the format says")
            getattr(self, "_" + kind[0])(w, x, cards)
            if "say" in x:
                chars += len(str(x["say"]))
        if chars == 0:
            self.no("the script has no spoken line")
        if chars > places.VIDEO_CHARACTERS:
            self.no(f"the script is {chars:,} characters. One video may use {places.VIDEO_CHARACTERS:,}")
        if not any("card" in x for x in L if isinstance(x, dict)):
            self.no("there is no card, so the video would have no chapters")
        if not cards:                               # the painter's own check of every label, with stand-in timings
            self._style()

    def _style(self):
        from ..production import finish
        t, beats, plan = 0.0, [], []
        for x in self.j["lines"]:
            d = 60.0
            beats.append({"id": x["id"], "text": "", "params": {k: str(v) for k, v in x.items() if k in STYLE}})
            plan.append({"id": x["id"], "t0": t, "t1": t + d, "treatment": "title_card" if "card" in x else "bite" if "show" in x else "footage"})
            t += d
            try:
                finish.layout({"fps": 24, "frames": 1440, "size": [1920, 1080], "duration": 60.0, "audio": [], "beats": [{**plan[-1], "t0": 0.0, "t1": 60.0}], "segments": []},
                              [beats[-1]], {}, {"board": False, "counter": self.j.get("look", {}).get("counter", "")})
            except (finish.FinishError, ValueError) as e:
                self.no(f"line {x['id']}: {e}")

    def _say(self, w, x, cards):
        t = x["say"]
        if not isinstance(t, str) or not t.strip() or "\n" in t or len(t) > 1200:
            self.no(f"{w}: the words must be one line of up to 1,200 characters")
            return
        if not _num(x.get("hold", 0), 0, 5):
            self.no(f"{w}: hold is 0 to 5 seconds")
        if cards:
            return self.scenes(w, x, t.split())
        shots, spare = x.get("shots") or [], x.get("spare") or []
        if not shots:
            self.no(f"{w} has no shots")
            return
        room = sum([self.shot(f"{w}, shot {k}", s) for k, s in enumerate(shots, 1)] + [self.shot(f"{w}, spare {k}", s) for k, s in enumerate(spare, 1)])
        after = 0
        for k, s in enumerate(shots):
            if isinstance(s, dict) and s.get("on"):
                p = find_phrase(t.split(), s["on"], after)
                if p is None:
                    self.no(f"{w}: the words '{s['on']}' are not in it, or come before the shot ahead of them")
                else:
                    after = p
        need = len(t) / WORDS_PER_SECOND_CHARS / self.tempo
        if not any("seconds" in s for s in shots if isinstance(s, dict)) and room < need * 1.08:
            self.no(f"{w} takes about {need:.1f} seconds to say and its shots fill only {room:.1f}. Give it longer shots, more of them, or spare ones")

    def _show(self, w, x, cards):
        s = x["show"]
        if not isinstance(s, dict) or set(s) - {"clip", "ranges", "freeze"} or not s.get("ranges"):
            self.no(f"{w}: show needs a clip and its ranges")
            return
        self.clip(w, s.get("clip"))
        tot = 0
        for r in s["ranges"]:
            if not (isinstance(r, list) and len(r) == 2 and all(_num(v, 0) for v in r) and .2 <= r[1] - r[0] <= 15):
                self.no(f"{w}: each range is [from, to] in seconds, 0.2 to 15 seconds long")
                return
            tot += r[1] - r[0]
        for k, q in enumerate(x.get("shots") or [], 1):
            self.shot(f"{w}, shot {k}", q)
        for c in x.get("captions") or []:
            if not (isinstance(c, list) and len(c) == 3 and str(c[0]).strip() and _num(c[1], 0) and _num(c[2], 0) and c[1] < c[2] <= tot + .3) or "|" in str(c[0]) or "@" in str(c[0]):
                self.no(f"{w}: each caption is [words, from, to] in seconds from the start of the line")
                return
        if not x.get("captions"):
            self.no(f"{w} has no captions. Every show line needs its words on screen")
        for m in x.get("mute") or []:
            if not (isinstance(m, list) and len(m) == 2 and _num(m[0], 0) and _num(m[1], 0)):
                self.no(f"{w}: mute is a list of [from, to]")
        if cards:
            self.scenes(w, x, [])

    def _card(self, w, x, cards):
        c = x["card"]
        if not isinstance(c, dict) or set(c) - {"label", "title", "sub"} or not c.get("title"):
            self.no(f"{w}: a card needs a title, and if wanted a label")
        if "seconds" in x and not _num(x["seconds"], 0, 6):
            self.no(f"{w}: seconds must be 0 to 6")
        if x.get("scenes"):
            self.scenes(w, x, [])

    def _picture(self, w, x, cards):
        if cards:
            self.no(f"{w}: this channel puts pictures inside scenes")
            return
        self.picture(w, x["picture"])
        if not _num(x.get("seconds", 1.6), .3, 12):
            self.no(f"{w}: seconds must be 0.3 to 12")

    def scenes(self, w, x, words):
        S = x.get("scenes") or []
        if not S:
            self.no(f"{w} has no scenes, and this channel draws every line as scenes")
        after = 0
        from .cards import COLOURS, FONTS, icons
        for k, s in enumerate(S, 1):
            q = f"{w}, scene {k}"
            if not isinstance(s, dict) or set(s) - {"on", "after", "background", "sweep", "elements"} or not s.get("elements"):
                self.no(f"{q}: a scene has elements, and if wanted on, after, background and sweep")
                continue
            if s.get("background", "ink") not in ("ink", "orange", "red", "blur"):
                self.no(f"{q}: background is ink, orange, red or blur")
            if s.get("background") == "blur" and not any("clip" in e for e in s["elements"] if isinstance(e, dict)):
                self.no(f"{q}: a blurred background needs a clip in the scene")
            if s.get("on"):
                p = find_phrase(words, s["on"], after)
                if p is None:
                    self.no(f"{q}: the words '{s['on']}' are not in the line, or come before the scene ahead of them")
                else:
                    after = p
            elif k > 1 and not _num(s.get("after"), .1):
                self.no(f"{q} needs to know when it starts: on (words) or after (seconds)")
            for e in s["elements"]:
                kind = [z for z in ELEMENT if isinstance(e, dict) and z in e]
                if "clip" in kind:
                    kind = ["clip"]
                if len(kind) != 1 or set(e) - ELEMENT[kind[0]] - PLACE:
                    self.no(f"{q}: an element is one of {', '.join(ELEMENT)}, with the details the format lists")
                    continue
                if not all(_num(e.get(z, 0), -400, 2400) for z in ("x", "y")):
                    self.no(f"{q}: x and y are places on a 1920 by 1080 picture")
                if e.get("on") and words and find_phrase(words, e["on"]) is None:
                    self.no(f"{q}: the words '{e['on']}' are not in the line")
                for z in ("colour", "highlight"):
                    if z in e and e[z] not in COLOURS:
                        self.no(f"{q}: {z} is one of {', '.join(COLOURS)}")
                if e.get("font", "marker") not in FONTS:
                    self.no(f"{q}: font is one of {', '.join(FONTS)}")
                if kind[0] == "clip":
                    self.clip(q, e["clip"])
                    if not _num(e.get("from"), 0):
                        self.no(f"{q}: a clip needs the second it starts from")
                    b = e.get("box", [0, 1])
                    if not (isinstance(b, list) and len(b) == 2 and all(_num(v, 0, 1) for v in b) and b[1] - b[0] > .1):
                        self.no(f"{q}: box is [top, bottom] as shares of the clip's height")
                if kind[0] == "icon" and e["icon"] not in icons():
                    self.no(f"{q}: there is no icon called '{e['icon']}'")
                if kind[0] == "picture":
                    self.picture(q, e["picture"])
                if kind[0] == "panel" and not (isinstance(e["panel"], list) and len(e["panel"]) == 2 and all(_num(v, 20, 1920) for v in e["panel"])):
                    self.no(f"{q}: a panel is [width, height]")

    def thumbnails(self):
        from . import thumbs
        T = self.j["thumbnails"]
        if not isinstance(T, list) or not 1 <= len(T) <= 3:
            self.no("thumbnails: one to three, the first with the role Upload")
            return
        if not str(T[0].get("role", "")).lower().startswith("upload"):
            self.no("the first thumbnail must have the role Upload")
        names = [t.get("file") for t in T]
        if len(set(names)) != len(names):
            self.no("two thumbnails have the same file name")
        for t in T:
            for p in thumbs.problems(t):
                self.no(f"thumbnail {t.get('file', '(no name)')}: {p}")
            for s in thumbs.sources(t):
                if "clip" in s:
                    self.clip(f"thumbnail {t.get('file')}", s["clip"])
                else:
                    self.picture(f"thumbnail {t.get('file')}", s["picture"])

    def post(self):
        p = self.j["post"]
        if not isinstance(p, dict) or set(p) - {"description", "tags", "settings", "pinned", "before", "chapters", "opening"}:
            self.no("post holds: description, tags, settings, pinned, before, chapters, opening")
            return
        d, tags = p.get("description", ""), p.get("tags", [])
        if not isinstance(d, str) or "{chapters}" not in d:
            self.no("the description must have {chapters} on the line where the chapter times go")
        elif len(d.encode()) > 4200 or re.search("[<>]", d):
            self.no("the description is too long with its chapters, or has < or > in it")
        if not isinstance(tags, list) or not tags or any(not isinstance(t, str) or "," in t for t in tags) or len(", ".join(map(str, tags))) > 500:
            self.no("tags: a list of words that is under 500 characters together")
        ids = {x["id"] for x in self.j["lines"] if isinstance(x, dict) and "card" in x}
        for k in p.get("chapters", {}):
            if k not in ids:
                self.no(f"post: there is no card {k} to name a chapter after")
