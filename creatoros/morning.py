"""The morning page: what is ready to schedule, with everything to paste, and what is late or at risk this week.

The owner's controls are on this page too (control.py). It reads the same files as the posting plan and changes none of them:

    episodes/_plan/plan.json          the slots (through postplan)
    episodes/<slug>/*_FINAL.mp4       the finished video
    episodes/<slug>/review.json       the stand-in's verdicts on that exact file (through postplan)
    episodes/<slug>/POST-PACK.md      title, description, tags and settings to paste
    episodes/<slug>/THUMB_*           the thumbnails the post pack names
    episodes/_claims/<channel>-<day>.txt   which build is working on a slot

A video is ready only when every check below was made and passed. A check that is missing, failed or still being made
shows as not ready, and says which one. Nothing here uploads, approves or schedules anything.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import pathlib
import re
import threading
from zoneinfo import ZoneInfo

from . import auth, postplan, studio

log = logging.getLogger("creatoros.morning")
DAYS = 7                       # the "late or at risk" window
LATE_HOURS = 24                # a video must be finished by the night before its slot
SETTLE_SECONDS = 60            # a file that changed this recently may still be being copied
SLACK = dt.timedelta(minutes=10)     # the checker writes its verdict while the last files are being saved
IMAGE = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
THUMB_MAX = 2 * 1024 * 1024    # YouTube refuses a thumbnail over 2 MB
_lock, _busy = threading.Lock(), set()


def _tz():
    return ZoneInfo(os.environ.get("CREATOROS_TZ", "Australia/Sydney"))


def folder_label(slug: str) -> str:
    """Where the folder is on the PC. CreatorOS sees it under another name, so the PC's own is written out."""
    return os.environ.get("CREATOROS_EPISODES_LABEL", r"CreatorOS\phase0\episodes") + "\\" + slug


# -- the finished file and its fingerprint --------------------------------------------------------------

def _cache_file():
    return studio.data_dir() / ".fingerprints.json"


def _stamp(f: pathlib.Path) -> list:
    s = f.stat()
    return [s.st_size, s.st_mtime_ns]


def fingerprint(f: pathlib.Path) -> str | None:
    """The SHA-256 of this file as it is now, if it has already been read; None if it has not."""
    got = studio._read(_cache_file(), {}).get(str(f))
    try:
        return got["sha"] if got and got["stamp"] == _stamp(f) else None
    except (OSError, KeyError, TypeError):
        return None


def read_fingerprint(f: pathlib.Path) -> str | None:
    """Read the whole file and remember its SHA-256. A file that changes while it is read is not remembered."""
    try:
        before, h = _stamp(f), hashlib.sha256()
        with open(f, "rb") as src:
            while b := src.read(1 << 20):
                h.update(b)
        if _stamp(f) != before:
            return None
        with _lock:
            c = _cache_file()
            c.parent.mkdir(parents=True, exist_ok=True)
            all_ = {k: v for k, v in studio._read(c, {}).items() if pathlib.Path(k).is_file()}
            all_[str(f)] = {"stamp": before, "sha": h.hexdigest()}
            t = c.with_suffix(f".{os.getpid()}.part")
            t.write_text(json.dumps(all_, indent=1))
            t.replace(c)
        return h.hexdigest()
    except OSError as e:
        log.warning("%s could not be read: %s", f, e)
        return None


def _read_soon(f: pathlib.Path) -> None:
    with _lock:
        if str(f) in _busy:
            return
        _busy.add(str(f))

    def go():
        try:
            read_fingerprint(f)
        finally:
            _busy.discard(str(f))
    threading.Thread(target=go, daemon=True).start()


def _finals(d: pathlib.Path) -> list[pathlib.Path]:
    return sorted(f for f in d.iterdir() if f.is_file() and not f.is_symlink() and f.name.endswith("_FINAL.mp4")) if d.is_dir() else []


def tick(root: pathlib.Path | None = None) -> int:
    """Read the finished files ahead of time, so the page does not wait for them."""
    root, n = root or postplan._root(), 0
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if studio.SLUG.fullmatch(d.name):
            for f in _finals(d):
                if fingerprint(f) is None and not _settling(f):
                    n += read_fingerprint(f) is not None
    return n


def _settling(f: pathlib.Path) -> bool:
    return dt.datetime.now().timestamp() - f.stat().st_mtime < SETTLE_SECONDS


