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
        from ..ui.web import render as shell
        return shell(conn, uid, title="Publishing", body=render(conn, me), active="publishing")


def e(x):
    return html.escape(str(x if x is not None else ""))


def render(conn, me=None, channel=None) -> str:
    """Publishing: the lock first and unmissable, then what is ready for the owner to upload by hand, then CreatorOS's own
    upload records, which stay empty while the lock is on. With a channel, only that one's. There is deliberately no unlock
    control on this page."""
    from .. import board, clock
    from ..ui import parts as P
    from ..ui import components as U
    from ..ui.icons import icon
    lk = controls.locked(conn)
    last = conn.execute("select state, reason, created_at, author_ref from publishing_lock order by created_at desc limit 1").fetchone()
    if lk:
        hero = (f'<div class="lock-hero" role="status"><div class="big">{icon("lock", 22)}</div><div class="grow">'
                f'<h2>CreatorOS cannot publish: it is locked</h2><p>Nothing here can upload, schedule or make a video public. You upload each finished video yourself in YouTube Studio.</p>'
                + (f'<p>Locked {e(clock.at(last["created_at"]))}. {e(last["reason"])}</p>' if last else "") + '</div>'
                f'{U.badge("LOCKED", "locked")}</div>')
    else:
        hero = U.callout("Real publishing is UNLOCKED", "Every upload still goes through the policy engine and a person's consent. Lock it again"
                         " at any time.", tone="bad", ic="octagon-alert",
                         actions=U.button("Lock publishing", kind="danger", ic="lock", act="/api/v1/publishing/lock",
                                          form={"title": "Lock real publishing", "fields": [{"name": "reason", "label": "Reason", "min": 3}]},
                                          done="Publishing locked"))
    q_rows, q_cls = [], []
    for j in conn.execute("select j.*, p.title, p.publish_at, p.display_timezone, p.visibility from upload_job j join"
                          " publish_package p on p.id = j.package_id where (%s::uuid is null or p.channel_id = %s::uuid) order by j.created_at desc limit 100", (channel, channel)):
        st = j["steps"] or {}
        when = PK.local_time(j) if j["publish_at"] else j["visibility"]
        live = j["status"] not in ("done", "cancelled", "failed", "published", "refused")
        cancel = U.button("Cancel", size="sm", kind="ghost", act=f"/api/v1/publishing/jobs/{j['id']}/cancel", body={"reason": ""},
                          confirm="Cancel this upload job? Nothing already on YouTube is touched.", done="Cancelled") if live else ""
        q_rows.append([U.raw(f"<b>{e(j['title'])}</b><div class=meta>{e(j['status_reason'] or '')}</div>"),
                       U.badge(j["target"], "idle" if j["target"] == "simulator" else "warn", ic="server" if j["target"] == "simulator" else "send"),
                       U.status(j["status"]), when or "—", U.raw(f"<code>{e(j['yt_video_id'])}</code>") if j["yt_video_id"] else "—",
                       U.raw(" ".join(U.badge(f"{k}: {(st.get(k) or {}).get('status', '—')}", U.tone_of((st.get(k) or {}).get("status")))
                                      for k in ("thumbnail", "captions", "playlist"))), U.raw(cancel)])
        q_cls.append("row-bad" if j["status"] in ("failed", "refused") else "")
    queue = U.card(U.table(["Video", "Target", "Status", "Goes out", "YouTube id", "Steps", ""], q_rows, row_cls=q_cls,
                           empty_state=U.empty("Empty, because publishing is locked" if lk else "The queue is empty", "While the lock is on, only practice runs can appear here.", ic="send", compact=True)),
                   title="CreatorOS's own uploads", ic="send", flush=True)
    m_rows = []
    for s_ in conn.execute("select * from manual_step where status in ('open', 'in_progress') and (%s::uuid is null or channel_id = %s::uuid) order by created_at", (channel, channel)):
        done = U.button("Mark done", size="sm", act=f"/api/v1/publishing/manual-steps/{s_['id']}", body={"status": "done"}, done="Marked done",
                        form={"title": f"Done: {s_['task']}", "fields": [{"name": "evidence", "label": "What you did and how you checked it",
                                                                           "type": "textarea", "min": 5}, {"name": "note", "label": "Note",
                                                                                                         "required": False}]})
        m_rows.append([U.raw(f"<b>{e(s_['task'])}</b><div class=meta>{e(s_['reason'])}</div>"), s_["instructions"], U.status(s_["status"]), U.raw(done)])
    manual = U.card(U.table(["Task", "What to do", "Status", ""], m_rows, empty_state=U.empty("No manual steps", "Steps YouTube's API cannot do"
                                                                                          " (for example some Studio settings) appear here for a person.", compact=True)),
                    title="Manual steps", ic="hand", flush=True)
    p_rows = []
    for pk in conn.execute("select p.*, (select count(*) from publish_consent_item i join publish_consent c on c.id = i.consent_id"
                           " where i.package_id = p.id and c.revoked_at is null and c.expires_at > now()) as consents"
                           " from publish_package p where (%s::uuid is null or p.channel_id = %s::uuid) order by created_at desc limit 50", (channel, channel)):
        p_rows.append([U.raw(f"<b>{e(pk['title'])}</b> <span class=meta>v{pk['version']}</span>"), pk["visibility"],
                       "yes" if pk["made_for_kids"] else "no", U.status(pk["status"]),
                       U.badge(f"{pk['consents']} active", "ok") if pk["consents"] else U.badge("none", "idle"), U.time_rel(pk["created_at"])])
    packages = U.card(U.table(["Package", "Visibility", "Made for kids", "Status", "Consent", "Made"], p_rows,
                              empty_state=U.empty("No packages", "A package fixes the exact render, title, description, thumbnail and"
                                                  " disclosure that would be uploaded.", compact=True)), title="Packages", ic="layers", flush=True)
    qr = gateway.report(conn)
    b_rows = [[b, U.raw(f'<div style="min-width:120px">{U.progress(min(1, (v["used"] / v["limit"]) if v["limit"] else 0))}</div>'),
               U.raw(f'<span class="num">{v["used"]} / {v["limit"]} {e(v["unit"])}</span>'), U.raw(f'<span class="num">{v["remaining"]}</span>'),
               U.raw(f'<span class="meta">{e(v["limit_source"])}</span>')] for b, v in qr["buckets"].items()]
    quota = U.card(U.table(["Bucket", "", "Used", "Left", "Limit from"], b_rows), title="YouTube API quota today (Pacific time)", ic="gauge",
                   flush=True, foot=qr["note"])
    plan = ""
    if me is not None:
        its = board.items(conn, me, channel=channel)["items"]
        ready, up = [i for i in its if i["phase"] == "ready"], [i for i in its if i["phase"] == "uploaded"]
        plan = U.section("Ready for you to upload", U.card(P.video_list(ready, channel=not channel) if ready else U.empty("Nothing is ready to upload", "Finished and checked videos appear here, soonest first.", ic="send", compact=True), flush=True),
                         sub="Upload each as Private, wait for YouTube's copyright check, then set the time shown here. Then press Mark as uploaded, or drag its folder to 2 Uploaded.")
        if up:
            plan += U.section("Uploaded lately", U.card(P.video_list(up, channel=not channel), flush=True))
    return (U.header("Publishing", lede="What is ready to go out, and what already did. CreatorOS prepares; you upload.", badges=" " + U.badge("Locked" if lk else "UNLOCKED", "locked" if lk else "bad"))
            + hero + plan + f'<details class="fold"><summary>CreatorOS\'s own uploading (switched off)</summary><div class="stack">{queue}{manual}{packages}{quota if not channel else ""}</div></details>')


__all__ = ["mount", "render", "db"]
