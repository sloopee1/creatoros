"""Production routes: pipelines, assets and rights, productions, the review player, the recommender.

Nothing here can publish or upload anywhere. The review player shows a render with everything that
went into it and takes notes and repair requests; that is all.
"""
from __future__ import annotations

import html
import json
import uuid

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from .. import audit, auth, db
from . import engine, pipeline, recommend
from .registry import STEPS, TREATMENTS, load_all


class CompileReq(BaseModel):
    definition: dict
    params: dict = {}


class SaveReq(BaseModel):
    definition: dict


class AssetReq(BaseModel):
    sha: str
    kind: str
    title: str
    source: str
    rights_basis: str
    source_ref: str = ""
    creator: str = ""
    licence: str = ""
    permitted_usage: str = ""
    attribution: str = ""
    restrictions: str = ""


class RightsReq(BaseModel):
    decision: str
    note: str


class StartReq(BaseModel):
    pipeline: str
    version: int | None = None
    title: str
    script: str
    assets: dict[str, str] = {}
    research: dict | None = None
    params: dict = {}
    channel_id: str | None = None


class ReviseReq(BaseModel):
    script: str | None = None
    params: dict = {}


class NoteReq(BaseModel):
    kind: str = "note"
    body: str = Field(min_length=1, max_length=4000)
    beat_id: str | None = None
    segment_id: str | None = None
    at_seconds: float | None = None


class UploadUrlReq(BaseModel):
    task_id: str
    lease_token: str
    sha: str
    size: int


class Concept(BaseModel):
    concept: dict


