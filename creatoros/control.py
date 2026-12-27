"""The owner's controls: what he asks for on the Morning page, what CreatorOS does about it at once, and what Claude's next
run has to do.

    episodes/_control/state.json        what the maker reads: paused, stopped, first in line, voice allowed. Written only here
    episodes/_control/requests.json     every request, for Claude's runs to read. Written only here
    episodes/_control/answers/<id>.json what a run did about one request. Written only by that run

One writer for each file, so nobody can overwrite somebody else's words. An answer written straight into requests.json is
taken over too. CreatorOS cannot start one of Claude's runs and does not pretend to: a request that needs one says when the next is due.
plan.json stays read only here. Slots change when a run changes the plan."""
from __future__ import annotations

import datetime as dt
import logging
import uuid

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import audit, auth, morning, policy, postplan
from .maker import places

log = logging.getLogger("creatoros.control")
PLAN = ("move", "swap", "skip", "refuse_topic")
NAMES = {"pause": "Pause", "resume": "Carry on", "retry": "Try again", "move": "Move the slot", "swap": "Swap two slots", "skip": "Skip the slot", "refuse_topic": "Another topic",
         "first": "Put first in line", "change": "Change the video", "uploaded": "Marked as uploaded", "not_uploaded": "Not uploaded after all",
         "voice_on": "Allow voicing", "voice_off": "Stop voicing"}
FINAL = ("done", "refused", "taken_back")
ALIVE = dt.timedelta(minutes=3)


class ControlError(ValueError):
    pass


def _utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _say(at: dt.datetime) -> str:
    return f"{at.astimezone(places.tz()):%a %-d %b, %H:%M}"


def next_run(now=None) -> str:
    """'tonight's nightly run, Mon 28 Dec, 02:11', or the honest absence of one."""
    r = places.next_claude_run(now)
    return f"{r[1]}, due {_say(r[0])}" if r else "a time CreatorOS does not know"


def maker() -> dict:
    """What the maker last said about itself, and whether that is recent."""
    m = places.read(places.jobs() / "_maker.json")
    try:
        m["alive"] = _utc() - dt.datetime.fromisoformat(m["alive_at"]) < ALIVE
    except (KeyError, ValueError, TypeError):
        m = {"alive": False}
    return m


def job(slug: str | None) -> dict:
    return places.read(places.jobs() / slug / "status.json") if slug and places.SLUG.fullmatch(slug) else {}


# -- what is in force now -------------------------------------------------------------------------------

def current(conn) -> dict:
    """The owner's choices that hold now, read from his requests in order."""
    planned = {r["slug"] for r in conn.execute("select slug from planned_slot where not dropped and slug is not null and publish_at > now() - interval '1 day'").fetchall()}
    out = {"making": True, "paused_channels": {}, "videos": {}, "first": [], "voice_allowed": False}
    for r in conn.execute("select r.*, c.name as channel from control_request r left join channel c on c.id = r.channel_id"
                          " where r.status not in ('refused', 'taken_back') order by r.created_at").fetchall():
        a, slug, v = r["action"], r["slug"], None
        if slug:
            v = out["videos"].setdefault(slug, {})
        if a in ("pause", "resume"):
            on = a == "pause"
            if slug:
                v["stopped"] = on
            elif r["channel_id"]:
                out["paused_channels"].pop(r["channel"], None)
                if on:
                    out["paused_channels"][r["channel"]] = True
            else:
                out["making"] = not on
        elif a in ("voice_on", "voice_off"):
            out["voice_allowed"] = a == "voice_on"
        elif a == "retry" and v is not None:
            v["retry"] = str(r["id"])
        elif a in ("uploaded", "not_uploaded") and v is not None:
            v["uploaded"] = a == "uploaded"
        elif a == "first" and slug:
            out["first"] = [slug] + [x for x in out["first"] if x != slug]
        elif a in ("skip", "refuse_topic") and v is not None and not (r["status"] == "done" and slug in planned):     # done, and back in the plan: wanted again
            v["hold"] = "you asked to skip this slot" if a == "skip" else "you said no to this topic"
    return out


def state(conn) -> dict:
    """What the maker is told. A stopped studio and a channel without its own winning template hold it back, as on the Episodes page."""
    c = current(conn)
    stop = lambda ch: bool(conn.execute("select stop_engaged(%s::uuid) as s", (ch,)).fetchone()["s"])  # noqa: E731
    problems = {}
    for ch in conn.execute("select id, name from channel order by name").fetchall():
        if stop(ch["id"]):
            problems[ch["name"]] = "the stop switch is on"
        elif ch["name"] in places.CHANNELS and (p := postplan.template_problem(conn, ch["id"])):
            problems[ch["name"]] = p
    return {"about": "Written by CreatorOS. Do not edit.", "written_at": _utc().isoformat(timespec="seconds"), **c, "paused_channels": sorted(c["paused_channels"]),
            "stop_switch": stop(None), "channel_problems": problems}


