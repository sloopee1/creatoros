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

from .. import audit, db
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
        rows = conn.execute("select p.id, p.title, p.status, p.readiness, p.created_at, d.name, d.version from production p"
                            " join pipeline_definition d on d.id = p.pipeline_id order by p.created_at desc limit 100").fetchall()
        body = "".join(f"<tr><td><a href='/review/{r['id']}'>{html.escape(r['title'])}</a></td><td>{r['name']} v{r['version']}</td>"
                       f"<td>{r['status']}</td><td>{r['readiness']}</td></tr>" for r in rows)
        return HTMLResponse(PAGE.format(title="Productions", body=f"<h1>Productions</h1><table><tr><th>Video</th><th>Pipeline</th>"
                                                                   f"<th>Status</th><th>Readiness</th></tr>{body}</table>"))

    @app.get("/review/{pid}", response_class=HTMLResponse)
    def review(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        pr = _prod(conn, pid)
        return HTMLResponse(render_review(conn, store, me["workspace_id"], pr))


PAGE = """<!doctype html><meta charset=utf-8><title>{title}</title>
<style>body{{font:14px system-ui;margin:20px;max-width:1280px}}table{{border-collapse:collapse;margin:6px 0 18px;width:100%}}
td,th{{border:1px solid #ccc;padding:3px 6px;text-align:left;vertical-align:top}}.fail{{color:#a40;font-weight:600}}
.pass{{color:#286}}.muted{{color:#777}}tr.seg:hover{{background:#f4f1ea;cursor:pointer}}tr.cur{{background:#fff2cc}}
.grid{{display:grid;grid-template-columns:640px 1fr;gap:18px}}video{{width:640px;background:#000}}
.bar{{position:relative;height:26px;background:#eee;margin:6px 0}}.bar div{{position:absolute;top:0;height:26px;
border-right:1px solid #fff;font-size:10px;overflow:hidden;color:#fff}}</style>
<script>
function seek(t){{const v=document.querySelector('video');v.currentTime=t;v.play()}}
async function note(kind){{const f=document.getElementById('nf');const v=document.querySelector('video');
const b={{kind:kind,body:f.body.value,beat_id:f.beat.value||null,segment_id:f.seg.value||null,at_seconds:v?v.currentTime:null}};
const r=await fetch(location.pathname.replace('/review/','/api/v1/productions/')+'/notes',{{method:'POST',headers:{{
'X-Requested-With':'CreatorOS','Content-Type':'application/json'}},body:JSON.stringify(b)}});
alert(r.ok?'Saved':'Refused: '+r.status);if(r.ok)location.reload()}}
</script>{body}"""

COLOURS = {"footage": "#486", "bite": "#1f7fa6", "title_card": "#444", "text_on_screen": "#666", "generated_image": "#358",
           "still_image": "#538", "stock_image": "#835", "chart": "#a70"}


def render_review(conn, store, ws, pr) -> str:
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
    out = [f"<h1>{e(pr['title'])}</h1>",
           f"<p>Pipeline <b>{e(pdef['name'])} v{pdef['version']}</b> · status <b>{e(pr['status'])}</b> · readiness "
           f"<b class={'pass' if pr['readiness'] == 'production_ready' else 'fail'}>{e(pr['readiness'].replace('_', ' '))}</b>"
           f" · render version: production {pid[:8]}{' (revision of ' + str(pr['parent_id'])[:8] + ')' if pr['parent_id'] else ''}"
           f" · <a href='/api/v1/productions/{pid}/timeline.otio'>timeline (OpenTimelineIO)</a>"
           " · publishing is switched off</p>"]
    if pr["readiness_reasons"]:
        out.append("<ul>" + "".join(f"<li class=fail>{e(r)}</li>" for r in pr["readiness_reasons"]) + "</ul>")
    if pr["status_reason"]:
        out.append(f"<p class=fail>{e(pr['status_reason'])}</p>")
    if plan:
        D = plan["duration"] or 1
        bar = "".join(f"<div title='{e(s['id'] + ' ' + s['beat'] + ' ' + s['treatment'])}' onclick='seek({s['t0']})' style='left:{100 * s['t0'] / D:.3f}%;"
                      f"width:{100 * (s['t1'] - s['t0']) / D:.3f}%;background:{'#c00' if s['id'] in flagged else COLOURS.get(s['treatment'], '#777')}'>{s['id']}</div>"
                      for s in plan["segments"])
        out.append(f"<div class=grid><div><video controls preload=metadata src='/api/v1/productions/{pid}/video'></video>"
                   f"<div class=bar>{bar}</div><p class=muted>Segments in time order; red = a check failed there. Click to jump.</p>"
                   "<form id=nf onsubmit='return false'><p><textarea name=body rows=3 cols=70 placeholder='Note or repair request'></textarea><br>"
                   "Beat <input name=beat size=5> Segment <input name=seg size=5> "
                   "<button onclick=\"note('note')\">Add note</button> <button onclick=\"note('repair_request')\">Request repair</button>"
                   " <span class=muted>(time is taken from the player)</span></p></form></div><div>")
        out.append("<h3>Beats</h3><table><tr><th>Beat</th><th>When</th><th>Treatment</th><th>Words</th><th>Sources</th></tr>")
        for b in plan["beats"]:
            out.append(f"<tr class=seg onclick='seek({b['t0']})'><td>{b['id']}</td><td>{b['t0']:.1f}–{b['t1']:.1f}</td>"
                       f"<td>{e(b['treatment'])}</td><td>{e(b['text'][:160])}</td><td>{e(', '.join(b.get('sources', [])))}</td></tr>")
        out.append("</table></div></div><h3>Segments</h3><table><tr><th>Segment</th><th>Beat</th><th>When</th><th>Frames</th>"
                   "<th>Treatment</th><th>Asset</th><th>Rights</th><th>Render</th><th>Checks</th></tr>")
        for s in plan["segments"]:
            src = s["media"].get("src") or s["media"].get("image")
            a = by_sha.get(src) if src else None
            if a is None and src:
                a = conn.execute("select * from asset where sha256 = %s order by created_at desc limit 1", (src,)).fetchone()
            rights = ("own work (no external asset)" if not src else
                      f"{a['rights_basis']}, {a['verification']}" + (f" — {', '.join(w for _, w in engine.rights_problems(a))}"
                                                                     if engine.rights_problems(a) else "") if a else "NOT REGISTERED")
            r = runs.get(s["id"], {})
            out.append(f"<tr class=seg onclick='seek({s['t0']})'><td>{s['id']}</td><td>{s['beat']}</td><td>{s['t0']:.2f}–{s['t1']:.2f}</td>"
                       f"<td>{s['frames']}</td><td>{e(s['treatment'])} {e(s['params'].get('motion', ''))}</td>"
                       f"<td>{e(a['title'] if a else '—')}{(' @' + str(s['params'].get('in'))) if 'in' in s['params'] else ''}</td>"
                       f"<td class={'fail' if src and (not a or engine.rights_problems(a)) else 'pass'}>{e(rights)}</td>"
                       f"<td>{e(r.get('status', '?'))}{(' ' + str(r['wall_ms']) + ' ms') if r.get('wall_ms') else ''}</td>"
                       f"<td class={'fail' if s['id'] in flagged else 'pass'}>{e(', '.join(flagged.get(s['id'], [])) or 'ok')}</td></tr>")
        out.append("</table>")
    out.append("<h3>Checks</h3><table><tr><th>Check</th><th>Source</th><th>Result</th><th>Severity</th><th>Where</th><th>Evidence</th><th>Repair</th></tr>")
    for c in checks:
        out.append(f"<tr><td>{e(c['check_id'])}</td><td>{c['source']}</td><td class={c['result']}>{c['result']}</td><td>{c['severity']}</td>"
                   f"<td>{e(json.dumps(c['location'])[:160])}</td><td class=muted>{e(json.dumps(c['evidence'])[:260])}</td><td>{e(c['repair'])}</td></tr>")
    out.append("</table><h3>Review notes</h3><table><tr><th>Kind</th><th>Beat</th><th>Segment</th><th>At</th><th>Note</th><th>Status</th></tr>")
    for n in notes:
        out.append(f"<tr><td>{n['kind']}</td><td>{e(n['beat_id'] or '')}</td><td>{e(n['segment_id'] or '')}</td>"
                   f"<td>{float(n['at_seconds']):.1f}</td><td>{e(n['body'])}</td><td>{n['status']}</td></tr>" if n['at_seconds'] is not None else
                   f"<tr><td>{n['kind']}</td><td>{e(n['beat_id'] or '')}</td><td>{e(n['segment_id'] or '')}</td><td></td><td>{e(n['body'])}</td><td>{n['status']}</td></tr>")
    out.append("</table>")
    from ..review.web import sections               # Phase 5: readiness, findings, frames, repairs, versions, rights
    out.append(sections(conn, store, ws, pr))
    return PAGE.format(title="Review: " + e(pr["title"]), body="".join(out))


__all__ = ["mount", "render_review", "Jsonb", "db"]
