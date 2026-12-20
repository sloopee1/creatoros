"""Channel proposals: planning artefacts for a possible new channel.

A proposal has no channel id and no function here creates, connects or launches a channel. Its demand
evidence must be evidence already recorded on the opportunity, at least one item of it verified. Workload is
calculated from the named pipelines' own step estimates and the owner's capacity settings, and labelled as an
estimate. A proposal must list launch conditions and at least one reason not to launch.
"""
from __future__ import annotations

import uuid

from psycopg.types.json import Jsonb

from .common import OpportunityError, ask, can_see, log


def get(conn, pid, actor=None):
    p = conn.execute("select p.*, o.channel_id from channel_proposal p join opportunity o on o.id = p.opportunity_id"
                     " where p.id = %s", (pid,)).fetchone()
    if p is None or (actor is not None and not can_see(conn, actor, p["channel_id"])):
        raise OpportunityError("no such proposal")
    return p


def workload(conn, pipelines, uploads_per_week) -> dict:
    from ..planning import capacity
    from . import intel
    facts = intel._pipeline_facts(conn, pipelines)
    st = capacity.settings(conn)
    per = float((st["per_video"] or {}).get("review_h") or 0)
    machine = [f["machine_seconds_rough"] for f in facts if f.get("exists")]
    return {"uploads_per_week": uploads_per_week,
            "person_hours_per_week": round(per * uploads_per_week, 2), "person_basis": st["basis"],
            "machine_seconds_per_video_rough": max(machine) if machine else None,
            "machine_basis": "sum of the pipeline steps' own expected runtimes; not measured on real productions",
            "paid_steps": sorted({p["step"] for f in facts for p in f.get("paid", [])}),
            "label": "estimate"}


def create(conn, opportunity_id, *, actor, concept, target_audience, positioning, demand_evidence, differentiation,
           formats, pipelines, example_concepts, uploads_per_week, risks, uncertainties, launch_conditions,
           reasons_not_to_launch, validation_trials=(), resources=None) -> uuid.UUID:
    from . import intel
    o = intel.get(conn, opportunity_id, actor)
    ask(conn, "proposal.create", actor, channel_id=o["channel_id"])
    if o["kind"] not in ("new_channel", "niche", "emerging_topic", "audience_need", "format", "from_lesson"):
        raise OpportunityError("a channel proposal grows from a new-channel, niche, topic, need or format opportunity")
    ev = {str(e["id"]): e for e in intel.evidence(conn, opportunity_id)}
    if not demand_evidence or any(str(x) not in ev for x in demand_evidence):
        raise OpportunityError("demand evidence must be evidence recorded on this opportunity")
    if not any(ev[str(x)]["verification"] == "verified" for x in demand_evidence):
        raise OpportunityError("at least one demand evidence item must be verified; hypotheses alone cannot show demand")
    if not launch_conditions or not reasons_not_to_launch:
        raise OpportunityError("list the launch conditions and at least one reason not to launch")
    for t in validation_trials:
        if conn.execute("select 1 from trial where id = %s", (t,)).fetchone() is None:
            raise OpportunityError("a validation trial does not exist")
    known = {r["name"] for r in conn.execute("select distinct name from pipeline_definition where role = 'pipeline'")}
    if set(pipelines) - known:
        raise OpportunityError(f"no saved pipeline named {sorted(set(pipelines) - known)}")
    wl = workload(conn, pipelines, uploads_per_week)
    pid = conn.execute(
        "insert into channel_proposal (workspace_id, opportunity_id, concept, target_audience, positioning, demand_evidence,"
        " differentiation, formats, pipelines, example_concepts, workload, resources, risks, uncertainties,"
        " validation_experiments, launch_conditions, reasons_not_to_launch, author_kind, author_ref) values (app_workspace(),"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (opportunity_id, concept, target_audience, positioning, Jsonb([str(x) for x in demand_evidence]), differentiation,
         Jsonb(list(formats)), list(pipelines), Jsonb(list(example_concepts)), Jsonb(wl),
         Jsonb(resources or {"spend_usd": 0, "note": "US$0 cap: free pipelines only"}), Jsonb(list(risks)),
         Jsonb(list(uncertainties)), Jsonb([str(t) for t in validation_trials]), Jsonb(list(launch_conditions)),
         Jsonb(list(reasons_not_to_launch)), *actor)).fetchone()["id"]
    log(conn, "proposal_event", "proposal_id", pid, "created", actor,
        detail={"opportunity": str(opportunity_id), "note": "planning artefact; no channel is created or connected"})
    return pid


def submit(conn, pid, *, actor):
    p = get(conn, pid, actor)
    ask(conn, "proposal.create", actor, channel_id=p["channel_id"])
    if p["status"] != "draft":
        raise OpportunityError("only a draft goes to review")
    conn.execute("update channel_proposal set status = 'in_review', updated_at = now() where id = %s", (pid,))
    log(conn, "proposal_event", "proposal_id", pid, "in_review", actor)


def review(conn, pid, decision, *, actor, note):
    """The owner's review. 'approved_for_validation' means: spend planning time on its trials. Not a launch."""
    p = get(conn, pid, actor)
    ask(conn, "proposal.review", actor, channel_id=p["channel_id"])
    if decision not in ("approved_for_validation", "rejected") or len(note or "") < 5:
        raise OpportunityError("decide approved_for_validation or rejected, with a note")
    if p["status"] != "in_review":
        raise OpportunityError("only a proposal in review can be decided")
    conn.execute("update channel_proposal set status = %s, updated_at = now() where id = %s", (decision, pid))
    log(conn, "proposal_event", "proposal_id", pid, decision, actor, detail={"note": note})


def listing(conn, actor) -> list[dict]:
    from .common import visible_channels
    vis = visible_channels(conn, actor)
    return [dict(r) for r in conn.execute("select p.*, o.name as opportunity, o.channel_id from channel_proposal p join"
                                          " opportunity o on o.id = p.opportunity_id order by p.updated_at desc")
            if r["channel_id"] is None or vis is None or r["channel_id"] in vis]


def history(conn, pid) -> list[dict]:
    return [dict(r) for r in conn.execute("select kind, detail, author_kind, author_ref, created_at from proposal_event where"
                                          " proposal_id = %s order by created_at, id", (pid,))]