# -- the files ------------------------------------------------------------------------------------------

ABOUT = ("Requests from Hamdan, written by CreatorOS. A run reads 'now' and carries out every request whose status is open, oldest first. It answers by writing"
         " answers/<id>.json beside this file: {\"id\": \"...\", \"status\": \"done\" or \"refused\" or \"working\", \"result\": \"one plain sentence\", \"at\": \"time with zone\"}."
         " Do not write to this file. The full rules are in claude/creatoros/phase14-register.md.")


def _row(r) -> dict:
    return {"id": str(r["id"]), "at": r["created_at"].astimezone(places.tz()).isoformat(timespec="seconds"), "action": r["action"], "target": r["target"], "words": r["words"],
            "status": r["status"], "result": r["result"], "answered_at": r["answered_at"].astimezone(places.tz()).isoformat(timespec="seconds") if r["answered_at"] else None}


def take_answers(conn) -> int:
    """Read what Claude's runs answered. An answer counts once a request is known and still open; what it says is shown as words."""
    d, n = places.control(), 0
    got = [places.read(f) for f in sorted((d / "answers").glob("*.json"))] if (d / "answers").is_dir() else []
    old = places.read(d / "requests.json")
    got += [x for x in (old.get("requests") if isinstance(old, dict) else None) or [] if isinstance(x, dict) and x.get("status") in ("done", "refused", "working")]
    for x in got:
        try:
            rid, st = uuid.UUID(str(x["id"])), x["status"]
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if st not in ("done", "refused", "working"):
            continue
        r = conn.execute("update control_request set status = %s, result = %s, answered_at = clock_timestamp() where id = %s and for_claude and status in ('open', 'working')"
                         " and (status, result) is distinct from (%s, %s) returning id, action", (st, str(x.get("result") or "")[:1000], rid, st, str(x.get("result") or "")[:1000])).fetchone()
        if r:
            n += 1
            audit.append(conn, actor_kind="role", actor_ref="claude-run", action=f"control.answer.{st}", subject=str(rid), detail={"request": r["action"], "result": str(x.get("result") or "")[:300]})
    return n


def write_files(conn) -> None:
    d = places.control()
    if not d.is_dir():
        raise ControlError("the control folder is not set up on this PC. Run UPDATE.cmd once")
    s = state(conn)
    places.write(d / "state.json", s)
    rows = conn.execute("select * from control_request where for_claude and (status in ('open', 'working') or created_at > now() - interval '21 days') order by created_at").fetchall()
    up = sorted(k for k, v in s["videos"].items() if v.get("uploaded"))
    places.write(d / "requests.json", {"about": ABOUT, "written_at": s["written_at"],
                                       "now": {"all_paused": not s["making"], "paused_channels": s["paused_channels"], "stopped_videos": sorted(k for k, v in s["videos"].items() if v.get("stopped")),
                                               "first_in_line": s["first"], "uploaded": up}, "requests": [_row(r) for r in rows]})


def watch_jobs(conn) -> int:
    """Put what the maker did into the audit log, once for each thing."""
    from .workflows import once
    n = 0
    for f in sorted(places.jobs().glob("*/status.json")) if places.jobs().is_dir() else []:
        s = places.read(f)
        if s.get("state") in ("refused", "failed", "delivered", "needs_you") and places.SLUG.fullmatch(f.parent.name):
            if once(conn, f"making:{f.parent.name}:{s.get('job', '')[:16]}:{s['state']}:{s.get('since')}"):
                n += 1
                audit.append(conn, actor_kind="step", actor_ref="maker", action=f"making.{s['state']}", subject=f.parent.name,
                             detail={k: str(s.get(k))[:400] for k in ("why", "reasons", "sha256", "characters_bought") if s.get(k) is not None})
    return n


def sync(conn) -> dict:
    out = {"answers": take_answers(conn), "jobs": watch_jobs(conn)}
    if places.control().is_dir():
        write_files(conn)
    return out


# -- asking ---------------------------------------------------------------------------------------------

def _slot(conn, me, slot_id) -> dict:
    try:
        s = conn.execute("select s.*, c.name as channel from planned_slot s join channel c on c.id = s.channel_id where s.id = %s and not s.dropped", (uuid.UUID(str(slot_id)),)).fetchone()
    except ValueError:
        s = None
    if s is None or not auth.may_reach_channel(conn, str(me["user_id"]), s["channel_id"]):
        raise ControlError("that slot is no longer in the plan. Reload the page")
    return s


def _target(s) -> dict:
    return {"channel": s["channel"], "slot": s["publish_at"].astimezone(places.tz()).isoformat(timespec="minutes"), "title": s["title"], "slug": s["slug"]}


