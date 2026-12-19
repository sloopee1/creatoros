"""Publishing routes and the /publishing page. Every route calls the same functions the worker uses, so a direct
API call meets exactly the same policy decisions as the page. Real uploads are refused while the lock is on."""
from __future__ import annotations

import html
import json

import httpx
from fastapi import Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from .. import db, policy, youtube
from ..review import common as C
from . import connect, controls, gateway, jobs, packages as PK
from .simulator import SimYouTube


class PackageReq(BaseModel):
    production_id: str
    title: str
    description: str = ""
    tags: list[str] = []
    default_language: str = "en"
    made_for_kids: bool | None = None
    visibility: str
    publish_at: str | None = None
    display_timezone: str = "Australia/Sydney"
    playlist_yt_id: str | None = None
    caption_name: str = ""
    translations: list[str] = []


class TranslationReq(BaseModel):
    production_id: str
    language: str
    title: str
    description: str = ""


class ConsentReq(BaseModel):
    package_ids: list[str]
    statement: str = Field(min_length=10)
    valid_hours: int = Field(72, ge=1, le=336)


class JobReq(BaseModel):
    package_id: str
    target: str = "simulator"


class ReasonReq(BaseModel):
    reason: str = ""
    phrase: str = ""


class PaceReq(BaseModel):
    max_per_week: int
    max_per_day: int
    min_gap_hours: float


class StepReq(BaseModel):
    status: str
    note: str = ""
    evidence: str | None = None
    assign_to: str | None = None


class LimitReq(BaseModel):
    bucket: str
    daily_limit: int
    source: str = Field(min_length=5)


def _j(x):
    return json.loads(json.dumps(x, default=str))


