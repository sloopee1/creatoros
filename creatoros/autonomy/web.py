"""Phase 9 pages and routes, in the existing page style: derivatives, language variants, supervised runs, the
intervention inbox, batch consent, operating modes, the stop switch and the workload.

Pages show what CreatorOS is doing, why, under which permissions, what finished, what failed, what needs a person
and what is blocked. Every action posts to one route per action name and calls the module function; the policy
engine and the database checks decide, never the page. Runs are advanced by the orchestrator
(`python -m creatoros.autonomy.cli advance ...` or a schedule), not inside a page request.
"""
from __future__ import annotations

import html
import json

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import policy
from ..opportunity.common import can_see, visible_channels
from ..review import readiness, risk
from ..variants import common as VC
from ..variants import derivatives as D
from ..variants import localise as L
from . import consent as BC
from . import interventions as I
from . import metrics as M
from . import runs as R


def _j(x):
    return json.loads(json.dumps(x, default=str))


def e(x):
    return html.escape(str(x if x is not None else ""))


def _actions(store):
    def ws(c):
        return c.execute("select app_workspace() as w").fetchone()["w"]
    p = lambda a: a[1]  # noqa: E731 - the person's id
    return {
        "derivative.plan": lambda c, a, b: D.plan(c, store, ws(c), b["parent_id"], fmt=b.get("format", "short"), actor=a,
                                                  limit=int(b.get("limit", 3))),
        "derivative.propose": lambda c, a, b: {"id": D.propose(c, store, ws(c), b["parent_id"], b["beat_ids"],
                                                               fmt=b.get("format", "short"), actor=a)},
        "derivative.accept": lambda c, a, b: {"id": D.accept(c, store, ws(c), b["candidate_id"], actor=a, title=b["title"],
                                                             keep_context_problem=bool(b.get("keep_context_problem")))},
        "derivative.reject": lambda c, a, b: D.reject(c, b["candidate_id"], actor=a, reason=b["reason"]),
        "variant.title.approve": lambda c, a, b: VC.approve_title(c, b["variant_id"], person=p(a), note=b.get("note", "")),
        "variant.check.accept": lambda c, a, b: VC.accept_check(c, b["variant_id"], b["check_id"], person=p(a), reason=b["reason"]),
        "variant.start": lambda c, a, b: {"production": VC.start_child(c, store, ws(c), b["variant_id"], actor=a)},
        "variant.validate": lambda c, a, b: (D.validate if VC.get(c, b["variant_id"])["kind"] == "derivative" else L.validate)(
            c, store, ws(c), b["variant_id"], actor=a),
        "localisation.plan": lambda c, a, b: {"id": L.plan(c, store, ws(c), b["parent_id"], b["language"], actor=a,
                                                           title=b["title"], kind=b.get("kind", "revoice"),
                                                           voice_profile_id=b.get("voice_profile_id"),
                                                           source_language=b.get("source_language"))},
        "localisation.translate": lambda c, a, b: L.translate(c, store, ws(c), b["variant_id"], b["beats"], actor=a),
        "localisation.check": lambda c, a, b: L.check(c, store, ws(c), b["variant_id"], actor=a),
        "localisation.language_review": lambda c, a, b: L.language_review(c, b["variant_id"], person=p(a),
                                                                          competence=b["competence"], note=b["note"]),
        "localisation.approve_subtitles": lambda c, a, b: L.approve_subtitles(c, store, ws(c), b["variant_id"], person=p(a),
                                                                              note=b.get("note", "")),
        "voice.register": lambda c, a, b: {"id": L.add_voice(c, actor=a, **b)},
        "voice.decide": lambda c, a, b: L.decide_voice(c, b["voice_profile_id"], b["decision"], actor=a, note=b["note"]),
        "glossary.add": lambda c, a, b: {"id": L.add_term(c, actor=a, **b)},
        "consent.give": lambda c, a, b: {"id": BC.give(c, person=p(a), channel_id=b["channel_id"], actions=b["actions"],
                                                       variant_ids=b["variant_ids"], statement=b["statement"],
                                                       hours=int(b.get("hours", 24)), max_uses=b.get("max_uses"))},
        "consent.revoke": lambda c, a, b: BC.revoke(c, b["consent_id"], person=p(a), reason=b["reason"]),
        "run.start": lambda c, a, b: {"id": R.start(c, channel_id=b["channel_id"], variant_ids=b["variant_ids"], actor=a,
                                                    consent_id=b.get("consent_id"))},
        "run.cancel": lambda c, a, b: R.cancel(c, b["run_id"], person=p(a), reason=b["reason"]),
        "run.resume": lambda c, a, b: R.resume(c, b["run_id"], person=p(a), note=b["note"]),
        "intervention.resolve": lambda c, a, b: I.resolve(c, b["intervention_id"], b["option"], person=p(a), note=b["note"]),
        "limits.set": lambda c, a, b: {"id": R.set_limits(c, b.pop("channel_id"), person=p(a), **b)},
        "mode.set": lambda c, a, b: risk.set_mode(c, b["channel_id"], b["mode"], person=p(a)),
        "stop.engage": lambda c, a, b: risk.engage_stop(c, person=p(a), reason=b["reason"], channel_id=b.get("channel_id")),
        "stop.release": lambda c, a, b: risk.release_stop(c, person=p(a), reason=b["reason"], channel_id=b.get("channel_id")),
    }