def _when(conn, s, to: str) -> tuple[str, str]:
    """(the new time, what to know about it)."""
    try:
        at = dt.datetime.fromisoformat(to)
    except (ValueError, TypeError):
        raise ControlError("choose a day and a time") from None
    at = at.replace(tzinfo=places.tz()) if at.tzinfo is None else at
    if at < _utc() + dt.timedelta(minutes=30):
        raise ControlError("that time has passed or is too close")
    if at > _utc() + dt.timedelta(days=60):
        raise ControlError("that is more than 60 days away")
    if at == s["publish_at"]:
        raise ControlError("that is the time it already has")
    rest = conn.execute("select s.publish_at, s.channel_id, c.name from planned_slot s join channel c on c.id = s.channel_id where not s.dropped and s.id <> %s and"
                        " s.publish_at between %s and %s", (s["id"], at - dt.timedelta(days=1), at + dt.timedelta(days=1))).fetchall()
    if any(r["publish_at"] == at for r in rest):
        raise ControlError("another video already has that time")
    know, day = [], at.astimezone(places.tz()).date()
    if any(r["channel_id"] == s["channel_id"] and abs(r["publish_at"] - at) < dt.timedelta(days=1) for r in rest):
        know.append(f"{s['channel']} has another video less than a day away")
    if any(abs(r["publish_at"] - at) < dt.timedelta(hours=3) for r in rest):
        know.append("another video goes out within 3 hours")
    if sum(r["publish_at"].astimezone(places.tz()).date() == day for r in rest) >= 2:
        know.append("that day already has two videos")
    return at.astimezone(places.tz()).isoformat(timespec="minutes"), "; ".join(know)


def _open(conn, action, **kw):
    q = " and ".join(f"{k} is not distinct from %s" for k in kw)
    return conn.execute(f"select * from control_request where action = any(%s) and status in ('open', 'working') and {q} order by created_at desc",
                        (list(action), *kw.values())).fetchall()


def ask(conn, me, body) -> dict:
    """Record one request, do what CreatorOS can do itself, and leave the rest for Claude. Returns what to tell him."""
    a, person = body.action, str(me["user_id"])
    slot = _slot(conn, me, body.slot_id) if body.slot_id else None
    ch = str(slot["channel_id"]) if slot else body.channel_id
    if ch and not slot:
        try:
            c = conn.execute("select id, name from channel where id = %s", (uuid.UUID(ch),)).fetchone()
        except ValueError:
            c = None
        if c is None or not auth.may_reach_channel(conn, person, c["id"]):
            raise ControlError("choose one of your channels")
        name = c["name"]
    else:
        name = slot["channel"] if slot else ""
    policy.enforce(conn, action="making.voice" if a.startswith("voice") else "making.plan" if a in (*PLAN, "change", "uploaded", "not_uploaded") else "making.control",
                   actor_kind="person", actor_ref=person, context={"channel_id": ch, "subject_id": str(slot["id"]) if slot else (ch or "all"), "request": a})
    slug = slot["slug"] if slot else None
    target = _target(slot) if slot else {"channel": name} if name else {"all": True}
    words, j, was = " ".join(body.words.split()) if a != "change" else body.words.strip(), job(slug), current(conn)
    run, claude, status, result = next_run(), False, "done", ""
    if a in (*PLAN, "first", "retry", "change", "uploaded", "not_uploaded") and not slot:
        raise ControlError("choose a video first")
    if a in ("first", "retry", "change", "uploaded", "not_uploaded") and not slug:
        raise ControlError("this slot has no video yet")
    finished = bool(slug and (d := morning.folder(slug)) and morning._finals(d))

    if a in ("pause", "resume"):
        k = {"slug": slug, "channel_id": None if not ch else uuid.UUID(ch)}
        now_on = (not was["making"]) if not ch else was["videos"].get(slug, {}).get("stopped", False) if slug else name in was["paused_channels"]
        if slot and not slug:
            raise ControlError("this slot has no video yet, so there is nothing to stop. Skip the slot, or pause the channel")
        if now_on == (a == "pause"):
            raise ControlError("it is already paused" if a == "pause" else "it is not paused")
        unseen = [r for r in _open(conn, ("pause", "resume"), **k) if r["status"] == "open"]
        for r in unseen:                            # nobody has acted on the earlier word: the new one replaces it
            _set(conn, r["id"], "taken_back", "You changed your mind before a run read it.")
        who = "This video" if slug else name or "All video making"
        if slug and j:
            result = f"{who} is stopped in CreatorOS. What was made so far is kept." if a == "pause" else f"{who} carries on where it stopped."
        elif a == "resume" and unseen:
            result = f"{who} carries on. Claude had not read the pause yet."
        else:
            claude, status = True, "open"
            result = (f"CreatorOS stops now. A build of Claude's that is already running does not. Claude reads this at {run}." if a == "pause" and not slug
                      else f"Claude reads this at {run}." if slug else f"CreatorOS carries on now. Claude reads this at {run}.")
    elif a in ("voice_on", "voice_off"):
        if was["voice_allowed"] == (a == "voice_on"):
            raise ControlError("that is already so")
        result = ("CreatorOS may now voice a complete, passed job by itself, from credits you already have, at most 13,000 characters a video." if a == "voice_on"
                  else "CreatorOS voices nothing until you allow it again.")
    elif a == "retry":
        if j.get("state") not in ("failed", "needs_you", "waiting"):
            raise ControlError("CreatorOS has nothing to try again for this video")
        result = "CreatorOS tries again now."
    elif a == "first":
        if finished and not (j and j.get("state") != "delivered"):
            raise ControlError("this video is already finished")
        for r in _open(conn, ("first",), slug=slug):
            _set(conn, r["id"], "taken_back", "Asked again.")
        if j:
            result = "It is first in line in CreatorOS now."
        else:
            claude, status, result = True, "open", f"Claude builds this one first at {run}."
    elif a in ("uploaded", "not_uploaded"):
        if bool(was["videos"].get(slug, {}).get("uploaded")) == (a == "uploaded"):
            raise ControlError("that is already so")
        result = "Marked as uploaded. Nobody builds or changes it any more." if a == "uploaded" else "It counts as not uploaded again."
    elif a == "change":
        if not (finished or morning._made_here(conn, slug)):
            raise ControlError("this video is not finished yet, so there is nothing to change")
        if len(words) < 5:
            raise ControlError("say in a few words what should change")
        claude, status, result = True, "open", f"Claude picks this up at {run}."
    else:
        dup = _open(conn, PLAN, channel_id=slot["channel_id"])
        if any(r["target"].get("slot") == target["slot"] or (r["target"].get("other") or {}).get("slot") == target["slot"] for r in dup):
            raise ControlError("you already asked for a change to this slot. Take that back first")
        know = ""
        if a == "move":
            target["to"], know = _when(conn, slot, body.to)
        elif a == "swap":
            o = _slot(conn, me, body.other)
            if o["id"] == slot["id"]:
                raise ControlError("choose another slot to swap with")
            if o["channel_id"] != slot["channel_id"]:
                raise ControlError("two slots can only be swapped on the same channel")
            target["other"] = _target(o)
        claude, status = True, "open"
        result = f"Claude picks this up at {run}." + (f" To know: {know}." if know else "")
    rid = conn.execute("insert into control_request (workspace_id, action, channel_id, slug, target, words, for_claude, status, result, answered_at, author_kind, author_ref)"
                       " values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, case when %s then null else clock_timestamp() end, 'person', %s) returning id",
                       (a, ch or None, slug, Jsonb(target), words, claude, status, "" if claude else result, claude, person)).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=person, action=f"control.{a}", subject=str(rid), detail={"target": target, "words": words[:500], "for_claude": claude})
    write_files(conn)
    return {"id": str(rid), "status": status, "say": result}


