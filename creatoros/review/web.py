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


class CommentaryReq(BaseModel):
    legal_basis: str
    credit_text: str
    analysis_note: str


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

    @app.post("/api/v1/review/{pid}/commentary", **post)
    def commentary(pid: str, body: CommentaryReq, p=Depends(person, scope="function")):
        conn, me, uid, ws = who(p)
        visible(conn, me, pid)

        def go():
            out = rights.grant_commentary(conn, store, ws, pid, person=uid, detail=body.model_dump())
            if store is not None:
                readiness.record(conn, store, ws, pid, actor=("person", uid))
            return out
        return run(go)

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
        from ..ui.web import render
        return render(conn, uid, title="Review", body=render_inbox(inbox.items(conn, store, ws, channels=chans), conn, me), active="review")


def _uuid(x) -> bool:
    try:
        uuid.UUID(str(x))
        return True
    except ValueError:
        return False


def e(x):
    return html.escape(str(x if x is not None else ""))


CHECKS = {"placeholder_content": "a stand-in voice or picture is still in it", "static_shots": "a picture stays still too long", "stray_frames": "frames of another shot at a cut",
          "streaming_logo": "a streaming logo may be on screen", "loudness": "the sound is too loud or too quiet", "captions": "the captions have a problem"}
WORDS = {"waive": "Accept it anyway", "request_changes": "Ask for changes", "approve": "Approve", "reject": "Reject", "defer": "Decide later", "accept": "It is fine", "disclose": "Disclose it", "do_not_disclose": "Do not disclose",
         "confirmed": "It is right", "rejected": "It is wrong", "unresolved": "Cannot tell", "resolved": "It is fixed", "reopened": "Not fixed", "promote": "Use it"}
STATES = {"warning": "Needs a look", "decision needed": "Needs your decision", "ready_for_approval": "Ready for your approval", "awaiting_review": "Repaired, needs a look", "unconfirmed": "Not confirmed"}


def render_inbox(items, conn=None, me=None, channel=None) -> str:
    """What waits for a decision, each with its reason and the buttons that settle it. With a channel, only that one's."""
    from ..ui import components as U
    rows, cls, names = [], [], {}
    if conn is not None:
        names = {str(c["id"]): c["name"] for c in conn.execute("select id, name from channel").fetchall()}
    tests = [it for it in items if it.get("video") and not it["video"].get("channel")]          # renders of no channel: tests of the engine
    if tests and conn is not None:
        inner = render_inbox(tests, None)
        tests = f'<details class="fold"><summary>Test renders that belong to no channel <span class="count">{len(tests)}</span></summary>{inner}</details>'
        items = [it for it in items if not (it.get("video") and not it["video"].get("channel"))]
    else:
        tests = ""
    for it in items:
        extra = {"check": it.get("check")} if it.get("check") else {}
        acts = [a for a in it["actions"] if a not in ("grant_exception", "replace_asset", "update incidents", "change limit")]
        what = CHECKS.get(it["check"], it["check"].replace("_", " ")) if it.get("check") else it["what"]
        what = what[:1].upper() + what[1:]
        why = "Fix it, or accept it with a reason." if it.get("check") else it["why"]
        btns = "".join(U.button(WORDS.get(a, a.replace("_", " ").capitalize()), size="sm", kind="primary" if a in ("approve",) else
                                ("danger-ghost" if a in ("reject",) else ""), act="/api/v1/inbox/decide",
                                body={"type": it["type"], "subject": it["subject"], "action": a, "detail": extra},
                                form={"title": f"{WORDS.get(a, a.replace('_', ' ').capitalize())}: {what}", "body": "The note is kept with the"
                                      " decision in the activity log.", "fields": [{"name": "note", "label": "Note for the record",
                                                                                "type": "textarea", "required": a in ("reject", "request_changes", "waive")}],
                                      "danger": a == "reject"}, done="Recorded") for a in acts)
        v = it.get("video") or {}
        link = U.link(f"/review/{v.get('production')}", v.get("title") or "Open it") if v.get("production") else "Not about one video"
        if v.get("production") and not channel:
            link = U.raw(f'{link}<div class="meta">{e(names.get(v.get("channel"), "No channel: a test"))}</div>')
        ev = json.dumps(it["evidence"], default=str)
        rows.append([U.raw(f"<b>{e(what)}</b><div class=meta>{e(why)}</div>"), link, U.badge(STATES.get(it["status"], it["status"].replace("_", " ").capitalize()), U.tone_of(it["status"])),
                     U.raw(f'<div class="row">{btns}</div><details><summary class="meta" style="cursor:pointer">Technical detail</summary><pre>{e(ev[:1200])}</pre></details>')])
        cls.append("row-bad" if it["status"] in ("blocked", "block") else "row-warn" if U.tone_of(it["status"]) == "warn" else "")
    body = U.table(["What needs deciding", "Video", "State", "Decide"], rows, row_cls=cls,
                   empty_state=U.empty("Nothing is waiting for you here", "Videos made with CreatorOS's own engine come here once their checks finish.", ic="inbox"))
    if conn is None:
        return U.card(body, flush=True, cls="stack-tbl")
    out = U.header("Review", lede="Decisions only you can make. Each one is kept in the activity log. Nothing here publishes.",
                   badges=" " + U.badge(f"{len(items)} waiting", "warn" if items else "ok"))
    out += U.section("Waiting for your decision", U.card(body, flush=True, cls="stack-tbl"))
    if conn is not None and me is not None:                 # the videos Claude's checker looks at: not his job, but he can see where they are
        from .. import board
        from ..ui import parts as P
        its = [i for i in board.items(conn, me, channel=channel)["items"] if i["phase"] == "check" or i["word"] == "Needs fixes"]
        out += U.section("With Claude's checker", U.card(P.video_list(its, channel=not channel) if its else U.empty("No finished video is waiting for its check", "Every finished video has been checked.", ic="circle-check", compact=True), flush=True),
                         sub="An independent check of each finished video. You do nothing here.")
    return out + tests