def mount(app, *, store, person, same_site_post):
    post = {"dependencies": [Depends(same_site_post)]}
    ACTIONS = _actions(store)

    def who(p):
        conn, me = p
        return conn, ("person", str(me["user_id"]))

    @app.post("/api/v1/phase9/{action}", **post)
    async def act(action: str, request: Request, p=Depends(person, scope="function")):
        conn, actor = who(p)
        fn = ACTIONS.get(action)
        if fn is None:
            raise HTTPException(404, "no such action")
        body = await request.json()
        try:
            return _j(fn(conn, actor, dict(body)) or {"ok": True})
        except policy.PolicyDenied as x:
            return JSONResponse({"detail": str(x), "outcome": x.decision.outcome}, status_code=403)
        except (VC.VariantError, R.RunError, BC.ConsentError, I.InterventionError, ValueError, TypeError, KeyError) as x:
            return JSONResponse({"detail": str(x)}, status_code=422)

    @app.get("/api/v1/variants/{vid}")
    def api_variant(vid: str, p=Depends(person, scope="function")):
        conn, _ = who(p)
        try:
            v = VC.get(conn, vid)
        except VC.VariantError:
            raise HTTPException(404, "no such variant") from None
        if not can_see(conn, who(p)[1], v["channel_id"]):
            raise HTTPException(404, "no such variant")
        return _j({"variant": dict(v), "checks": [dict(x) for x in D.latest_checks(conn, v["id"])],
                   "events": [dict(x) for x in conn.execute("select * from variant_event where variant_id = %s order by"
                                                           " created_at", (v["id"],))]})

    @app.get("/api/v1/autonomy/runs/{rid}")
    def api_run(rid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        try:
            h = R.history(conn, rid)
            if not can_see(conn, actor, h["run"]["channel_id"]):
                raise R.RunError("hidden")
            return _j(h)
        except (R.RunError, Exception):  # noqa: BLE001 - a malformed id is "not found"
            raise HTTPException(404, "no such run") from None

    @app.get("/api/v1/autonomy/metrics")
    def api_metrics(p=Depends(person, scope="function")):
        conn, _ = who(p)
        return _j(M.report(conn))

    @app.get("/api/v1/interventions")
    def api_inbox(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return _j({"open": I.inbox(conn, visible_channels(conn, actor))})

    def page(title, body):
        from ..production.web import PAGE
        nav = ('<p class=muted><a href="/variants">Derivatives and language variants</a> · <a href="/localisation">Voices and'
               ' glossary</a> · <a href="/autonomy">Supervised work</a> · <a href="/interventions">Needs a person</a></p>')
        js = """<script>async function act(a,b){const r=await fetch('/api/v1/phase9/'+a,{method:'POST',headers:{
'X-Requested-With':'CreatorOS','Content-Type':'application/json'},body:JSON.stringify(b||{})});const j=await r.json();
if(!r.ok){alert(j.detail||r.status);throw j}location.reload();return j}
function ask(a,b,f,q){const v=prompt(q);if(v)act(a,Object.assign({},b,{[f]:v}))}</script>"""
        return HTMLResponse(PAGE.format(title=title, body=nav + body + js))

    @app.get("/variants", response_class=HTMLResponse)
    def variants_page(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Derivatives and language variants", render_variants(conn, visible_channels(conn, actor)))

    @app.get("/variants/parent/{pid}", response_class=HTMLResponse)
    def parent_page(pid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Parent video", render_parent(conn, store, pid, actor))

    @app.get("/variants/{vid}", response_class=HTMLResponse)
    def variant_page(vid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        try:
            if not can_see(conn, actor, VC.get(conn, vid)["channel_id"]):
                raise VC.VariantError("hidden")
            return page("Variant", render_variant(conn, store, vid))
        except VC.VariantError:
            raise HTTPException(404, "no such variant") from None

    @app.get("/localisation", response_class=HTMLResponse)
    def loc_page(p=Depends(person, scope="function")):
        conn, _ = who(p)
        return page("Voices and glossary", render_localisation(conn))

    @app.get("/autonomy", response_class=HTMLResponse)
    def auto_page(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Supervised work", render_autonomy(conn, visible_channels(conn, actor)))

    @app.get("/autonomy/runs/{rid}", response_class=HTMLResponse)
    def run_page(rid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        try:
            if not can_see(conn, actor, R.get(conn, rid)["channel_id"]):
                raise R.RunError("hidden")
            return page("Supervised run", render_run(conn, rid))
        except Exception:  # noqa: BLE001
            raise HTTPException(404, "no such run") from None

    @app.get("/interventions", response_class=HTMLResponse)
    def inbox_page(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Needs a person", render_inbox(conn, visible_channels(conn, actor)))


# -- rendering -------------------------------------------------------------------------------------------------------

def _table(head, rows):
    return ("<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>" +
            "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>")


def _cls(status):
    return {"approved": "pass", "completed": "pass", "done": "pass", "rejected": "fail", "failed": "fail", "refused": "fail",
            "blocked": "fail", "stopped": "fail", "waiting_human": "fail", "queued": "muted", "held": "fail"}.get(status, "")


def _vis(rows, vis, key="channel_id"):
    return [r for r in rows if vis is None or r[key] is None or r[key] in vis]


def render_variants(conn, vis=None) -> str:
    rows = _vis(conn.execute("select v.*, p.title as parent_title from variant v join production p on p.id ="
                             " v.parent_production_id order by v.created_at desc limit 200").fetchall(), vis)
    out = ["<h1>Derivatives and language variants</h1>",
           "<p class=muted>Each is a child of one approved long-form render, made by the same engine on the parent's"
           " pipeline version, and checked, reviewed and approved on its own. The parent's approval counts for nothing.</p>"]
    out.append(_table(["Variant", "Kind", "Parent", "Language", "Status", "Why"], [
        (f"<a href='/variants/{v['id']}'>{e(v['title'])}</a>", e(f"{v['kind']} ({v['format']})"),
         f"<a href='/variants/parent/{v['parent_production_id']}'>{e(v['parent_title'])}</a>", e(v["language"]),
         f"<span class={_cls(v['status'])}>{e(v['status'])}</span>", e(v["status_reason"][:160])) for v in rows]))
    cands = _vis(conn.execute("select c.*, p.title from derivative_candidate c join production p on p.id ="
                              " c.parent_production_id order by c.created_at desc limit 50").fetchall(), vis)
    out.append("<h2>Derivative candidates</h2>")
    out.append(_table(["Parent", "Format", "Beats", "Seconds", "Needs context", "Status", "Similar"], [
        (f"<a href='/variants/parent/{c['parent_production_id']}'>{e(c['title'])}</a>", e(c["format"]),
         e(", ".join(c["beat_ids"])), e(c["seconds"]), "yes: " + e("; ".join(c["context_notes"])) if c["context_needed"] else "no",
         f"<span class={_cls(c['status'])}>{e(c['status'])}</span> {e(c['status_reason'])}", e(len(c["similarity"])))
        for c in cands]))
    return "".join(out)


def render_parent(conn, store, pid, actor) -> str:
    try:
        p = conn.execute("select * from production where id = %s", (str(__import__("uuid").UUID(pid)),)).fetchone()
    except ValueError:
        p = None
    if p is None or not can_see(conn, actor, p["channel_id"]):
        raise HTTPException(404, "no such render")
    ws = conn.execute("select app_workspace() as w").fetchone()["w"]
    st = readiness.compute(conn, p["id"], store, ws)
    out = [f"<h1>{e(p['title'])}</h1><p>Parent state: <b class={_cls(st['state'])}>{e(st['state'])}</b>"
           f" {'' if st['state'] == 'approved' else '(derivatives and language variants need an approved parent)'}</p>",
           f"<p><button onclick=\"act('derivative.plan',{{parent_id:'{p['id']}'}})\">Propose Short candidates</button></p>"]
    cands = conn.execute("select * from derivative_candidate where parent_production_id = %s order by created_at", (p["id"],)).fetchall()
    out.append("<h2>Candidates</h2>")
    out.append(_table(["Beats", "Seconds", "Opening", "Ending", "Boundaries", "Retention", "Status", ""], [
        (e(", ".join(c["beat_ids"])), e(c["seconds"]), e("; ".join(c["evidence"]["opening"]["notes"]) or "stands alone"),
         e(c["evidence"]["ending"]["note"] or "complete"),
         e(f"start {c['evidence']['topic_boundary']['starts_at_boundary']}, end {c['evidence']['topic_boundary']['ends_at_boundary']}"),
         e(c["evidence"]["retention"]["basis"]), f"<span class={_cls(c['status'])}>{e(c['status'])}</span> {e(c['status_reason'])}",
         (f"<button onclick=\"ask('derivative.accept',{{candidate_id:'{c['id']}'}},'title','Title for this derivative')\">Accept</button>"
          f" <button onclick=\"ask('derivative.reject',{{candidate_id:'{c['id']}'}},'reason','Why reject it?')\">Reject</button>")
         if c["status"] == "proposed" else "") for c in cands]))
    out.append("<h2>Children</h2>")
    out.append(_table(["Variant", "Kind", "Language", "Status"], [
        (f"<a href='/variants/{v['id']}'>{e(v['title'])}</a>", e(f"{v['kind']} ({v['format']})"), e(v["language"]),
         f"<span class={_cls(v['status'])}>{e(v['status'])}</span>") for v in VC.children(conn, VC.RC.video_root(conn, p["id"]))]))
    return "".join(out)


def render_variant(conn, store, vid) -> str:
    v = VC.get(conn, vid)
    ws = conn.execute("select app_workspace() as w").fetchone()["w"]
    pdef = conn.execute("select name, version from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
    out = [f"<h1>{e(v['title'])}</h1>",
           f"<p>{e(v['kind'])} ({e(v['format'])}) · {e(v['source_language'])} → {e(v['language'])} · status <b class="
           f"{_cls(v['status'])}>{e(v['status'])}</b> {e(v['status_reason'])}</p>",
           f"<p>Parent: <a href='/variants/parent/{v['parent_production_id']}'>{e(v['parent_production_id'])}</a> · pipeline "
           f"{e(pdef['name'])}@{e(pdef['version'])} (the parent's) · child render: "
           + (f"<a href='/review/{v['child_production_id']}'>{e(v['child_production_id'])}</a>" if v["child_production_id"]
              else "not started") + "</p>"]
    if v["child_production_id"]:
        st = readiness.compute(conn, v["child_production_id"], store, ws)
        out.append(f"<p>Its own review: <b class={_cls(st['state'])}>{e(st['state'])}</b></p><ul>" +
                   "".join(f"<li>{e(r)}</li>" for r in st["reasons"][:12]) + "</ul>")
    out.append(f"<p><button onclick=\"act('variant.title.approve',{{variant_id:'{v['id']}'}})\">Approve this title</button>"
               + (f" <button onclick=\"ask('localisation.language_review',{{variant_id:'{v['id']}',competence:prompt('How do you"
                  f" know the language?')}},'note','What did you check?')\">Record language review</button>"
                  if v["kind"] == "localisation" else "") + "</p>")
    tr = L.current(conn, v["id"]) if v["kind"] == "localisation" else {}
    out.append("<h2>Source beats</h2>")
    out.append(_table(["Beat", "Parent beat", "Source text", "Text in this variant", "Revision", "Sources", "Parent time"], [
        (e(b["beat"]), e(b["parent_beat"]), e(b["source_text"]), e(b.get("text") or "<not translated>"),
         e(tr[b["beat"]]["revision"]) if b["beat"] in tr else "", e(", ".join(b.get("sources") or [])),
         e(f"{float(b['parent_t0']):.2f}-{float(b['parent_t1']):.2f} s")) for b in v["source_beats"]]))
    checks = D.latest_checks(conn, v["id"])
    out.append("<h2>Its own checks</h2>")
    out.append(_table(["Check", "Result", "Severity", "Beat", "Finding"], [
        (e(c["check_id"]), f"<span class={'fail' if c['result'] == 'fail' else 'pass' if c['result'] == 'pass' else 'muted'}>"
         f"{e(c['result'])}</span>", e(c["severity"]), e(c["beat_id"]), e(c["finding"])) for c in checks]))
    if v["kind"] == "localisation" and v["format"] == "revoice":
        vp = L.voice_problems(conn, v)
        out.append("<h2>Voice</h2><p>" + (f"<span class=fail>Cannot be used: {e('; '.join(vp))}</span>" if vp else
                                          "<span class=pass>licence checked; may be used</span>") + "</p>")
    out.append("<h2>Rights snapshot (when planned)</h2>")
    out.append(_table(["Asset", "Basis", "Verification", "Licence", "Restrictions"], [
        (e(r["title"]), e(r["rights_basis"]), e(r["verification"]), e(r["licence"]), e(r["restrictions"]))
        for r in v["rights"].values()]))
    drift = VC.rights_drift(conn, v)
    if drift:
        out.append("<p class=fail>Changed since: " + e("; ".join(drift)) + "</p>")
    out.append("<h2>Modifications</h2><pre>" + e(json.dumps(v["modifications"], indent=1, default=str)) + "</pre>")
    out.append("<h2>History</h2>")
    out.append(_table(["When", "What", "Who", "Detail"], [
        (e(f"{r['created_at']:%Y-%m-%d %H:%M}"), e(r["kind"]), e(f"{r['author_kind']}:{r['author_ref'][:8]}"),
         e(json.dumps(r["detail"], default=str)[:200])) for r in conn.execute(
            "select * from variant_event where variant_id = %s order by created_at", (v["id"],))]))
    return "".join(out)


def render_localisation(conn) -> str:
    out = ["<h1>Voices and glossary</h1>",
           "<p class=muted>A voice may be used only when a person has checked its licence and it is shown to permit"
           " commercial use. Paid voice services are refused while the spending cap is US$0.</p>", "<h2>Voices</h2>"]
    rows = []
    for vp in conn.execute("select * from voice_profile order by created_at desc"):
        st = L.voice_state(conn, vp["id"])
        rows.append((e(vp["provider"]), e(vp["voice"]), e(vp["language"]), e(vp["licence"] or "none"),
                     e(vp["licence_ref"] or "none"), e(vp["commercial_use"]), e(st["decision"] or "not checked")))
    out.append(_table(["Provider", "Voice", "Language", "Licence", "Read at", "Commercial use", "Checked"], rows))
    out.append("<h2>Glossary</h2>")
    out.append(_table(["Term", "Rule", "Translation", "Languages", "Note"], [
        (e(g["term"]), e(g["rule"]), e(g["target"]), e(f"{g['source_language']} → {g['language']}"), e(g["note"]))
        for g in conn.execute("select * from glossary_term where retired_at is null order by term")]))
    out.append("<h2>Language variants</h2>")
    out.append(_table(["Variant", "Language", "Kind", "Translated", "Status"], [
        (f"<a href='/variants/{v['id']}'>{e(v['title'])}</a>", e(v["language"]), e(v["format"]),
         e(f"{len(L.current(conn, v['id']))} of {len(v['source_beats'])}"),
         f"<span class={_cls(v['status'])}>{e(v['status'])}</span>")
        for v in conn.execute("select * from variant where kind = 'localisation' order by created_at desc")]))
    return "".join(out)


def render_autonomy(conn, vis=None) -> str:
    out = ["<h1>Supervised work</h1>",
           "<p class=muted>CreatorOS runs authorised steps inside the limits below and stops for a person whenever it should."
           " Operating modes never override rights, safety, review or publishing controls. Publishing is locked.</p>"]
    from ..publishing import controls
    out.append(f"<p>Publishing: <b class=fail>{'LOCKED' if controls.locked(conn) else 'unlocked'}</b></p>")
    out.append("<h2>Channels: mode, stop switch, limits</h2>")
    rows = []
    for ch in _vis(conn.execute("select * from channel order by name").fetchall(), vis, "id"):
        lim = R.limits(conn, ch["id"])
        stop = policy._stop_switch_engaged(conn, ch["id"])
        auths = [a["action"] for a in conn.execute("select distinct on (action) action, revoked from mode_authorisation where"
                                                   " channel_id = %s order by action, created_at desc", (ch["id"],)) if not a["revoked"]]
        rows.append((e(ch["name"]), e(policy._mode(conn, ch["id"], "production.start")), e(", ".join(auths) or "none"),
                     f"<b class=fail>ENGAGED</b>" if stop else "off",
                     e(f"{lim['max_active_runs']} runs, {lim['max_jobs_per_day']} jobs/day, failure budget "
                       f"{lim['failure_budget_per_day']}, {lim['max_render_minutes_per_job']} min/job ({lim['reason']})"),
                     f"<button onclick=\"ask('stop.engage',{{channel_id:'{ch['id']}'}},'reason','Why stop?')\">Stop</button>"
                     f" <button onclick=\"ask('stop.release',{{channel_id:'{ch['id']}'}},'reason','Why release?')\">Release</button>"))
    out.append(_table(["Channel", "Mode", "Authorised steps", "Stop switch", "Limits", ""], rows))
    pf = R.portfolio(conn)
    out.append(f"<h2>Workload, week of {e(pf['week'])}</h2><p>{e(pf['variants'])} variants in progress · render about "
               f"{e(pf['render_minutes'])} min · review {e(pf['review_hours_needed'])} h of {e(pf['review_hours_available'])} h"
               f" · workers {e(pf['workers'])} · planned uploads {e(pf['planned_uploads'])}</p><p class=muted>"
               f"{e(pf['upload_target_note'])}</p>")
    out.append("<h2>Batch consents</h2>")
    out.append(_table(["Given", "Channel", "Actions", "Pipelines", "Subjects", "Uses", "State", ""], [
        (e(f"{c['created_at']:%Y-%m-%d %H:%M}"), e(c["channel_id"]), e(", ".join(c["actions"])), e(", ".join(c["pipelines"])),
         e(len(c["subjects"])), e(f"{len(BC.state(conn, c['id'])['uses'])} of {c['max_uses']}"),
         e(BC.state(conn, c["id"])["state"]) + (f" ({e(c['revoke_reason'])})" if c["revoke_reason"] else ""),
         f"<button onclick=\"ask('consent.revoke',{{consent_id:'{c['id']}'}},'reason','Why withdraw it?')\">Withdraw</button>"
         if c["revoked_at"] is None else "") for c in _vis(conn.execute("select * from batch_consent order by created_at desc"
                                                                       " limit 50").fetchall(), vis)]))
    out.append("<h2>Runs</h2>")
    out.append(_table(["Started", "Kind", "Variants", "Mode", "Status", "Why"], [
        (f"<a href='/autonomy/runs/{r['id']}'>{e(f'{r['created_at']:%Y-%m-%d %H:%M}')}</a>", e(r["kind"]), e(len(r["variant_ids"])),
         e(r["mode"]), f"<span class={_cls(r['status'])}>{e(r['status'])}</span>", e(r["status_reason"][:160]))
        for r in _vis(conn.execute("select * from autonomy_run order by created_at desc limit 50").fetchall(), vis)]))
    m = M.report(conn) if vis is None else {"note": "workspace-wide figures are shown to the owner"}
    out.append("<h2>What it has produced</h2><p class=muted>Counts from the records. Finishing a video is not evidence that"
               " an audience wants it.</p><pre>" + e(json.dumps(m, indent=1, default=str)) + "</pre>")
    return "".join(out)


def render_run(conn, rid) -> str:
    h = R.history(conn, rid)
    r = h["run"]
    out = [f"<h1>Supervised run</h1><p>{e(r['kind'])} · channel {e(r['channel_id'])} · mode {e(r['mode'])} · started by "
           f"{e(r['started_by'])} · consent {e(r['consent_id'] or 'none')} · <b class={_cls(r['status'])}>{e(r['status'])}</b>"
           f" {e(r['status_reason'])}</p>",
           f"<p><button onclick=\"ask('run.cancel',{{run_id:'{r['id']}'}},'reason','Why cancel?')\">Cancel</button>"
           f" <button onclick=\"ask('run.resume',{{run_id:'{r['id']}'}},'note','Why resume?')\">Resume</button></p>"]
    out.append(_table(["#", "Step", "Status", "Tries", "Permissions", "Consent", "Resources", "Error"], [
        (e(s["seq"]), e(s["step_key"].split(":")[1]) + (" (outside action)" if s["external"] else ""),
         f"<span class={_cls(s['status'])}>{e(s['status'])}</span>", e(s["attempts"]),
         e("; ".join(f"{x.get('outcome')}: {'; '.join(x.get('reasons') or [])}" for x in s["permissions"])[:200]),
         e(json.dumps(s["consent"])[:120] if s["consent"] else ""), e(json.dumps(s["resources"], default=str)[:160]
                                                                       if s["resources"] else ""), e(s["error"][:200]))
        for s in h["steps"]]))
    out.append("<h2>Interventions</h2>" + render_interventions(h["interventions"]))
    return "".join(out)


def render_interventions(items) -> str:
    rows = []
    for i in items:
        btns = " ".join(f"<button onclick=\"ask('intervention.resolve',{{intervention_id:'{i['id']}',option:'{o}'}},'note',"
                        f"'{e(I.DEFAULT_OPTIONS[o])} - why?')\">{e(o)}</button>" for o in i["options"]) if i["status"] == "open" else \
            e(i["resolution"])
        rows.append((e(i["kind"].replace("_", " ")), e(i["what_happened"]), e(i["why"][:300]), e(i["decision_needed"]),
                     e(i["if_no_action"]), e(json.dumps(i["evidence"], default=str)[:200]), btns))
    return _table(["Kind", "What happened", "Why a person is needed", "Decision needed", "If nobody acts", "Evidence", ""], rows)


def render_inbox(conn, vis=None) -> str:
    items = I.inbox(conn, vis)
    return f"<h1>Needs a person ({len(items)})</h1>" + render_interventions(items)