def _set(conn, rid, status, result):
    conn.execute("update control_request set status = %s, result = %s, answered_at = clock_timestamp() where id = %s", (status, result, rid))


def take_back(conn, me, rid) -> dict:
    try:
        r = conn.execute("select * from control_request where id = %s", (uuid.UUID(rid),)).fetchone()
    except ValueError:
        r = None
    if r is None or (r["channel_id"] and not auth.may_reach_channel(conn, str(me["user_id"]), r["channel_id"])):
        raise ControlError("no such request")
    policy.enforce(conn, action="making.plan", actor_kind="person", actor_ref=str(me["user_id"]), context={"channel_id": r["channel_id"], "subject_id": rid, "request": "take_back"})
    take_answers(conn)
    r = conn.execute("select * from control_request where id = %s", (r["id"],)).fetchone()
    if r["status"] != "open":
        raise ControlError("it is too late to take this back: " + ("Claude is working on it" if r["status"] == "working" else "it is already " + r["status"].replace("_", " ")))
    _set(conn, r["id"], "taken_back", "You took this back.")
    audit.append(conn, actor_kind="person", actor_ref=str(me["user_id"]), action="control.taken_back", subject=rid, detail={"request": r["action"]})
    write_files(conn)
    return {"say": "Taken back. Nothing was changed."}


# -- where every video stands ---------------------------------------------------------------------------

