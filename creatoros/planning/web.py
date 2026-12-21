"""Planning and packaging routes, and the /plan page.

Writes need the editor role; approvals need the owner role and are always recorded as the signed-in person.
Nothing here publishes, schedules on YouTube, or uploads anywhere.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import uuid

from fastapi import Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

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
    def ranking(p=Depends(person, scope="function")):
        conn, _ = p
        return run(lambda: compare.ranking(conn))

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
        return run(lambda: {"weeks": capacity.calendar(conn, start or dt.date.today(), min(max(weeks, 1), 12)),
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

    @app.get("/plan", response_class=HTMLResponse)
    def plan_page(p=Depends(person, scope="function")):
        conn, me = p
        from ..ui.web import render
        return render(conn, str(me["user_id"]), title="Ideas & calendar", body=render_plan(conn), active="plan")


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""))


def render_plan(conn) -> str:
    """Ideas and calendar: the human-made ranking, the capacity calendar, every idea with its evidence state, and lessons."""
    from ..ui import components as U
    ideas = conn.execute("select * from idea order by created_at desc limit 200").fetchall()
    rk = compare.ranking(conn)
    cal = capacity.calendar(conn, dt.date.today(), 4)
    chans = [(str(c["id"]), c["name"]) for c in conn.execute("select id, name from channel order by name")]
    new_idea = U.button("New idea", ic="plus", kind="primary", act="/api/v1/ideas", done="Idea added", form={
        "title": "New idea", "body": "An idea is a working title and a reason a viewer would care. It is not scheduled or made yet.",
        "fields": [{"name": "working_title", "label": "Working title", "min": 1},
                   {"name": "description", "label": "What it is", "type": "textarea", "required": False},
                   {"name": "viewer_interest", "label": "Why a viewer would click", "required": False},
                   {"name": "format", "label": "Format", "type": "select", "options": [[x, x] for x in
                                                                                     ("explainer", "commentary", "story", "data", "other")]}]
                  + ([{"name": "channel_id", "label": "Channel", "type": "select", "options": [[i, n] for i, n in chans]}] if chans else [])})
    # ranking
    r_rows, r_cls = [], []
    for k, r in enumerate(rk["ranked"], 1):
        lo, hi = r["plausible_positions"]
        r_rows.append([U.raw(f'<span class="num">{k}</span>'),
                       U.raw(f"<b>{_e(r['title'])}</b>" + (" " + U.badge("needs more comparisons", "warn") if r["under_compared"] else "")),
                       U.raw(f'<span class="num">{lo}–{hi}</span>'), r["vs_next"] or "—", U.raw(f'<span class="num">{r["comparisons"]}</span>')])
        r_cls.append("row-warn" if r["under_compared"] else "")
    notes = []
    if rk["not_compared"]:
        notes.append(U.callout("Not compared yet", ", ".join(map(str, rk["not_compared"])), tone="info"))
    if rk["conflicts"]:
        notes.append(U.callout("Conflicting judgements", "; ".join(c["kind"] + ": " + ", ".join(c["ideas"]) for c in rk["conflicts"]), tone="warn"))
    if rk["next"]:
        notes.append(U.callout("Compare next", "; ".join((" vs ".join(map(str, n["compare"])) if "compare" in n else "evidence for " + str(n["evidence_for"]))
                                                        + f" ({n['why']})" for n in rk["next"]), tone="info", ic="split"))
    ranking = U.card(U.table(["#", "Idea", "Plausible positions", "Against the next one", "Comparisons"], r_rows, row_cls=r_cls, numeric=(4,),
                             empty_state=U.empty("No ranking yet", "Ranking comes only from a person comparing two ideas side by side, with reasons."
                                                 " There is no overall score.", ic="scale", compact=True)),
                     title="Ranking", ic="scale", flush=True, sub=rk["method"])
    ranking = (f'<div class="grid g-main"><div>{ranking}</div><div class="stack">{"".join(notes)}</div></div>' if notes else ranking)
    # calendar
    c_rows, c_cls = [], []
    for w in cal:
        for c in w["channels"]:
            need, have = w["need"]["render_h"], w["have"]["render_h"]
            c_rows.append([w["week"], c["channel"], U.raw(f'<span class="num">{c["planned"]} / {c["target"]}</span>'),
                           U.raw(f'<div style="min-width:80px">{U.progress(min(1, (c["planned"] / c["target"]) if c["target"] else 0), tone="ok" if c["planned"] >= c["target"] else "warn")}</div>'),
                           U.status(c["status"]), U.raw(f'<span class="num">{need} of {have} h</span>')])
            c_cls.append("row-bad" if float(need or 0) > float(have or 0) else "")
    calendar = U.card(U.table(["Week", "Channel", "Planned / target", "", "State", "Render hours"], c_rows, row_cls=c_cls,
                              empty_state=U.empty("Nothing planned", "Schedule an idea to a date to see it against each channel's target"
                                                  " and the render hours available.", ic="calendar", compact=True)),
                      title="Calendar", ic="calendar", flush=True, sub="Next four weeks. Planning only: nothing is scheduled on YouTube.")
    # ideas
    i_rows, i_cls = [], []
    for i in ideas:
        ev = I.evidence_status(conn, i["id"])
        un = len(ev["unsupported_important_claims"])
        i_rows.append([U.raw(f"<b>{_e(i['working_title'])}</b>" + (f"<div class=meta>{_e(i['viewer_interest'])}</div>" if i.get("viewer_interest") else "")),
                       U.status(i["status"]), i["format"], U.badge("evidence-backed", "ok") if ev["evidence_backed"] else
                       U.badge(f"{un} unsupported claim(s)", "warn"), U.time_rel(i["created_at"])])
        i_cls.append("" if ev["evidence_backed"] else "row-warn")
    idea_tbl = U.card(U.table(["Idea", "Status", "Format", "Evidence", "Added"], i_rows, row_cls=i_cls, filter_placeholder="Filter ideas",
                              empty_state=U.empty("No ideas yet", "Add an idea, or adopt one from an opportunity.", ic="lightbulb",
                                                  actions=new_idea)), title="Ideas", ic="lightbulb", flush=True)
    ls = conn.execute("select l.statement, l.strength, l.scope, c.name from lesson l join experiment e on e.id = l.experiment_id"
                      " left join channel c on c.id = e.channel_id order by l.created_at desc limit 50").fetchall()
    lessons = U.card(U.table(["Lesson", "Channel", "Rests on"], [[x["statement"], x["name"] or "this video only", x["strength"].replace("_", " ")] for x in ls]),
                     title="Lessons from real results", ic="book-open", flush=True) if ls else ""
    return (U.header("Ideas & calendar", lede="Nothing on this page publishes. Approvals are recorded as you.", actions=new_idea,
                     badges=" " + U.badge(f"{len(ideas)} ideas", "idle")) +
            f'<div class="stack">{ranking}{calendar}{idea_tbl}{lessons}</div>')
