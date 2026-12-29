"""Lessons from experiments: proposed, reviewed, approved, adopted, revised and retired.

Kinds: confirmed (two or more conclusive trials or Phase 4 lessons that agree), tentative (one), rejected
hypothesis (trials that failed), context observation (an inconclusive trial, or a note that only holds in one
setting). Scope widens only with evidence: one trial is one video or one channel; workspace-wide needs a
confirmed lesson from at least three trials on at least two channels (also database checks). A lesson keeps
the trials and records it came from. Adopted lessons feed opportunity evaluations, and every use is logged
so later trials can say whether the lesson helped. A finished trial that goes against an adopted lesson on
the same factor and channel flags it for review; nothing is retired automatically.

Every new lesson also says (detail) the format it was seen in, its sample, at least two other explanations, what the next
build does differently, and when and how to check it again, at most 90 days on. Past that date it is shown as out of date and
no longer used, until somebody checks it.
"""
from __future__ import annotations

import datetime as dt
import uuid

from psycopg.types.json import Jsonb

from .. import clock, notifications
from .common import OpportunityError, ask, can_see, log

COMPONENT_OF = {   # lesson factor -> evaluation component it informs
    "title": "audience_interest", "thumbnail": "audience_interest", "packaging": "audience_interest", "topic": "audience_interest",
    "format": "repeatability", "length": "repeatability", "pipeline": "feasibility", "cost": "cost_time",
    "rights": "rights", "niche": "audience_needs", "competition": "competition", "performance": "channel_performance",
}
FLOW = {"proposed": {"in_review", "rejected"}, "in_review": {"approved", "rejected", "proposed"},
        "approved": {"adopted", "retired"}, "adopted": {"retired"}, "rejected": set(), "retired": set()}


def get(conn, lid, actor=None):
    x = conn.execute("select * from lesson_card where id = %s", (lid,)).fetchone()
    if x is None or (actor is not None and not can_see(conn, actor, x["channel_id"])):
        raise OpportunityError("no such lesson")
    return x


RECHECK_DAYS = 90


def check_detail(d: dict | None) -> dict:
    """The five things a lesson must say beside its statement and evidence. A missing one is named."""
    d = dict(d or {})
    miss = [w for k, w in (("format", "the kind of video it was seen in"), ("sample", "how many videos and showings or views it rests on"), ("use", "what the next build does differently"),
                           ("recheck_how", "what would retire it")) if len(str(d.get(k) or "").strip()) < 3]
    alts = [a for a in d.get("alternatives") or [] if len(str(a).strip()) >= 5] if isinstance(d.get("alternatives"), (list, tuple)) else []
    if len({str(a).strip().lower() for a in alts}) < 2:
        miss.append("at least two other explanations")
    try:
        by = dt.date.fromisoformat(str(d.get("recheck_by")))
    except ValueError:
        by, _ = None, miss.append("the date to check it again")
    if miss:
        raise OpportunityError("a lesson also needs " + ", ".join(miss))
    if not clock.today() < by <= clock.today() + dt.timedelta(days=RECHECK_DAYS):
        raise OpportunityError(f"the date to check it again must be within the next {RECHECK_DAYS} days")
    return {**d, "alternatives": alts, "recheck_by": by.isoformat()}


def out_of_date(x) -> bool:
    """Whether a lesson has passed the day it was to be checked again. Lessons from before that day was asked for have none."""
    by = (x["detail"] or {}).get("recheck_by")
    return bool(by) and dt.date.fromisoformat(by) < clock.today()


def _videos(conn, t) -> set[str]:
    """The videos a test rested on, by folder name or YouTube ID."""
    g = (t["packaging"] or {}).get("groups") or {}
    ids = [str(x) for x in (t["actual"] or {}).get("metric_value_ids") or []]
    return {*(g.get("first") or []), *(g.get("second") or [])} | ({r["v"] for r in conn.execute("select distinct yt_video_id as v from metric_value where id = any(%s::uuid[]) and yt_video_id <> ''", (ids,))} if ids else set())


