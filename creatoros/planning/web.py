"""Planning and packaging routes. The pages are in ui/ideas_page.py and ui/calendar_page.py.

Writes need the editor role; approvals need the owner role and are always recorded as the signed-in person.
Nothing here publishes, schedules on YouTube, or uploads anywhere.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .. import clock
from ..production import recommend
from . import capacity, compare, experiments, ideas as I, packaging, treatments


class IdeaReq(BaseModel):
    working_title: str = Field(min_length=1, max_length=200)
    description: str = ""
    audience: str = ""
    topic: str = ""
    format: str = "explainer"
    viewer_interest: str = ""
    needs_show_footage: bool = False
    target_minutes: float | None = None
    rights_notes: str = ""
    channel_id: str | None = None


class EditReq(BaseModel):
    fields: dict


class StatusReq(BaseModel):
    status: str
    note: str = ""


class ClaimReq(BaseModel):
    statement: str = Field(min_length=3)
    important: bool = True


class EvidenceReq(BaseModel):
    type: str
    statement: str = Field(min_length=3)
    source: str = ""
    source_ref: str = ""
    claim_id: str | None = None
    verification: str | None = None
    confidence: str | None = None
    provenance: dict = {}


class ApproveReq(BaseModel):
    decision: str = "approved"
    note: str = ""
    detail: dict = {}
    ai_recommended: bool = False


class CompareReq(BaseModel):
    a: str
    b: str
    outcome: str
    reasoning: str = Field(min_length=10)
    factors: dict = {}


class PairReq(BaseModel):
    a: str
    b: str


class AdoptReq(BaseModel):
    note: str = ""


class TargetReq(BaseModel):
    channel_id: str
    uploads_per_week: int = Field(ge=0, le=21)


class ScheduleReq(BaseModel):
    publish_date: dt.date


class PlanReq(BaseModel):
    script: str
    pipeline: str
    assets: dict[str, str] = {}


class TreatmentReq(BaseModel):
    beat_id: str
    treatment: str
    params: dict | None = None


class TitleReq(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    replaces: str | None = None


class ThumbReq(BaseModel):
    sha: str
    subject: str = ""
    focal_point: str = ""
    overlay_text: str = ""
    overlay_box: list[float] | None = None
    composition: str = ""
    replaces: str | None = None


class OverrideReq(BaseModel):
    a: str
    b: str
    check: str
    reason: str = Field(min_length=10)


class ContextReq(BaseModel):
    title_id: str
    thumbnail_id: str


class AssessReq(ContextReq):
    clear: bool
    compelling: bool
    note: str = ""


class ExperimentReq(BaseModel):
    objective: str = Field(min_length=10)
    tests: str
    a: dict
    b: dict
    start_date: dt.date | None = None
    end_date: dt.date | None = None


class ResultReq(BaseModel):
    source: str
    outcome: str
    metrics: dict = {}
    evidence_ref: str = Field(min_length=1)
    limitations: str = Field(min_length=10)
    interpretation: str = ""


class LessonReq(BaseModel):
    factor: str = Field(min_length=1)
    statement: str = Field(min_length=10)


def _jsonable(x):
    return json.loads(json.dumps(x, default=str))


def mount(app, *, store, person, same_site_post, need):
    def editor(p):
        conn, me = p
        need(me, "editor")
        return conn, me, ("person", str(me["user_id"]))

    def owner(p):
        conn, me = p
        need(me, "owner")
        return conn, me, str(me["user_id"])

    def run(fn):
        try:
            return _jsonable(fn())
        except I.PlanningError as e:
            raise HTTPException(422, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))

    post = {"dependencies": [Depends(same_site_post)]}

    # ideas
    @app.post("/api/v1/ideas", **post)
    def new_idea(body: IdeaReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: {"id": str(I.create(conn, actor=actor, **body.model_dump()))})

    @app.get("/api/v1/ideas")
    def list_ideas(p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: {"ideas": [I._public(r) for r in conn.execute("select * from idea order by created_at desc")]})

    @app.get("/api/v1/ideas/{iid}")
    def one_idea(iid: str, p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: {"idea": I._public(I.get(conn, iid)), "evidence": I.evidence_status(conn, iid),
                            "history": I.history(conn, iid), "pipelines": recommend.for_idea(conn, I.get(conn, iid)),
                            "lessons": experiments.lessons_for(conn, I.get(conn, iid)["channel_id"])})

    @app.post("/api/v1/ideas/{iid}/edit", **post)
    def edit_idea(iid: str, body: EditReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: I.edit(conn, iid, actor=actor, **body.fields) or {"ok": True})

    @app.post("/api/v1/ideas/{iid}/status", **post)
    def idea_status(iid: str, body: StatusReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: I.set_status(conn, iid, body.status, actor=actor, note=body.note) or {"ok": True})

    @app.post("/api/v1/ideas/{iid}/claims", **post)
    def add_claim(iid: str, body: ClaimReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: {"id": str(I.add_claim(conn, iid, body.statement, actor=actor, important=body.important))})

    @app.post("/api/v1/ideas/{iid}/evidence", **post)
    def add_evidence(iid: str, body: EvidenceReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: {"id": str(I.add_evidence(conn, iid, actor=actor, **body.model_dump()))})

    @app.post("/api/v1/approvals/{subject_type}/{sid}", **post)
    def approve(subject_type: str, sid: str, body: ApproveReq, p=Depends(person, scope="function")):
        conn, _, me = owner(p)
        if subject_type == "treatment_plan" and body.decision == "approved":
            return run(lambda: treatments.approve(conn, sid, person=me, note=body.note) or {"ok": True})
        if subject_type in ("title", "thumbnail") and body.decision == "approved":
            return run(lambda: packaging.approve_variant(conn, subject_type, sid, person=me, note=body.note) or {"ok": True})
        if subject_type == "distinctness_override":
            raise HTTPException(422, "use the override route; it checks the finding")
        if subject_type == "pipeline_choice" and not body.detail.get("pipeline"):
            raise HTTPException(422, "a pipeline choice names the pipeline in detail.pipeline")
        return run(lambda: I.approve(conn, subject_type, sid, person=me, decision=body.decision, note=body.note,
                                     detail=body.detail, ai_recommended=body.ai_recommended) or {"ok": True})

    # comparison and ranking
    @app.post("/api/v1/compare/side-by-side")
    def side(body: PairReq, p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: compare.side_by_side(conn, body.a, body.b))

    @app.post("/api/v1/compare", **post)
    def record(body: CompareReq, p=Depends(person, scope="function")):
        conn, me, _ = editor(p)
        return run(lambda: {"id": str(compare.record(conn, body.a, body.b, body.outcome, body.reasoning,
                                                     person=str(me["user_id"]), factors=body.factors))})

    @app.post("/api/v1/compare/suggest", **post)
    def suggest(body: PairReq, p=Depends(person, scope="function")):
        conn, _, _ = editor(p)
        return run(lambda: compare.suggest(conn, body.a, body.b))

    @app.post("/api/v1/compare/suggestions/{sid}/adopt", **post)
    def adopt(sid: str, body: AdoptReq, p=Depends(person, scope="function")):
        conn, me, _ = editor(p)
        return run(lambda: {"id": str(compare.adopt(conn, sid, person=str(me["user_id"]), note=body.note))})

    @app.get("/api/v1/ranking")
    def ranking(channel: uuid.UUID | None = None, p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: compare.ranking(conn, channel))

    @app.get("/api/v1/ranking/explain")
    def explain(a: str, b: str, p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: compare.explain(conn, a, b))

    # capacity and calendar
    @app.post("/api/v1/targets", **post)
    def set_target(body: TargetReq, p=Depends(person, scope="function")):
        conn, _, me = owner(p)
        return run(lambda: capacity.set_target(conn, body.channel_id, body.uploads_per_week, actor=("person", me)) or {"ok": True})

    @app.post("/api/v1/ideas/{iid}/schedule", **post)
    def schedule(iid: str, body: ScheduleReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: capacity.schedule(conn, iid, body.publish_date, actor=actor))

    @app.get("/api/v1/calendar")
    def calendar(start: dt.date | None = None, weeks: int = 4, p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: {"weeks": capacity.calendar(conn, start or clock.today(), min(max(weeks, 1), 12)),
                            "settings": capacity.settings(conn)})

    # treatment plans
    @app.post("/api/v1/ideas/{iid}/plans", **post)
    def new_plan(iid: str, body: PlanReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: treatments.plan(conn, treatments.build(conn, iid, body.script, body.pipeline, assets=body.assets,
                                                                  actor=actor)))

    @app.get("/api/v1/plans/{pid}")
    def get_plan(pid: str, p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: treatments.plan(conn, pid))

    @app.post("/api/v1/plans/{pid}/treatment", **post)
    def change(pid: str, body: TreatmentReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: treatments.plan(conn, treatments.change_treatment(conn, pid, body.beat_id, body.treatment,
                                                                             actor=actor, params=body.params)))

    @app.post("/api/v1/plans/{pid}/produce", **post)
    def produce(pid: str, p=Depends(person, scope="function")):
        conn, me, _ = owner(p)
        if store is None:
            raise HTTPException(503, "no file store configured")
        return run(lambda: {"production": str(treatments.produce(conn, store, me["workspace_id"], pid, person=str(me["user_id"])))})

    @app.get("/api/v1/treatments/catalogue")
    def catalogue(p=Depends(person, scope="function")):
        return {k: {"treatment": t, "note": n, "available": t is not None} for k, (t, n) in treatments.CATALOGUE.items()}

    # packaging
    @app.post("/api/v1/ideas/{iid}/titles", **post)
    def add_title(iid: str, body: TitleReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: {"id": str(packaging.add_title(conn, iid, body.text, actor=actor, replaces=body.replaces))})

    @app.post("/api/v1/ideas/{iid}/thumbnails", **post)
    def add_thumb(iid: str, body: ThumbReq, p=Depends(person, scope="function")):
        conn, me, actor = editor(p)
        if store is None:
            raise HTTPException(503, "no file store configured")
        d = body.model_dump()
        return run(lambda: {"id": str(packaging.add_thumbnail(conn, store, me["workspace_id"], iid, actor=actor, **d))})

    @app.get("/api/v1/ideas/{iid}/distinctness")
    def distinct(iid: str, p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: packaging.distinct_set(conn, iid))

    @app.post("/api/v1/packaging/override", **post)
    def override(body: OverrideReq, p=Depends(person, scope="function")):
        conn, _, me = owner(p)
        return run(lambda: packaging.override(conn, body.a, body.b, body.check, person=me, reason=body.reason) or {"ok": True})

    @app.post("/api/v1/packaging/context", **post)
    def context(body: ContextReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: packaging.context_test(conn, body.title_id, body.thumbnail_id, actor=actor))

    @app.post("/api/v1/packaging/assess", **post)
    def assess(body: AssessReq, p=Depends(person, scope="function")):
        conn, me, _ = editor(p)
        return run(lambda: packaging.person_assessment(conn, body.title_id, body.thumbnail_id, person=str(me["user_id"]),
                                                       clear=body.clear, compelling=body.compelling, note=body.note)
                   or {"ok": True})

    # experiments
    @app.post("/api/v1/ideas/{iid}/experiments", **post)
    def new_experiment(iid: str, body: ExperimentReq, p=Depends(person, scope="function")):
        conn, _, actor = editor(p)
        return run(lambda: {"id": str(experiments.create(conn, iid, actor=actor, **body.model_dump()))})

    @app.post("/api/v1/experiments/{eid}/results", **post)
    def result(eid: str, body: ResultReq, p=Depends(person, scope="function")):
        conn, me, _ = editor(p)
        return run(lambda: {"id": str(experiments.record_result(conn, eid, person=str(me["user_id"]), **body.model_dump()))})

    @app.post("/api/v1/results/{rid}/lesson", **post)
    def lesson(rid: str, body: LessonReq, p=Depends(person, scope="function")):
        conn, me, _ = editor(p)
        return run(lambda: {"id": (lambda x: str(x) if x else None)(
            experiments.learn(conn, rid, factor=body.factor, statement=body.statement, person=str(me["user_id"])))})
