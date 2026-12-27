"""Channel calendar and capacity.

Target: uploads a week, set per channel (three until one is set). Each planned video carries its workload by
stage, each figure labelled with where it came from:
- render hours: measured from this workspace's finished productions of the chosen pipeline when there are any,
  otherwise an estimate from the pipeline's registered step runtimes (labelled so);
- research, script and review hours: the owner's per-video settings (estimates until measured).

A week has capacity: worker render hours (hours a day x 7 x active workers), writing hours and review hours.
Booking a video that would push any of them over is refused, with the reason and the first week that fits.
Going over a channel's upload target is a warning, not a refusal; falling short of it is reported too.
Nothing here publishes or schedules anything on YouTube.
"""
from __future__ import annotations

import datetime as dt

from psycopg.types.json import Jsonb

from .. import clock
from ..production import recommend
from ..production.pipeline import compile as compile_pipeline
from ..production.registry import STEPS
from . import ideas as I


class CapacityError(I.PlanningError):
    pass


# Hamdan, 19 Dec 2026: Claude does the research, script and checks. His time per video is approvals only (idea,
# pipeline, plan, title and thumbnail, watching the final cut). The figure is an estimate until measured.
PER_VIDEO = {"research_h": 0, "script_h": 0, "review_h": 0.25}
BASIS = ("Hamdan's split (19 Dec 2026): Claude researches, writes and checks; Hamdan approves and watches the final cut,"
         " about 15 minutes a video (estimate, not measured)")


def settings(conn):
    s = conn.execute("select * from capacity_setting").fetchone()
    if s is None:
        s = conn.execute("insert into capacity_setting (workspace_id, render_hours_per_day, review_hours_per_week,"
                         " writing_hours_per_week, per_video, basis, author_kind, author_ref) values (app_workspace(), 6, 4,"
                         " 0, %s, %s, 'step', 'planning.defaults') returning *", (Jsonb(PER_VIDEO), BASIS)).fetchone()
    return s


def set_target(conn, channel_id, uploads_per_week, *, actor):
    conn.execute("insert into channel_target (workspace_id, channel_id, uploads_per_week, author_kind, author_ref) values"
                 " (app_workspace(), %s, %s, %s, %s) on conflict (workspace_id, channel_id) do update set uploads_per_week ="
                 " excluded.uploads_per_week", (channel_id, uploads_per_week, *actor))


def target(conn, channel_id) -> int:
    r = conn.execute("select uploads_per_week from channel_target where channel_id = %s", (channel_id,)).fetchone()
    return r["uploads_per_week"] if r else 3