def stage(conn, x: dict, now: dict, mk: dict) -> dict:
    """What is true of this slot, what holds it up and what happens next, in his words. Read from files and records, never guessed."""
    s, slug, j = x["slot"], x["slot"]["slug"], job(x["slot"]["slug"])
    run, name = next_run(), x["channel"]
    mine, out = now["videos"].get(slug or "", {}), None

    def say(word, tone, hold, nxt, part=None):
        return {"word": word, "tone": tone, "hold": hold, "next": nxt, "part": part, "job": j}
    verdicts = [v for v in x["verdicts"].values() if v]
    bad = next((v for v in verdicts if v["verdict"] != "GO"), None)
    redo = j.get("state") not in (None, "delivered")                     # a changed job is being made again
    if x.get("up") or mine.get("uploaded"):
        return say("Uploaded", "ok", "Nothing.", "Nothing. It is done.")
    if x["ready"] and not redo:
        return say("Ready to schedule", "ok", "Nothing.", "You upload it as Private and set the time.")
    paused = "You paused all video making." if not now["making"] else f"You paused {name}." if name in now["paused_channels"] else "You stopped this video." if mine.get("stopped") else ""
    if mine.get("hold") and not x["file"]:
        out = say("On hold", "warn", mine["hold"][:1].upper() + mine["hold"][1:] + ".", f"Claude changes the plan at {run}.")
    elif j and redo:
        t = j.get("state")
        why = str(j.get("why") or "")
        why = why[:1].upper() + why[1:] + ("" if why.endswith(".") or not why else ".")
        if not mk["alive"]:
            out = say("Waiting", "bad", "The part of CreatorOS that makes videos is not running on this PC.", "Start CreatorOS with START.cmd. It carries on where it stopped.")
        elif t == "making":
            out = say(f"Being made, {j.get('percent', 0)}%", "info", "Nothing.", f"{j.get('stage_label', '')} now. Then it waits for its check.", j.get("percent"))
        elif t == "refused":
            r = j.get("reasons") or []
            out = say("Sent back", "bad", "The job Claude handed over is not complete: " + "; ".join(r[:2]) + (f"; and {len(r) - 2} more" if len(r) > 2 else "") + ".", f"Claude completes it at {run}.")
        elif t == "failed":
            out = say("Stopped", "bad", why, f"Claude looks at it at {run}." if j.get("needs_claude") else "Press Try again. If it stops again, Claude has to look.")
        elif t == "needs_you":
            out = say("Needs you", "bad", why, "It carries on by itself after that." if "allowed CreatorOS" in why else "Press Try again once that is sorted.")
        elif t == "held":
            out = say("Paused", "warn", paused or why, "It carries on when you press Carry on.")
        elif t == "waiting":
            out = say("Waiting", "warn", why, "CreatorOS tries again by itself.")
        else:
            out = say("In line", "info", why or "Nothing.", "CreatorOS makes it by itself.")
    elif x["file"] or x["sha"]:
        if bad:
            out = say("Needs fixes", "bad", f"The check said {bad['verdict']}: {bad['summary']}", f"Claude fixes it at {run}.")
        elif len(verdicts) < 2 and x["sha"]:
            out = say("Finished, not checked yet", "info", "Nobody has checked this exact file yet.", f"Claude's checker looks at it at {run}.")
        else:
            w = next(((w, t) for w, ok, t in x["checks"] if not ok), ("", ""))
            out = say("Finished, not ready", "warn", w[1] or w[0], "Reload in a minute." if "Reload" in w[1] else f"Claude looks at it at {run}.")
    elif slug and (c := morning.claim(name, s["publish_at"])):
        out = say("Claude is building it", "info", "Nothing CreatorOS knows of. Last note: " + c, "It appears here when it is finished.")
    elif slug:
        clips = s["footage"] if s["footage"] and not s["footage"].lower().startswith(("held", "done")) else ""
        out = say("Topic chosen", "idle", "Its script and shots are not made yet." + (f" Clips: {clips}." if clips else ""), "Claude builds the soonest slot first. The next run is " + run + ".")
    else:
        out = say("No topic yet", "idle", "No topic has been chosen.", "Claude chooses one before the slot. The next run is " + run + ".")
    if paused and out["word"] not in ("Paused",) and not (x["file"] or x["sha"]):
        out["hold"], out["next"] = paused, "Nothing until you press Carry on."
    return out


# -- the page -------------------------------------------------------------------------------------------

def _b(U, label, action, *, body=None, form=None, confirm=None, kind="", ic=None, size=""):
    return U.button(label, act="/api/v1/control", body={"action": action, **(body or {})}, form=form, confirm=confirm, kind=kind, ic=ic, size=size)


def what(r) -> str:
    """One request in words."""
    t = r["target"]
    v = f"{t.get('title') or ''}" + (f" ({_say(dt.datetime.fromisoformat(t['slot']))})" if t.get("slot") else "")
    who = v or t.get("channel") or "all videos"
    if r["action"] == "move":
        return f"Move {v} to {_say(dt.datetime.fromisoformat(t['to']))}"
    if r["action"] == "swap":
        o = t["other"]
        return f"Swap {v} with {o['title']} ({_say(dt.datetime.fromisoformat(o['slot']))})"
    return {"pause": f"Pause {who}", "resume": f"Carry on with {who}", "retry": f"Try {who} again", "skip": f"Skip the slot of {who}", "refuse_topic": f"Another topic instead of {who}",
            "first": f"Make {who} first", "change": f"Change {who}", "uploaded": f"{who} is uploaded", "not_uploaded": f"{who} is not uploaded after all",
            "voice_on": "Let CreatorOS voice videos by itself", "voice_off": "Stop CreatorOS voicing"}[r["action"]]