def mount(app, *, store, person, same_site_post, google):
    post = {"dependencies": [Depends(same_site_post)]}
    sim = SimYouTube()                        # the in-process simulator: no network, ever
    app.state.publishing_simulator = sim

    def http_for(target):
        if target == "simulator":
            return sim.client()
        return httpx.Client(timeout=120)      # only reached after the policy engine allowed a real upload

    def app_for(target):
        if target == "simulator":
            return youtube.OAuthApp("simulator", "simulator", "http://localhost/sim", b"s" * 32, sim.client())
        g = google()
        if g is None:
            raise HTTPException(503, "Google sign-in is not configured")
        return g

    def who(p):
        conn, me = p
        return conn, me, str(me["user_id"]), me["workspace_id"]

    def run(fn):
        try:
            return _j(fn())
        except policy.PolicyDenied as e:
            return JSONResponse({"detail": str(e), "outcome": e.decision.outcome, "rule": list(e.decision.rule_keys)},
                                status_code=403)
        except (C.ReviewError, PK.PackageError) as e:
            raise HTTPException(422, str(e))

    @app.get("/api/v1/publishing/status")
    def status(p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        from .. import auth
        return _j({"locked": controls.locked(conn), "channels": [connect.status(conn, c["id"]) for c in
                                                                auth.channels_for(conn, me["user_id"])],
                   "quota": gateway.report(conn), "simulated_quota": gateway.report(conn, target="simulator")})

    @app.post("/api/v1/publishing/packages", **post)
    def new_package(body: PackageReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        d = body.model_dump()
        prod = d.pop("production_id")
        trs = d.pop("translations")
        return run(lambda: {"id": PK.create(conn, store, ws, prod, actor=("person", uid), translations=trs, **d)})

    @app.post("/api/v1/publishing/packages/{pid}/approve", **post)
    def approve_package(pid: str, body: ReasonReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: PK.approve(conn, pid, person=uid, note=body.reason) or {"ok": True})

    @app.post("/api/v1/publishing/translations", **post)
    def new_translation(body: TranslationReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: {"id": PK.add_translation(conn, body.production_id, body.language, body.title, body.description,
                                                     actor=("person", uid))})

    @app.post("/api/v1/publishing/translations/{tid}/approve", **post)
    def approve_translation(tid: str, body: ReasonReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: PK.approve_translation(conn, tid, person=uid, note=body.reason) or {"ok": True})

    @app.post("/api/v1/publishing/consent", **post)
    def consent(body: ConsentReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: {"id": controls.give_consent(conn, body.package_ids, person=uid, statement=body.statement,
                                                        valid_hours=body.valid_hours)})

    @app.post("/api/v1/publishing/consent/{cid}/withdraw", **post)
    def withdraw(cid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: controls.revoke_consent(conn, cid, person=uid) or {"ok": True})

    @app.post("/api/v1/publishing/jobs", **post)
    def new_job(body: JobReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: {"id": jobs.create(conn, body.package_id, target=body.target, actor=("person", uid))})

    @app.get("/api/v1/publishing/jobs/{jid}")
    def get_job(jid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        j = jobs.get(conn, jid)
        out = {k: v for k, v in dict(j).items() if k not in ("session_ciphertext", "session_nonce")}
        return _j({"job": out, "history": jobs.history(conn, jid)})

    @app.post("/api/v1/publishing/jobs/{jid}/queue", **post)
    def queue(jid: str, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: {"task": jobs.queue(conn, jid, actor=("person", uid))})

    @app.post("/api/v1/publishing/jobs/{jid}/cancel", **post)
    def cancel(jid: str, body: ReasonReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: jobs.cancel(conn, jid, actor=("person", uid), reason=body.reason or "cancelled by a person")
                   or {"ok": True})

    @app.post("/api/v1/publishing/jobs/{jid}/publish-now", **post)
    def publish_now(jid: str, p=Depends(person, scope="function")):
        """Ask the central gate and, if it allows, queue the job for the gateway worker at once. The upload itself
        always runs on the worker, which asks the same gate again before it sends anything."""
        conn, me, uid, ws = who(p)
        return run(lambda: {"task": jobs.queue(conn, jid, actor=("person", uid))})

    @app.post("/api/v1/publishing/lock", **post)
    def lock(body: ReasonReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: controls.lock(conn, person=uid, reason=body.reason or "locked by a person") or {"locked": True})

    @app.post("/api/v1/publishing/unlock", **post)
    def unlock(body: ReasonReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: controls.unlock(conn, person=uid, reason=body.reason, phrase=body.phrase) or {"locked": False})

    @app.post("/api/v1/publishing/pace/{cid}", **post)
    def pace(cid: str, body: PaceReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: controls.set_pace(conn, cid, person=uid, **body.model_dump()) or controls.pace_limits(conn, cid))

    @app.post("/api/v1/publishing/packages/{pid}/pace-exception", **post)
    def pace_exception(pid: str, body: ReasonReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: controls.pace_exception(conn, pid, person=uid, reason=body.reason) or {"ok": True})

    @app.get("/api/v1/publishing/quota")
    def quota(target: str = "youtube", p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return _j(gateway.report(conn, target=target))

    @app.post("/api/v1/publishing/quota/limits", **post)
    def quota_limits(body: LimitReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: gateway.set_limit(conn, body.bucket, body.daily_limit, person=uid, source=body.source)
                   or gateway.report(conn))

    @app.get("/api/v1/publishing/manual-steps")
    def steps(p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return _j({"steps": conn.execute("select * from manual_step order by created_at desc limit 200").fetchall()})

    @app.post("/api/v1/publishing/manual-steps/{sid}", **post)
    def step_update(sid: str, body: StepReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return run(lambda: controls.manual_update(conn, sid, body.status, person=uid, note=body.note, evidence=body.evidence,
                                                  assign_to=body.assign_to) or {"ok": True})

    @app.post("/api/v1/channels/{cid}/youtube/connect-publish", **post)
    def connect_publish(cid: str, simulated: bool = False, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        g = app_for("simulator" if simulated else "youtube")
        return run(lambda: {"consent_url": connect.begin(conn, g, user=me, channel_id=cid, simulated=simulated)})

    @app.get("/publishing", response_class=HTMLResponse)
    def page(p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        return HTMLResponse(render(conn))


def e(x):
    return html.escape(str(x if x is not None else ""))


def render(conn) -> str:
    from ..production.web import PAGE
    lk = controls.locked(conn)
    out = [f"<h1>Publishing</h1><p class={'pass' if lk else 'fail'}><b>Real publishing is "
           f"{'LOCKED' if lk else 'UNLOCKED'}.</b> {'Only the owner can unlock it, and only after a real publishing connection exists.' if lk else ''}</p>"]
    out.append("<h2>Upload queue</h2><table><tr><th>Video</th><th>Target</th><th>Status</th><th>Goes out</th><th>YouTube id</th>"
               "<th>Thumbnail</th><th>Captions</th><th>Playlist</th><th>Why</th></tr>")
    for j in conn.execute("select j.*, p.title, p.publish_at, p.display_timezone, p.visibility from upload_job j join"
                          " publish_package p on p.id = j.package_id order by j.created_at desc limit 100"):
        st = j["steps"]
        when = PK.local_time(j) if j["publish_at"] else j["visibility"]
        out.append(f"<tr><td>{e(j['title'])}</td><td>{j['target']}</td><td>{j['status']}</td><td>{e(when)}</td>"
                   f"<td>{e(j['yt_video_id'] or '')}</td>" + "".join(f"<td>{e((st.get(k) or {}).get('status', '—'))}</td>"
                                                                      for k in ("thumbnail", "captions", "playlist")) +
                   f"<td class=muted>{e(j['status_reason'])}</td></tr>")
    out.append("</table><h2>Manual steps</h2><table><tr><th>Task</th><th>Why</th><th>What to do</th><th>Status</th></tr>")
    for s in conn.execute("select * from manual_step where status in ('open', 'in_progress') order by created_at"):
        out.append(f"<tr><td>{e(s['task'])}</td><td>{e(s['reason'])}</td><td>{e(s['instructions'])}</td><td>{s['status']}</td></tr>")
    q = gateway.report(conn)
    out.append("</table><h2>YouTube API quota today (Pacific time)</h2><table><tr><th>Bucket</th><th>Used</th><th>Limit</th>"
               "<th>Left</th><th>Limit from</th></tr>")
    for b, v in q["buckets"].items():
        out.append(f"<tr><td>{b}</td><td>{v['used']}</td><td>{v['limit']} {v['unit']}</td><td>{v['remaining']}</td>"
                   f"<td class=muted>{e(v['limit_source'])}</td></tr>")
    out.append("</table><p class=muted>" + e(q["note"]) + "</p>")
    return PAGE.format(title="Publishing", body="".join(out))


__all__ = ["mount", "render", "db"]
