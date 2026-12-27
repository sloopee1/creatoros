"""Episodes and Clips: the two pages that let a clip video be made entirely from CreatorOS.

Episodes  a script with its details, either left in the episodes folder on this PC or written on the page. The page says
          what is missing and what the voice will use before anything starts; Make registers the clips and starts it.
Clips     search every spoken line of the clips held, watch them, and ask for more official uploads.

CreatorOS never contacts YouTube here and holds no downloader. A request for a clip is one line in a text file; the
separate clip fetcher picks it up under its own limits. Clips stay "commentary use" and need the owner's sign-off.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import pathlib
import re
import sqlite3
import threading
import uuid

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from . import auth, clock, db, postplan
from .production import episode, voice

log = logging.getLogger("creatoros.studio")
BOOT = uuid.uuid4().hex                             # a job from an earlier start of the app is no longer running
_jobs = threading.Lock()
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
SHOWS = {"dexter": "Dexter", "avatar": "Avatar", "invincible": "Invincible", "spongebob": "SpongeBob", "jjk": "Jujutsu Kaisen", "other": "Something else"}


def _p(env, default):
    return pathlib.Path(os.environ.get(env, default))


def data_dir():
    return _p("CREATOROS_DATA", "/data") / "episodes"


def clip_root():
    return _p("CREATOROS_CLIPS", "/clips")


# ---------- clips

def library() -> dict[str, pathlib.Path]:
    """Every source video held, by the name a script uses for it."""
    out = {}
    root = clip_root()
    if root.is_dir():
        for f in sorted(root.rglob("*.mp4")):
            rel = "/" + f.relative_to(root).as_posix()
            if re.fullmatch(r"[\w-]{11}", f.stem) and re.search(r"/src[^/]*/|/library/", rel):
                out.setdefault(episode.key_for(f), f)
    return out


def _store_db():
    f = _p("CREATOROS_CLIP_STORE", "/clip-store") / "clips.sqlite"
    if not f.is_file():
        return None
    c = sqlite3.connect(f"file:{f}?mode=ro&immutable=1", uri=True)
    c.row_factory = sqlite3.Row
    return c


def search(words: str, limit: int = 60) -> list[dict]:
    c = _store_db()
    terms = re.findall(r"[\w']+", words)
    if c is None or not terms:
        return []
    try:
        return [dict(r) for r in c.execute(
            "select line.text, line.start, line.stop, clip.id, clip.title, clip.file from line join clip on clip.id = line.clip"
            " where line match ? order by rank limit ?", (" ".join(f'"{t}"' for t in terms), limit))]
    finally:
        c.close()


def clip_list() -> list[dict]:
    c = _store_db()
    if c is None:
        return []
    try:
        return [dict(r) for r in c.execute("select id, title, channel, seconds, file, transcribed from clip order by title")]
    finally:
        c.close()


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def waiting() -> list[str]:
    try:
        t = (clip_root() / "queue.txt").read_text(encoding="utf-8-sig")
    except OSError:
        return []
    return [x.strip() for x in t.splitlines() if x.strip().startswith("http")]


def request_clips(links: str, show: str) -> int:
    """Leaves links for the separate fetcher. Only plain YouTube video links, and only what is neither held nor waiting."""
    if show not in SHOWS:
        raise ValueError("choose a show")
    ids, bad = [], []
    for x in links.split():
        m = re.fullmatch(r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:[^#\s]*&)?v=|shorts/)|youtu\.be/)([\w-]{11})(?:[?&#]\S*)?", x)
        (ids if m else bad).append(m.group(1) if m else x)
    if bad:
        raise ValueError(f"not a YouTube video link: {bad[0][:80]}")
    have, queued = {f.stem for f in library().values()}, "\n".join(waiting())
    new = [i for i in dict.fromkeys(ids) if i not in have and i not in queued]
    if new:
        d = _p("CREATOROS_CLIP_REQUESTS", "/clip-requests")
        if not d.is_dir():
            raise ValueError("the clip fetcher's request folder is not set up on this PC; run UPDATE.cmd")
        name = f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
        (d / f"{name}.part").write_text("".join(f"https://www.youtube.com/watch?v={i} | tvclips/library/{show}\r\n" for i in new))
        (d / f"{name}.part").rename(d / f"{name}.txt")
    return len(new)


# ---------- episodes

def _folders() -> dict[str, pathlib.Path]:
    out = {}
    for root in (_p("CREATOROS_EPISODES", "/episodes"), data_dir()):
        if root.is_dir():
            for d in sorted(root.iterdir()):
                if SLUG.fullmatch(d.name) and (d / "episode.json").is_file() and (d / "script.txt").is_file():
                    out[d.name] = d
    return out


def load(slug: str) -> dict | None:
    d = _folders().get(slug)
    if d is None:
        return None
    e = _read(d / "episode.json", {})
    return {"slug": slug, "dir": d, "title": str(e.get("title") or slug), "channel": str(e.get("channel") or ""), "note": str(e.get("note") or ""),
            "hd": e.get("hd", True) is not False, "script": (d / "script.txt").read_text(encoding="utf-8-sig")}


def prepared(ep) -> bool:
    """Left in the episodes folder for the owner, not written by them on the page."""
    return ep["dir"].parent != data_dir()


def _spec(conn, channel):
    ch = conn.execute("select id, profile from channel where lower(name) = lower(%s)", (channel,)).fetchone()
    return (ch, ((ch["profile"] or {}).get("creatoros") or {}).get("voice")) if ch else (None, None)


def check(conn, ep, lib=None) -> dict:
    """What stands between this script and a video, and how many voice characters it would use. Starts nothing."""
    from .production.steps_common import parse_script
    from .production.registry import load_all
    load_all()
    problems = []
    try:
        r = parse_script(ep["script"], "footage")
        beats, errs = r.get("beats", []), r.get("errors", [])
    except ValueError as e:
        beats, errs = [], [str(e)]
    problems += errs[:5]
    if not beats and not errs:
        problems.append("the script has no lines")
    lib = library() if lib is None else lib
    own = {episode.key_for(f): f for f in (ep["dir"] / "clips").iterdir() if f.suffix.lower() in episode.VIDEO} if (ep["dir"] / "clips").is_dir() else {}
    files = {k: own.get(k) or lib.get(k) for k in sorted(episode.used_keys(ep["script"]))}
    missing = [k for k, f in files.items() if f is None]
    if missing:
        problems.append(f"{len(missing)} clip(s) not on this PC yet: {', '.join(missing[:8])}")
    ch, spec = _spec(conn, ep["channel"])
    if ch is None:
        problems.append(f"no channel called {ep['channel'] or '(blank)'}")
    elif not spec:
        problems.append(f"{ep['channel']} has no voice chosen")
    checked = postplan.verdict(conn, "script", postplan.script_sha(ep["script"]))
    if prepared(ep) and (checked is None or checked["verdict"] != "GO"):      # your own scripts are yours to make; a prepared one must pass
        problems.append("the stand-in has not passed this script yet" if checked is None else f"the stand-in wants a fix: {checked['summary']}")
    if prepared(ep) and ch is not None and (own_template := postplan.template_problem(conn, ch["id"])):
        problems.append(own_template)
    silent = [b["id"] for b in beats if b.get("treatment") == "bite" and not b["params"].get("say") and not b["params"].get("say_none")]
    lines = [b["text"] for b in beats if b.get("kind") == "N" and b.get("text")]
    saved = [_p("CREATOROS_VOICE_SAVED", "/data/voice-saved"), ep["dir"] / "voice"]
    new = [t for t in lines if spec and not any((d / f"{voice.saved_key(t, spec)}.wav").is_file() for d in saved)]
    return {"problems": problems, "files": files, "lines": len(lines), "new_characters": sum(map(len, new)), "new_lines": len(new), "checked": checked, "silent": silent, "channel_id": ch["id"] if ch else None}


def job(slug) -> dict:
    j = _read(data_dir() / ".jobs" / f"{slug}.json", {})
    if j.get("state") == "preparing" and j.get("boot") != BOOT:
        return {**j, "state": "failed", "error": "CreatorOS was restarted while it was getting the clips ready. Press Make again."}
    return j


def _set(slug, **kw):
    d = data_dir() / ".jobs"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{slug}.part").write_text(json.dumps({"boot": BOOT, "at": dt.datetime.now(dt.timezone.utc).isoformat(), **kw}))
    (d / f"{slug}.part").replace(d / f"{slug}.json")


def make(dsn, store, ws, slug: str, person: str) -> None:
    """Registers the clips the script uses, brings over lines already voiced, and starts the production. Safe to repeat."""
    try:
        ep = load(slug)
        with db.connect(dsn) as conn, db.tenant(conn, ws):
            c = check(conn, ep)
            if c["problems"]:
                raise ValueError("; ".join(c["problems"]))
            saved = _p("CREATOROS_VOICE_SAVED", "/data/voice-saved")
            for f in sorted((ep["dir"] / "voice").glob("*")) if (ep["dir"] / "voice").is_dir() else []:
                if f.suffix in (".wav", ".json"):       # the prepared take wins, so a corrected line replaces an older one
                    saved.mkdir(parents=True, exist_ok=True)
                    (saved / f"{f.name}.part").write_bytes(f.read_bytes())
                    (saved / f"{f.name}.part").replace(saved / f.name)
            actor = ("person", person)
            assets = {k: episode.register(conn, store, ws, f, ep["note"] or "Official upload; short excerpts; commentary use", actor) for k, f in c["files"].items()}
            pid = episode.launch(conn, store, ws, script=ep["script"], assets=assets, title=ep["title"], channel=ep["channel"], actor=actor,
                                 params={"width": 1920, "height": 1080} if ep["hd"] else None)
        _set(slug, state="started", production=str(pid))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - it runs in the background; the page must say what went wrong
        log.exception("episode %s was not started", slug)
        _set(slug, state="failed", error=str(e)[:500])


class EpisodeReq(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    channel: str = Field(min_length=1, max_length=200)
    script: str = Field(min_length=3, max_length=100000)


class ClipReq(BaseModel):
    links: str = Field(min_length=11, max_length=20000)
    show: str


# ---------- pages

def _clock(s):
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _state(conn, ep, c):
    """(badge text, tone, link to the video or None)"""
    j = job(ep["slug"])
    if j.get("state") == "preparing":
        return "Getting the clips ready", "info", None
    if j.get("state") == "started":
        p = conn.execute("select id, status from production where id = %s", (j["production"],)).fetchone()
        if p:
            if p["status"] == "done":
                v = postplan.video_state(conn, p["id"])
                word, tone = (("Made, ready to review", "ok") if v["passed"] or not v["needed"] else ("Stand-in wants fixes", "bad") if v["bad"]
                              else ("Made, waiting for the stand-in", "info"))
                return word, tone, f"/review/{p['id']}"
            word, tone = { **dict.fromkeys(("failed", "blocked", "held"), ("Stopped", "bad"))}.get(p["status"], ("Being made", "info"))
            return word, tone, f"/review/{p['id']}"
    if c["channel_id"] and conn.execute("select 1 from publication where channel_id = %s and published_at is not null and lower(title) = lower(%s)", (c["channel_id"], ep["title"])).fetchone():
        return "On YouTube already", "ok", None
    if j.get("state") == "failed" and not c["problems"]:
        return "Did not start", "bad", None
    return ("Not ready", "warn", None) if c["problems"] else ("Ready to make", "ok", None)


def _make_button(U, ep, c, again):
    n = c["new_characters"]
    cost = (f"The voice will use about {n:,} of your prepaid ElevenLabs characters for {c['new_lines']} new lines. It stops rather than charge you more."
            if n else "Every line is already voiced, so this uses no ElevenLabs characters.")
    return U.button("Make it again" if again else "Make this video", ic="clapperboard", kind="" if again else "primary", act=f"/api/v1/episodes/{ep['slug']}/make",
                    done="Started. CreatorOS is making it now.", disabled=bool(c["problems"]),
                    confirm={"title": f"Make \"{ep['title']}\"?", "body": cost + " Nothing is published. This PC does the work, so leave it on.", "confirmLabel": "Make it"})


def _seen(conn, me):
    """Episodes this person may see: those of channels they can reach, and those whose channel does not exist yet."""
    out = []
    for slug in _folders():
        ep = load(slug)
        ch, _ = _spec(conn, ep["channel"])
        if ch is None or auth.may_reach_channel(conn, str(me["user_id"]), ch["id"]):
            out.append(ep)
    return out


def episodes_body(conn, me) -> str:
    from .ui import components as U
    chans = [c["name"] for c in conn.execute("select id, name from channel order by name") if auth.may_reach_channel(conn, str(me["user_id"]), c["id"])]
    new = U.button("New script", ic="plus", act="/api/v1/episodes", done="Saved. Open it to check and make it.", form={
        "title": "New script", "body": "Write or paste a script. Name a clip by its YouTube ID, for example N[footage from=c74U_PQ8ykI at=30-36]: The line.",
        "fields": [{"name": "title", "label": "Title", "min": 1}, {"name": "channel", "label": "Channel", "type": "select", "options": [[n, n] for n in chans]},
                   {"name": "script", "label": "Script, one line each", "type": "textarea"}]}) if chans else ""
    lib, rows = library(), []
    for ep in _seen(conn, me):
        c = check(conn, ep, lib)
        word, tone, url = _state(conn, ep, c)
        rows.append([U.link(f"/episodes/{ep['slug']}", ep["title"]), ep["channel"] or "None", U.badge(word, tone), U.num(c["lines"]), U.num(len(c["files"])),
                     U.link(url, "Open the video") if url else ("" if word == "On YouTube already" else c["problems"][0] if c["problems"] else "")])
    return (U.header("Scripts", lede="Scripts the production engine can turn into a video. Claude leaves them here, or you write your own.", actions=new)
            + U.card(U.table(["Script", "Channel", "State", "Voiced lines", "Clips used", "Next"], rows, numeric=(3, 4),
                             empty_state=U.empty("No scripts yet", "New scripts appear here by themselves.", ic="file-text")), flush=True))


def episode_body(conn, ep) -> str:
    from .ui import components as U
    c = check(conn, ep)
    word, tone, url = _state(conn, ep, c)
    j = job(ep["slug"])
    busy = word in ("Getting the clips ready", "Being made")
    acts = (U.button("Open the video", href=url, kind="primary") if url else "") + ("" if busy else _make_button(U, ep, c, bool(url)))
    out = U.header(ep["title"], lede=ep["channel"], badges=U.badge(word, tone), actions=U.raw(acts))
    if c["problems"]:
        out += U.callout("Not ready yet", ". ".join(c["problems"]) + ".", tone="warn")
    if j.get("state") == "failed":
        out += U.callout("The last try did not start", j.get("error", ""), tone="bad")
    if c["silent"]:
        out += U.callout("Show lines without captions", f"{len(c['silent'])} show line(s) have no words written, so no caption will appear on them: "
                         + ", ".join(c["silent"][:8]) + ".", tone="warn")
    if c["checked"]:
        out += U.callout(f"Stand-in on the script: {c['checked']['verdict']}", c["checked"]["summary"], tone="ok" if c["checked"]["verdict"] == "GO" else "warn")
    out += U.grid(U.stat("Voiced lines", str(c["lines"]), ic="file-text"), U.stat("Clips used", str(len(c["files"])), ic="folder-open"),
                  U.stat("New voice characters", f"{c['new_characters']:,}", sub="from your prepaid ElevenLabs plan", ic="gauge"), cols=3)
    rows = [[k, U.badge("On this PC", "ok") if f else U.badge("Missing", "warn")] for k, f in c["files"].items()]
    out += U.section("Clips", U.card(U.table(["Clip", "State"], rows), flush=True), sub="Used as commentary. You sign off that use on the video's Rights card before it can be approved.")
    return out + U.section("Script", U.card(U.code_block(ep["script"])))


def clips_body(q: str, conn=None) -> str:
    from .ui import components as U
    clips, lib = clip_list(), library()
    held, health = {f.stem for f in lib.values()}, _read(_p("CREATOROS_DOWNLOADER_HEALTH", "/downloader-health/health.json"), None)
    if health is None and conn is not None:                  # its file is not readable now: the last report CreatorOS stored, as on the Footage finder
        from .acquisition import health as H
        health = H.downloader(conn)
    st = _read(_p("CREATOROS_CLIP_STORE", "/clip-store") / "status.json", {})
    ask = U.button("Ask for clips", ic="plus", kind="primary", act="/api/v1/clips/requests", done="Added. The clip fetcher will pick them up.", form={
        "title": "Ask for clips", "body": "Paste official YouTube links, one per line. The separate clip fetcher downloads them slowly, when YouTube allows it.",
        "fields": [{"name": "links", "label": "YouTube links", "type": "textarea"}, {"name": "show", "label": "Show", "type": "select", "options": [[k, v] for k, v in SHOWS.items()]}]})
    if health is None:
        dl = U.stat("Downloads", "No report", sub="The clip fetcher has not reported yet", ic="triangle-alert")
    else:
        until = health.get("paused_until")
        dl = U.stat("Downloads", "Paused" if health.get("paused") else "Running", sub=(f"until {clock.at(dt.datetime.fromisoformat(until.replace('Z', '+00:00')))}, then it carries on by itself" if health.get("paused") and until else f"{health.get('requests_today', 0)} of {health.get('daily_limit', 20)} asked for today"), ic="history")
    out = U.header("Clips", lede="Every show clip you hold. Search what is said in them, watch them, and ask for more.", actions=ask)
    out += U.grid(U.stat("Videos held", str(len(lib)), ic="folder-open"), dl, U.stat("Waiting to download", str(len(waiting()) or (health or {}).get("queue", 0)), ic="history"),
                  U.stat("Searchable", str(sum(1 for c in clips if c["transcribed"])), sub=f"{st.get('waiting', 0)} being transcribed" if st else None, ic="search"), cols=4)
    out += U.raw(f'<form method="get" action="/clips" role="search" class="row" style="margin:16px 0;display:flex;gap:8px"><input class="input" type="search" name="q" value="{U.e(q)}"'
                 ' placeholder="Words someone says, such as blood slides" aria-label="Words spoken in a clip" style="flex:1"><button class="btn primary" type="submit"><span>Search</span></button></form>')
    if q:
        rows = [[U.link(f"/clips/{r['id']}?t={max(0, int(r['start']))}", _clock(r["start"])) if r["id"] in held else _clock(r["start"]), r["text"], r["title"],
                 U.raw(f"<code>{U.e(episode.key_for(pathlib.Path(r['id'] + '.mp4')))}@{r['start']:.1f}-{r['stop']:.1f}</code>")] for r in search(q)]
        return out + U.section(f"Lines matching “{q}”", U.card(U.table(["Watch", "Line", "Clip", "For a script"], rows, empty_state=U.empty("No line matches", "Try fewer words.", ic="search")), flush=True))
    rows = [[U.link(f"/clips/{c['id']}", c["title"] or c["id"]) if c["id"] in held else c["title"], c["channel"] or "", _clock(c["seconds"] or 0), U.badge("Searchable", "ok") if c["transcribed"] else U.badge("Not transcribed")] for c in clips]
    return out + U.section("All clips", U.card(U.table(["Clip", "Uploaded by", "Length", "Search"], rows, filter_placeholder="Filter by title",
                                                       empty_state=U.empty("No clips listed yet", "Start the clip search helper on this PC and they appear here.", ic="folder-open")), flush=True))


def mount(app, *, dsn, store, person, same_site_post):
    from .identity import ROLE_RANK
    from .ui.web import render

    def need(me, role):
        if ROLE_RANK.get(me["role"], 0) < ROLE_RANK[role]:
            raise HTTPException(403, f"needs the {role} role")

    def one(conn, me, slug):
        ep = next((e for e in _seen(conn, me) if e["slug"] == slug), None)
        if ep is None:
            raise HTTPException(404, "no such episode")
        return ep

    @app.get("/episodes", response_class=HTMLResponse)
    def episodes_page(p=Depends(person, scope="function")):
        conn, me = p
        postplan.sync(conn)
        return render(conn, str(me["user_id"]), title="Scripts", body=episodes_body(conn, me), active="episodes")

    @app.get("/episodes/{slug}", response_class=HTMLResponse)
    def episode_page(slug: str, p=Depends(person, scope="function")):
        conn, me = p
        postplan.sync(conn)
        ep = one(conn, me, slug)
        return render(conn, str(me["user_id"]), title=ep["title"], body=episode_body(conn, ep), active="episodes", crumbs=[(ep["title"], None)])

    @app.post("/api/v1/episodes", dependencies=[Depends(same_site_post)])
    def new_episode(body: EpisodeReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "editor")
        ch, _ = _spec(conn, body.channel)
        if ch is None or not auth.may_reach_channel(conn, str(me["user_id"]), ch["id"]):
            raise HTTPException(422, "choose one of your channels")
        slug = (re.sub(r"[^a-z0-9]+", "-", body.title.lower()).strip("-")[:40] or "episode") + "-" + uuid.uuid4().hex[:6]
        d = data_dir() / slug
        d.mkdir(parents=True)
        (d / "script.txt").write_text(body.script)
        (d / "episode.json").write_text(json.dumps({"title": body.title, "channel": body.channel}))
        return {"slug": slug, "url": f"/episodes/{slug}"}

    @app.post("/api/v1/episodes/{slug}/make", dependencies=[Depends(same_site_post)])
    def make_episode(slug: str, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "owner")                               # it can use prepaid voice characters
        postplan.sync(conn)                             # a verdict that has just arrived counts
        ep = one(conn, me, slug)
        c = check(conn, ep)
        if c["problems"]:
            raise HTTPException(422, "; ".join(c["problems"]))
        ws = conn.execute("select app_workspace() as w").fetchone()["w"]
        with _jobs:
            if _state(conn, ep, c)[0] in ("Getting the clips ready", "Being made"):
                raise HTTPException(409, "this episode is already being made")
            _set(slug, state="preparing")
        threading.Thread(target=make, args=(dsn, store, ws, slug, str(me["user_id"])), daemon=True).start()
        return {"state": "preparing"}

    @app.get("/clips", response_class=HTMLResponse)
    def clips_page(q: str = "", p=Depends(person, scope="function")):
        conn, me = p
        return render(conn, str(me["user_id"]), title="Clips", body=clips_body(q.strip()[:200], conn), active="clips")

    def clip(cid):
        f = next((f for f in library().values() if f.stem == cid), None)
        if f is None:
            raise HTTPException(404, "this clip is not on this PC")
        return f

    @app.get("/clips/{cid}", response_class=HTMLResponse)
    def clip_page(cid: str, t: int = 0, p=Depends(person, scope="function")):
        from .ui import components as U
        conn, me = p
        clip(cid)
        info = next((c for c in clip_list() if c["id"] == cid), {"title": cid, "channel": ""})
        body = U.header(info["title"] or cid, lede=info["channel"] or "") + U.card(U.raw(
            f'<video controls preload="metadata" style="width:100%;max-height:70vh;background:#000" src="/api/v1/clips/{U.e(cid)}/file#t={max(0, t)}"></video>'))
        return render(conn, str(me["user_id"]), title=info["title"] or cid, body=body, active="clips", crumbs=[(info["title"] or cid, None)])

    @app.get("/api/v1/clips/{cid}/file")
    def clip_file(cid: str, p=Depends(person, scope="function")):
        return FileResponse(clip(cid), media_type="video/mp4")

    @app.post("/api/v1/clips/requests", dependencies=[Depends(same_site_post)])
    def ask_for_clips(body: ClipReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "owner")
        try:
            return {"added": request_clips(body.links, body.show)}
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