def asked(conn, me, slug=None, slot=None) -> list:
    """What waits for Claude, and what Claude answered lately. What CreatorOS did at once is in the page itself and in the audit log."""
    rows = conn.execute("select * from control_request where for_claude and (status in ('open', 'working') or (status <> 'taken_back' and coalesce(answered_at, created_at) > now() - interval '36 hours'))"
                        " order by (status in ('open', 'working')) desc, created_at desc limit 40").fetchall()
    out = [r for r in rows if r["channel_id"] is None or auth.may_reach_channel(conn, str(me["user_id"]), r["channel_id"])]
    if slot:
        out = [r for r in out if r["target"].get("slot") == slot or (slug and r["slug"] == slug) or (r["target"].get("other") or {}).get("slot") == slot]
    return out


def _asked_table(U, rows):
    out = []
    for r in rows:
        live = r["status"] in ("open", "working")
        word = {"open": ("Waiting for Claude", "warn"), "working": ("Claude is on it", "info"), "done": ("Done", "ok"), "refused": ("Not done", "bad")}[r["status"]]
        res = r["result"] or (f"Claude picks this up at {next_run()}." if live else "")
        out.append([_say(r["created_at"]), U.raw(U.e(what(r)) + (f'<div class="meta">“{U.e(r["words"])}”</div>' if r["words"] else "")), U.badge(*word), res,
                    U.button("Take back", size="sm", act=f"/api/v1/control/{r['id']}/take-back") if r["status"] == "open" else ""])
    return U.table(["Asked", "What", "State", "Answer", ""], out)


def top(conn, me, g) -> str:
    """The switches: everything, one channel, the voice."""
    from .ui import components as U
    now, mk = current(conn), maker()
    on = now["making"]
    body = f'<div class="row" style="display:flex;gap:12px;flex-wrap:wrap;align-items:center"><div class="grow" style="flex:1;min-width:260px"><b>Video making is {"on" if on else "paused"}.</b> '
    body += U.e((f"CreatorOS is making “{job(mk['making']).get('title') or mk['making']}” now." if mk.get("making") else "CreatorOS has nothing in the works right now.") if mk["alive"]
                else "The part of CreatorOS that makes videos has not reported in the last 3 minutes. Start CreatorOS with START.cmd.")
    body += "</div>" + (_b(U, "Pause all video making", "pause", ic="circle-pause") if on else _b(U, "Carry on with everything", "resume", kind="primary")) + "</div>"
    if now["voice_allowed"]:
        v = U.kv([("Voice", U.raw("CreatorOS may voice videos by itself, from credits you already have. " + _b(U, "Stop that", "voice_off", size="sm",
                 confirm={"title": "Stop CreatorOS voicing?", "body": "Jobs that still need voice wait until you allow it again. Nothing made so far is lost.", "confirmLabel": "Stop it"})))])
    else:
        v = U.callout("CreatorOS may not voice videos by itself yet", "Voice uses credits you already paid for, so it needs your word once. After that a complete, checked job is voiced without asking: at most 13,000"
                      " characters a video, never past what is left, and never a new charge.", tone="warn", actions=_b(U, "Allow it", "voice_on", kind="primary",
                      confirm={"title": "Let CreatorOS voice videos by itself?", "body": "Only from prepaid ElevenLabs credits, at most 13,000 characters a video, and it keeps back what the finale video needs."
                               " You can stop it here at any time.", "confirmLabel": "Allow it"}))
    c = mk.get("credits") or {}
    if mk["alive"] and c.get("left") is not None:
        h = mk.get("held_back")
        cred = U.stat("Voice characters left", U.num(c["left"]), sub=f"read from ElevenLabs {_say(dt.datetime.fromtimestamp(c['read_at'], dt.timezone.utc))}"
                      + (f"; {h['characters']:,} kept for {h['slug']}" if h else ""), ic="gauge")
    else:
        cred = U.stat("Voice characters left", "", unavailable="Not available", sub=c.get("problem") or "the maker has not reported", ic="gauge")
    r = places.next_claude_run()
    run = U.stat("Claude's next run", _say(r[0]) if r else "", unavailable=None if r else "Not known", sub="from the schedule; CreatorOS cannot start it" if r else None, ic="history")
    rows = asked(conn, me)
    wait = sum(x["status"] in ("open", "working") for x in rows)
    out = U.card(U.raw(f'<div class="stack">{body}{v}</div>')) + '<div style="height:16px"></div>' + U.grid(cred, run, U.stat("Your requests waiting", U.num(wait), sub="for Claude's next run" if wait else "nothing is waiting", ic="inbox"), cols=3)
    if rows:
        out += U.section("What you asked for", U.card(_asked_table(U, rows), flush=True), sub="Open requests, and the answers of the last day and a half.")
    return out