def propose(conn, *, actor, statement, factor, kind, scope, trial_ids=(), legacy_lesson_ids=(), channel_id=None,
            supersedes=None, detail=None) -> uuid.UUID:
    """Check the kind and scope against the evidence, then store the proposal."""
    ask(conn, "lesson.propose", actor, channel_id=channel_id)
    if factor not in COMPONENT_OF:
        raise OpportunityError(f"factor must be one of {sorted(COMPONENT_OF)}")
    trial_ids = list(dict.fromkeys(str(t) for t in trial_ids))                    # the same test named twice is one test
    ts = [conn.execute("select * from trial where id = %s", (t,)).fetchone() for t in trial_ids]
    if any(t is None for t in ts):
        raise OpportunityError("a cited trial does not exist")
    legacy = [conn.execute("select l.*, e.channel_id from lesson l join experiment e on e.id = l.experiment_id where l.id = %s",
                           (x,)).fetchone() for x in legacy_lesson_ids]
    if any(x is None for x in legacy):
        raise OpportunityError("a cited Phase 4 lesson does not exist")
    for t in ts:
        if t["status"] not in ("completed", "inconclusive"):
            raise OpportunityError("lessons come from finished trials")
        if not can_see(conn, actor, t["channel_id"]):
            raise OpportunityError("a cited trial is on a channel you cannot reach")
    outcomes = [t["outcome"] for t in ts] + ["success"] * len(legacy)
    conclusive = [o for o in outcomes if o in ("success", "failure")]
    channels = {t["channel_id"] for t in ts if t["channel_id"]} | {x["channel_id"] for x in legacy if x["channel_id"]}
    if scope != "workspace" and channel_id is not None and any(str(c) != str(channel_id) for c in channels):
        raise OpportunityError("a lesson for one channel needs its tests on that same channel")
    if kind == "confirmed":
        sets = [_videos(conn, t) for t in ts]
        if any(a & b for i, a in enumerate(sets) for b in sets[:i]):
            raise OpportunityError("two of the tests share videos, so they do not confirm each other")
        if len(conclusive) < 2 or len(set(conclusive)) != 1 or len(conclusive) != len(outcomes) or conclusive[0] != "success":
            raise OpportunityError("a confirmed lesson needs at least two conclusive trials (or Phase 4 lessons) that all"
                                   " succeeded; one result is at most tentative")
    elif kind == "tentative":
        if not conclusive or "failure" in conclusive:
            raise OpportunityError("a tentative lesson needs at least one conclusive successful trial")
    elif kind == "rejected_hypothesis":
        if not conclusive or set(conclusive) != {"failure"}:
            raise OpportunityError("a rejected hypothesis comes from trials that failed")
    elif kind == "context_observation":
        pass
    else:
        raise OpportunityError("kind is confirmed, tentative, rejected_hypothesis or context_observation")
    if scope == "workspace" and not (kind == "confirmed" and len(ts) >= 3 and len(channels) >= 2):
        raise OpportunityError("a workspace-wide lesson needs a confirmed result from at least three trials on at least two"
                               " channels; one channel's result stays that channel's")
    if scope == "this_channel":
        if len(channels) != 1:
            raise OpportunityError("a channel lesson needs its trials on that one channel")
        channel_id = next(iter(channels))
    detail = check_detail(detail)
    confidence = "high" if kind == "confirmed" and len(conclusive) >= 3 else "medium" if kind == "confirmed" else "low"
    evidence = [{"trial": str(t["id"]), "outcome": t["outcome"], "observed": t["actual"], "interpretation": t["interpretation"]}
                for t in ts] + [{"phase4_lesson": str(x["id"]), "statement": x["statement"]} for x in legacy]
    lid = conn.execute(
        "insert into lesson_card (workspace_id, statement, kind, scope, channel_id, factor, trial_ids, legacy_lesson_ids,"
        " evidence, confidence, supersedes, detail, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s) returning id",
        (statement, kind, scope, channel_id, factor, Jsonb([str(t["id"]) for t in ts]),
         Jsonb([str(x["id"]) for x in legacy]), Jsonb(evidence), confidence, supersedes, Jsonb(detail), *actor)).fetchone()["id"]
    log(conn, "lesson_event", "lesson_id", lid, "proposed", actor, detail={"kind": kind, "scope": scope, "trials": len(ts)})
    return lid


def _move(conn, lid, to, actor, note="", action="lesson.review"):
    x = get(conn, lid, actor)
    if to not in FLOW[x["status"]]:
        raise OpportunityError(f"a {x['status']} lesson cannot become {to}")
    ask(conn, action, actor, channel_id=x["channel_id"])
    conn.execute("update lesson_card set status = %s, updated_at = now() where id = %s", (to, lid))
    log(conn, "lesson_event", "lesson_id", lid, to, actor, detail={"from": x["status"], "note": note})


def submit(conn, lid, *, actor, note=""):
    _move(conn, lid, "in_review", actor, note, "lesson.propose")


def review(conn, lid, *, actor, note):
    """A reviewer records what they checked in the evidence. It does not approve."""
    x = get(conn, lid, actor)
    ask(conn, "lesson.review", actor, channel_id=x["channel_id"])
    if len(note or "") < 10:
        raise OpportunityError("say what you checked in the evidence")
    log(conn, "lesson_event", "lesson_id", lid, "evidence_reviewed", actor, detail={"note": note})


def decide(conn, lid, decision, *, actor, note=""):
    if decision not in ("approved", "rejected"):
        raise OpportunityError("approve or reject")
    if decision == "approved" and not conn.execute("select 1 from lesson_event where lesson_id = %s and kind = 'evidence_reviewed'",
                                                   (lid,)).fetchone():
        raise OpportunityError("the evidence must be reviewed before the lesson is approved")
    _move(conn, lid, decision, actor, note, "lesson.approve")


