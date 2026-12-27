"""The posting plan: what goes out when, the week's winning template for each channel, and the stand-in's verdicts.

Research and the stand-in run outside CreatorOS (running an AI model in here would cost money, and the cap is US$0).
Their results arrive as plain files in the episodes folder on this PC, and this module reads them in:

    episodes/_plan/plan.json       the slots and the weekly template of each channel
    episodes/<slug>/review.json    the stand-in's verdicts on a script or a finished video

A verdict names the exact script text or video file it looked at (its SHA-256), so a changed script or a new render
needs a new verdict. A verdict can hold work back. It is never an approval: approving and uploading stay with the
owner. When a video needs checking, a copy goes to the check-out folder for the stand-in to look at.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import pathlib
import shutil
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from . import audit

log = logging.getLogger("creatoros.postplan")
ACTOR = ("step", "posting-plan")
GATES = ("topic", "script", "cut", "package")
FIGURE_DAYS = 29


def _root():
    return pathlib.Path(os.environ.get("CREATOROS_EPISODES", "/episodes"))


def _checkout():
    return pathlib.Path(os.environ.get("CREATOROS_CHECKOUT", "/check-out"))


def script_sha(text: str) -> str:
    """The same words give the same fingerprint, whatever the line endings."""
    return hashlib.sha256("\n".join(x.rstrip() for x in text.lstrip("\ufeff").strip().splitlines()).encode()).hexdigest()


def _when(s: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError(f"'{s}' has no time zone")
    return t


# -- reading the files in ----------------------------------------------------------------------------

def sync(conn, root: pathlib.Path | None = None) -> dict:
    """Read the plan and the verdicts. Safe to repeat: nothing is stored twice. A file that cannot be read is
    reported and changes nothing."""
    root, out = root or _root(), {"slots": 0, "templates": 0, "reviews": 0, "problems": []}
    f = root / "_plan" / "plan.json"
    if f.is_file():
        try:
            with conn.transaction():
                for name, c in json.loads(f.read_text(encoding="utf-8-sig"))["channels"].items():
                    _channel(conn, name, c, out)
        except Exception as e:  # noqa: BLE001 - a bad file must not take a page down
            log.warning("plan.json was not read: %s", e)
            out["problems"].append(f"The posting plan file could not be read: {type(e).__name__}: {e}"[:300])
    for r in sorted(root.glob("*/review.json")) if root.is_dir() else []:
        try:
            with conn.transaction():
                for x in json.loads(r.read_text(encoding="utf-8-sig"))["reviews"]:
                    out["reviews"] += add_review(conn, **x)
        except Exception as e:  # noqa: BLE001
            log.warning("%s was not read: %s", r, e)
            out["problems"].append(f"The stand-in's file for {r.parent.name} could not be read: {type(e).__name__}: {e}"[:300])
    return out


def _channel(conn, name, c, out):
    ch = conn.execute("select id from channel where lower(name) = lower(%s)", (name,)).fetchone()
    if ch is None:
        raise ValueError(f"no channel called {name}")
    keep = []
    for s in c.get("slots", []):
        at = _when(s["at"])
        keep.append(at)
        new = {"title": s["title"], "slug": s.get("slug"), "footage": s.get("footage", ""), "note": s.get("note", ""),
               "outside": bool(s.get("outside")), "dropped": False}
        old = conn.execute("select * from planned_slot where channel_id = %s and publish_at = %s", (ch["id"], at)).fetchone()
        if old and all(old[k] == v for k, v in new.items()):
            continue
        conn.execute("insert into planned_slot (workspace_id, channel_id, publish_at, title, slug, footage, note, outside, author_kind,"
                     " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (workspace_id, channel_id,"
                     " publish_at) do update set title = excluded.title, slug = excluded.slug, footage = excluded.footage, note ="
                     " excluded.note, outside = excluded.outside, dropped = false, updated_at = clock_timestamp()",
                     (ch["id"], at, new["title"], new["slug"], new["footage"], new["note"], new["outside"], *ACTOR))
        audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="plan.slot", subject=at.isoformat(),
                     detail={"channel": name, "title": new["title"], "was": old["title"] if old and not old["dropped"] else None})
        out["slots"] += 1
    if "slots" in c:                             # a future slot that left the file left the plan
        for r in conn.execute("update planned_slot set dropped = true, updated_at = clock_timestamp() where channel_id = %s and not dropped"
                              " and publish_at > now() and publish_at <> all(%s) returning publish_at, title", (ch["id"], keep)).fetchall():
            audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="plan.slot_dropped", subject=r["publish_at"].isoformat(),
                         detail={"channel": name, "title": r["title"]})
    t = c.get("template")
    if t:
        body = {k: t.get(k) for k in ("title", "channel", "structure", "inside", "craft", "packaging", "ours", "not_measured", "next_topics")}
        from .competitors import FIGURE
        figs = [x for x in _texts({k: v for k, v in body.items() if k != "title"}) if FIGURE.search(x) and _youtube_number(x)]
        if figs:
            raise ValueError(f"put YouTube numbers under 'figures', not in the breakdown: {figs[0][:80]!r}")
        h = hashlib.sha256(json.dumps([t["url"], body], sort_keys=True).encode()).hexdigest()
        row = conn.execute("insert into winning_template (workspace_id, channel_id, week_of, source_url, body, body_hash, author_kind,"
                           " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s) on conflict do nothing returning id",
                           (ch["id"], dt.date.fromisoformat(t["week_of"]), t["url"], Jsonb(body), h, *ACTOR)).fetchone()
        if row:
            out["templates"] += 1
            audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="plan.template", subject=name,
                         detail={"week_of": t["week_of"], "video": t["url"]})
            if t.get("figures"):
                read = _when(t["figures_read_at"])
                end = read + dt.timedelta(days=FIGURE_DAYS)
                if end > dt.datetime.now(dt.timezone.utc):
                    conn.execute("insert into winning_template_figures (workspace_id, template_id, figures, read_at, expires_at, author_kind,"
                                 " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s)",
                                 (row["id"], Jsonb(t["figures"]), read, end, *ACTOR))


def _texts(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _texts(v)
    elif isinstance(x, list):
        for v in x:
            yield from _texts(v)


def _youtube_number(s: str) -> bool:
    import re
    return bool(re.search(r"\d[\d.,]*\s*[km]?\s*(views?|subs|subscribers|likes|comments|times)\b|\b(views|subscribers)\W{0,3}\d", s, re.I))


def add_review(conn, *, gate, sha, verdict, summary, at, findings=(), not_checked="", reviewer="stand-in") -> int:
    if len(sha) != 64:
        raise ValueError("a verdict must name the SHA-256 of what it looked at")
    n = conn.execute("insert into standin_review (workspace_id, gate, subject_sha, verdict, summary, findings, not_checked, reviewer,"
                     " reviewed_at, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, 'role', 'stand-in')"
                     " on conflict do nothing", (gate, sha, verdict, summary, Jsonb(list(findings)), not_checked, reviewer, _when(at))).rowcount
    if n:
        audit.append(conn, actor_kind="role", actor_ref="stand-in", action=f"standin.{verdict.lower()}", subject=sha,
                     detail={"gate": gate, "summary": summary[:300]})
    return n


# -- verdicts ----------------------------------------------------------------------------------------

def verdict(conn, gate: str, sha: str | None) -> dict | None:
    return conn.execute("select * from standin_review where gate = %s and subject_sha = %s order by reviewed_at desc, created_at desc limit 1",
                        (gate, sha)).fetchone() if sha else None


def video_state(conn, prod_id) -> dict:
    """Whether this render needs the stand-in, and what it said. Needed by every episode made from the Episodes page."""
    p = conn.execute("select p.params, a.sha256 from production p left join artefact a on a.id = p.final_artefact_id where p.id = %s",
                     (prod_id,)).fetchone()
    need = bool(p and (p["params"] or {}).get("standin_check"))
    got = {g: verdict(conn, g, p["sha256"] if p else None) for g in ("cut", "package")}
    missing = [g for g, v in got.items() if v is None]
    bad = [v for v in got.values() if v and v["verdict"] != "GO"]
    return {"needed": need, "sha": p["sha256"] if p else None, "verdicts": got, "missing": missing, "bad": bad,
            "passed": not missing and not bad}


def readiness_reasons(conn, prod_id) -> tuple[list, list]:
    """(what blocks, what must change) for the readiness engine."""
    s = video_state(conn, prod_id)
    if not s["needed"]:
        return [], []
    words = {"cut": "the finished cut", "package": "the title and thumbnail"}
    own = template_problem(conn, conn.execute("select channel_id from production where id = %s", (prod_id,)).fetchone()["channel_id"])
    block = [own] if own else []
    block += [f"the stand-in has not checked {words[g]} of this exact video" for g in s["missing"]]
    block += [f"the stand-in said stop on {words[v['gate']]}: {v['summary']}" for v in s["bad"] if v["verdict"] == "STOP"]
    return block, [f"the stand-in wants a fix to {words[v['gate']]}: {v['summary']}" for v in s["bad"] if v["verdict"] == "FIX"]


def export(conn, store, ws) -> list[str]:
    """Put a copy of each finished video that still needs the stand-in where it can look at it; remove it once judged."""
    d, out = _checkout(), []
    if not d.is_dir():
        return out
    for p in conn.execute("select p.id, p.title, a.sha256 from production p join artefact a on a.id = p.final_artefact_id where p.status = 'done'"
                          " and (p.params->>'standin_check')::boolean is true and p.finished_at > now() - interval '14 days'").fetchall():
        f, done = d / f"{p['sha256']}.mp4", video_state(conn, p["id"])["passed"]
        if done:
            f.unlink(missing_ok=True)
            continue
        if f.exists() or not store.exists(ws, p["sha256"]):
            continue
        with store.open(ws, p["sha256"]) as src, open(f"{f}.part", "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(f"{f}.part", f)
        checks = conn.execute("select check_id, result, severity, evidence from check_result where production_id = %s", (p["id"],)).fetchall()
        (d / f"{p['sha256']}.json").write_text(json.dumps({"production": str(p["id"]), "title": p["title"], "sha": p["sha256"],
                                                           "checks": checks}, indent=1, default=str))
        audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="standin.copy_out", subject=str(p["id"]), detail={"sha": p["sha256"]})
        out.append(p["sha256"])
    return out


# -- the plan ----------------------------------------------------------------------------------------

def template(conn, channel_id) -> dict | None:
    t = conn.execute("select t.*, f.figures, f.expires_at from winning_template t left join winning_template_figures f on f.template_id = t.id"
                     " and f.expires_at > now() where t.channel_id = %s order by t.week_of desc, t.created_at desc limit 1", (channel_id,)).fetchone()
    return {**t, "stale": (dt.date.today() - t["week_of"]).days > 8} if t else None


def template_problem(conn, channel_id) -> str | None:
    """Every channel follows a winning video from its own niche. Says what is wrong when it does not."""
    t = template(conn, channel_id)
    if t is None:
        return "this channel has no winning template of its own yet"
    other = conn.execute("select c.name from winning_template w join channel c on c.id = w.channel_id where w.source_url = %s and w.channel_id <> %s"
                         " limit 1", (t["source_url"], channel_id)).fetchone()
    if other:
        return f"this channel's winning template is {other['name']}'s, and it needs one from its own niche"
    return "this channel's winning template was never watched in full" if not t["body"].get("structure") else None


def slot_state(conn, s, episodes: dict, lib=None) -> tuple[str, str, str | None]:
    """(what is true of this slot now, tone, link). Read from CreatorOS's own records, never from the plan file."""
    from . import studio
    if s["outside"]:
        return "Made outside CreatorOS", "info", None
    ep = episodes.get(s["slug"] or "")
    if ep is None:
        return "Needs a script", "warn", None
    url = f"/episodes/{ep['slug']}"
    j = studio.job(ep["slug"])
    if j.get("state") == "started":
        p = conn.execute("select id, status from production where id = %s", (j["production"],)).fetchone()
        if p and p["status"] == "done":
            v = video_state(conn, p["id"])
            r = f"/review/{p['id']}"
            if v["passed"]:
                return "Passed the stand-in", "ok", r
            return ("Stand-in wants fixes", "bad", r) if v["bad"] else ("Made, waiting for the stand-in", "info", r)
        if p:
            return ("Being made", "info", url) if p["status"] == "running" else ("Stopped", "bad", url)
    sv = verdict(conn, "script", script_sha(ep["script"]))
    if sv is None:
        return "Script waiting for the stand-in", "warn", url
    if sv["verdict"] != "GO":
        return "Script needs fixes", "bad", url
    c = studio.check(conn, ep, lib)
    return ("Waiting for clips", "warn", url) if c["problems"] else ("Ready to make", "ok", url)