def board(conn, g) -> str:
    """Every upcoming video on every channel."""
    from .ui import components as U
    now, mk, out, tz = current(conn), maker(), "", places.tz()
    for c in g["channels"]:
        rows, cls = [], []
        for x in c["items"]:
            if x["slot"]["publish_at"] < g["now"] and (x["up"] or x["slot"]["outside"]):
                continue
            t, s = stage(conn, x, now, mk), x["slot"]
            rows.append([f"{s['publish_at'].astimezone(tz):%a %-d %b, %H:%M}", U.link(f"/video/{s['id']}", "No topic yet" if not s["slug"] and s["title"] == "Open" else s["title"]),
                         U.badge(t["word"], t["tone"]), t["hold"], t["next"], U.button("Change", size="sm", href=f"/video/{s['id']}", title=f"Change the {s['publish_at'].astimezone(tz):%a %-d %b} slot")])
            cls.append("row-bad" if t["tone"] == "bad" else "")
        paused = c["name"] in now["paused_channels"]
        act = _b(U, f"Carry on with {c['name']}", "resume", body={"channel_id": str(c["id"])}, kind="primary", size="sm") if paused else _b(U, f"Pause {c['name']}", "pause", body={"channel_id": str(c["id"])}, size="sm")
        out += U.card(U.table(["Slot (Sydney)", "Video", "Stage", "What is holding it up", "What happens next", ""], rows, row_cls=cls), title=c["name"], sub="Paused" if paused else None, actions=act, flush=True, level=3)
        out += '<div style="height:16px"></div>'
    return U.section("Every upcoming video", U.raw(out), sub="Press Change on a video to move it, stop it, refuse its topic or ask for something else.", id="videos")


def video_page(conn, me, slot_id) -> str:
    from .ui import components as U
    s = _slot(conn, me, slot_id)
    x = morning.look(conn, s, s["channel"])
    now, mk = current(conn), maker()
    x["up"] = morning.on_youtube(conn, s["channel_id"], x)
    t, sid, slug = stage(conn, x, now, mk), {"slot_id": str(s["id"])}, s["slug"]
    title, j, mine = s["title"] if slug or s["title"] != "Open" else "No topic yet", t["job"], now["videos"].get(slug or "", {})
    out = U.header(title, eyebrow=f"{s['channel']}, {s['publish_at'].astimezone(places.tz()):%A %-d %B, %H:%M} Sydney", badges=U.badge(t["word"], t["tone"]), actions=U.button("Back to Morning", href="/#videos"))
    rows = [("What is holding it up", t["hold"]), ("What happens next", t["next"])]
    if j.get("characters_bought") is not None:
        rows.append(("Voice characters used", f"{j['characters_bought']:,}"))
    if j.get("state") == "delivered" and (j.get("painted") is not None):
        rows.append(("Last time it was made", f"{j['painted']} stretches painted, {j['kept']} kept from before"))
    if slug:
        rows.append(("Folder", U.raw(f"<code>{U.e(morning.folder_label(slug))}</code>")))
    out += U.card(U.raw((U.progress(t["part"] / 100) + '<div style="height:14px"></div>' if t["part"] is not None else "") + U.kv(rows)))
    mineasked = asked(conn, me, slug, _target(s)["slot"])
    if mineasked:
        out += U.section("What you asked for", U.card(_asked_table(U, mineasked), flush=True))
    if j.get("state") == "refused" and len(j.get("reasons") or []) > 2:
        out += U.section("Why the job was sent back", U.card(U.raw("<ul>" + "".join(f"<li>{U.e(r)}</li>" for r in j["reasons"][:30]) + "</ul>")))
    P, run = [], next_run()
    done, up = t["word"] in ("Ready to schedule", "Uploaded") or bool(x["file"] or x["sha"]), t["word"] == "Uploaded"
    has_plan = any(r["action"] in PLAN and r["status"] in ("open", "working") for r in mineasked)

    def row(label, text, btn):
        P.append(f'<div class="row" style="display:flex;gap:16px;align-items:center;justify-content:space-between;padding:12px 0{";border-top:1px solid var(--line)" if P else ""}"><div><b>{U.e(label)}</b>'
                 f'<div class="meta">{U.e(text)}</div></div>{btn}</div>')
    if j.get("state") in ("failed", "needs_you", "waiting"):
        row("Try again", "CreatorOS starts this one again now and keeps what is already made.", _b(U, "Try again", "retry", body=sid, kind="primary",
            confirm={"title": "Try again?", "body": str(j.get("why", ""))[:600], "confirmLabel": "Try again"} if "a second time" in str(j.get("why")) else None))
    if done and slug:
        if up and mine.get("uploaded"):
            row("Not uploaded after all", "Counts it as not uploaded again.", _b(U, "It is not uploaded", "not_uploaded", body=sid))
        elif not up:
            row("I uploaded it", "Tells CreatorOS and Claude that it is done.", _b(U, "Mark as uploaded", "uploaded", body=sid, kind="primary" if x["ready"] else ""))
        if not up:
            row("Change something in this video", f"Say it in your own words. Claude does it at {run}.", _b(U, "Ask for a change", "change", body=sid, form={
                "title": "What should change?", "body": f"Claude reads this at {run}. The video has to be checked again after a change.", "confirmLabel": "Ask for it",
                "fields": [{"name": "words", "label": "In your own words", "type": "textarea", "min": 5, "placeholder": "The music is too loud under the verdict"}]}))
    if not up:
        if slug and mine.get("stopped"):
            row("Carry on with this video", "It goes on where it stopped.", _b(U, "Carry on", "resume", body=sid, kind="primary"))
        elif slug and not done or j.get("state") not in (None, "delivered"):
            row("Stop this video", "Nothing more is made for it until you carry on. What is made is kept.", _b(U, "Stop it", "pause", body=sid))
        if slug and (not done or j.get("state") not in (None, "delivered")):
            row("Make this one first", "It goes ahead of every other video.", _b(U, "Put it first", "first", body=sid))
    if not up and not has_plan and s["publish_at"] > _utc():
        row("Move it to another time", f"Claude changes the plan at {run}.", _b(U, "Move it", "move", body=sid, form={
            "title": "Move it to", "body": "Sydney time.", "confirmLabel": "Ask for it",
            "fields": [{"name": "to", "label": "New day and time", "type": "datetime-local", "value": f"{s['publish_at'].astimezone(places.tz()):%Y-%m-%dT%H:%M}"}]}))
        others = conn.execute("select id, publish_at, title from planned_slot where channel_id = %s and not dropped and publish_at > now() and id <> %s order by publish_at limit 20",
                              (s["channel_id"], s["id"])).fetchall()
        if others:
            row("Swap it with another slot", f"The two {s['channel']} videos change places. Claude does it at {run}.", _b(U, "Swap it", "swap", body=sid, form={
                "title": "Swap it with", "confirmLabel": "Ask for it", "fields": [{"name": "other", "label": "The other slot", "type": "select",
                "options": [[str(o["id"]), f"{_say(o['publish_at'])}: {o['title']}"] for o in others]}]}))
        loses = " Work already done on it stops. Nothing is deleted." if j or done or morning.claim(s["channel"], s["publish_at"]) else ""
        if slug and not done:
            row("I do not want this topic", f"Claude chooses another one for this slot at {run}.", _b(U, "Another topic", "refuse_topic", body=sid, form={
                "title": "Say no to this topic?", "body": "Claude chooses another one for this slot." + loses, "confirmLabel": "Say no to it",
                "fields": [{"name": "words", "label": "Why, or what you want instead (optional)", "type": "textarea", "required": False}]}))
        row("Skip this slot", f"No video goes out then. Claude changes the plan at {run}.", _b(U, "Skip it", "skip", body=sid,
            confirm={"title": "Skip this slot?", "body": f"No {s['channel']} video goes out on {_say(s['publish_at'])}." + loses, "confirmLabel": "Skip it", "danger": True}))
    if has_plan:
        P.append('<div class="meta" style="padding:12px 0;border-top:1px solid var(--line)">You already asked for a change to this slot. Take it back above to ask for another.</div>')
    return out + U.section("What you can do", U.card(U.raw("".join(P)) if P else U.raw("Nothing more is needed here.")))


