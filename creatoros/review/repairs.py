"""Targeted repair requests, rendered through the Phase 3 segment cache.

A repair is raised against one render version and one beat or segment. Applying repairs makes a new render
version of the same video (engine.revise): only segments whose inputs changed render again; the rest are reused
from the cache. Both versions and every status change are kept.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from .. import audit
from ..production import engine
from . import common as C

OPEN = ("open", "assigned", "in_progress", "awaiting_review", "reopened")
FLOW = {"open": {"assigned", "in_progress", "rejected"}, "assigned": {"in_progress", "rejected"},
        "in_progress": {"awaiting_review", "open"}, "awaiting_review": {"resolved", "reopened"},
        "resolved": {"reopened"}, "rejected": {"reopened"}, "reopened": {"assigned", "in_progress", "rejected"}}


def _event(conn, rid, frm, to, actor, note="", detail=None):
    conn.execute("insert into repair_event (workspace_id, repair_id, from_status, to_status, note, detail, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)",
                 (rid, frm, to, note, Jsonb(detail or {}), *actor))


def request(conn, prod_id, *, target, problem, severity, requested_change, actor, beat_id=None, segment_id=None,
            evidence=None, finding_id=None) -> str:
    p = C.production(conn, prod_id)
    C.ask(conn, "repair.request", actor, channel_id=p["channel_id"], subject_id=str(prod_id), severity=severity)
    if finding_id:
        f = conn.execute("select production_id, beat_id, segment_id, evidence from review_finding where id = %s",
                         (finding_id,)).fetchone()
        if f is None or f["production_id"] != p["id"]:
            raise C.ReviewError("that finding is not about this render")
        beat_id, segment_id = beat_id or f["beat_id"], segment_id or f["segment_id"]
        evidence = {**(evidence or {}), "finding": str(finding_id), "finding_evidence": f["evidence"]}
    rid = conn.execute(
        "insert into repair_request (workspace_id, video_id, production_id, target, beat_id, segment_id, problem, severity,"
        " requested_change, evidence, finding_id, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s) returning id",
        (C.video_root(conn, prod_id), prod_id, target, beat_id, segment_id, problem, severity, requested_change,
         Jsonb(evidence or {}), finding_id, *actor)).fetchone()["id"]
    _event(conn, rid, "", "open", actor, "raised")
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="repair.requested", subject=str(rid),
                 detail={"render": str(prod_id), "target": target, "beat": beat_id or "", "segment": segment_id or "",
                         "severity": severity})
    return str(rid)


def get(conn, rid):
    r = conn.execute("select * from repair_request where id = %s", (rid,)).fetchone()
    if r is None:
        raise C.ReviewError("no such repair request")
    return r


def update(conn, rid, to, *, person, note="", assigned_to=None):
    """A person moves a repair along its flow. Resolving needs the fixing render to exist and be reviewed."""
    r = get(conn, rid)
    if to not in FLOW.get(r["status"], ()):
        raise C.ReviewError(f"a repair cannot go from {r['status']} to {to}")
    p = C.production(conn, r["production_id"])
    d = C.ask(conn, "repair.update", ("person", person), channel_id=p["channel_id"], subject_id=str(rid), to=to)
    if to == "resolved":
        if r["fixed_in"] is None:
            raise C.ReviewError("nothing has been rendered for this repair yet")
        if C.production(conn, r["fixed_in"])["status"] != "done":
            raise C.ReviewError("the fixing render has not finished")
        conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, policy_decision_id,"
                     " author_kind, author_ref) values (app_workspace(), 'repair', %s, 'approved', %s, %s, %s, 'person', %s)",
                     (rid, note, Jsonb({"fixed_in": str(r["fixed_in"])}), d.id, person))
    _event(conn, rid, r["status"], to, ("person", person), note)
    conn.execute("update repair_request set status = %s, assigned_to = coalesce(%s, assigned_to) where id = %s",
                 (to, assigned_to, rid))
    audit.append(conn, actor_kind="person", actor_ref=person, action=f"repair.{to}", subject=str(rid),
                 detail={"from": r["status"], "note": note[:300]})


def apply(conn, store, ws, repair_ids: list, *, actor, script: str | None = None, params: dict | None = None,
          assets: dict | None = None) -> str:
    """Render a new version of the video carrying these repairs. Starts the render; `sync` records the outcome."""
    reqs = [get(conn, x) for x in repair_ids]
    if not reqs:
        raise C.ReviewError("no repairs given")
    base = {r["production_id"] for r in reqs}
    if len(base) != 1:
        raise C.ReviewError("repairs applied together must be raised against the same render")
    if any(r["status"] not in ("open", "assigned", "reopened") for r in reqs):
        raise C.ReviewError("only open, assigned or reopened repairs can be applied")
    worst = max((r["severity"] for r in reqs), key=lambda s: {"minor": 1, "major": 2, "critical": 3}[s])
    parent = C.production(conn, base.pop())
    C.ask(conn, "repair.apply", actor, channel_id=parent["channel_id"], subject_id=str(parent["id"]), severity=worst)
    new = engine.revise(conn, store, ws, parent["id"], script=script, params=params, assets=assets, actor=actor)
    for r in reqs:
        _event(conn, r["id"], r["status"], "in_progress", actor, "re-rendering", {"render": str(new)})
        conn.execute("update repair_request set status = 'in_progress', fixed_in = %s where id = %s", (new, r["id"]))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="repair.applied", subject=str(new),
                 detail={"repairs": [str(r["id"]) for r in reqs], "from_render": str(parent["id"])})
    idea = C.idea_for(conn, parent["id"])
    if idea is not None:
        conn.execute("update idea set production_id = %s where id = %s", (new, idea["id"]))
    return str(new)


def rerender_stats(conn, prod_id) -> dict:
    rows = conn.execute("select status, count(*) as n from step_run where production_id = %s and node_id = 'render'"
                        " group by status", (prod_id,)).fetchall()
    d = {r["status"]: r["n"] for r in rows}
    return {"segments_rendered": d.get("done", 0), "segments_reused": d.get("reused", 0)}


def unchanged(conn, prod_id) -> dict | None:
    """What this render changed on screen against the one before it, from the frame fingerprints both renders recorded.
    None when there is nothing to compare: a first render, or one that was not finished in stretches."""
    q = ("select p.id, a.meta from production p join artefact a on a.id = p.final_artefact_id where a.meta ? 'stretches' and p.status = 'done'")
    me = conn.execute(q + " and p.id = %s", (prod_id,)).fetchone()
    if me is None:
        return None
    p = C.production(conn, prod_id)
    old = conn.execute(q + " and p.id = %s", (p["parent_id"],)).fetchone() if p["parent_id"] else conn.execute(
        q + " and p.title = %s and p.channel_id is not distinct from %s and p.created_at < %s order by p.created_at desc limit 1",
        (p["title"], p["channel_id"], p["created_at"])).fetchone()
    if old is None:
        return None
    a, b = ({tuple(x) for x in r["meta"]["stretches"]} for r in (old, me))
    fps = (p["params"] or {}).get("fps") or 24
    new = sorted(b - a)
    return {"against": str(old["id"]), "same_length": old["meta"]["frames"] == me["meta"]["frames"], "stretches": len(b), "changed": len(new),
            "frames": me["meta"]["frames"], "frames_same": sum(y - x for x, y, _ in b & a), "sound_same": old["meta"].get("sound") == me["meta"].get("sound"),
            "where": [[round(x / fps, 1), round(y / fps, 1)] for x, y, _ in new]}


def sync(conn, prod_id=None) -> int:
    """Move in-progress repairs whose render finished to awaiting review, recording what was re-rendered."""
    q = "select * from repair_request where status = 'in_progress' and fixed_in is not null"
    rows = conn.execute(q + (" and fixed_in = %s" if prod_id else ""), (prod_id,) if prod_id else ()).fetchall()
    n = 0
    for r in rows:
        p = C.production(conn, r["fixed_in"])
        if p["status"] in ("done", "failed", "blocked"):
            to = "awaiting_review" if p["status"] == "done" else "open"
            stats = rerender_stats(conn, r["fixed_in"])
            _event(conn, r["id"], "in_progress", to, ("step", "review.repairs"),
                   "render finished" if to == "awaiting_review" else f"render {p['status']}", stats)
            conn.execute("update repair_request set status = %s where id = %s", (to, r["id"]))
            n += 1
    return n


def for_video(conn, prod_id) -> list[dict]:
    return conn.execute("select * from repair_request where video_id = %s order by created_at",
                        (C.video_root(conn, prod_id),)).fetchall()


def history(conn, rid) -> list[dict]:
    return conn.execute("select * from repair_event where repair_id = %s order by created_at", (rid,)).fetchall()
