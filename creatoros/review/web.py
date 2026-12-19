"""Review, compliance and gate routes, the extra review-player sections, and the approval inbox page.

Routes only translate HTTP: every rule lives in the review modules and the central policy engine, so calling a
route directly gets exactly the answer the page gets. A policy refusal is answered (not raised) so the stored
refusal and its audit entry are kept.
"""
from __future__ import annotations

import html
import json
import os
import uuid

from fastapi import Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .. import policy
from . import common as C
from . import decisions, disclosure, evals, findings, frames, inbox, readiness, repairs, rights, risk, similarity


class CommentReq(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    severity: str = "note"
    at_seconds: float | None = None
    beat_id: str | None = None
    segment_id: str | None = None


class StatusReq(BaseModel):
    status: str
    summary: str = ""


class FrameReq(BaseModel):
    at_seconds: float
    span: float = 0.0
    frames: int = 1


class FindingDecisionReq(BaseModel):
    decision: str
    note: str = ""


class RepairReq(BaseModel):
    target: str
    problem: str
    severity: str
    requested_change: str
    beat_id: str | None = None
    segment_id: str | None = None
    finding_id: str | None = None
    evidence: dict = {}


class RepairStatusReq(BaseModel):
    status: str
    note: str = ""
    assigned_to: str | None = None


class ApplyReq(BaseModel):
    repair_ids: list[str]
    script: str | None = None
    params: dict | None = None
    assets: dict | None = None


class VideoDecisionReq(BaseModel):
    decision: str
    note: str = ""


class WaiveReq(BaseModel):
    check: str
    reason: str


class InboxReq(BaseModel):
    type: str
    subject: str
    action: str
    note: str = ""
    detail: dict = {}


class StopReq(BaseModel):
    engage: bool
    reason: str
    channel_id: str | None = None


class ModeReq(BaseModel):
    mode: str
    action_type: str = "*"


class AuthoriseReq(BaseModel):
    action: str
    max_per_day: int
    max_severity: str = "minor"


class IncidentReq(BaseModel):
    origin: str
    kind: str
    severity: str
    evidence: dict
    channel_id: str | None = None
    production_id: str | None = None


class IncidentUpdateReq(BaseModel):
    status: str
    resolution: str = ""
    preventive_action: str = ""


class LimitReq(BaseModel):
    channel_id: str | None = None
    window_days: int
    max_platform: int
    max_internal: int
    restricted_actions: list[str]


class EvalSetReq(BaseModel):
    role: str
    cases: list[dict]


class PromptReq(BaseModel):
    role: str
    model: str
    text: str


class NoteReq(BaseModel):
    note: str = ""


def _j(x):
    return json.loads(json.dumps(x, default=str))


def mount(app, *, store, person, same_site_post):
    post = {"dependencies": [Depends(same_site_post)]}

    def who(p):
        conn, me = p
        return conn, me, str(me["user_id"]), me["workspace_id"]

    def run(fn):
        try:
            return _j(fn())
        except policy.PolicyDenied as e:
            return JSONResponse({"detail": str(e), "outcome": e.decision.outcome, "rule": list(e.decision.rule_keys),
                                 "requires": e.decision.requires}, status_code=403)
        except C.ReviewError as e:
            raise HTTPException(422, str(e))

    def need_store():
        if store is None:
            raise HTTPException(503, "no file store configured")

    def visible(conn, me, pid):
        from .. import auth
        p = C.production(conn, pid) if _uuid(pid) else None
        if p is None or (p["channel_id"] is not None and not auth.may_reach_channel(conn, me["user_id"], p["channel_id"])):
            raise HTTPException(404, "no such render")
        return p

    @app.post("/api/v1/review/{pid}/run", **post)
    def review_run(pid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        need_store()
        visible(conn, me, pid)
        a = ("person", uid)
        return run(lambda: {"analysis": findings.analyse(conn, store, ws, pid, actor=a),
                            "similarity": similarity.run(conn, store, ws, pid, actor=a),
                            "disclosure": disclosure.assess(conn, store, ws, pid, actor=a),
                            "readiness": readiness.record(conn, store, ws, pid, actor=a)})

    @app.post("/api/v1/review/{pid}/comments", **post)
    def add_comment(pid: str, body: CommentReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)
        return run(lambda: {"id": decisions.comment(conn, pid, body.body, person=uid, severity=body.severity,
                                                    at_seconds=body.at_seconds, beat_id=body.beat_id,
                                                    segment_id=body.segment_id, store=store, ws=ws)})

    @app.post("/api/v1/review/{pid}/status", **post)
    def review_status(pid: str, body: StatusReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)
        return run(lambda: decisions.set_status(conn, pid, body.status, person=uid, summary=body.summary)
                   or readiness.record(conn, store, ws, pid, actor=("person", uid)))

    @app.post("/api/v1/review/{pid}/frames", **post)
    def take_frame(pid: str, body: FrameReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        need_store()
        visible(conn, me, pid)
        return run(lambda: {"id": frames.extract(conn, store, ws, pid, body.at_seconds, span=body.span, frames=body.frames,
                                                 actor=("person", uid))})

    @app.get("/api/v1/review/frames/{fid}")
    def frame_image(fid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        need_store()
        f = frames.get(conn, fid) if _uuid(fid) else None
        if f is None:
            raise HTTPException(404, "no such frame")
        visible(conn, me, str(f["production_id"]))
        return Response(C.read_bytes(store, ws, f["sha256"]), media_type="image/png")

    @app.post("/api/v1/review/findings/{fid}/decision", **post)
    def finding_decision(fid: str, body: FindingDecisionReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: findings.decide(conn, fid, body.decision, person=uid, note=body.note) or {"ok": True})

    @app.post("/api/v1/review/{pid}/repairs", **post)
    def new_repair(pid: str, body: RepairReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)
        return run(lambda: {"id": repairs.request(conn, pid, actor=("person", uid), **body.model_dump())})

    @app.post("/api/v1/repairs/{rid}/status", **post)
    def repair_status(rid: str, body: RepairStatusReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: repairs.update(conn, rid, body.status, person=uid, note=body.note, assigned_to=body.assigned_to)
                   or {"ok": True})

    @app.post("/api/v1/review/{pid}/repairs/apply", **post)
    def apply_repairs(pid: str, body: ApplyReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        need_store()
        visible(conn, me, pid)
        return run(lambda: {"render": repairs.apply(conn, store, ws, body.repair_ids, actor=("person", uid), script=body.script,
                                                    params=body.params, assets=body.assets)})

    @app.get("/api/v1/review/{pid}/readiness")
    def get_readiness(pid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)
        return _j(readiness.compute(conn, pid, store, ws))

    @app.post("/api/v1/review/{pid}/decision", **post)
    def video_decision(pid: str, body: VideoDecisionReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)
        return run(lambda: decisions.decide_video(conn, store, ws, pid, body.decision, person=uid, note=body.note))

    @app.post("/api/v1/review/{pid}/waive", **post)
    def waive(pid: str, body: WaiveReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)
        return run(lambda: decisions.waive_check(conn, pid, body.check, person=uid, reason=body.reason) or {"ok": True})

    @app.get("/api/v1/review/{pid}/rights")
    def rights_report(pid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)
        return _j(rights.compliance(conn, store, ws, pid))

    @app.get("/api/v1/inbox")
    def get_inbox(p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        from .. import auth
        chans = {c["id"] for c in auth.channels_for(conn, me["user_id"])}
        return _j({"items": [i for i in inbox.items(conn, store, ws, channels=chans | {None})]})

    @app.post("/api/v1/inbox/decide", **post)
    def inbox_decide(body: InboxReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: inbox.decide(conn, store, ws, body.type, body.subject, body.action, person=uid, note=body.note,
                                        detail=body.detail))

    @app.post("/api/v1/stop-switch", **post)
    def stop(body: StopReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        f = risk.engage_stop if body.engage else risk.release_stop
        return run(lambda: f(conn, person=uid, reason=body.reason, channel_id=body.channel_id) or {"ok": True})

    @app.post("/api/v1/channels/{cid}/mode", **post)
    def mode(cid: str, body: ModeReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: risk.set_mode(conn, cid, body.mode, person=uid, action_type=body.action_type) or {"ok": True})

    @app.post("/api/v1/channels/{cid}/authorise", **post)
    def authorise(cid: str, body: AuthoriseReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: risk.authorise(conn, cid, body.action, person=uid, max_per_day=body.max_per_day,
                                          max_severity=body.max_severity) or {"ok": True})

    @app.post("/api/v1/incidents", **post)
    def incident(body: IncidentReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: {"id": risk.record_incident(conn, actor=("person", uid), **body.model_dump())})

    @app.post("/api/v1/incidents/{iid}/update", **post)
    def incident_update(iid: str, body: IncidentUpdateReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: risk.update_incident(conn, iid, body.status, person=uid, resolution=body.resolution,
                                                preventive_action=body.preventive_action) or {"ok": True})

    @app.post("/api/v1/risk/limits", **post)
    def limits(body: LimitReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: risk.set_limit(conn, person=uid, **body.model_dump()) or {"ok": True})

    @app.get("/api/v1/risk")
    def risk_state(channel_id: str | None = None, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return _j(risk.evaluate(conn, channel_id))

    @app.post("/api/v1/evals/sets", **post)
    def eval_set(body: EvalSetReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: {"id": evals.create_set(conn, body.role, body.cases, person=uid)})

    @app.post("/api/v1/prompts", **post)
    def new_prompt(body: PromptReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: {"id": evals.create_prompt(conn, body.role, body.model, body.text, person=uid)})

    @app.post("/api/v1/prompts/{pid}/evaluate", **post)
    def evaluate(pid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        url = os.environ.get("CREATOROS_LOCAL_MODEL_URL")
        if not url:
            raise HTTPException(503, "no local model is configured (CREATOROS_LOCAL_MODEL_URL); nothing paid is called")
        import httpx
        http = httpx.Client()
        return run(lambda: evals.run(conn, pid, actor=("person", uid), caller=lambda prompt, model, inp:
                                     findings.call_model(http, url, model, prompt, inp, {})))

    @app.post("/api/v1/prompts/{pid}/promote", **post)
    def promote(pid: str, body: NoteReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: evals.promote(conn, pid, person=uid, note=body.note) or {"ok": True})

    @app.get("/inbox", response_class=HTMLResponse)
    def inbox_page(p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        from .. import auth
        chans = {c["id"] for c in auth.channels_for(conn, me["user_id"])} | {None}
        return HTMLResponse(render_inbox(inbox.items(conn, store, ws, channels=chans)))


def _uuid(x) -> bool:
    try:
        uuid.UUID(str(x))
        return True
    except ValueError:
        return False


def e(x):
    return html.escape(str(x if x is not None else ""))


INBOX_JS = """<script>
async function act(t,s,a,extra){const note=prompt('Note for the record ('+a+')','');if(note===null)return;
const r=await fetch('/api/v1/inbox/decide',{method:'POST',headers:{'X-Requested-With':'CreatorOS','Content-Type':'application/json'},
body:JSON.stringify({type:t,subject:s,action:a,note:note,detail:extra||{}})});const j=await r.json();
alert(r.ok?'Recorded':'Refused: '+(j.detail||r.status));if(r.ok)location.reload()}</script>"""


def render_inbox(items) -> str:
    from ..production.web import PAGE
    out = ["<h1>Approval inbox</h1><p class=muted>Only a person decides here. Every decision is checked by the policy engine"
           " and written to the audit log. Nothing here publishes.</p>", INBOX_JS,
           "<table><tr><th>Needs</th><th>Why</th><th>Video</th><th>Status</th><th>Evidence</th><th>Actions</th></tr>"]
    for it in items:
        extra = json.dumps({"check": it.get("check")} if it.get("check") else {})
        btns = " ".join(f"<button onclick='act({json.dumps(it['type'])},{json.dumps(it['subject'])},{json.dumps(a)},{extra})'>"
                        f"{e(a.replace('_', ' '))}</button>" for a in it["actions"] if a not in ("grant_exception", "replace_asset",
                                                                                                 "update incidents", "change limit"))
        v = it.get("video") or {}
        link = f"<a href='/review/{e(v.get('production'))}'>{e(v.get('title') or 'render')}</a>" if v.get("production") else ""
        out.append(f"<tr><td>{e(it['what'])}</td><td>{e(it['why'])}</td><td>{link}</td><td>{e(it['status'])}</td>"
                   f"<td class=muted>{e(json.dumps(it['evidence'], default=str)[:400])}</td><td>{btns}</td></tr>")
    if not items:
        out.append("<tr><td colspan=6>Nothing is waiting on you.</td></tr>")
    out.append("</table>")
    return PAGE.format(title="Inbox", body="".join(out))


def sections(conn, store, ws, pr) -> str:
    """Phase 5 parts of the review player: readiness, findings with frames, comments, repairs, versions, rights,
    captions and disclosure, all pinned to times the player can jump to."""
    pid = pr["id"]
    r = readiness.compute(conn, pid, store, ws)
    out = [f"<h2>Readiness: <span class={'pass' if r['state'] in ('ready_for_approval', 'approved') else 'fail'}>"
           f"{e(r['state'].replace('_', ' '))}</span></h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in r["reasons"]) + "</ul>"]
    out.append("<h3>Findings</h3><table><tr><th>When</th><th>Category</th><th>Severity</th><th>Source</th><th>Finding</th>"
               "<th>Evidence</th><th>Frames</th><th>Decision</th></tr>")
    for f in findings.status_of(conn, pid):
        t = float(f["at_seconds"]) if f["at_seconds"] is not None else None
        fr = " ".join(f"<a href='/api/v1/review/frames/{x}' target=_blank><img src='/api/v1/review/frames/{x}' height=40></a>"
                      for x in f["frame_ids"])
        out.append(f"<tr class=seg {'onclick=seek(' + str(t) + ')' if t is not None else ''}><td>{'' if t is None else f'{t:.1f} s'}"
                   f" {e(f['beat_id'] or '')} {e(f['segment_id'] or '')}</td><td>{e(f['category'])}</td><td>{f['severity']}</td>"
                   f"<td>{f['source']}{' (' + e(f['model']) + ')' if f['model'] else ''}, {f['certainty']}</td><td>{e(f['finding'])}"
                   f"<br><span class=muted>{e(f['suggested_correction'])}</span></td><td class=muted>"
                   f"{e(json.dumps(f['evidence'], default=str)[:220])}</td><td>{fr}</td><td>{e(f['decision'] or '—')}</td></tr>")
    out.append("</table><h3>Comments</h3><table><tr><th>When</th><th>Beat</th><th>Segment</th><th>Severity</th><th>By</th>"
               "<th>Comment</th></tr>")
    for c in conn.execute("select * from review_comment where production_id = %s order by created_at", (pid,)):
        when = "" if c["at_seconds"] is None else f"{float(c['at_seconds']):.1f} s"
        out.append(f"<tr><td>{when}</td><td>{e(c['beat_id'] or '')}</td><td>{e(c['segment_id'] or '')}</td><td>{c['severity']}</td>"
                   f"<td>{e(c['author_ref'][:8])}</td><td>{e(c['body'])}</td></tr>")
    plan = C.plan(conn, store, ws, pid)
    out.append("</table><h3>Audio</h3><table><tr><th>When</th><th>Kind</th><th>Beat</th><th>Length</th></tr>")
    for a in sorted((plan or {}).get("audio", []), key=lambda x: x["t"]):
        out.append(f"<tr class=seg onclick='seek({a['t']})'><td>{a['t']:.2f} s</td><td>{'narration' if a['kind'] == 'vo' else 'clip sound'}"
                   f"</td><td>{e(a['beat'])}</td><td>{a['dur']:.2f} s</td></tr>")
    out.append("</table><h3>Repairs (this video)</h3><table><tr><th>Raised on</th><th>Target</th><th>Where</th><th>Problem</th>"
               "<th>Change</th><th>Status</th><th>Fixed in</th></tr>")
    for rp in repairs.for_video(conn, pid):
        out.append(f"<tr><td>{str(rp['production_id'])[:8]}</td><td>{rp['target']}</td><td>{e(rp['beat_id'] or '')}"
                   f" {e(rp['segment_id'] or '')}</td><td>{e(rp['problem'])}</td><td>{e(rp['requested_change'])}</td>"
                   f"<td>{rp['status']}</td><td>{str(rp['fixed_in'] or '')[:8]}</td></tr>")
    out.append("</table><h3>Render versions</h3><table><tr><th>Render</th><th>Made</th><th>Status</th><th>Segments rendered /"
               " reused</th></tr>")
    for v in C.lineage(conn, pid):
        st = repairs.rerender_stats(conn, v["id"])
        out.append(f"<tr><td><a href='/review/{v['id']}'>{str(v['id'])[:8]}</a>{' (this one)' if v['id'] == pid else ''}</td>"
                   f"<td>{v['created_at']:%d %b %H:%M}</td><td>{v['status']}</td><td>{st['segments_rendered']} /"
                   f" {st['segments_reused']}</td></tr>")
    comp = rights.compliance(conn, store, ws, pid)
    out.append("</table><h3>Rights</h3><table><tr><th>Asset</th><th>Problem</th><th>Severity</th><th>Exception</th></tr>")
    for x in comp["problems"]:
        out.append(f"<tr><td>{e(x['title'])}</td><td>{e(x['why'])}</td><td>{x['severity']}</td><td>{e(x.get('exception') or '')}"
                   f"</td></tr>")
    if not comp["problems"]:
        out.append(f"<tr><td colspan=4 class=pass>{comp['assets']} asset(s), no rights problems</td></tr>")
    out.append("</table><h3>Disclosure</h3><table><tr><th>Category</th><th>Assessment</th><th>Platform setting</th>"
               "<th>Decision</th><th>Basis</th></tr>")
    for d in disclosure.latest(conn, pid):
        out.append(f"<tr><td>{e(d['category'])}</td><td>{d['assessment']}</td><td>{e(d['platform_setting'])}</td>"
                   f"<td>{e(d['decision'] or 'waiting for a person')}</td><td class=muted>{e(d['basis'])}</td></tr>")
    caps = C.captions(conn, store, ws, pid)
    out.append("</table><h3>Captions</h3><pre style='max-height:180px;overflow:auto;background:#f6f6f6;padding:6px'>"
               f"{e(caps or 'No captions on this render')}</pre>")
    return "".join(out)