def page(conn, me) -> str:
    from . import auth, studio
    from .ui import components as U
    got = sync(conn)
    out = U.header("Posting plan", lede="What goes out when, and the winning video each channel is following this week. Planning only: nothing here uploads.")
    for p in got["problems"]:
        out += U.callout("Not read", p, tone="bad")
    chans = [c for c in conn.execute("select id, name from channel order by name").fetchall() if auth.may_reach_channel(conn, str(me["user_id"]), c["id"])]
    eps, lib, shown = {e["slug"]: e for e in studio._seen(conn, me)}, studio.library(), 0
    tz = ZoneInfo(os.environ.get("CREATOROS_TZ", "Australia/Sydney"))
    for c in chans:
        slots = conn.execute("select * from planned_slot where channel_id = %s and not dropped and publish_at > now() - interval '2 days' order by"
                             " publish_at limit 20", (c["id"],)).fetchall()
        t = template(conn, c["id"])
        if not slots and not t:
            continue
        shown += 1
        rows, nxt = [], None
        for s in slots:
            word, tone, url = slot_state(conn, s, eps, lib)
            past = s["publish_at"] < dt.datetime.now(dt.timezone.utc)
            if not past and nxt is None and word not in ("Passed the stand-in", "Made outside CreatorOS"):
                nxt = (s, word)
            rows.append([s["publish_at"].astimezone(tz).strftime("%a %d %b, %H:%M"), U.link(url, s["title"]) if url else s["title"],
                         U.badge("Slot passed", "idle") if past else U.badge(word, tone), s["footage"], s["note"]])
        body = U.callout("Next to work on", f"{nxt[0]['title']}, for {nxt[0]['publish_at'].astimezone(tz):%A %d %B at %H:%M}. {nxt[1]}.", tone="info") if nxt else ""
        body += U.card(U.table(["Goes out (Sydney)", "Video", "State", "Clips", "Note"], rows, empty_state=U.empty("No slots planned", "The weekly scan fills these in.", ic="calendar")), flush=True)
        out += U.section(c["name"], body) + (_template_card(U, t) if t else "")
    if not shown:
        out += U.empty("No plan yet", "The plan arrives from the weekly scan and appears here by itself.", ic="calendar")
    return out