# -- the post pack --------------------------------------------------------------------------------------

def read_pack(text: str) -> dict:
    """The parts of POST-PACK.md. What is not there stays empty; nothing is filled in."""
    head, parts, cur = [], {}, None
    for line in text.lstrip("\ufeff").replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            cur = line[3:].strip()
            parts[cur] = []
        elif cur is None:
            head.append(line)
        else:
            parts[cur].append(line)
    sec = {k.lower().split(" (")[0].strip(): "\n".join(v).strip() for k, v in parts.items()}
    bold = [m.groups() for m in (re.match(r"\*\*(.+?):?\*\*:?\s*(.*)", x) for x in head) if m]
    top = {k.lower(): v.strip() for k, v in bold}
    thumbs = {}
    for line in sec.get("thumbnails", "").splitlines():
        m = re.match(r"-\s*([^:]+):\s*(\S+\.(?:jpe?g|png))\s*$", line, re.I)
        if m:
            thumbs[m.group(1).strip()] = m.group(2)
    settings, pinned = [], ""
    for line in sec.get("settings", "").splitlines():
        x = line.strip().removeprefix("-").strip()
        if x.lower().startswith("pinned comment:"):
            pinned = x.split(":", 1)[1].strip()
            if len(pinned) > 1 and pinned[0] == pinned[-1] == '"':
                pinned = pinned[1:-1]
        elif x:
            settings.append(x)
    f = re.match(r"(\S+\.mp4)", top.get("file", ""))
    return {"file": f.group(1) if f else "", "slot": top.get("slot", ""), "title": " ".join(sec.get("title", "").split()),
            "description": sec.get("description", ""), "tags": " ".join(sec.get("tags", "").split()), "pinned": pinned,
            "settings": settings, "thumbs": thumbs,
            "first": [f"{k}: {v}" for k, v in bold if k.lower() not in ("file", "slot") and v]}


def pack_slot(s: str, tz) -> dt.datetime | None:
    """The time a post pack names: 'Mon 28 Dec 2026, 02:00 Sydney'."""
    m = re.search(r"(\d{1,2}) ([A-Z][a-z]{2})[a-z]* (\d{4}),? (\d{1,2}):(\d{2})", s)
    try:
        return dt.datetime.strptime(" ".join(m.groups()), "%d %b %Y %H %M").replace(tzinfo=tz) if m else None
    except ValueError:
        return None


# -- one slot -------------------------------------------------------------------------------------------

def folder(slug: str | None) -> pathlib.Path | None:
    """The episode's own folder. A slug from the plan is only ever a plain name, never a path."""
    if not slug or not studio.SLUG.fullmatch(slug):
        return None
    d = postplan._root() / slug
    return d if d.is_dir() and not d.is_symlink() else None


