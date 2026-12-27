"""Every planned video, with one state that all pages share.

The Morning page, the calendar, the Videos page, the ideas and each channel's overview all read this, so they cannot
disagree. The facts come from morning.gather (the live plan, the files in each video's folder, the stand-in's verdicts)
and control.stage (what holds it up and what happens next). Nothing here is guessed or stored.

    idea              a title somebody might make one day. No date
    planned video     a slot in the live plan: a channel, a day and a time, with or without a topic
    video being made  a planned video somebody has started building
    render            one run of CreatorOS's own production engine. Its records are under Shared, Production engine
"""
from __future__ import annotations

import datetime as dt

from . import auth, clock, control, morning, postplan
from .planning import capacity

# phase: (label, tone, icon, what it means). In the order a video goes through them, the ones that need somebody first.
PHASES = {
    "stuck": ("Stuck", "bad", "octagon-alert", "Something stops it. Each one says what."),
    "ready": ("Ready to schedule", "ok", "circle-check", "Finished and checked. You upload it as Private and set the time."),
    "making": ("Being made", "info", "clapperboard", "Somebody is building it now, or it is next in line."),
    "check": ("Waiting for its check", "info", "eye", "The video is finished. Claude's checker still has to look at it."),
    "topic": ("Topic chosen", "idle", "lightbulb", "It has a topic and a time. Its script and shots are not made yet."),
    "open": ("No topic yet", "idle", "circle-dashed", "The time is held. Claude picks a topic before it."),
    "uploaded": ("Uploaded", "ok", "check", "It is on YouTube, or you said you uploaded it."),
}
WORD = {"Ready to schedule": "ready", "Uploaded": "uploaded", "In line": "making", "Claude is building it": "making", "Finished, not checked yet": "check",
        "Made outside CreatorOS": "check", "Script written": "topic", "Script passed": "topic", "Ready to make": "topic", "Topic chosen": "topic", "No topic yet": "open"}
OLD = dt.timedelta(days=14)


def phase(word: str) -> str:
    return WORD.get(word) or ("making" if word.startswith("Being made") else "stuck")


def timing(at: dt.datetime, up: bool, now: dt.datetime) -> str:
    """done, today, upcoming, overdue (the time passed and nobody said it went out) or missed (that was over two weeks ago)."""
    if up:
        return "done"
    if at < now:
        return "overdue" if now - at < OLD else "missed"
    return "today" if clock.today(at) == clock.today(now) else "upcoming"


TIMING = {"done": ("Done", "ok"), "today": ("Today", "info"), "upcoming": ("Upcoming", "idle"), "overdue": ("Overdue", "bad"), "missed": ("Never marked as uploaded", "warn")}


def channels(conn, user_id) -> list[dict]:
    """The channels this person can reach, each with its colours and weekly target."""
    out = []
    for c in auth.channels_for(conn, user_id):
        r = conn.execute("select id, name, profile, youtube_channel_id, is_sample from channel where id = %s", (c["id"],)).fetchone()
        out.append({**r, "look": look(r), "target": capacity.target(conn, r["id"])})
    return out


PLAIN = (("#26324a", "#8cc2ff"), ("#3a2a1c", "#f2b26b"), ("#1f3a2e", "#7fd9a8"), ("#3a1f35", "#e79ad0"))


def look(c) -> dict:
    """Ground and accent from the channel's fixed identity; plain colours for a channel without one."""
    from .ui.identity_block import _colour
    i = (((c["profile"] or {}).get("creatoros") or {}).get("identity") or {}).get("look") or {}
    got = [x[1] for x in i.get("colours", []) if _colour(x[1])]
    ground, accent = (got[0], got[1]) if len(got) > 1 else PLAIN[sum(map(ord, c["name"])) % len(PLAIN)]
    return {"ground": ground, "accent": accent}


