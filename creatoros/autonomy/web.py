"""Phase 9 pages and routes, in the existing page style: derivatives, language variants, supervised runs, the
intervention inbox, batch consent, operating modes, the stop switch and the workload.

Pages show what CreatorOS is doing, why, under which permissions, what finished, what failed, what needs a person
and what is blocked. Every action posts to one route per action name and calls the module function; the policy
engine and the database checks decide, never the page. Runs are advanced by the orchestrator
(`python -m creatoros.autonomy.cli advance ...` or a schedule), not inside a page request.
"""
from __future__ import annotations

import datetime as dt
import html
import json

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import clock, policy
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

    ACTIVE = {"Shorts and languages": "variants", "Parent video": "variants", "Variant": "variants",
              "Voices and glossary": "localisation", "Automation": "autonomy", "Supervised run": "autonomy",
              "Needs a person": "interventions"}
    PARENT = {"Parent video": True, "Variant": True, "Supervised run": True}

    def page(conn, actor, title, body):
        from ..ui.web import render
        return render(conn, actor[1], title=title, body=body, active=ACTIVE.get(title), crumbs=[(title, "")] if title in PARENT else None)

    @app.get("/variants", response_class=HTMLResponse)
    def variants_page(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page(conn, actor, "Shorts and languages", render_variants(conn, visible_channels(conn, actor)))

    @app.get("/variants/parent/{pid}", response_class=HTMLResponse)
    def parent_page(pid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page(conn, actor, "Parent video", render_parent(conn, store, pid, actor))

    @app.get("/variants/{vid}", response_class=HTMLResponse)
    def variant_page(vid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        try:
            if not can_see(conn, actor, VC.get(conn, vid)["channel_id"]):
                raise VC.VariantError("hidden")
            return page(conn, actor, "Variant", render_variant(conn, store, vid))
        except VC.VariantError:
            raise HTTPException(404, "no such variant") from None

    @app.get("/localisation", response_class=HTMLResponse)
    def loc_page(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page(conn, actor, "Voices and glossary", render_localisation(conn))

    @app.get("/autonomy", response_class=HTMLResponse)
    def auto_page(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page(conn, actor, "Automation", render_autonomy(conn, visible_channels(conn, actor), owner=p[1]["role"] == "owner"))

    @app.get("/autonomy/runs/{rid}", response_class=HTMLResponse)
    def run_page(rid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        try:
            if not can_see(conn, actor, R.get(conn, rid)["channel_id"]):
                raise R.RunError("hidden")
            return page(conn, actor, "Supervised run", render_run(conn, rid))
        except Exception:  # noqa: BLE001
            raise HTTPException(404, "no such run") from None

    @app.get("/interventions", response_class=HTMLResponse)
    def inbox_page(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page(conn, actor, "Needs a person", render_inbox(conn, visible_channels(conn, actor)))


# -- rendering -------------------------------------------------------------------------------------------------------
# Every page body is built from the shared components; rows hold HTML this module has already escaped.

def _U():
    from ..ui import components as U
    return U


def _table(head, rows, empty=None, row_cls=None):
    U = _U()
    return U.table(head, [[U.raw(str(c)) for c in r] for r in rows], row_cls=row_cls,
                   empty_state=U.empty(*empty, compact=True) if empty else None)


def _st(status):
    return _U().status(status)


def _vis(rows, vis, key="channel_id"):
    return [r for r in rows if vis is None or r[key] is None or r[key] in vis]


def _act(label, action, body, *, kind="", size="sm", form=None, confirm=None, ic=None):
    return _U().button(label, act=f"/api/v1/phase9/{action}", body=body, kind=kind, size=size, form=form, confirm=confirm, ic=ic, done="Done")


def _ask(label, action, body, field, question, *, kind="", size="sm", danger=False, ic=None, min_len=3):
    return _act(label, action, body, kind=kind, size=size, ic=ic,
                form={"title": label, "danger": danger, "fields": [{"name": field, "label": question, "type": "textarea", "min": min_len}]})


def render_variants(conn, vis=None) -> str:
    U = _U()
    rows = _vis(conn.execute("select v.*, p.title as parent_title from variant v join production p on p.id ="
                             " v.parent_production_id order by v.created_at desc limit 200").fetchall(), vis)
    # group children under their parent: the family is the unit a person reviews
    fam = {}
    for v in rows:
        fam.setdefault((str(v["parent_production_id"]), v["parent_title"]), []).append(v)
    trees = []
    for (pid, ptitle), kids in fam.items():
        k = "".join(f'<div class="kid">{U.icon("languages" if v["kind"] == "localisation" else "film", 15)}'
                    f'<a href="/variants/{v["id"]}" class="grow"><b>{e(v["title"])}</b></a>'
                    f'<span class="meta">{e(v["kind"])} · {e(v["format"])} · {e(v["language"])}</span>{_st(v["status"])}</div>' for v in kids)
        trees.append(f'<div class="family"><div class="parent">{U.icon("clapperboard", 16)}<a href="/variants/parent/{pid}" class="grow">'
                     f'<b>{e(ptitle)}</b></a><span class="meta">parent · {len(kids)} child(ren)</span></div><div class="kids">{k}</div></div>')
    family = U.card('<div class="stack">' + "".join(trees) + "</div>" if trees else U.empty(
        "No variants yet", "Open an approved parent video to propose Shorts or plan a language version.", ic="layers"), title="Families", ic="layers")
    detail = _table(["Variant", "Kind", "Parent", "Language", "Status", "Why"], [
        (f"<a href='/variants/{v['id']}'><b>{e(v['title'])}</b></a>", e(f"{v['kind']} ({v['format']})"),
         f"<a href='/variants/parent/{v['parent_production_id']}'>{e(v['parent_title'])}</a>", e(v["language"]), _st(v["status"]),
         f"<span class=meta>{e(v['status_reason'][:160])}</span>") for v in rows], ("No variants", ""))
    cands = _vis(conn.execute("select c.*, p.title from derivative_candidate c join production p on p.id ="
                              " c.parent_production_id order by c.created_at desc limit 50").fetchall(), vis)
    ctab = _table(["Parent", "Format", "Beats", "Seconds", "Needs context", "Status", "Similar"], [
        (f"<a href='/variants/parent/{c['parent_production_id']}'>{e(c['title'])}</a>", e(c["format"]),
         f"<code>{e(', '.join(c['beat_ids']))}</code>", f"<span class=num>{e(c['seconds'])}</span>",
         U.badge("yes", "warn") + f"<div class=meta>{e('; '.join(c['context_notes']))}</div>" if c["context_needed"] else "no",
         _st(c["status"]) + f"<div class=meta>{e(c['status_reason'])}</div>", f"<span class=num>{e(len(c['similarity']))}</span>")
        for c in cands], ("No candidates", "Candidates are proposed from an approved parent's beats."))
    return (U.header("Shorts and languages", lede="Shorts and language versions of videos you approved. Each one is checked and approved on its own.")
            + family + '<div class="section">' + U.tabs([("all", "All variants", U.card(detail, flush=True), len(rows)),
                                                         ("cand", "Derivative candidates", U.card(ctab, flush=True), len(cands))], id="vt") + "</div>")


def render_parent(conn, store, pid, actor) -> str:
    U = _U()
    try:
        p = conn.execute("select * from production where id = %s", (str(__import__("uuid").UUID(pid)),)).fetchone()
    except ValueError:
        p = None
    if p is None or not can_see(conn, actor, p["channel_id"]):
        raise HTTPException(404, "no such render")
    ws = conn.execute("select app_workspace() as w").fetchone()["w"]
    st = readiness.compute(conn, p["id"], store, ws)
    ok = st["state"] == "approved"
    cands = conn.execute("select * from derivative_candidate where parent_production_id = %s order by created_at", (p["id"],)).fetchall()
    crow = []
    for c in cands:
        ev = c["evidence"]
        acts = ((_ask("Accept", "derivative.accept", {"candidate_id": str(c["id"])}, "title", "Title for this derivative", kind="primary", min_len=1)
                 + _ask("Reject", "derivative.reject", {"candidate_id": str(c["id"])}, "reason", "Why reject it?", kind="ghost"))
                if c["status"] == "proposed" else "")
        crow.append((f"<code>{e(', '.join(c['beat_ids']))}</code>", f"<span class=num>{e(c['seconds'])}</span>",
                     e("; ".join(ev["opening"]["notes"]) or "stands alone"), e(ev["ending"]["note"] or "complete"),
                     e(f"start {ev['topic_boundary']['starts_at_boundary']}, end {ev['topic_boundary']['ends_at_boundary']}"),
                     f"<span class=meta>{e(ev['retention']['basis'])}</span>", _st(c["status"]) + f"<div class=meta>{e(c['status_reason'])}</div>",
                     f'<div class="row">{acts}</div>'))
    kids = VC.children(conn, VC.RC.video_root(conn, p["id"]))
    tree = (f'<div class="family"><div class="parent">{U.icon("clapperboard", 16)}<b class="grow">{e(p["title"])}</b>{_st(st["state"])}</div>'
            f'<div class="kids">' + "".join(f'<div class="kid">{U.icon("languages" if v["kind"] == "localisation" else "film", 15)}'
                                           f'<a class="grow" href="/variants/{v["id"]}">{e(v["title"])}</a><span class="meta">{e(v["kind"])} · {e(v["format"])}'
                                           f' · {e(v["language"])}</span>{_st(v["status"])}</div>' for v in kids)
            + ("" if kids else '<div class="kid meta">No children yet.</div>') + "</div></div>")
    propose = _act("Propose Short candidates", "derivative.plan", {"parent_id": str(p["id"])}, kind="primary", size="", ic="plus")
    return (U.header(p["title"], eyebrow="Parent video", badges=" " + _st(st["state"]), actions=propose,
                     lede=("Approved: Shorts and language versions can be made from it." if ok else
                           "Derivatives and language variants need an approved parent."))
            + U.card(tree, title="Family", ic="layers")
            + '<div class="section">' + U.card(_table(["Beats", "Seconds", "Opening", "Ending", "Boundaries", "Retention", "Status", ""], crow,
                                                      ("No candidates", "Propose Short candidates to find self-contained runs of beats.")),
                                               title="Candidates", ic="film", flush=True) + "</div>")


def render_variant(conn, store, vid) -> str:
    U = _U()
    v = VC.get(conn, vid)
    ws = conn.execute("select app_workspace() as w").fetchone()["w"]
    pdef = conn.execute("select name, version from pipeline_definition where id = %s", (v["pipeline_id"],)).fetchone()
    vid_s = str(v["id"])
    actions = _act("Approve this title", "variant.title.approve", {"variant_id": vid_s}, size="", ic="check")
    if v["kind"] == "localisation":
        actions += U.button("Record language review", act="/api/v1/phase9/localisation.language_review", body={"variant_id": vid_s}, done="Recorded",
                            form={"title": "Record a language review", "fields": [
                                {"name": "competence", "label": "How do you know the language?", "min": 3},
                                {"name": "note", "label": "What did you check?", "type": "textarea", "min": 3}]})
    review = ""
    if v["child_production_id"]:
        st = readiness.compute(conn, v["child_production_id"], store, ws)
        review = U.card(f'<p>{_st(st["state"])} <a href="/review/{v["child_production_id"]}">open its review</a></p>'
                        + ("<ul class=prose>" + "".join(f"<li>{e(r)}</li>" for r in st["reasons"][:12]) + "</ul>" if st["reasons"] else ""),
                        title="Its own review", ic="circle-check")
    about = U.kv([("Kind", f"{v['kind']} ({v['format']})"), ("Languages", f"{v['source_language']} → {v['language']}"),
                  ("Parent", U.raw(f"<a href='/variants/parent/{v['parent_production_id']}'><code>{e(str(v['parent_production_id'])[:8])}</code></a>")),
                  ("Pipeline", f"{pdef['name']}@{pdef['version']} (the parent's)"),
                  ("Child render", U.raw(f"<a href='/review/{v['child_production_id']}'><code>{e(str(v['child_production_id'])[:8])}</code></a>")
                   if v["child_production_id"] else "not started"), ("Why", v["status_reason"] or "—")])
    tr = L.current(conn, v["id"]) if v["kind"] == "localisation" else {}
    beats = _table(["Beat", "Parent beat", "Source text", "Text in this variant", "Revision", "Sources", "Parent time"], [
        (f"<code>{e(b['beat'])}</code>", f"<code>{e(b['parent_beat'])}</code>", e(b["source_text"]),
         e(b.get("text")) if b.get("text") else U.badge("not translated", "warn"),
         e(tr[b["beat"]]["revision"]) if b["beat"] in tr else "", e(", ".join(b.get("sources") or [])),
         f"<span class=num>{float(b['parent_t0']):.2f}-{float(b['parent_t1']):.2f} s</span>") for b in v["source_beats"]])
    checks = D.latest_checks(conn, v["id"])
    ctab = _table(["Check", "Result", "Severity", "Beat", "Finding"], [
        (f"<code>{e(c['check_id'])}</code>", _st(c["result"]), U.sev(c["severity"]) if c["severity"] else "—", e(c["beat_id"]), e(c["finding"]))
        for c in checks], ("Not checked yet", "Validate the variant to run its own checks."),
        row_cls=["row-bad" if c["result"] == "fail" else "" for c in checks])
    voice = ""
    if v["kind"] == "localisation" and v["format"] == "revoice":
        vp = L.voice_problems(conn, v)
        voice = (U.callout("Voice cannot be used", "; ".join(vp), tone="bad") if vp else U.callout("Voice licence checked", "It may be used.", tone="ok"))
    rights = _table(["Asset", "Basis", "Verification", "Licence", "Restrictions"], [
        (e(r["title"]), e(r["rights_basis"]), _st(r["verification"]), e(r["licence"]), e(r["restrictions"])) for r in v["rights"].values()])
    drift = VC.rights_drift(conn, v)
    hist = _table(["When", "What", "Who", "Detail"], [
        (e(f"{clock.at(r['created_at'])}"), e(r["kind"]), f"<span class='meta num'>{e(r['author_kind'])}:{e(r['author_ref'][:8])}</span>",
         f"<span class=meta>{e(json.dumps(r['detail'], default=str)[:200])}</span>") for r in conn.execute(
            "select * from variant_event where variant_id = %s order by created_at", (v["id"],))])
    tabs = U.tabs([
        ("beats", "Source beats", U.card(beats, flush=True), len(v["source_beats"])),
        ("checks", "Its own checks", U.card(ctab, flush=True), len(checks)),
        ("rights", "Rights snapshot", (U.callout("Changed since it was planned", "; ".join(drift), tone="bad") if drift else "")
         + U.card(rights, flush=True, title="Rights snapshot (when planned)", ic="shield-check"), None),
        ("mods", "Modifications", U.card(f"<pre>{e(json.dumps(v['modifications'], indent=1, default=str))}</pre>"), None),
        ("hist", "History", U.card(hist, flush=True), None)], id="vd")
    return (U.header(v["title"], eyebrow=f"Variant · {v['kind']}", badges=" " + _st(v["status"]), actions=actions)
            + f'<div class="grid g-main"><div class="stack">{voice}{tabs}</div><div class="stack">{U.card(about, title="About", ic="info")}{review}</div></div>')


def render_localisation(conn) -> str:
    U = _U()
    rows = []
    for vp in conn.execute("select * from voice_profile order by created_at desc"):
        st = L.voice_state(conn, vp["id"])
        rows.append((f"<b>{e(vp['provider'])}</b>", e(vp["voice"]), e(vp["language"]), e(vp["licence"] or "none"),
                     f"<span class=meta>{e(vp['licence_ref'] or 'none')}</span>", e(vp["commercial_use"]), _st(st["decision"] or "not_checked")))
    gl = [(f"<b>{e(g['term'])}</b>", e(g["rule"]), e(g["target"]), e(f"{g['source_language']} → {g['language']}"), e(g["note"]))
          for g in conn.execute("select * from glossary_term where retired_at is null order by term")]
    lv = [(f"<a href='/variants/{v['id']}'><b>{e(v['title'])}</b></a>", e(v["language"]), e(v["format"]),
           f"<span class=num>{len(L.current(conn, v['id']))} of {len(v['source_beats'])}</span>", _st(v["status"]))
          for v in conn.execute("select * from variant where kind = 'localisation' order by created_at desc")]
    return (U.header("Voices and glossary", lede="A voice may be used only when a person has checked its licence and it is shown to permit"
                                               " commercial use. Paid voice services are refused while the spending cap is US$0.")
            + '<div class="stack">'
            + U.card(_table(["Provider", "Voice", "Language", "Licence", "Read at", "Commercial use", "Checked"], rows,
                            ("No voices registered", "Register a voice with its licence before any language version uses it.")), title="Voices", ic="mic", flush=True)
            + U.grid(U.card(_table(["Term", "Rule", "Translation", "Languages", "Note"], gl, ("No glossary terms", "Names and terms that must"
                                                                                             " be kept or translated a fixed way.")), title="Glossary", ic="book-open", flush=True),
                     U.card(_table(["Variant", "Language", "Kind", "Translated", "Status"], lv, ("No language variants", "")),
                            title="Language variants", ic="languages", flush=True), cols=2) + "</div>")


def _channel_name(conn, cid) -> str:
    r = conn.execute("select name from channel where id = %s", (cid,)).fetchone() if cid else None
    return r["name"] if r else "No channel"


def _names(conn, per_channel: dict) -> str:
    names = {str(r["id"]): r["name"] for r in conn.execute("select id, name from channel")}
    return ", ".join(f"{names.get(k, k[:8])} {n}" for k, n in per_channel.items()) or "none"


from ..ui.overview import MODES  # noqa: E402 - the words for a channel's mode, said the same everywhere


def render_autonomy(conn, vis=None, owner=None) -> str:
    U = _U()
    from ..publishing import controls
    lk = controls.locked(conn)
    ws_stop = policy._stop_switch_engaged(conn, None)
    if ws_stop:
        stop = (f'<div class="stop-panel engaged" role="alert"><div class="stop-ico">{U.icon("octagon", 24)}</div><div class="grow">'
                f'<h2>Stop switch is ENGAGED for the whole workspace</h2><p class="muted small">No automated step starts anywhere until a person'
                f' releases it. Work in progress halts at its next step.</p></div>'
                + _ask("Release stop switch", "stop.release", {}, "reason", "Why is it safe to resume?", size="lg") + "</div>")
    else:
        stop = (f'<div class="stop-panel"><div class="stop-ico">{U.icon("octagon", 24)}</div><div class="grow">'
                f'<h2>Stop switch</h2><p class="muted small">Stops every automatic step on every channel at once. Use it when anything'
                f' looks wrong. Letting go of it needs a reason, which is kept in the activity log.</p></div>'
                + U.button("STOP ALL", kind="stop", ic="octagon", act="/api/v1/phase9/stop.engage", body={}, done="Stop switch engaged",
                           form={"title": "Stop all automated work?", "body": "Every channel stops at its next step. Nothing is deleted.",
                                 "danger": True, "confirmLabel": "Stop everything", "fields": [{"name": "reason", "label": "Why stop?", "min": 3}]}) + "</div>")
    rows, cls = [], []
    for ch in _vis(conn.execute("select * from channel order by name").fetchall(), vis, "id"):
        lim = R.limits(conn, ch["id"])
        on = policy._stop_switch_engaged(conn, ch["id"])
        auths = [a["action"] for a in conn.execute("select distinct on (action) action, revoked from mode_authorisation where"
                                                   " channel_id = %s order by action, created_at desc", (ch["id"],)) if not a["revoked"]]
        cid = str(ch["id"])
        btn = (_ask("Release", "stop.release", {"channel_id": cid}, "reason", "Why is it safe to resume?") if on else
               _ask("Stop", "stop.engage", {"channel_id": cid}, "reason", "Why stop this channel?", kind="danger-ghost", danger=True, ic="octagon"))
        rows.append((f"<b>{e(ch['name'])}</b>", e(MODES.get(policy._mode(conn, ch["id"], "production.start"), "")),
                     " ".join(U.badge(x, "idle") for x in auths) or "<span class=meta>none</span>",
                     U.badge("ENGAGED", "bad", ic="octagon") if on else U.badge("off", "idle"),
                     f"<span class='meta num'>{e(lim['max_active_runs'])} runs · {e(lim['max_jobs_per_day'])} jobs/day · failure budget "
                     f"{e(lim['failure_budget_per_day'])} · {e(lim['max_render_minutes_per_job'])} min/job</span><div class=meta>{e(lim['reason'])}</div>", btn))
        cls.append("row-bad" if on else "")
    channels = U.card(_table(["Channel", "Who starts work", "Steps it may do alone", "Stop switch", "Limits", ""], rows, ("No channels", ""), row_cls=cls),
                      title="What each channel allows", ic="tv", flush=True)
    pf = R.portfolio(conn)
    ph, pa = float(pf["review_hours_needed"]), float(pf["review_hours_available"])
    work = U.card(U.grid(U.stat("Variants in progress", pf["variants"], ic="layers"), U.stat("Render", f'{pf["render_minutes"]} min', ic="cpu"),
                         U.stat("Review needed", f"{ph:g} of {pa:g} h", ic="clock", tone="bad" if ph > pa else None),
                         U.stat("Workers", pf["workers"] if not isinstance(pf["workers"], dict) else len(pf["workers"]), ic="server"), cols=4)
                  + f'<p class="meta" style="margin-top:12px">Planned uploads this week: {e(_names(conn, pf["planned_uploads"]))}. {e(pf["upload_target_note"])}.</p>',
                  title=f"Workload this week, {clock.span(clock.week_start(clock.today()), clock.week_start(clock.today()) + dt.timedelta(days=6))}", ic="gauge")
    cons = _vis(conn.execute("select * from batch_consent order by created_at desc limit 50").fetchall(), vis)
    crow = []
    for c in cons:
        bs = BC.state(conn, c["id"])
        crow.append((e(clock.at(c["created_at"])), e(_channel_name(conn, c["channel_id"])), " ".join(U.badge(x, "idle") for x in c["actions"]),
                     e(", ".join(c["pipelines"])), f"<span class=num>{e(len(c['subjects']))}</span>",
                     f"<span class=num>{e(len(bs['uses']))} of {e(c['max_uses'])}</span>", _st(bs["state"]) + (f"<div class=meta>{e(c['revoke_reason'])}</div>" if c["revoke_reason"] else ""),
                     _ask("Withdraw", "consent.revoke", {"consent_id": str(c["id"])}, "reason", "Why withdraw it?", kind="ghost") if c["revoked_at"] is None else ""))
    consents = U.card(_table(["Given", "Channel", "Actions", "Pipelines", "Subjects", "Uses", "State", ""], crow,
                             ("No batch consents", "A batch consent lets a supervised run do named steps for named variants, for a limited time.")),
                      title="Batch consents", ic="badge-check", flush=True)
    runs = _vis(conn.execute("select * from autonomy_run order by created_at desc limit 50").fetchall(), vis)
    rtab = _table(["Started", "Kind", "Variants", "Mode", "Status", "Why"], [
        (f"<a href='/autonomy/runs/{r['id']}'>{e(clock.at(r["created_at"]))}</a>",
         e(r["kind"]), f"<span class=num>{e(len(r['variant_ids']))}</span>", e(r["mode"]), _st(r["status"]),
         f"<span class=meta>{e(r['status_reason'][:160])}</span>") for r in runs], ("No supervised runs", ""),
        row_cls=["row-bad" if r["status"] in ("failed", "stopped") else "row-warn" if r["status"] == "waiting_human" else "" for r in runs])
    if owner or (owner is None and vis is None):
        m = M.report(conn)
        sup = m["supervised"]
        produced = (U.grid(*[U.stat(k.capitalize(), f'{m[k]["approved"]} of {m[k]["decided"]} approved', ic="circle-check",
                                    sub=(f'{m[k]["variants"]} made · ' + (m[k]["approval_rate"]["note"] or f'rate {m[k]["approval_rate"]["value"]}')))
                             for k in ("derivative", "localisation")],
                           U.stat("Supervised runs", sup["runs_total"], ic="workflow", sub=f'completion {sup["completion_rate"] if sup["completion_rate"] is not None else "—"}'
                                  f' · {sup["interventions_per_run"] if sup["interventions_per_run"] is not None else "—"} interventions/run'), cols=3)
                    + U.callout("Audience", m["performance"]["note"], tone="info")
                    + f'<details style="margin-top:12px"><summary class="meta" style="cursor:pointer">All figures</summary><pre>{e(json.dumps(m, indent=1, default=str))}</pre></details>')
    else:
        produced = U.callout("Workspace-wide figures are shown to the owner", "", tone="info")
    return (U.header("Automation and stop switch", lede="What the production engine may do by itself, and the switch that stops all of it. To pause the videos Claude and CreatorOS make for the plan, use the switches on the Morning page.",
                     badges=" " + (U.badge("Publishing LOCKED", "locked") if lk else U.badge("Publishing unlocked", "bad")))
            + stop + '<div class="stack">' + channels + work + (consents + U.card(rtab, title="Supervised runs", ic="workflow", flush=True) if cons or runs else
                U.callout("No supervised runs yet", "A supervised run does named steps by itself for a limited time, after you give consent. Runs and consents appear here once there are any.", tone="info"))
            + U.card(produced, title="What it has made", ic="chart-line", sub="Counts from the records. Finishing a video is not evidence that an audience wants it.")
            + "</div>")


def _peek(x) -> str:
    if not x:
        return "—"
    return (f"<details><summary class=meta style='cursor:pointer'>show</summary>"
            f"<pre>{e(json.dumps(x, indent=1, default=str)[:1500])}</pre></details>")


def render_run(conn, rid) -> str:
    U = _U()
    h = R.history(conn, rid)
    r = h["run"]
    rid_s = str(r["id"])
    actions = ((_ask("Resume", "run.resume", {"run_id": rid_s}, "note", "Why is it safe to resume?", size="", kind="primary")
                if r["status"] in ("stopped", "waiting_human") else "")
               + (_ask("Cancel run", "run.cancel", {"run_id": rid_s}, "reason", "Why cancel?", kind="danger-ghost", size="", danger=True)
                  if r["status"] in ("running", "stopped", "waiting_human") else ""))
    total = len(h["steps"])
    done = sum(1 for s_ in h["steps"] if s_["status"] in ("done", "completed", "skipped"))
    srows = [(f"<span class=num>{e(s_['seq'])}</span>", f"<code>{e(s_['step_key'].split(':')[1])}</code>" + (" " + U.badge("outside action", "warn", ic="external-link") if s_["external"] else ""),
              _st(s_["status"]), f"<span class=num>{e(s_['attempts'])}</span>",
              f"<span class=meta>{e('; '.join(f'{x.get("outcome")}: ' + '; '.join(x.get('reasons') or []) for x in s_['permissions'])[:200])}</span>",
              _peek(s_["consent"]), _peek(s_["resources"]), e(s_["error"][:200]))
             for s_ in h["steps"]]
    about = U.kv([("Kind", r["kind"]), ("Channel", _channel_name(conn, r["channel_id"])), ("Mode", r["mode"]),
                  ("Started by", r["started_by"]), ("Consent", r["consent_id"] or "none"), ("Why", r["status_reason"] or "—")])
    prog = U.card(U.progress(done / total if total else 0, tone="ok" if r["status"] == "completed" else "bad" if r["status"] in ("failed", "stopped") else "")
                  + f'<p class="meta num" style="margin-top:6px">{done} of {total} steps</p>', title="Progress", ic="activity")
    steps = U.card(_table(["#", "Step", "Status", "Tries", "Permissions", "Consent", "Resources", "Error"], srows,
                          row_cls=["row-bad" if s_["status"] in ("failed", "refused", "blocked") else "row-warn" if s_["status"] == "waiting_human" else ""
                                   for s_ in h["steps"]]), title="Steps", ic="list-checks", flush=True)
    return (U.header("Supervised run", eyebrow=f"Run {rid_s[:8]}", badges=" " + _st(r["status"]), actions=actions)
            + U.grid(U.card(about, title="About", ic="info"), prog, cols=2, cls="g-side")
            + f'<div class="stack section">{steps}'
            + U.card(render_interventions(h["interventions"]), title="Interventions", ic="hand", flush=True) + "</div>")


def render_interventions(items) -> str:
    U = _U()
    rows = []
    for i in items:
        if i["status"] == "open":
            btns = '<div class="row wrap">' + "".join(
                U.button(o.replace("_", " ").capitalize(), size="sm", kind="primary" if k == 0 else "", act="/api/v1/phase9/intervention.resolve",
                         body={"intervention_id": str(i["id"]), "option": o}, done="Resolved",
                         form={"title": f'{o.replace("_", " ").capitalize()}: {I.DEFAULT_OPTIONS[o]}', "fields": [
                             {"name": "note", "label": "Why this choice?", "type": "textarea", "min": 3}]}) for k, o in enumerate(i["options"])) + "</div>"
        else:
            btns = _st(i["resolution"] or i["status"])
        rows.append((f"<b>{e(i['kind'].replace('_', ' '))}</b>", e(i["what_happened"]), e(i["why"][:300]), f"<b>{e(i['decision_needed'])}</b>",
                     f"<span class=meta>{e(i['if_no_action'])}</span>",
                     f"<details><summary class=meta style='cursor:pointer'>evidence</summary><pre>{e(json.dumps(i['evidence'], default=str)[:800])}</pre></details>", btns))
    return _table(["Kind", "What happened", "Why a person is needed", "Decision needed", "If nobody acts", "Evidence", ""], rows,
                  ("Nothing needs a person", "When a supervised run meets something it should not decide alone, it stops and asks here."))


def render_inbox(conn, vis=None) -> str:
    U = _U()
    items = I.inbox(conn, vis)
    return (U.header("Needs a person", lede="The production engine stopped and asks you to choose. Each choice is kept in the activity log.",
                     badges=" " + U.badge(f"{len(items)} open", "warn" if items else "ok"))
            + U.card(render_interventions(items), flush=True))