def claim(channel: str, at: dt.datetime) -> str:
    """What the build working on this slot last wrote, if one has claimed it and is not done."""
    f = postplan._root() / "_claims" / f"{channel.lower().replace(' ', '-')}-{at.astimezone(_tz()):%Y-%m-%d}.txt"
    try:
        lines = [x.strip() for x in f.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    except (OSError, UnicodeDecodeError):
        return ""
    return "" if not lines or "DONE" in lines[-1] else lines[-1][:200]


def _made_here(conn, slug):
    """The video CreatorOS itself made for this slot: (production id, sha) or None."""
    j = studio.job(slug)
    if j.get("state") != "started":
        return None
    p = conn.execute("select p.id, p.status, a.sha256 from production p left join artefact a on a.id = p.final_artefact_id where p.id = %s",
                     (j["production"],)).fetchone()
    return p if p and p["status"] == "done" and p["sha256"] else None


def look(conn, s: dict, channel: str) -> dict:
    """Everything that must be true before a video can be scheduled, each checked now: [(what, passed, detail)]."""
    d, checks = folder(s["slug"]), []
    out = {"slot": s, "channel": channel, "checks": checks, "ready": False, "pack": None, "thumbs": [], "verdicts": {}, "file": None, "review": None,
           "warn": [], "sha": None}

    def need(what, ok, detail=""):
        checks.append((what, bool(ok), detail))
        return bool(ok)
    if not s["slug"]:
        need("Topic", False, "No topic has been chosen for this slot yet.")
        return out
    # 1. one finished file, fully written
    finals = _finals(d) if d else []
    if len(finals) > 1:
        need("Finished video", False, "There is more than one finished file in the folder: " + ", ".join(f.name for f in finals))
    elif finals:
        f = finals[0]
        out["file"] = f.name
        sha = fingerprint(f)
        if f.stat().st_size == 0:
            need("Finished video", False, f"{f.name} is empty.")
        elif sha is None and _settling(f):
            need("Finished video", False, f"{f.name} was saved less than a minute ago. Reload in a minute.")
        elif sha is None:
            _read_soon(f)
            need("Finished video", False, f"{f.name} is being read, to match it to the stand-in's check. Reload in a minute.")
        else:
            out["sha"] = sha
            need("Finished video", True, f.name)
    else:
        p = _made_here(conn, s["slug"])
        if p is None and s["outside"]:
            need("Finished video", False, "Made outside CreatorOS, and there is no finished file in its folder to check.")
        elif p is None:
            c = claim(channel, s["publish_at"])
            need("Finished video", False, "Not made yet." + (f" A build is on it: {c}" if c else ""))
        else:
            from .review import readiness
            out["sha"], out["review"] = p["sha256"], f"/review/{p['id']}"
            need("Finished video", True, "Made in CreatorOS")
            st = readiness.compute(conn, p["id"])["state"]
            need("Your approval", st == "approved", "" if st == "approved" else "CreatorOS made this one, so it needs your approval on its review page first.")
    if d is None or not (finals or out["sha"]):
        return out
    # 2. the stand-in, on that exact file
    for g, what in (("cut", "Stand-in: the cut"), ("package", "Stand-in: title and thumbnail")):
        v = postplan.verdict(conn, g, out["sha"])
        out["verdicts"][g] = v
        need(what, v and v["verdict"] == "GO",
             "This exact file has not been checked." if v is None else f"{v['verdict']}. {v['summary']}")
    # 3. the post pack
    try:
        text = (d / "POST-PACK.md").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        need("Post pack", False, "POST-PACK.md is missing or cannot be read.")
        return out
    pack = out["pack"] = read_pack(text)
    bad = [k for k in ("title", "description", "tags") if not pack[k]]
    bad = [f"it has no {k}" for k in bad]
    if len(pack["title"]) > 100:
        bad.append(f"the title is {len(pack['title'])} characters and YouTube allows 100")
    if len(pack["description"].encode()) > 5000:
        bad.append("the description is over YouTube's 5,000")
    if re.search("[<>]", pack["title"] + pack["description"]):
        bad.append("YouTube does not allow < or > in a title or description")
    if out["file"] and pack["file"] != out["file"]:
        bad.append(f"it is for {pack['file'] or 'no named file'}, not {out['file']}")
    need("Post pack", not bad, ("; ".join(bad)[:1].upper() + "; ".join(bad)[1:] + ".") if bad else "")
    # 4. the thumbnails it names
    bad, v = [], out["verdicts"]["package"]
    for role, name in pack["thumbs"].items():
        f = d / name
        if pathlib.PurePath(name).name != name or not f.is_file() or f.is_symlink():
            bad.append(f"{name} is not in the folder")
            continue
        out["thumbs"].append((role, name))
        if f.stat().st_size > THUMB_MAX:
            bad.append(f"{name} is over YouTube's 2 MB")
        if not _is_image(f):
            bad.append(f"{name} is not a picture that opens")
        if v and dt.datetime.fromtimestamp(f.stat().st_mtime, dt.timezone.utc) > v["reviewed_at"] + SLACK:
            bad.append(f"{name} was changed after the stand-in checked it")
    if not any(r.lower().startswith("upload") for r in pack["thumbs"]):
        bad.append("the post pack does not say which thumbnail to upload")
    need("Thumbnails", not bad, "; ".join(bad))
    # what to know, without holding it back
    at, tz = pack_slot(pack["slot"], _tz()), _tz()
    if at is None:
        out["warn"].append("The post pack names no slot time. Use the time shown here.")
    elif at != s["publish_at"]:
        out["warn"].append(f"The post pack says {at:%a %d %b, %H:%M}, but the plan says {s['publish_at'].astimezone(tz):%a %d %b, %H:%M}. Use the plan's.")
    if pack["title"] and pack["title"] != s["title"]:
        out["warn"].append(f"The plan calls it \"{s['title']}\". Paste the title below.")
    if v and dt.datetime.fromtimestamp((d / "POST-PACK.md").stat().st_mtime, dt.timezone.utc) > v["reviewed_at"] + SLACK:
        out["warn"].append("The post pack was edited after the stand-in checked it. Read it through before you paste it.")
    if len(pack["tags"]) > 500:
        out["warn"].append("The tags are over YouTube's 500 characters. Drop the last few.")
    out["ready"] = all(ok for _, ok, _ in checks)
    return out


def _is_image(f: pathlib.Path) -> bool:
    from PIL import Image
    try:
        with Image.open(f) as im:
            im.verify()
            return im.format in ("JPEG", "PNG")
    except Exception:  # noqa: BLE001 - whatever is wrong with it, it is not a usable picture
        return False


def on_youtube(conn, channel_id, x: dict) -> bool:
    """Whether CreatorOS has already seen a video with this title on the channel."""
    titles = {x["slot"]["title"].lower(), (x["pack"] or {}).get("title", "").lower()} - {""}
    return conn.execute("select 1 from publication where channel_id = %s and published_at is not null and lower(title) = any(%s) limit 1",
                        (channel_id, list(titles))).fetchone() is not None


def risk(x: dict, now: dt.datetime) -> tuple[str, str, str] | None:
    """(word, tone, why) for a slot that needs attention, or None."""
    at = x["slot"]["publish_at"]
    why = next((f"{w}: {t}" if t else f"{w} failed." for w, ok, t in x["checks"] if not ok), "")
    if at < now:
        return ("Slot passed", "warn", ("The video was ready. " if x["ready"] else "Made outside CreatorOS. ") + "CreatorOS has not seen it on YouTube. If it is not up, give it a new time.") \
            if x["ready"] or x["slot"]["outside"] else ("Late", "bad", "The slot has passed. " + why)
    if x["ready"] or at > now + dt.timedelta(days=DAYS):
        return None
    return ("Late" if at - now < dt.timedelta(hours=LATE_HOURS) else "At risk", "bad" if at - now < dt.timedelta(hours=LATE_HOURS) else "warn", why)


def gather(conn, me, now: dt.datetime | None = None) -> dict:
    """The page's facts, for the channels this person can reach."""
    now = now or dt.datetime.now(dt.timezone.utc)
    from . import control
    got, out = postplan.sync(conn), []
    marked = {k for k, v in control.current(conn)["videos"].items() if v.get("uploaded")}
    chans = [c for c in conn.execute("select id, name, youtube_channel_id from channel order by name").fetchall()
             if auth.may_reach_channel(conn, str(me["user_id"]), c["id"])]
    for c in chans:
        rows = conn.execute("select * from planned_slot where channel_id = %s and not dropped and publish_at > %s order by publish_at limit 40",
                            (c["id"], now - dt.timedelta(days=2))).fetchall()
        items = []
        for s in rows:
            x = look(conn, s, c["name"])
            x["seen"] = on_youtube(conn, c["id"], x)
            x["up"] = x["seen"] or s["slug"] in marked
            x["risk"] = None if x["up"] else risk(x, now)
            items.append(x)
        if items:
            out.append({"id": c["id"], "name": c["name"], "linked": bool(c["youtube_channel_id"] or conn.execute("select 1 from publication where channel_id = %s and published_at is not null"
                                                                                                    " limit 1", (c["id"],)).fetchone()), "items": items})
    return {"now": now, "problems": got["problems"], "plan": (postplan._root() / "_plan" / "plan.json").is_file(), "channels": out}


# -- the page -------------------------------------------------------------------------------------------

def _copy(U, what, text):
    return U.button(f"Copy {what}", size="sm", attrs=f' data-copy="{U.e(text)}"')


def _field(U, label, what, text, small=False):
    body = f"<b>{U.e(text)}</b>" if small else f'<pre style="white-space:pre-wrap;max-height:260px;overflow:auto;margin:0">{U.e(text)}</pre>'
    return (f'<div style="margin-top:14px"><div class="row" style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px">'
            f'<h4 style="margin:0">{U.e(label)}</h4>{_copy(U, what, text)}</div>{body}</div>')


def _card(U, x, linked) -> str:
    s, p, tz = x["slot"], x["pack"], _tz()
    where = folder_label(s["slug"])
    body = ""
    if not linked:
        body += U.callout("CreatorOS knows no YouTube channel for this yet", f"{x['channel']} has never been connected and has no published video on record. If the channel does not exist, create it first.", tone="warn")
    for w in p["first"]:
        k, _, v = w.partition(": ")
        body += U.callout(k, v[:1].upper() + v[1:], tone="warn")
    for w in x["warn"]:
        body += U.callout("Check this", w, tone="warn")
    thumbs = "".join(f'<figure style="margin:0"><a href="/api/v1/morning/{U.e(s["slug"])}/thumb/{U.e(n)}" target="_blank" rel="noopener"><img loading="lazy" alt="{U.e(role)}: {U.e(n)}"'
                     f' src="/api/v1/morning/{U.e(s["slug"])}/thumb/{U.e(n)}" style="width:100%;border-radius:8px;display:block"></a>'
                     f'<figcaption class="meta" style="margin-top:4px"><b>{U.e(role)}</b>: {U.e(n)}</figcaption></figure>' for role, n in x["thumbs"])
    body += f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;margin:12px 0">{thumbs}</div>'
    file = U.raw(f"<code>{U.e(x['file'])}</code>") if x["file"] else U.link(x["review"], "Open it in CreatorOS")
    body += U.kv([("Video", file), ("Folder", U.raw(f"<code>{U.e(where)}</code> " + _copy(U, "folder", where)))])
    body += _field(U, "Title", "title", p["title"], small=True) + _field(U, "Description", "description", p["description"]) + _field(U, "Tags", "tags", p["tags"])
    if p["pinned"]:
        body += _field(U, "Pinned comment", "comment", p["pinned"], small=True)
    if p["settings"]:
        body += '<div style="margin-top:14px"><h4>Settings</h4><ul>' + "".join(f"<li>{U.e(z)}</li>" for z in p["settings"]) + "</ul></div>"
    v = x["verdicts"]
    rows = [[{"cut": "The cut", "package": "Title and thumbnail"}[g], U.badge(v[g]["verdict"], "ok"), v[g]["summary"], v[g]["not_checked"] or "Nothing listed"] for g in ("cut", "package")]
    body += '<div style="margin-top:14px"><h4>Stand-in</h4>' + U.table(["Check", "Verdict", "Why", "Could not check"], rows, dense=True) + "</div>"
    at = s["publish_at"].astimezone(tz)
    return U.card(U.raw(body), title=p["title"], ic="calendar", sub=f"{at:%A %-d %B, %H:%M} Sydney", actions=U.badge("Ready to schedule", "ok"), id=s["slug"], level=3)


def page(conn, me) -> str:
    from . import control
    from .ui import components as U
    control.take_answers(conn)
    g, tz = gather(conn, me), _tz()
    now = g["now"].astimezone(tz)
    items = [(c, x) for c in g["channels"] for x in c["items"]]
    ready = sorted([(c, x) for c, x in items if x["ready"] and not x["up"] and x["slot"]["publish_at"] > g["now"]], key=lambda y: y[1]["slot"]["publish_at"])
    risky = sorted([(c, x) for c, x in items if x["risk"]], key=lambda y: y[1]["slot"]["publish_at"])
    late = sum(x["risk"][0] == "Late" for _, x in risky)
    out = U.header("Morning", eyebrow=f"{now:%A %-d %B, %H:%M} Sydney",
                   lede="Every video, where it stands, and what you can do about it. You upload finished ones yourself: set them to Private, "
                        "wait for YouTube's copyright check, then set the time.", actions=U.button("Posting plan", ic="calendar", href="/schedule"))
    for p in g["problems"]:
        out += U.callout("Not read", p, tone="bad")
    if not g["plan"]:
        out += U.callout("The posting plan file is missing", "Nothing below can be trusted to be complete until episodes/_plan/plan.json is back.", tone="bad")
    if not items:
        return out + U.empty("No slots planned", "The weekly scan fills the plan, and the slots appear here by themselves.", ic="calendar")
    first = ready[0][1] if ready else None
    out += U.grid(U.stat("Ready to schedule", U.num(len(ready)), sub=f"next: {first['slot']['publish_at'].astimezone(tz):%a %-d %b, %H:%M}" if first else "nothing has passed every check", ic="circle-check"),
                  U.stat("Late", U.num(late), sub=f"under {LATE_HOURS} hours to go, or the slot has passed", ic="octagon-alert", tone="bad" if late else ""),
                  U.stat("At risk", U.num(len(risky) - late), sub=f"in the next {DAYS} days, not ready yet", ic="triangle-alert", tone="warn" if len(risky) > late else ""), cols=3)
    out += '<div style="height:16px"></div>' + control.top(conn, me, g) + control.board(conn, g)
    if ready:
        rows = [[f"{x['slot']['publish_at'].astimezone(tz):%a %-d %b, %H:%M}", c["name"], U.link("#" + x["slot"]["slug"], x["pack"]["title"])] for c, x in ready]
        out += U.section("Ready to schedule", U.card(U.table(["Slot (Sydney)", "Channel", "Video"], rows), flush=True), sub="In order. Click one to jump to its text and thumbnails.")
    rows = [[f"{x['slot']['publish_at'].astimezone(tz):%a %-d %b, %H:%M}", c["name"], x["slot"]["title"], U.badge(x["risk"][0], x["risk"][1]), x["risk"][2], x["slot"]["note"]] for c, x in risky]
    out += U.section(f"Late or at risk, next {DAYS} days", U.card(U.table(["Slot (Sydney)", "Channel", "Video", "State", "What is missing", "Note in the plan"], rows,
                                                                          empty_state=U.empty("Nothing is late or at risk", f"Every slot in the next {DAYS} days has a video that passed every check.", ic="circle-check", compact=True)), flush=True))
    for c in g["channels"]:
        mine = [x for d, x in ready if d is c]
        body = "".join(_card(U, x, c["linked"]) + '<div style="height:16px"></div>' for x in mine)
        up = [x for x in c["items"] if x["up"]]
        if not mine:
            nxt = next((x for x in c["items"] if x["slot"]["publish_at"] > g["now"]), None)
            body = U.callout("Nothing ready for this channel", f"Next slot: {nxt['slot']['publish_at'].astimezone(tz):%A %-d %B, %H:%M}, {nxt['slot']['title']}." if nxt else "No slot is planned.", tone="info")
        if up:
            for word, rows in (("Already on YouTube", [x for x in up if x["seen"]]), ("You marked as uploaded", [x for x in up if not x["seen"]])):
                if rows:
                    body += U.callout(word, ", ".join(x["slot"]["title"] for x in rows) + ".", tone="ok")
        half = [x for x in c["items"] if not x["ready"] and not x["up"] and x["sha"]]
        for x in half:                                     # a finished file that did not pass: say exactly what stopped it
            body += U.card(U.table(["Check", "Result", "Detail"], [[w, U.badge("Passed", "ok") if ok else U.badge("Not passed", "bad"), t] for w, ok, t in x["checks"]], dense=True),
                           title=x["slot"]["title"], sub=f"{x['slot']['publish_at'].astimezone(tz):%a %-d %b, %H:%M}", actions=U.badge("Not ready", "bad"), flush=True, level=3)
        out += U.section(c["name"], body)
    return out


def mount(app, *, person):
    from fastapi import Depends, HTTPException
    from fastapi.responses import FileResponse, HTMLResponse
    from .ui.web import render

    @app.get("/", response_class=HTMLResponse)
    def morning(p=Depends(person, scope="function")):
        conn, me = p
        return render(conn, str(me["user_id"]), title="Morning", body=page(conn, me), active="morning")

    @app.get("/api/v1/morning/{slug}/thumb/{name}")
    def thumb(slug: str, name: str, p=Depends(person, scope="function")):
        conn, me = p
        d = folder(slug)
        chans = conn.execute("select distinct channel_id from planned_slot where slug = %s and not dropped", (slug,)).fetchall()
        f = next((f for f in d.iterdir() if f.name == name and f.suffix.lower() in IMAGE and f.is_file() and not f.is_symlink()), None) if d else None
        if f is None or not any(auth.may_reach_channel(conn, str(me["user_id"]), c["channel_id"]) for c in chans):
            raise HTTPException(404, "no such thumbnail")
        return FileResponse(f, media_type=IMAGE[f.suffix.lower()], headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})