def week_of(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def workers(conn) -> int:
    return conn.execute("select count(*) as n from worker where revoked_at is null").fetchone()["n"]


def chosen_pipeline(conn, idea_id) -> str | None:
    a = conn.execute("select detail from approval where subject_type = 'pipeline_choice' and subject_id = %s and"
                     " decision = 'approved' order by created_at desc limit 1", (idea_id,)).fetchone()
    return a["detail"].get("pipeline") if a else None


def workload(conn, idea_id) -> dict:
    idea = I.get(conn, idea_id)
    s = settings(conn)
    minutes = float(idea["target_minutes"] or 10)
    pipe = chosen_pipeline(conn, idea_id)
    if pipe is None:
        raise CapacityError("choose and approve a pipeline for this idea before scheduling it")
    name = pipe.split(" v")[0]
    m = recommend._measured(conn, name)
    if m:
        render_h = m["work_seconds_per_video_minute"] * minutes / 3600
        render_basis = f"measured: {m['work_seconds_per_video_minute']} s of work per video minute over {m['productions']} production(s)"
    else:
        body = conn.execute("select body from pipeline_definition where name = %s order by version desc limit 1", (name,)).fetchone()
        secs = sum(STEPS[n.step].expected_runtime_s for n in compile_pipeline(body["body"]).order)
        render_h = secs * max(1.0, minutes) / 3600
        render_basis = "estimate: registered step runtimes x minutes; not measured yet"
    pv = s["per_video"]
    return {"render_h": round(render_h, 3), "render_basis": render_basis,
            "research_h": pv["research_h"], "script_h": pv["script_h"], "review_h": pv["review_h"],
            "people_basis": s["basis"], "pipeline": pipe, "minutes": minutes}


def uploads(conn, a: dt.date, b: dt.date) -> dict:
    """Videos planned from day a up to day b, per channel. The live posting plan is the truth; an approved idea given a date
    here counts as well, unless the plan already holds it."""
    n, held = {}, set()
    for r in conn.execute("select channel_id, lower(title) as title from planned_slot where not dropped and publish_at >= %s and publish_at < %s",
                          (clock.start_of(a), clock.start_of(b))).fetchall():
        n[str(r["channel_id"])] = n.get(str(r["channel_id"]), 0) + 1
        held.add((r["channel_id"], r["title"]))
    for r in conn.execute("select s.channel_id, lower(i.working_title) as title from calendar_slot s join idea i on i.id = s.idea_id where s.status = 'planned'"
                          " and s.publish_date >= %s and s.publish_date < %s", (a, b)).fetchall():
        if (r["channel_id"], r["title"]) not in held:
            n[str(r["channel_id"])] = n.get(str(r["channel_id"]), 0) + 1
    return n


def week_load(conn, week: dt.date, extra: dict | None = None) -> dict:
    s = settings(conn)
    end = week + dt.timedelta(days=7)
    slots = conn.execute("select * from calendar_slot where status = 'planned' and publish_date >= %s and publish_date < %s",
                         (week, end)).fetchall()
    loads = [x["workload"] for x in slots] + ([extra] if extra else [])
    need = {"render_h": sum(w["render_h"] for w in loads),
            "writing_h": sum(w["research_h"] + w["script_h"] for w in loads),
            "review_h": sum(w["review_h"] for w in loads)}
    have = {"render_h": float(s["render_hours_per_day"]) * 7 * workers(conn),
            "writing_h": float(s["writing_hours_per_week"]), "review_h": float(s["review_hours_per_week"])}
    over = {k: round(need[k] - have[k], 2) for k in need if need[k] > have[k] + 1e-9}
    per_channel = uploads(conn, week, end)
    return {"week": week.isoformat(), "videos": len(slots), "need": {k: round(v, 2) for k, v in need.items()},
            "have": have, "over": over, "per_channel": per_channel, "workers": workers(conn)}


def schedule(conn, idea_id, publish_date: dt.date, *, actor) -> dict:
    idea = I.get(conn, idea_id)
    if idea["status"] not in ("approved", "planned"):
        raise CapacityError("only an approved idea can be scheduled")
    if idea["channel_id"] is None:
        raise CapacityError("give the idea a channel first")
    if publish_date < clock.today():
        raise CapacityError("that date has passed")
    w = workload(conn, idea_id)
    week = week_of(publish_date)
    load = week_load(conn, week, w)
    if load["workers"] == 0:
        raise CapacityError("no worker is registered, so nothing can render")
    if load["over"]:
        nxt = week + dt.timedelta(days=7)
        for _ in range(26):
            if not week_load(conn, nxt, w)["over"]:
                break
            nxt += dt.timedelta(days=7)
        raise CapacityError(f"week of {week} would be over capacity: " +
                            ", ".join(f"{k.replace('_h', '')} short by {v} h" for k, v in load["over"].items()) +
                            f"; first week with room: {nxt}")
    tgt = target(conn, idea["channel_id"])
    in_channel = load["per_channel"].get(str(idea["channel_id"]), 0) + 1
    warnings = [f"{in_channel} uploads that week for this channel, above its target of {tgt}"] if in_channel > tgt else []
    sid = conn.execute("insert into calendar_slot (workspace_id, idea_id, channel_id, publish_date, workload, author_kind,"
                       " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s) returning id",
                       (idea_id, idea["channel_id"], publish_date, Jsonb(w), *actor)).fetchone()["id"]
    if idea["status"] == "approved":
        I.set_status(conn, idea_id, "planned", actor=actor, note=f"scheduled for {publish_date}")
    return {"slot": str(sid), "warnings": warnings, "week": week_load(conn, week)}


def calendar(conn, start: dt.date, weeks: int = 4) -> list[dict]:
    chans = conn.execute("select id, name from channel order by name").fetchall()
    out = []
    for k in range(weeks):
        wk = week_of(start) + dt.timedelta(days=7 * k)
        load = week_load(conn, wk)
        rows = []
        for c in chans:
            n, t = load["per_channel"].get(str(c["id"]), 0), target(conn, c["id"])
            rows.append({"channel": c["name"], "planned": n, "target": t,
                         "status": "short" if n < t else "over target" if n > t else "on target"})
        out.append({**load, "ends": (wk + dt.timedelta(days=6)).isoformat(), "when": clock.week_word(wk), "channels": rows})
    return out