def items(conn, me, *, start=None, end=None, channel=None, now=None) -> dict:
    """{"now", "problems", "plan", "items"}: every planned video in the range, soonest first."""
    g = morning.gather(conn, me, now, start=start, end=end, channel=channel)
    ruled, mk, out = control.current(conn), control.maker(), []
    chans = {c["id"]: c for c in channels(conn, me["user_id"])}
    waits = {}                                                      # his open requests to change the plan, by slot
    for r in conn.execute("select * from control_request where status in ('open', 'working') and action = any(%s)", (list(control.PLAN),)).fetchall():
        for t in (r["target"].get("slot"), (r["target"].get("other") or {}).get("slot")):
            if t:
                waits[(r["channel_id"], dt.datetime.fromisoformat(t))] = r
    for c in g["channels"]:
        for x in c["items"]:
            s = x["slot"]
            t = control.stage(conn, x, ruled, mk)
            # a finished video made elsewhere whose file is gone: his to judge once the time has passed
            title = "No topic yet" if not s["slug"] and s["title"].lower().startswith("open") else s["title"]
            out.append({"x": x, "slot": s, "id": str(s["id"]), "at": s["publish_at"], "title": title, "channel": chans.get(c["id"]) or {"id": c["id"], "name": c["name"]},
                        "linked": c["linked"], "word": t["word"], "tone": t["tone"], "hold": t["hold"], "next": t["next"], "part": t["part"], "job": t["job"],
                        "phase": phase(t["word"]), "timing": timing(s["publish_at"], bool(x["up"]), g["now"]), "url": f"/video/{s['id']}", "risk": x["risk"], "asked": waits.get((c["id"], s["publish_at"]))})
            if out[-1]["phase"] == "ready" and not c["linked"]:
                out[-1]["hold"], out[-1]["next"] = "Its YouTube channel has to exist first.", "Create the channel, then upload this as Private and set the time."
    out.sort(key=lambda i: (i["at"], i["channel"]["name"]))
    return {"now": g["now"], "problems": g["problems"], "plan": g["plan"], "items": out, "ruled": ruled, "maker": mk}


def week(channel, its, monday: dt.date, pubs=()) -> dict:
    """One channel's week against its target, counted from its slots. `its` may hold other weeks and channels too. pubs: videos YouTube
    has that were never a slot (published())."""
    mine = [i for i in its if i["channel"]["id"] == channel["id"] and clock.week_start(clock.today(i["at"])) == monday]
    n = {p: sum(i["phase"] == p for i in mine) for p in PHASES}
    other = sum(p["channel"]["id"] == channel["id"] and clock.week_start(clock.today(p["at"])) == monday for p in pubs)
    past = monday < clock.week_start(clock.today())
    done, target = n["ready"] + n["uploaded"] + other, channel["target"]
    topics = sum(i["phase"] != "open" for i in mine)
    short = 0 if past else max(0, target - len(mine) - other)
    late = [i for i in mine if i["timing"] in ("overdue", "missed")]
    if not target:
        word, tone = "No weekly target", "idle"
    elif past and not mine:
        word, tone = f"{other} uploaded" if other else "Nothing on record", "idle"
    elif n["uploaded"] + other >= target:
        word, tone = "Week done", "ok"
    elif done >= target:
        word, tone = "All ready", "ok"
    elif past:
        word, tone = (f"{len(late)} not marked as uploaded", "warn") if late else (f"{n['uploaded'] + other} uploaded", "idle")
    elif short:
        word, tone = f"{short} short of its target", "bad"
    elif n["stuck"]:
        word, tone = f"{n['stuck']} stuck", "bad"
    else:
        word, tone = f"{target - done} still to make", "idle" if monday > clock.week_start(clock.today()) else "warn"
    return {"channel": channel, "monday": monday, "items": mine, "n": n, "planned": len(mine), "topics": topics, "done": done, "target": target, "short": short, "late": late, "other": other, "past": past, "word": word, "tone": tone}


def published(conn, me, start: dt.datetime, end: dt.datetime, *, channel=None, its=()) -> list[dict]:
    """Videos YouTube has, in this range, that no slot in `its` already shows. What happened, not a plan."""
    shown = {(i["channel"]["id"], t.lower()) for i in its for t in (i["title"], (i["x"]["pack"] or {}).get("title", "")) if t}
    chans = {c["id"]: c for c in channels(conn, me["user_id"])}
    return [{"at": r["published_at"], "title": r["title"], "channel": chans[r["channel_id"]], "url": f"https://www.youtube.com/watch?v={r['yt_video_id']}" if r["yt_video_id"] else None, "source": r["published_at_source"]}
            for r in conn.execute("select * from publication where published_at >= %s and published_at < %s order by published_at", (start, end)).fetchall()
            if r["channel_id"] in chans and channel in (None, r["channel_id"], str(r["channel_id"])) and (r["channel_id"], (r["title"] or "").lower()) not in shown]


def topic_check(note: str) -> tuple[str, str] | None:
    """What the plan's note says about the topic check: (word, tone). The notes are Claude's, in fixed phrases (daily-sop.md)."""
    import re
    if m := re.search(r"topic passed by the stand-in(?: on)?(?: (\d{1,2} [A-Z][a-z]{2}))?", note or "", re.I):
        return "Researched, topic check passed" + (f" {m.group(1)}" if m.group(1) else ""), "ok"
    if re.search(r"not checked by the stand-in yet", note or "", re.I):
        return "Topic not checked yet", "warn"
    return None


__all__ = ["PHASES", "channels", "items", "postplan", "published", "week"]