def adopt(conn, lid, *, actor, into=("opportunity_evaluation",), note=""):
    _move(conn, lid, "adopted", actor, note, "lesson.adopt")
    conn.execute("update lesson_card set adopted_into = %s where id = %s", (Jsonb(list(into)), lid))


def recheck(conn, lid, *, actor, note):
    """The owner looked at a lesson again and it still holds: it counts for another stretch. What he checked is kept."""
    x = get(conn, lid, actor)
    ask(conn, "lesson.adopt", actor, channel_id=x["channel_id"])
    if x["status"] != "adopted":
        raise OpportunityError("only a lesson in use is checked again")
    if len(note or "") < 10:
        raise OpportunityError("say what you looked at")
    by = (clock.today() + dt.timedelta(days=RECHECK_DAYS)).isoformat()
    log(conn, "lesson_event", "lesson_id", lid, "rechecked", actor, detail={"note": note, "was": (x["detail"] or {}).get("recheck_by"), "recheck_by": by})
    conn.execute("update lesson_card set detail = detail || %s, updated_at = now() where id = %s", (Jsonb({"recheck_by": by}), lid))


def retire(conn, lid, *, actor, note):
    if len(note or "") < 10:
        raise OpportunityError("say why the lesson is retired (what evidence contradicts it)")
    _move(conn, lid, "retired", actor, note, "lesson.adopt")


def revise(conn, lid, *, actor, statement, kind, scope, trial_ids, note, detail=None) -> uuid.UUID:
    """A new lesson that replaces this one; the old one is retired and keeps its history."""
    old = get(conn, lid, actor)
    new = propose(conn, actor=actor, statement=statement, factor=old["factor"], kind=kind, scope=scope, trial_ids=trial_ids,
                  channel_id=old["channel_id"], supersedes=lid,
                  detail=detail or {k: v for k, v in (old["detail"] or {}).items() if k != "line_id"})
    if old["status"] in ("approved", "adopted"):
        retire(conn, lid, actor=actor, note=f"revised by {new}: {note}")
    return new


def adopted_for(conn, channel_id, *, all_channels=False) -> list[dict]:
    """Adopted lessons a recommendation for this channel may use: the channel's own and workspace-wide ones, unless out of date
    or about a single video."""
    rows = conn.execute("select * from lesson_card where status = 'adopted' order by updated_at desc").fetchall()
    return [dict(r) for r in rows if not out_of_date(r) and (all_channels or r["scope"] == "workspace" or
                                                             (channel_id is not None and r["channel_id"] == channel_id and r["scope"] != "this_video"))]


def lesson_record(conn, lid) -> tuple[int, int]:
    """How often decisions that used this lesson were later borne out by a trial."""
    rows = conn.execute("select outcome from lesson_use where lesson_id = %s and outcome <> 'unknown'", (lid,)).fetchall()
    return sum(r["outcome"] == "helped" for r in rows), sum(r["outcome"] == "did_not_help" for r in rows)


def trial_finished(conn, tid, outcome, actor):
    """Tell the lessons that informed the trial how it went; flag adopted lessons the result goes against."""
    t = conn.execute("select * from trial where id = %s", (tid,)).fetchone()
    for lid in t["informed_by"]:
        if outcome in ("success", "failure"):
            conn.execute("insert into lesson_use (workspace_id, lesson_id, used_in, outcome, outcome_source, author_kind,"
                         " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s)",
                         (lid, f"trial:{tid}", "helped" if outcome == "success" else "did_not_help", tid, *actor))
    if outcome != "failure":
        return
    for x in conn.execute("select * from lesson_card where status = 'adopted' and kind in ('confirmed', 'tentative')"
                          " and channel_id is not distinct from %s", (t["channel_id"],)).fetchall():
        if str(x["id"]) in t["informed_by"]:
            log(conn, "lesson_event", "lesson_id", x["id"], "contradicted", actor,
                detail={"trial": str(tid), "note": "a trial built on this lesson failed; review whether it still holds"})
            notifications.emit(conn, kind="review.decision_needed", severity="info", title="A lesson may no longer hold",
                               body=f"Trial '{t['name']}' failed although it followed '{x['statement'][:120]}'.",
                               dedupe_key=f"lesson.contradicted:{x['id']}:{tid}")


def history(conn, lid) -> list[dict]:
    return [dict(r) for r in conn.execute("select kind, detail, author_kind, author_ref, created_at from lesson_event where"
                                          " lesson_id = %s order by created_at, id", (lid,))]


def library(conn, actor) -> list[dict]:
    from .common import visible_channels
    vis = visible_channels(conn, actor)
    return [dict(r) for r in conn.execute("select * from lesson_card order by updated_at desc")
            if r["channel_id"] is None or vis is None or r["channel_id"] in vis]