def mount(app, *, store, person, same_site_post, need, worker_session):
    load_all()

    def _ws(me):
        return me["workspace_id"]

    def link_for(ws):
        return (lambda sha: store.download_url(ws, sha)) if store is not None else None

    def _prod(conn, pid):
        try:
            row = conn.execute("select * from production where id = %s", (str(uuid.UUID(pid)),)).fetchone()
        except ValueError:
            row = None
        if row is None:
            raise HTTPException(404, "no such production")
        return row

    # -- workers: a place to put a step's output ---------------------------------------------------
    @app.post("/worker/v1/upload-url")
    def upload_url(body: UploadUrlReq, s=Depends(worker_session, scope="function")):
        conn, worker = s
        if store is None:
            raise HTTPException(503, "no file store configured")
        ok = conn.execute("select 1 from task where id = %s and lease_token = %s and status = 'leased' and"
                          " lease_worker_id = %s and lease_until >= now()",
                          (body.task_id, body.lease_token, worker["id"])).fetchone()
        if not ok:
            raise HTTPException(409, "not the current holder of that task")
        ws = conn.execute("select app_workspace() as w").fetchone()["w"]
        if store.exists(ws, body.sha):
            return {"exists": True}
        return {"exists": False, "url": store.upload_url(ws, body.sha, body.size)}

    # -- pipelines ---------------------------------------------------------------------------------
    @app.get("/api/v1/pipelines")
    def list_pipelines(p=Depends(person, scope="function")):
        conn, _ = p
        return {"pipelines": [{**r, "id": str(r["id"])} for r in conn.execute(
            "select id, name, version, body_hash, description, created_at from pipeline_definition order by name, version")],
            "steps": sorted(STEPS), "treatments": sorted(TREATMENTS)}

    @app.post("/api/v1/pipelines/compile", dependencies=[Depends(same_site_post)])
    def compile_pipeline(body: CompileReq, p=Depends(person, scope="function")):
        try:
            plan = pipeline.compile(body.definition, body.params)
        except pipeline.PipelineError as e:
            raise HTTPException(422, str(e))
        return {"ok": True, "hash": plan.hash, "plan": plan.describe()}

    @app.post("/api/v1/pipelines", dependencies=[Depends(same_site_post)])
    def save_pipeline(body: SaveReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "editor")
        try:
            row = engine.save_pipeline(conn, body.definition, actor=("person", str(me["user_id"])))
        except (pipeline.PipelineError, engine.ProductionError) as e:
            raise HTTPException(422, str(e))
        return {"id": str(row["id"]), "name": row["name"], "version": row["version"]}

    # -- assets and rights ------------------------------------------------------------------------
    @app.get("/api/v1/assets")
    def list_assets(p=Depends(person, scope="function")):
        conn, _ = p
        out = []
        for a in conn.execute("select * from asset where source <> 'generated' order by created_at desc limit 500"):
            out.append({"id": str(a["id"]), "title": a["title"], "kind": a["kind"], "basis": a["rights_basis"],
                        "verification": a["verification"], "problems": [w for _, w in engine.rights_problems(a)]})
        return {"assets": out}

    @app.post("/api/v1/assets", dependencies=[Depends(same_site_post)])
    def add_asset(body: AssetReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "editor")
        ws = _ws(me)
        if store is None or not store.exists(ws, body.sha):
            raise HTTPException(404, "upload the file first; no stored file has that hash")
        path = str(store._path(ws, body.sha)) if hasattr(store, "_path") else None
        if path is None:
            raise HTTPException(501, "registering assets from object storage needs a local copy in Phase 3")
        try:
            aid = engine.register_asset(conn, store, ws, path, kind=body.kind, title=body.title, source=body.source,
                                        rights_basis=body.rights_basis, source_ref=body.source_ref, creator=body.creator,
                                        licence=body.licence, permitted_usage=body.permitted_usage,
                                        attribution=body.attribution, restrictions=body.restrictions,
                                        actor=("person", str(me["user_id"])))
        except Exception as e:  # noqa: BLE001 - database checks (e.g. CC BY without attribution) answer here
            raise HTTPException(422, str(e).splitlines()[0])
        return {"id": str(aid), "verification": "unverified"}

    @app.post("/api/v1/assets/{aid}/rights", dependencies=[Depends(same_site_post)])
    def decide_rights(aid: str, body: RightsReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "owner")
        try:
            engine.verify_asset(conn, aid, by=str(me["user_id"]), decision=body.decision, note=body.note)
        except engine.ProductionError as e:
            raise HTTPException(422, str(e))
        return {"ok": True}

    # -- productions -----------------------------------------------------------------------------
    @app.post("/api/v1/productions", dependencies=[Depends(same_site_post)])
    def start_production(body: StartReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "editor")
        if store is None:
            raise HTTPException(503, "no file store configured")
        try:
            pid = engine.start(conn, store, _ws(me), pipeline=body.pipeline, version=body.version, title=body.title,
                               script=body.script, assets={k: uuid.UUID(v) for k, v in body.assets.items()},
                               research=body.research, params=body.params, channel_id=body.channel_id,
                               actor=("person", str(me["user_id"])))
        except (engine.ProductionError, pipeline.PipelineError, ValueError) as e:
            raise HTTPException(422, str(e))
        return {"id": str(pid)}

    @app.post("/api/v1/productions/{pid}/advance", dependencies=[Depends(same_site_post)])
    def advance(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "editor")
        _prod(conn, pid)
        return engine.advance(conn, store, _ws(me), pid, link=link_for(_ws(me)))

    @app.post("/api/v1/productions/{pid}/revise", dependencies=[Depends(same_site_post)])
    def revise(pid: str, body: ReviseReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "editor")
        _prod(conn, pid)
        return {"id": str(engine.revise(conn, store, _ws(me), pid, script=body.script, params=body.params,
                                        actor=("person", str(me["user_id"]))))}

    @app.get("/api/v1/productions/{pid}")
    def get_production(pid: str, p=Depends(person, scope="function")):
        conn, _ = p
        pr = _prod(conn, pid)
        return {"id": pid, "title": pr["title"], "status": pr["status"], "status_reason": pr["status_reason"],
                "readiness": pr["readiness"], "readiness_reasons": pr["readiness_reasons"],
                "checks": [dict(r) for r in conn.execute(
                    "select check_id, source, result, severity, location, evidence, repair from check_result"
                    " where production_id = %s order by created_at", (pid,))],
                "cost": engine.cost_report(conn, pid)}

    def _final(conn, pid, slot=("assemble", "video")):
        a = conn.execute("select * from artefact where production_id = %s and node_id = %s and slot = %s"
                         " order by created_at desc limit 1", (pid, *slot)).fetchone()
        if a is None:
            raise HTTPException(404, "not rendered yet")
        return a

    @app.get("/api/v1/productions/{pid}/video")
    def video(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        _prod(conn, pid)
        a = _final(conn, pid)
        if hasattr(store, "_path"):
            return FileResponse(store._path(_ws(me), a["sha256"]), media_type="video/mp4")
        return RedirectResponse(store.download_url(_ws(me), a["sha256"]))

    @app.get("/api/v1/productions/{pid}/timeline.otio")
    def otio_file(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        _prod(conn, pid)
        a = _final(conn, pid, ("timeline", "timeline"))
        with store.open(_ws(me), a["sha256"]) as f:
            return HTMLResponse(f.read().decode(), media_type="application/json",
                                headers={"Content-Disposition": f'attachment; filename="{pid}.otio"'})

    @app.post("/api/v1/productions/{pid}/notes", dependencies=[Depends(same_site_post)])
    def add_note(pid: str, body: NoteReq, p=Depends(person, scope="function")):
        conn, me = p
        need(me, "editor")
        _prod(conn, pid)
        if body.kind not in ("note", "repair_request"):
            raise HTTPException(422, "kind is note or repair_request")
        nid = conn.execute("insert into review_note (workspace_id, production_id, beat_id, segment_id, at_seconds, kind,"
                           " body, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, 'person', %s)"
                           " returning id", (pid, body.beat_id, body.segment_id, body.at_seconds, body.kind, body.body,
                                             str(me["user_id"]))).fetchone()["id"]
        audit.append(conn, actor_kind="person", actor_ref=str(me["user_id"]), action=f"review.{body.kind}",
                     subject=pid, detail={"beat": body.beat_id, "segment": body.segment_id})
        return {"id": str(nid)}

    @app.post("/api/v1/recommend", dependencies=[Depends(same_site_post)])
    def recommend_pipeline(body: Concept, p=Depends(person, scope="function")):
        conn, _ = p
        return recommend.recommend(conn, body.concept)

    @app.get("/productions", response_class=HTMLResponse)
    def list_page(p=Depends(person, scope="function")):
        conn, _ = p
        rows = conn.execute("select p.id, p.title, p.status, p.readiness, p.created_at, p.channel_id, c.name as channel, d.name, d.version from production p"
                            " join pipeline_definition d on d.id = p.pipeline_id left join channel c on c.id = p.channel_id order by p.created_at desc limit 100").fetchall()
        rows = [r for r in rows if r["channel_id"] is None or auth.may_reach_channel(conn, str(_["user_id"]), r["channel_id"])]
        from ..ui.web import render
        return render(conn, str(_["user_id"]), title="Renders", body=render_productions(conn, rows), active="productions")

    @app.get("/review/{pid}", response_class=HTMLResponse)
    def review(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        pr = _prod(conn, pid)
        if pr["channel_id"] and not auth.may_reach_channel(conn, str(me["user_id"]), pr["channel_id"]):
            raise HTTPException(404, "no such production")
        from ..ui import components as U
        from ..ui.web import render
        try:
            with conn.transaction():
                body = render_review(conn, store, me["workspace_id"], pr)
        except FileNotFoundError:
            body = U.header(pr["title"], eyebrow="Render") + U.callout("The files of this render are not here", "CreatorOS remembers it, but its stored files are missing on this machine, so it cannot be shown or decided on.", tone="bad")
        return render(conn, str(me["user_id"]), title=pr["title"], body=body,
                      active="review" if pr["channel_id"] else "productions", channel=pr["channel_id"], crumbs=[(pr["title"], "")])


COLOURS = {"footage": "#3d7a5a", "bite": "#1f7fa6", "title_card": "#444", "text_on_screen": "#666", "generated_image": "#358",
           "still_image": "#538", "stock_image": "#835", "chart": "#8a5a00"}


def render_productions(conn, rows) -> str:
    from ..ui import components as U
    from ..ui.icons import icon
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    runs = conn.execute("select production_id, count(*) filter (where status in ('done', 'reused')) as done, count(*) as total,"
                        " coalesce(sum(wall_ms), 0) as wall, count(*) filter (where status = 'reused') as reused from step_run group by"
                        " production_id").fetchall()
    st = {r["production_id"]: r for r in runs}
    cost = {r["run_ref"]: r["s"] for r in conn.execute("select run_ref, sum(amount_micros) as s from cost_entry group by run_ref")}
    body = []
    for r in rows:
        x = st.get(r["id"])
        prog = U.raw(f'{U.progress(float(x["done"]) / float(x["total"]) if x["total"] else 0, tone="ok" if r["status"] == "done" else "bad" if r["status"] in ("failed", "blocked") else "")}'
                     f'<div class="meta num">{x["done"]}/{x["total"]} steps · {x["reused"]} reused</div>') if x else U.raw('<span class="meta">no steps yet</span>')
        body.append([U.raw(f'<a href="/review/{r["id"]}"><b>{html.escape(r["title"])}</b></a>'), r["channel"] or "None: a test", f"{r['name'].replace('_', ' ')} v{r['version']}", U.status(r["status"]),
                     U.raw(f'<div style="min-width:140px">{prog}</div>'), U.status(r["readiness"]),
                     U.raw(f'<span class="num">{(float(x["wall"] or 0) / 1000 if x else 0):,.1f} s</span>'),
                     U.raw(f'<span class="num">US${float(cost.get(str(r["id"]), 0) or 0) / 1e6:,.2f}</span>'), U.time_rel(r["created_at"])])
    cls = ["row-bad" if r["status"] in ("failed", "blocked") else "" for r in rows]
    summary = " ".join(U.badge(f"{k} {n}", None) for k, n in sorted(counts.items()))
    return (U.header("Renders", lede="Every run of CreatorOS's own production engine. The videos in the plan are under Videos; most of those are made outside this engine.",
                     badges=" " + summary) +
            U.card(U.table(["Render", "Channel", "Pipeline", "State", "Steps", "Review", "Work time", "Cost", "Started"], body, row_cls=cls,
                           filter_placeholder="Find a render",
                           empty_state=U.empty("No renders yet", "A render starts from an approved idea or a pipeline in the editor.",
                                               ic="clapperboard", actions=U.button("Open pipelines", href="/pipelines", size="sm"))), flush=True))


def render_review(conn, store, ws, pr) -> str:
    """The review player: the video and its timeline, readiness with blocking problems apart from warnings, the person's
    decision, and every check, finding, note, repair, version, rights record, disclosure and caption behind it."""
    from ..review import readiness as RD
    from ..review.web import sections
    from ..ui import components as U
    from ..ui.icons import icon
    e = html.escape
    pid = str(pr["id"])
    plan_row = conn.execute("select sha256 from artefact where production_id = %s and node_id = 'timeline' and slot = 'plan'"
                            " order by created_at desc limit 1", (pid,)).fetchone()
    plan = json.loads(engine._read(store, ws, plan_row["sha256"])) if plan_row else None
    checks = conn.execute("select * from check_result where production_id = %s order by severity, check_id", (pid,)).fetchall()
    notes = conn.execute("select * from review_note where production_id = %s order by created_at", (pid,)).fetchall()
    runs = {r["item"]: r for r in conn.execute("select item, status, wall_ms from step_run where production_id = %s and node_id = 'render'", (pid,))}
    pdef = conn.execute("select name, version from pipeline_definition where id = %s", (pr["pipeline_id"],)).fetchone()
    assets = {str(a["id"]): a for a in conn.execute("select * from asset where id = any(%s)", (pr["asset_ids"],))}
    by_sha = {a["sha256"]: a for a in assets.values()}
    flagged = {}
    for c in checks:
        if c["result"] == "fail":
            for loc in c["location"] or []:
                if isinstance(loc, dict) and loc.get("segment"):
                    flagged.setdefault(loc["segment"], []).append(c["check_id"])
    rd = RD.compute(conn, pid, store, ws) if pr["status"] == "done" else None
    readiness_word = pr["readiness"].replace("_", " ")
    # -- header and decision
    api = f"/api/v1/review/{pid}"
    note_form = lambda t, lab, need=False: {"title": t, "body": "Your note is kept with the decision in the audit log.",  # noqa: E731
                                           "fields": [{"name": "note", "label": lab, "type": "textarea", "required": need, "min": 3 if need else 0}]}
    can_approve = rd is not None and rd["state"] == "ready_for_approval"
    decision = (U.button("Approve", ic="circle-check", kind="primary", act=f"{api}/decision", body={"decision": "approve"},
                         form=note_form("Approve this video?", "Note (optional)"), done="Approved",
                         disabled=not can_approve, title=None if can_approve else "Approval opens when readiness says ready for approval")
                + U.menu(icon("chevron-down", 15), [
                    U.raw(U.button("Request changes", kind="ghost", act=f"{api}/decision", body={"decision": "request_changes"},
                                   form=note_form("Request changes", "What needs to change?", True), done="Changes requested",
                                   attrs=' role="menuitem"')),
                    U.raw(U.button("Defer", kind="ghost", act=f"{api}/decision", body={"decision": "defer"},
                                   form=note_form("Defer the decision", "Why defer?", True), done="Deferred", attrs=' role="menuitem"')),
                    None,
                    U.raw(U.button("Reject", kind="ghost danger-ghost", act=f"{api}/decision", body={"decision": "reject"},
                                   form={**note_form("Reject this video?", "Why is it rejected?", True), "danger": True,
                                         "confirmLabel": "Reject"}, done="Rejected", attrs=' role="menuitem"'))],
                    kind="", size="", title="More decisions"))
    actions = (U.button("Run checks", ic="refresh-cw", act=f"{api}/run", done="Review checks ran",
                        title="Run the analysers, similarity, disclosure and readiness again") +
               U.button("Timeline", ic="external-link", href=f"/api/v1/productions/{pid}/timeline.otio",
                        title="Download the timeline (OpenTimelineIO)") + decision)
    badges = " " + U.status(pr["status"]) + (" " + U.status(rd["state"]) if rd else "")
    out = [U.header(pr["title"], eyebrow=f"Review · {pdef['name']} v{pdef['version']}", badges=badges, actions=actions,
                    lede=U.raw(f'Render <code>{pid[:8]}</code>' + (f' · revision of <a href="/review/{pr["parent_id"]}"><code>{str(pr["parent_id"])[:8]}</code></a>'
                                                                    if pr["parent_id"] else "") +
                               f' · production readiness: <b>{e(readiness_word)}</b> · <a href="/api/v1/productions/{pid}/timeline.otio">'
                               'timeline (OpenTimelineIO)</a> · <span title="Publishing is locked workspace-wide">publishing is switched off</span>'))]
    if pr["status_reason"]:
        out.append(U.callout(f"The render is {pr['status']}", pr["status_reason"], tone="bad" if pr["status"] in ("failed", "blocked") else "warn"))
    # -- readiness summary
    if rd:
        groups = [("Blocking", rd["blocked_by"], "bad", "octagon-alert"), ("Needs changes", rd["changes"], "warn", "triangle-alert"),
                  ("Waiting for a person", rd["pending"], "info", "clock")]
        lists = "".join(f'<div style="margin-top:10px"><div class="sev {"critical" if t == "bad" else "major" if t == "warn" else "note"}">'
                        f'{icon(ic, 13)}{e(lab)} · {len(items)}</div><ul class="small" style="margin:6px 0 0;padding-left:18px">'
                        + "".join(f"<li>{e(x)}</li>" for x in items[:12]) + (f"<li class=faint>and {len(items) - 12} more</li>" if len(items) > 12 else "")
                        + "</ul></div>" for lab, items, t, ic in groups if items)
        ready_card = U.card(f'<div class="row" style="justify-content:space-between"><span>Readiness: <b>{e(rd["state"].replace("_", " "))}</b></span>'
                            f'{U.status(rd["state"])}</div>' + (lists or '<p class="small" style="margin-top:10px">Nothing blocks or waits.'
                                                                   ' A person may approve.</p>')
                            + '<p class="meta" style="margin-top:12px">Only a person approves. Every decision is checked by the policy engine'
                              ' and written to the audit log.</p>',
                            title="Readiness", ic="badge-check", cls="attn" if rd["blocked_by"] else ("warn" if rd["changes"] else ""))
    else:
        ready_card = U.card(U.empty("No readiness yet", "Readiness is worked out once the render finishes.", ic="clock", compact=True),
                            title="Readiness", ic="badge-check")
    # -- player, timeline, notes
    if plan:
        D = plan["duration"] or 1
        tl = "".join(f'<a href="#" onclick="seek({s["t0"]});return false" data-tip-h="<b>{e(s["id"])}</b> · {e(s["beat"])}<br>{e(s["treatment"])}'
                     f' · {s["t0"]:.1f}-{s["t1"]:.1f} s{"<br>failed: " + e(", ".join(flagged[s["id"]])) if s["id"] in flagged else ""}"'
                     f' class="{"flag" if s["id"] in flagged else ""}" style="left:{100 * s["t0"] / D:.3f}%;width:{100 * (s["t1"] - s["t0"]) / D:.3f}%;'
                     f'background:{COLOURS.get(s["treatment"], "#5d6676")}" aria-label="Jump to {e(s["id"])} at {s["t0"]:.1f} seconds">{e(s["id"])}</a>'
                     for s in plan["segments"])
        used = sorted({s["treatment"] for s in plan["segments"]})
        legend = "".join(f'<span><i style="background:{COLOURS.get(t, "#5d6676")}"></i>{e(t.replace("_", " "))}</span>' for t in used) + \
            '<span><i style="background:var(--surface);box-shadow:inset 0 -3px 0 var(--bad-solid)"></i>a check failed here</span>'
        player = (f'<div class="video-frame"><video controls preload="metadata" src="/api/v1/productions/{pid}/video"></video></div>'
                  f'<div style="margin-top:10px" class="tline">{tl}</div><div class="legend">{legend}</div>')
    else:
        player = U.empty("Not rendered yet", "The player and timeline appear when the render finishes.", ic="film")
    note_box = (f'<form id="nf" onsubmit="return false" class="card" style="padding:12px;margin-top:12px">'
                f'<label class="label" for="nf-body">Note or repair request</label>'
                f'<textarea class="input" id="nf-body" name="body" rows="2" placeholder="What did you notice? The time is taken from the player."></textarea>'
                f'<div class="row" style="margin-top:8px"><label class="small">Beat <input class="input sm" name="beat" style="width:72px"></label>'
                f'<label class="small">Segment <input class="input sm" name="seg" style="width:72px"></label><span class="grow"></span>'
                f'<button type="button" class="btn sm" onclick="note(\'note\', this)">Add note</button>'
                f'<button type="button" class="btn sm primary" onclick="note(\'repair_request\', this)">Request repair</button></div></form>')
    beats_tbl = U.table(["Beat", "When", "Treatment", "Words", "Sources"], [
        [U.raw(f'<a href="#" onclick="seek({b["t0"]});return false"><code>{e(b["id"])}</code></a>'), U.raw(f'<span class="num">{b["t0"]:.1f}-{b["t1"]:.1f}</span>'),
         b["treatment"].replace("_", " "), b["text"][:160], ", ".join(b.get("sources", [])) or "—"] for b in (plan or {}).get("beats", [])],
        dense=True, empty_state=U.empty("No beats", "Beats appear once the timeline is planned.", compact=True))
    out.append(f'<div class="grid g-main"><div>{player}{note_box}</div><div class="stack">{ready_card}</div></div>'
               f'<div class="section">{U.card(beats_tbl, title="Beats", ic="list-todo", flush=True)}</div>')
    # -- detail tabs
    seg_rows, seg_cls = [], []
    for s in (plan or {}).get("segments", []):
        src = s["media"].get("src") or s["media"].get("image")
        a = by_sha.get(src) if src else None
        if a is None and src:
            a = conn.execute("select * from asset where sha256 = %s order by created_at desc limit 1", (src,)).fetchone()
        probs = engine.rights_problems(a) if a else []
        rights = ("own work (no external asset)" if not src else
                  (f"{a['rights_basis']}, {a['verification']}" + (f" — {', '.join(w for _, w in probs)}" if probs else "")) if a else "NOT REGISTERED")
        r = runs.get(s["id"], {})
        seg_rows.append([U.raw(f'<a href="#" onclick="seek({s["t0"]});return false"><code>{e(s["id"])}</code></a>'), s["beat"],
                         U.raw(f'<span class="num">{s["t0"]:.2f}-{s["t1"]:.2f}</span>'), U.num(s["frames"]),
                         f"{s['treatment']} {s['params'].get('motion', '')}".strip(),
                         (a["title"] if a else "—") + ((" @" + str(s["params"].get("in"))) if "in" in s["params"] else ""),
                         U.badge(rights, "bad" if src and (not a or probs) else "ok", ic="shield-check"),
                         U.raw(f'{U.status(r.get("status", "unknown"))} <span class="meta num">{str(r["wall_ms"]) + " ms" if r.get("wall_ms") else ""}</span>'),
                         U.badge(", ".join(flagged[s["id"]]), "bad") if s["id"] in flagged else U.badge("ok", "ok")])
        seg_cls.append("row-bad" if s["id"] in flagged else "")
    seg_html = U.table(["Segment", "Beat", "When", "Frames", "Treatment", "Asset", "Rights", "Render", "Checks"], seg_rows, row_cls=seg_cls,
                       dense=True, empty_state=U.empty("No segments", "Segments appear when the timeline is planned.", compact=True))
    chk_rows = [[U.raw(f"<b>{e(c['check_id'])}</b>"), c["source"], U.status(c["result"]), U.sev(c["severity"]),
                 U.raw(f'<span class="meta">{e(json.dumps(c["location"])[:120])}</span>'), U.raw(f'<span class="meta">{e(json.dumps(c["evidence"])[:200])}</span>'),
                 c["repair"] or "—"] for c in checks]
    chk_cls = ["row-bad" if c["result"] == "fail" and c["severity"] == "critical" else "row-warn" if c["result"] == "fail" else "" for c in checks]
    chk_html = U.table(["Check", "Source", "Result", "Severity", "Where", "Evidence", "Repair"], chk_rows, row_cls=chk_cls,
                       empty_state=U.empty("No checks yet", "The render's quality checks appear when it finishes.", compact=True))
    note_rows = [[U.status(n["kind"]), n["beat_id"] or "—", n["segment_id"] or "—",
                  U.raw(f'<span class="num">{float(n["at_seconds"]):.1f} s</span>') if n["at_seconds"] is not None else "—", n["body"], U.status(n["status"])]
                 for n in notes]
    notes_html = U.table(["Kind", "Beat", "Segment", "At", "Note", "Status"], note_rows,
                         empty_state=U.empty("No notes", "Notes and repair requests you add from the player appear here.", ic="file-text", compact=True))
    fails = sum(1 for c in checks if c["result"] == "fail")
    out.append(U.section("Details", U.tabs([
        ("review", "Review", sections(conn, store, ws, pr), None),
        ("segments", "Segments", U.card(seg_html, flush=True), len(seg_rows)),
        ("checks", "Checks", U.card(chk_html, flush=True), f"{fails} failed" if fails else len(checks)),
        ("notes", "Notes", U.card(notes_html, flush=True), len(notes)),
    ], id="review")))
    js = """<script>
function seek(t){const v=document.querySelector('video');if(!v)return;v.currentTime=t;v.play()}
async function note(kind,btn){const f=document.getElementById('nf');const v=document.querySelector('video');
if(!f.body.value.trim()){CreatorOS.toast('bad','Write the note first');f.body.focus();return}
const b={kind:kind,body:f.body.value,beat_id:f.beat.value||null,segment_id:f.seg.value||null,at_seconds:v?v.currentTime:null};
CreatorOS.run(btn,location.pathname.replace('/review/','/api/v1/productions/')+'/notes',b,{done:kind==='note'?'Note added':'Repair requested'})}
</script>"""
    return "".join(out) + js


__all__ = ["mount", "render_review", "Jsonb", "db"]