class Ask(BaseModel):
    action: str = Field(pattern="^(" + "|".join(NAMES) + ")$")
    slot_id: str | None = Field(None, max_length=60)
    channel_id: str | None = Field(None, max_length=60)
    words: str = Field("", max_length=4000)
    to: str | None = Field(None, max_length=40)
    other: str | None = Field(None, max_length=60)


def mount(app, *, person, same_site_post):
    from fastapi import Depends, HTTPException
    from fastapi.responses import HTMLResponse, JSONResponse
    from .ui.web import render

    @app.get("/video/{slot_id}", response_class=HTMLResponse)
    def video(slot_id: str, p=Depends(person, scope="function")):
        conn, me = p
        postplan.sync(conn)
        take_answers(conn)
        try:
            body = video_page(conn, me, slot_id)
        except ControlError as e:
            raise HTTPException(404, str(e)) from None
        return render(conn, str(me["user_id"]), title="Video", body=body, active="morning", crumbs=[("Video", None)])

    def answer(fn, conn, *a):
        try:
            with conn.transaction():
                return fn(conn, *a)
        except policy.PolicyDenied as e:            # answered, not raised; the refusal is stored again after the undo
            e.after_rollback(conn)
            return JSONResponse({"detail": str(e)}, status_code=403)
        except ControlError as e:
            m = str(e)
            raise HTTPException(422, m[:1].upper() + m[1:] + ("" if m.endswith(".") else ".")) from None
        except OSError as e:
            log.exception("the control files were not written")
            raise HTTPException(503, f"The control files could not be written ({type(e).__name__}).") from None

    @app.post("/api/v1/control", dependencies=[Depends(same_site_post)])
    def control(body: Ask, p=Depends(person, scope="function")):
        conn, me = p
        return answer(ask, conn, me, body)

    @app.post("/api/v1/control/{rid}/take-back", dependencies=[Depends(same_site_post)])
    def back(rid: str, p=Depends(person, scope="function")):
        conn, me = p
        return answer(take_back, conn, me, rid)