def _template_card(U, t) -> str:
    b, f = t["body"], t["figures"] or {}
    rows = [[x.get("time", ""), x.get("beat", ""), x.get("job", "")] for x in b.get("structure") or []]
    body = U.callout("This template is out of date", "It is more than a week old. The Sunday scan replaces it.", tone="warn") if t["stale"] else ""
    if f:
        body += U.kv([(k.replace("_", " ").capitalize(), f"{v:,}" if isinstance(v, int) else v) for k, v in f.items()])
    else:
        body += U.callout("No figures", "YouTube numbers may only be kept for 30 days, so they have been removed.", tone="info")
    body += f'<div>{U.table(["Time", "Part", "Its job"], rows)}</div>'
    for k, name in (("inside", "Inside each part"), ("craft", "Editing and sound"), ("packaging", "Title and thumbnail"), ("ours", "What stays ours"), ("not_measured", "Not measured")):
        if b.get(k):
            body += f"<div><h4>{name}</h4><ul>" + "".join(f"<li>{U.e(x)}</li>" for x in ([b[k]] if isinstance(b[k], str) else b[k])) + "</ul></div>"
    return U.section(f"This week's winning video: {b.get('title', '')}", U.card(U.raw(f'<div class="stack">{body}</div>')), sub=f"{b.get('channel', '')}. Week of {t['week_of']:%d %B %Y}. {t['source_url']}")