def chapters(lay: dict) -> tuple[list[str], str]:
    """(lines for the description, what YouTube would refuse about them). Times are where the chapter cards really are."""
    at, fps = {b["id"]: b["f0"] for b in lay["beats"]}, lay["fps"]
    rows = [(at[c["beat"]] // fps, c["title"]) for c in lay["chapters"]]
    if rows and rows[0][0] > 0:
        rows.insert(0, (0, "Start"))
    ends = [t for t, _ in rows[1:]] + [lay["frames"] // fps]
    why = "YouTube shows chapters only when there are at least three." if len(rows) < 3 else \
        "YouTube shows chapters only when each one is at least 10 seconds long." if any(b - a < 10 for (a, _), b in zip(rows, ends)) else ""
    return [f"{t // 60}:{t % 60:02d} {title}" for t, title in rows], why


def _chapters_card(conn, store, ws, pid) -> str:
    d = C.read_json(store, ws, C.artefact(conn, pid, "finish_plan", "parts"))
    if not d or not d.get("on") or not d["layout"]["chapters"]:
        return ""
    from ..ui import components as U
    lines, why = chapters(d["layout"])
    text = "\n".join(lines)
    return U.card(U.raw((U.callout("These will not show on YouTube", why, tone="warn") if why else "") + f'<pre style="white-space:pre-wrap">{U.e(text)}</pre>'), title="Chapters to paste", ic="list-checks",
                  sub="read from this video's own chapter cards", actions=U.button("Copy chapters", size="sm", attrs=f' data-copy="{U.e(text)}"'))


def _unchanged_card(r) -> str:
    """What a repair touched on screen, and the proof that it left the rest alone."""
    if r is None:
        return ""
    from ..ui import components as U
    clock = lambda t: f"{int(t) // 60}:{t % 60:04.1f}"  # noqa: E731
    if not r["same_length"]:
        text, tone = "The video's length changed, so its stretches do not line up with the earlier render and nothing can be claimed about them.", "warn"
    else:
        where = ", ".join(f"{clock(a)} to {clock(b)}" for a, b in r["where"][:12]) + (" and more" if len(r["where"]) > 12 else "")
        text = (f"{r['frames_same']:,} of {r['frames']:,} frames are the same as in the earlier render, checked frame by frame in both finished files. "
                + (f"Changed: {where}. " if r["changed"] else "Nothing changed on screen. ")
                + ("The sound is identical." if r["sound_same"] else "The sound changed."))
        tone = "ok"
    return U.section("What this version changed", U.callout(f"{r['changed']} of {r['stretches']} stretches changed", text, tone=tone, actions=U.button("Earlier render", size="sm", href=f"/review/{r['against']}")))


def sections(conn, store, ws, pr) -> str:
    """Phase 5 parts of the review player: findings with frames, comments, audio, repairs, versions, rights, disclosure and
    captions, pinned to times the player can jump to. (Readiness is shown beside the player.)"""
    from ..ui import components as U
    pid = pr["id"]
    api = f"/api/v1/review/{pid}"
    f_rows, f_cls = [], []
    for f in findings.status_of(conn, pid):
        t = float(f["at_seconds"]) if f["at_seconds"] is not None else None
        fr = " ".join(f"<a href='/api/v1/review/frames/{x}' target=_blank><img src='/api/v1/review/frames/{x}' alt='frame' height=40"
                      f" style='border-radius:4px;border:1px solid var(--line)'></a>" for x in f["frame_ids"])
        when = U.raw(f'<a href="#" onclick="seek({t});return false" class="num">{t:.1f} s</a>') if t is not None else "—"
        decide = "" if f["decision"] else U.raw(
            U.button("Confirm", size="sm", act=f"/api/v1/review/findings/{f['id']}/decision", body={"decision": "confirmed"}, done="Confirmed") +
            U.button("Reject", size="sm", kind="ghost", act=f"/api/v1/review/findings/{f['id']}/decision", body={"decision": "rejected"},
                     form={"title": "Reject this finding?", "fields": [{"name": "note", "label": "Why is it wrong?", "type": "textarea", "min": 3}]},
                     done="Rejected"))
        f_rows.append([when, U.raw(f"<code>{e(f['beat_id'] or '')}</code> <code>{e(f['segment_id'] or '')}</code>"), f["category"].replace("_", " "),
                       U.sev(f["severity"]), f"{f['source']}{' (' + f['model'] + ')' if f['model'] else ''}, {f['certainty']}",
                       U.raw(f"{e(f['finding'])}<div class=meta>{e(f['suggested_correction'])}</div>"), U.raw(fr or "—"),
                       U.status(f["decision"]) if f["decision"] else decide])
        f_cls.append("row-bad" if f["severity"] == "critical" and f["decision"] != "rejected" else "row-warn" if f["severity"] == "major" else "")
    findings_html = U.table(["When", "Where", "Category", "Severity", "Source", "Finding", "Frames", "Decision"], f_rows, row_cls=f_cls,
                            empty_state=U.empty("No findings", "Run the checks to analyse this render; findings are tied to a beat, segment or time.",
                                                ic="search", compact=True, actions=U.button("Run checks", size="sm", act=f"{api}/run", done="Checks ran")))
    c_rows = [[U.raw(f'<span class="num">{float(c["at_seconds"]):.1f} s</span>') if c["at_seconds"] is not None else "—", c["beat_id"] or "—",
               c["segment_id"] or "—", U.sev(c["severity"]), U.short_id(c["author_ref"]), c["body"]]
              for c in conn.execute("select * from review_comment where production_id = %s order by created_at", (pid,))]
    comment_btn = U.button("Add comment", ic="plus", size="sm", act=f"{api}/comments", form={"title": "Add a review comment", "fields": [
        {"name": "body", "label": "Comment", "type": "textarea"}, {"name": "severity", "label": "Severity", "type": "select",
                                                                 "options": [["note", "Note"], ["minor", "Minor"], ["major", "Major"], ["critical", "Critical"]]},
        {"name": "beat_id", "label": "Beat (optional)", "required": False, "placeholder": "b03"}]}, done="Comment added")
    comments_html = U.table(["When", "Beat", "Segment", "Severity", "By", "Comment"], c_rows,
                            empty_state=U.empty("No comments", "Comments from reviewers appear here with the time they refer to.", compact=True))
    plan = C.plan(conn, store, ws, pid)
    audio_rows = [[U.raw(f'<a href="#" onclick="seek({a_["t"]});return false" class="num">{a_["t"]:.2f} s</a>'),
                   "narration" if a_["kind"] == "vo" else "clip sound", a_["beat"], U.raw(f'<span class="num">{a_["dur"]:.2f} s</span>')]
                  for a_ in sorted((plan or {}).get("audio", []), key=lambda x: x["t"])]
    rp_rows = [[U.short_id(rp["production_id"]), rp["target"].replace("_", " "), f"{rp['beat_id'] or ''} {rp['segment_id'] or ''}".strip() or "—",
                rp["problem"], rp["requested_change"], U.status(rp["status"]), U.short_id(rp["fixed_in"])] for rp in repairs.for_video(conn, pid)]
    repair_btn = U.button("Request repair", ic="plus", size="sm", act=f"{api}/repairs", form={"title": "Request a repair", "body":
        "A repair re-renders only the segments it changes; the current version is kept.", "fields": [
        {"name": "target", "label": "What to repair", "type": "select", "options": [[x, x.replace("_", " ")] for x in (
            "script_beat", "narration", "visual_treatment", "asset", "timeline", "audio", "captions", "segment", "packaging")]},
        {"name": "severity", "label": "Severity", "type": "select", "options": [["major", "Major"], ["critical", "Critical"], ["minor", "Minor"]]},
        {"name": "problem", "label": "The problem", "type": "textarea", "min": 3},
        {"name": "requested_change", "label": "The change you want", "type": "textarea", "min": 3},
        {"name": "beat_id", "label": "Beat (optional)", "required": False}]}, done="Repair requested")
    v_rows = []
    for v in C.lineage(conn, pid):
        st = repairs.rerender_stats(conn, v["id"])
        v_rows.append([U.raw(f'<a href="/review/{v["id"]}"><code>{str(v["id"])[:8]}</code></a>' + (" " + U.badge("this one", "info") if v["id"] == pid else "")),
                       U.time_rel(v["created_at"]), U.status(v["status"]), U.raw(f'<span class="num">{st["segments_rendered"]} / {st["segments_reused"]}</span>')])
    comp = rights.compliance(conn, store, ws, pid)
    r_rows = [[x["title"], x["why"], U.sev(x["severity"]), x.get("exception") or "—"] for x in comp["problems"]]
    rights_html = (U.table(["Asset", "Problem", "Severity", "Exception"], r_rows) if r_rows else
                   U.callout(f"{comp['assets']} asset(s), no rights problems", "Every asset has a rights basis that allows this use.", tone="ok"))
    waiting = [x for x in comp["problems"] if x["code"] == "commentary_claim_unverified" and not x.get("exception")]
    rights_btn = U.button(f"Sign off {len(waiting)} commentary clip{'s' if len(waiting) != 1 else ''}", size="sm", ic="check", act=f"{api}/commentary",
                          form={"title": "Sign off commentary use for this video", "body":
        f"This covers all {len(waiting)} show clips listed under Rights, in this video only. It records your decision to rely on fair dealing"
        " for criticism or review. It is not a licence, and the rights holder can still claim or strike the video.", "fields": [
        {"name": "legal_basis", "label": "Legal basis you rely on", "type": "textarea", "min": 10,
         "value": "Fair dealing for criticism or review (Copyright Act 1968, s 41)"},
        {"name": "credit_text", "label": "Credit for the description", "type": "textarea", "min": 10,
         "placeholder": "Show, rights holder and where the clips come from"},
        {"name": "analysis_note", "label": "How the narration analyses the clips", "type": "textarea", "min": 10}]}, done="Signed off") if waiting else ""
    d_rows = [[d["category"].replace("_", " "), U.status(d["assessment"]), d["platform_setting"], d["decision"] or U.badge("waiting for a person", "warn"),
               U.raw(f'<span class="meta">{e(d["basis"])}</span>')] for d in disclosure.latest(conn, pid)]
    caps = C.captions(conn, store, ws, pid)
    from .. import postplan
    grid = (postplan.verdict_card(conn, pid) + _chapters_card(conn, store, ws, pid)
            + U.card(findings_html, title="Findings", ic="search", flush=True, actions=U.button("Run checks", size="sm", ic="refresh-cw", act=f"{api}/run", done="Checks ran"))
            + U.grid(U.card(comments_html, title="Comments", ic="file-text", flush=True, actions=comment_btn),
                     U.card(U.table(["When", "Kind", "Beat", "Length"], audio_rows, dense=True, empty_state=U.empty("No audio",
                            "No narration or clip sound in the plan.", compact=True)), title="Audio", level=3, ic="mic", flush=True), cols=2)
            + U.card(U.table(["Raised on", "Target", "Where", "Problem", "Change", "Status", "Fixed in"], rp_rows,
                             empty_state=U.empty("No repairs", "Repairs requested on any version of this video appear here.", compact=True)),
                     title="Repairs (this video)", ic="refresh-cw", flush=True, actions=repair_btn)
            + _unchanged_card(repairs.unchanged(conn, pid))
            + U.grid(U.card(U.table(["Render", "Made", "Status", "Segments rendered / reused"], v_rows), title="Render versions", ic="history", flush=True),
                     U.card(rights_html, title="Rights", ic="shield-check", flush=not r_rows, actions=rights_btn), cols=2)
            + U.card(U.table(["Category", "Assessment", "Platform setting", "Decision", "Basis"], d_rows,
                             empty_state=U.empty("Not assessed", "Run the checks to assess what YouTube's realistic-content disclosure needs.", compact=True)),
                     title="Disclosure", ic="info", flush=True)
            + U.card(f"<pre>{e(caps or 'No captions on this render')}</pre>", title="Captions", ic="captions"))
    return f'<div class="stack">{grid}</div>'