def verdict_card(conn, prod_id) -> str:
    """The stand-in's verdicts, for a video's review page."""
    from .ui import components as U
    s = video_state(conn, prod_id)
    if not s["needed"]:
        return ""
    rows = [[{"cut": "Finished cut", "package": "Title and thumbnail"}[g], U.badge(v["verdict"], {"GO": "ok", "FIX": "warn"}.get(v["verdict"], "bad")) if v
             else U.badge("Not checked yet", "warn"), v["summary"] if v else "", v["not_checked"] if v else ""] for g, v in s["verdicts"].items()]
    return U.section("Stand-in", U.card(U.table(["Check", "Verdict", "Why", "Could not check"], rows), flush=True),
                     sub="An independent check of this exact file. It can hold a video back; it never approves one.")


def tick(dsn: str, store=None) -> dict:
    """Every few minutes: read new files in, copy out videos that need checking, and fingerprint finished ones."""
    from . import control, db, morning
    from .jobs import _workspaces
    if store is None:
        from .production.episode import _store
        store = _store()
    out = {}
    for ws in _workspaces(dsn):
        with db.connect(dsn) as conn, db.tenant(conn, ws):
            out[str(ws)] = {**sync(conn), "copied_out": export(conn, store, ws)}
            out[str(ws)]["controls"] = control.sync(conn)
    out["files_read"] = morning.tick()                  # outside the transaction: a finished video takes a while to read
    return out
