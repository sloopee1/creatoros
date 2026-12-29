"""Phase 8 pages and routes, in the existing CreatorOS page style.

Pages: /opportunities (dashboard and ranking), /opportunities/{id} (detail, evidence, evaluation, decisions),
/opportunities/compare (side by side, why one over the other), /proposals, /proposals/{id}, /rules,
/experiments, /experiments/{id}, /lessons, /comparer. Every action goes through one route per action name,
which calls the module function; the policy engine and the database checks decide, not the page.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import clock, policy
from .. import learning
from . import comparer, intel, lessons, proposals, rules, trials
from .common import OpportunityError, ask


def _j(x):
    return json.loads(json.dumps(x, default=str))


def e(x):
    return html.escape(str(x if x is not None else ""))


def _date(v):
    return dt.datetime.fromisoformat(v) if isinstance(v, str) else v


def _match(c, a, b):
    from .. import ledger
    try:
        planned, upload = _uuid(b["planned_id"]), _uuid(b["upload_id"])
    except HTTPException:
        raise OpportunityError("no such video") from None
    ask(c, "publication.match", a, channel_id=ledger._pub(c, planned)["channel_id"])
    learning.match(c, planned, upload, actor=a)


ACTIONS = {   # action -> (function, needs actor) ; arguments come from the JSON body
    "opportunity.create": lambda c, a, b: {"id": intel.create(c, actor=a, **b)},
    "opportunity.evidence": lambda c, a, b: {"id": intel.add_evidence(c, b.pop("opportunity_id"), actor=a,
                                                                       observed_at=_date(b.pop("observed_at", None)), **b)},
    "opportunity.status": lambda c, a, b: intel.set_status(c, b["opportunity_id"], b["status"], actor=a, note=b.get("note", "")),
    "opportunity.evaluate": lambda c, a, b: intel.evaluate(c, b["opportunity_id"], actor=a),
    "opportunity.compare": lambda c, a, b: {"id": intel.compare(c, b["a"], b["b"], b["outcome"], b["reasoning"], actor=a,
                                                                factors=b.get("factors"), confidence=b.get("confidence"))},
    "revenue.record": lambda c, a, b: {"id": intel.record_revenue(c, actor=a, **b)},
    "proposal.create": lambda c, a, b: {"id": proposals.create(c, b.pop("opportunity_id"), actor=a, **b)},
    "proposal.submit": lambda c, a, b: proposals.submit(c, b["proposal_id"], actor=a),
    "proposal.review": lambda c, a, b: proposals.review(c, b["proposal_id"], b["decision"], actor=a, note=b.get("note", "")),
    "rules.set": lambda c, a, b: rules.set_rules(c, b["name"], b["rules"], actor=a, review_days=b.get("review_days", 30)),
    "rules.evaluate": lambda c, a, b: rules.evaluate(c, b["subject_type"], b["subject_id"], actor=a,
                                                     rule_set=b.get("rule_set", "launch_default")),
    "rules.decide": lambda c, a, b: rules.decide(c, b["decision_id"], b["verdict"], actor=a, note=b.get("note", "")),
    "trial.create": lambda c, a, b: {"id": trials.create(c, actor=a, **b)},
    "trial.submit": lambda c, a, b: trials.submit(c, b["trial_id"], actor=a, note=b.get("note", "")),
    "trial.approve": lambda c, a, b: trials.approve(c, b["trial_id"], actor=a, note=b.get("note", "")),
    "trial.start": lambda c, a, b: trials.start(c, b["trial_id"], actor=a),
    "trial.cancel": lambda c, a, b: trials.cancel(c, b["trial_id"], actor=a, note=b.get("note", "")),
    "trial.complete": lambda c, a, b: trials.complete(c, b.pop("trial_id"), actor=a, **b),
    "trial.start_suggested": lambda c, a, b: {"id": learning.start_trial(c, b["line_id"], b["sha"], actor=a)},
    "trial.settle": lambda c, a, b: trials.settle(c, b["trial_id"], actor=a),
    "lesson.add_suggested": lambda c, a, b: {"id": learning.add_lesson(c, b["line_id"], b["sha"], actor=a)},
    "publication.match": _match,
    "lesson.propose": lambda c, a, b: {"id": lessons.propose(c, actor=a, **b)},
    "lesson.submit": lambda c, a, b: lessons.submit(c, b["lesson_id"], actor=a),
    "lesson.review": lambda c, a, b: lessons.review(c, b["lesson_id"], actor=a, note=b.get("note", "")),
    "lesson.decide": lambda c, a, b: lessons.decide(c, b["lesson_id"], b["decision"], actor=a, note=b.get("note", "")),
    "lesson.adopt": lambda c, a, b: lessons.adopt(c, b["lesson_id"], actor=a),
    "lesson.recheck": lambda c, a, b: lessons.recheck(c, b["lesson_id"], actor=a, note=b.get("note", "")),
    "lesson.retire": lambda c, a, b: lessons.retire(c, b["lesson_id"], actor=a, note=b.get("note", "")),
    "comparer.report": lambda c, a, b: comparer.report(c, actor=a),
    "comparer.change_weight": lambda c, a, b: comparer.change_weight(c, b["factor"], b["weight"], actor=a,
                                                                     calibration_id=b["calibration_id"], reason=b["reason"]),
}


def mount(app, *, person, same_site_post):
    post = {"dependencies": [Depends(same_site_post)]}

    def who(p):
        conn, me = p
        return conn, ("person", str(me["user_id"]))

    @app.post("/api/v1/opportunity/{action}", **post)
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
        except (OpportunityError, ValueError, TypeError, KeyError) as x:
            return JSONResponse({"detail": str(x)}, status_code=422)

    @app.get("/api/v1/opportunities")
    def api_list(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return _j({"opportunities": intel.listing(conn, actor), "ranking": intel.ranking(conn, actor)})

    @app.get("/api/v1/opportunities/{oid}")
    def api_one(oid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        try:
            o = intel.get(conn, _uuid(oid), actor)
        except OpportunityError:
            raise HTTPException(404, "no such opportunity") from None
        ev = intel.latest_evaluation(conn, o["id"])
        return _j({"opportunity": dict(o), "evidence": intel.evidence(conn, o["id"]), "evaluation": dict(ev) if ev else None,
                   "decisions": rules.decisions(conn, o["id"])})

    @app.get("/api/v1/comparer/accuracy")
    def api_acc(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return _j(comparer.report(conn, actor=actor, save=False))

    ACTIVE = {"Opportunities": "opportunities", "Compare opportunities": "opportunities", "Opportunity": "opportunities",
              "Channel proposals": "proposals", "Channel proposal": "proposals", "Launch and stop rules": "rules",
              "Experiments": "experiments", "Experiment": "experiments", "Lessons": "lessons", "Comparison accuracy": "comparer"}
    PARENT = {"Opportunity": ("Opportunities", "/opportunities"), "Compare opportunities": ("Opportunities", "/opportunities"),
              "Channel proposal": ("Channel proposals", "/proposals"), "Experiment": ("Experiments", "/experiments")}

    def page(title, body, conn=None, actor=None):
        from ..ui.web import render
        crumbs = [(title, "")] if title in PARENT else None
        return render(conn, actor[1], title=title, body=body, active=ACTIVE.get(title), crumbs=crumbs)

    def guard(fn):
        try:
            return fn()
        except OpportunityError:
            raise HTTPException(404, "not found") from None

    @app.get("/opportunities", response_class=HTMLResponse)
    def dash(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Opportunities", render_dashboard(conn, actor), conn, actor)

    @app.get("/opportunities/compare", response_class=HTMLResponse)
    def cmp(a: str, b: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Compare opportunities", guard(lambda: render_compare(conn, actor, _uuid(a), _uuid(b))), conn, actor)

    @app.get("/opportunities/{oid}", response_class=HTMLResponse)
    def detail(oid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Opportunity", guard(lambda: render_opportunity(conn, actor, _uuid(oid))), conn, actor)

    @app.get("/proposals", response_class=HTMLResponse)
    def props(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Channel proposals", render_proposals(conn, actor), conn, actor)

    @app.get("/proposals/{pid}", response_class=HTMLResponse)
    def prop(pid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Channel proposal", guard(lambda: render_proposal(conn, actor, _uuid(pid))), conn, actor)

    @app.get("/rules", response_class=HTMLResponse)
    def rls(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Launch and stop rules", render_rules(conn, actor), conn, actor)

    @app.get("/experiments", response_class=HTMLResponse)
    def exps(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Experiments", render_trials(conn, actor), conn, actor)

    @app.get("/experiments/{tid}", response_class=HTMLResponse)
    def exp(tid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Experiment", guard(lambda: render_trial(conn, actor, _uuid(tid))), conn, actor)

    @app.get("/lessons", response_class=HTMLResponse)
    def les(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Lessons", render_lessons(conn, actor), conn, actor)

    @app.get("/comparer", response_class=HTMLResponse)
    def acc(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Comparison accuracy", render_comparer(conn, actor), conn, actor)


def _uuid(x):
    try:
        return uuid.UUID(x)
    except ValueError:
        raise HTTPException(404, "not found") from None


CLS = {"observed": "ok", "calculated": "ok", "confirmed_result": "ok", "qualitative": "idle", "hypothesis": "warn", "prediction": "warn"}


def _table(head, rows, empty=None, row_cls=None):
    """Rows here hold HTML this module has already escaped."""
    from ..ui import components as U
    return U.table(head, [[U.raw(str(c)) for c in r] for r in rows], row_cls=row_cls,
                   empty_state=U.empty(*empty, compact=True) if empty else None)


def _when(x):
    return e(clock.at(x)) if x else "—"


def render_dashboard(conn, actor):
    from ..ui import components as U
    opps = intel.listing(conn, actor)
    rk = intel.ranking(conn, actor)
    rows, cls = [], []
    for o in opps:
        ev = intel.latest_evaluation(conn, o["id"])
        verdict = ev["summary"]["verdict"] if ev else "not evaluated"
        rows.append([f'<a href="/opportunities/{o["id"]}"><b>{e(o["name"])}</b></a><div class=meta>{e(o["target_audience"])}</div>', e(o["kind"]),
                     U.status(o["status"]) + (' <div class=meta>hypothesis: not enough verified evidence</div>' if o["status"] == "hypothesis" else ""),
                     f'<span class=num>{o["evidence_n"]}</span>', U.badge(verdict, U.tone_of(verdict.replace(" ", "_")) if ev else "idle")])
        cls.append("")
    rank = [[f'<span class=num>{r["rank"]}</span>', f'<b>{e(r["name"])}</b>', f'<span class=num>{r["rank_range"][0]}–{r["rank_range"][1]}</span>',
             e(r["chance_above_next"]) + (" " + U.badge("too close to call", "warn") if r["too_close"] else ""), f'<span class=num>{r["comparisons"]}</span>']
            for r in rk["order"]]
    hyp = sum(1 for o in opps if o["status"] == "hypothesis")
    stats = U.grid(U.stat("Opportunities", len(opps), ic="radar"), U.stat("Still hypotheses", hyp, ic="circle-dashed", tone="warn" if hyp else None,
                                                                          sub="need two verified items from two sources"),
                   U.stat("Compared by people", sum(1 for r in rk["order"] if r["comparisons"]), ic="scale"), cols=3)
    new = U.button("New opportunity", ic="plus", kind="primary", act="/api/v1/opportunity/opportunity.create", done="Opportunity added",
                   form={"title": "New opportunity", "body": "It starts as a hypothesis until verified evidence supports it.", "fields": [
                       {"name": "name", "label": "Name", "min": 2}, {"name": "kind", "label": "Kind", "type": "select",
                                                                    "options": [[k, k.replace("_", " ").capitalize()] for k in (
                                                                        "niche", "new_channel", "existing_channel", "emerging_topic", "audience_need", "format",
                                                                        "production_advantage", "performance_gap")]},
                       {"name": "description", "label": "Description", "type": "textarea", "min": 3},
                       {"name": "target_audience", "label": "Audience", "min": 2},
                       {"name": "direction", "label": "Proposed niche or content direction", "min": 3}]})
    return (U.header("Opportunities", lede="Every opportunity starts as a hypothesis. It is labelled evidence-backed only with two verified"
                                           " supporting items from two sources. Evaluations show components, never one score.", actions=new)
            + stats + '<div class="section"></div>'
            + U.card(_table(["Opportunity", "Kind", "Status", "Evidence", "Latest evaluation"], rows,
                            ("No opportunities yet", "Add one, or let research propose one; each starts as a hypothesis.")), title="All opportunities",
                     ic="radar", flush=True)
            + '<div class="section">' + U.card(_table(["Rank", "Opportunity", "Plausible rank", "Chance above the next", "Comparisons"], rank,
                                                      ("No comparisons yet", "Ranking comes only from people comparing two opportunities.")),
                                               title="Ranking from people's comparisons", ic="scale", flush=True, sub=rk["note"]) + "</div>")


def render_opportunity(conn, actor, oid):
    from ..ui import components as U
    o = intel.get(conn, oid, actor)
    ev = intel.evidence(conn, oid)
    evl = intel.latest_evaluation(conn, oid)
    erows = [[U.badge(x["classification"], CLS.get(x["classification"], "idle")), e(x["type"]).replace("_", " "), e(x["component"]),
              e(x["stance"]), f'<div style="min-width:220px">{e(x["statement"])}</div>', e(x["source"]) + (f'<div class=meta>{e(x["source_ref"])}</div>' if x["source_ref"] else ""),
              f'<span class=num>{clock.day(x["observed_at"])}</span>', U.status(x["verification"]), e(x["confidence"]),
              e(x["retention"]) + (f' until {clock.day(x["expires_at"])}' if x["expires_at"] else ""),
              f'<details><summary class=meta style="cursor:pointer">show</summary><pre>{e(json.dumps(x["provenance"])[:600])}</pre></details>'] for x in ev]
    comp = ""
    if evl:
        comp_rows = [[f'<b>{e(c["component"])}</b>', e(c["question"]), U.badge(c["assessment"], U.tone_of(c["assessment"])), e(c["confidence"]),
                      e(", ".join(c["evidence_kinds"])),
                      "<br>".join(f'{e(i["classification"])}: {e(i["statement"])[:90]} — {e(i["source"])}' for i in c["evidence"]) +
                      "<br>".join(f'calculated: {e(x["fact"])}' for x in c["calculated"]) +
                      "<br>".join(f'lesson ({e(x["kind"])}): {e(x["statement"])[:90]}' for x in c["lessons"]),
                      e("; ".join(c["missing"])) or "—"] for c in evl["components"]]
        comp = U.card(U.callout(evl["summary"]["verdict"], f'{evl["summary"]["why"]}. {evl["summary"]["note"]}', tone="info", ic="list-checks")
                      + _table(["Component", "Question", "Assessment", "Confidence", "Evidence kinds", "Evidence and calculations", "Missing"], comp_rows),
                      title="Evaluation", ic="list-checks", sub=clock.at(evl["created_at"]))
    dec = _table(["When", "Rule set", "Recommendation", "Why", "Person"],
                 [[_when(d["created_at"]), e(f'{d["rule_set"]}@{d["version"]}'), f'<b>{e(d["recommendation"])}</b>',
                   e(d["explanation"]) + "<div class=meta>" + "<br>".join(f'{e(r["rule"])}: {e(r["result"])} — {e(r["why"])}' for r in d["results"]) + "</div>",
                   e(d["person_decision"] or "not decided")] for d in rules.decisions(conn, oid)], ("No recommendations yet", "Check the launch and stop rules to get one."))
    tr = _table(["Experiment", "Status", "Outcome"], [[f'<a href="/experiments/{t["id"]}">{e(t["name"])}</a>', U.status(t["status"]), e(t["outcome"] or "—")]
                                                      for t in conn.execute("select id, name, status, outcome from trial where opportunity_id = %s", (oid,))],
                ("No experiments", "Experiments that test this opportunity appear here."))
    rev = _table(["Amount", "Period", "Scope", "Classification", "Source", "Evidence date"],
                 [[f'<span class=num>{float(r["amount_micros"]) / 1e6:,.2f} {e(r["currency"])}</span>', e(f'{r["period_start"]}–{r["period_end"]}'), e(r["scope"]),
                   U.badge(r["classification"], "ok" if r["classification"] == "actual" else "warn"), e(r["source"]) + " " + e(r["source_ref"] or r["basis"]),
                   e(r["evidence_date"])]
                  for r in conn.execute("select * from revenue_figure where subject_type = 'opportunity' and subject_id = %s", (oid,))],
                 ("No revenue figures", "Only cited figures are recorded here; CreatorOS never estimates revenue on its own."))
    actions = (U.button("Evaluate", ic="list-checks", act="/api/v1/opportunity/opportunity.evaluate", body={"opportunity_id": str(o["id"])}, done="Evaluated")
               + U.button("Check launch and stop rules", ic="scale", act="/api/v1/opportunity/rules.evaluate",
                          body={"subject_type": "opportunity", "subject_id": str(o["id"])}, done="Rules checked"))
    about = U.kv([("Kind", o["kind"]), ("Audience", o["target_audience"]), ("Direction", o["direction"]),
                  ("Assumptions", "; ".join(o["assumptions"]) or "none stated"), ("Risks", "; ".join(o["risks"]) or "none stated"),
                  ("Pipelines", ", ".join(o["pipelines"]) or "none"), ("Next validation step", o["next_validation"] or "not set"),
                  ("Origin", U.raw(f'<code>{e(json.dumps(o["origin"]))}</code>'))])
    return (U.header(o["name"], eyebrow="Opportunity", lede=o["description"], badges=" " + U.status(o["status"]), actions=actions)
            + f'<div class="stack">{U.card(about, title="About", ic="info")}'
            + U.card(_table(["Class", "Type", "Component", "Stance", "Statement", "Source", "Seen", "Verification", "Confidence", "Retention", "Provenance"],
                            erows, ("No evidence yet", "Add evidence with its source; unverified items keep this a hypothesis.")), title="Evidence", ic="file-text", flush=True)
            + comp
            + U.card(dec, title="Rule recommendations", ic="scale", flush=True, sub="A recommendation is not an authorisation. Nothing is created or spent by accepting one.")
            + U.grid(U.card(tr, title="Experiments", ic="flask-conical", flush=True), U.card(rev, title="Revenue figures", ic="wallet", flush=True), cols=2)
            + "</div>")


def render_compare(conn, actor, a, b):
    from ..ui import components as U
    x = intel.explain(conn, a, b, actor)
    oa, ob = intel.get(conn, a, actor), intel.get(conn, b, actor)
    rows = [[e(r["component"]), e(" / ".join(r["x"])), e(" / ".join(r["y"]))] for r in x["component_differences"]]
    direct = [[e(d["winner"]), e(d["reasoning"]), e(d["confidence"])] for d in x["direct"]]
    return (U.header(f'{oa["name"]} (x) vs {ob["name"]} (y)', eyebrow="Compare opportunities", lede=x["note"])
            + U.card(_table(["Winner", "Reasoning", "Confidence"], direct, ("No direct comparisons", "No person has compared these two yet.")),
                     title="People's comparisons", ic="scale", flush=True)
            + '<div class="section">' + U.card(_table(["Component", "x: assessment / confidence", "y: assessment / confidence"], rows),
                                               title="Where their evaluations differ", ic="split", flush=True) + "</div>")


def render_proposals(conn, actor):
    from ..ui import components as U
    rows = [[f'<a href="/proposals/{p["id"]}"><b>{e(p["concept"][:80])}</b></a>', e(p["opportunity"]), U.status(p["status"]),
             " ".join(U.badge(x, "idle") for x in p["pipelines"]) or "—"] for p in proposals.listing(conn, actor)]
    return (U.header("Channel proposals", lede="Planning artefacts only: no proposal creates, connects or launches a channel.",
                     badges=" " + U.badge("planning only", "info", ic="info"))
            + U.card(_table(["Proposal", "Opportunity", "Status", "Pipelines"], rows,
                            ("No proposals", "A proposal is written from an evidence-backed opportunity.")), flush=True))


def render_proposal(conn, actor, pid):
    from ..ui import components as U
    p = proposals.get(conn, pid, actor)
    ev = {str(x["id"]): x for x in intel.evidence(conn, p["opportunity_id"])}

    def li(xs):
        return ("<ul class=\"prose\">" + "".join(f"<li>{e(x)}</li>" for x in xs) + "</ul>") if xs else '<p class="muted small">None stated.</p>'
    c = lambda t, b, ic=None: U.card(U.raw(b), title=t, ic=ic)  # noqa: E731
    return (U.header(p["concept"], eyebrow="Channel proposal", lede=p["positioning"], badges=" " + U.status(p["status"]) + " " + U.badge("planning only", "info"))
            + U.grid(c("Demand evidence", li([f'{ev[i]["classification"]}, {ev[i]["verification"]}: {ev[i]["statement"]} ({ev[i]["source"]})'
                                              for i in p["demand_evidence"] if i in ev]), "file-text"),
                     c("Differentiation", f'<p>{e(p["differentiation"])}</p><p class="meta">Audience: {e(p["target_audience"])}</p>', "target"), cols=2)
            + U.grid(c("Formats and pipelines", li(p["formats"]) + f'<p class="meta">{e(", ".join(p["pipelines"]))}</p>', "workflow"),
                     c("Example videos", li(p["example_concepts"]), "film"),
                     c("Workload (estimate)", f'<pre>{e(json.dumps(p["workload"], indent=1))}</pre>', "clock"), cols=3, cls="section")
            + U.grid(c("Risks", li(p["risks"]), "triangle-alert"), c("Uncertainties", li(p["uncertainties"]), "circle-dashed"), cols=2, cls="section")
            + U.grid(c("Launch conditions", li(p["launch_conditions"]), "list-checks"), c("Reasons not to launch", li(p["reasons_not_to_launch"]), "octagon"),
                     cols=2, cls="section")
            + '<div class="section">' + U.card(_table(["When", "What", "Who"], [[_when(h["created_at"]), e(h["kind"]), f'<span class="meta num">{e(h["author_ref"])[:12]}</span>']
                                                                               for h in proposals.history(conn, pid)]), title="History", ic="history", flush=True) + "</div>")


def render_rules(conn, actor):
    from ..ui import components as U
    sets = conn.execute("select * from rule_set order by name, version desc").fetchall()
    cards = [U.card(_table(["Rule", "Kind", "Settings", "Why it exists"],
                           [[f'<code>{e(r["id"])}</code>', e(r["kind"]), f'<code>{e(json.dumps({k: v for k, v in r.items() if k not in ("id", "kind", "why")}))}</code>',
                             e(r["why"])] for r in st["rules"]]), title=f'{st["name"]} v{st["version"]}', ic="scale", flush=True,
                    sub=f'review every {st["review_days"]} days') for st in sets]
    ds = conn.execute("select d.*, s.name, s.version from rule_decision d join rule_set s on s.id = d.rule_set_id order by"
                      " d.created_at desc limit 50").fetchall()
    recent = U.card(_table(["When", "Subject", "Recommendation", "Explanation", "Person"],
                           [[_when(d["created_at"]), e(f'{d["subject_type"]} {str(d["subject_id"])[:8]}'), f'<b>{e(d["recommendation"])}</b>',
                             e(d["explanation"]), e(d["person_decision"] or "not decided")] for d in ds],
                           ("No recommendations yet", "Rules are checked against an opportunity or channel on request.")),
                    title="Recent recommendations", ic="history", flush=True)
    return (U.header("Launch and stop rules", lede="Every rule states why it exists. A recommendation is never an authorisation to launch or spend.")
            + '<div class="stack">' + "".join(cards) + recent + "</div>")


def _names(conn):
    return {r["id"]: r["name"] for r in conn.execute("select id, name from channel")}


def _lesson_list(conn, xs, names) -> str:
    from ..ui import components as U, results_block as R
    if not xs:
        return U.card(U.empty("No lessons yet", "A lesson comes from a finished test and counts only once you have approved it.", ic="lightbulb", compact=True))
    return "".join(R.lesson(conn, x, channel_names=names) for x in xs)


def render_learning(conn, actor, channel) -> str:
    """One channel: what was predicted, what is being tested, and what it taught. Lessons for every channel are named as such."""
    from ..ui import components as U, results_block as R
    names = _names(conn)
    ls = [x for x in lessons.library(conn, actor) if x["channel_id"] in (channel, None)]
    note = R.files_note(conn, names[channel])          # first: it reads new predictions in
    return (U.header("Experiments and lessons", lede="What each video was expected to do, what happened, and what that taught. One good or bad video never becomes a rule.")
            + R.suggestions(conn, channel) + R.matching(conn, channel)
            + U.section("Said before, happened after", R.predictions(conn, channel) + note, sub="Each is locked before the video goes out. Only a locked one is scored.")
            + U.section("Experiments", render_trials(conn, actor, channel), sub="A test fixes its videos and its pass mark first. A few videos can give a lead, never a proof.")
            + U.section("Lessons", _lesson_list(conn, ls, names), sub="A lesson past its check date is no longer used."))


def render_trials(conn, actor, channel=None):
    from ..ui import components as U
    ts = [t for t in trials.listing(conn, actor) if channel is None or t["channel_id"] == channel]
    rows = [[f'<a href="/experiments/{t["id"]}"><b>{e(t["name"])}</b></a>', U.status(t["status"]), e(t["predicted_outcome"] or "—"),
             U.status(t["outcome"]) if t["outcome"] else "—", e(t["confidence"]), f'<code>{e(t["rule_key"])}</code>' if t["rule_key"] else "—"] for t in ts]
    body = U.card(_table(["Experiment", "Status", "Predicted", "Outcome", "Confidence", "Rule tested"], rows,
                         ("No experiments yet", "An experiment changes one thing and says in advance what would count as success.")), flush=True)
    if channel is not None:
        return body
    from ..ui import results_block as R
    return U.header("Experiments", lede="Results come from YouTube's own figures; too little data is called inconclusive. Running one changes nothing on YouTube.") + R.suggestions(conn, None, _names(conn)) + body


def render_trial(conn, actor, tid):
    from ..ui import components as U
    t = trials.get(conn, tid, actor)
    rc = trials.rule_confidence(conn, t["rule_key"]) if t["rule_key"] else None
    ev = conn.execute("select * from rule_confidence_event where source_id = %s", (tid,)).fetchall()
    tid_s = str(t["id"])
    acts = {"proposed": [("Submit for approval", "trial.submit", "primary")], "awaiting_approval": [("Approve", "trial.approve", "primary")],
            "approved": [("Start", "trial.start", "primary")]}.get(t["status"], [])
    groups = (t["packaging"] or {}).get("groups")
    actions = "".join(U.button(lbl, kind=k, act=f"/api/v1/opportunity/{a}", body={"trial_id": tid_s}, done="Done",
                               form={"title": lbl, "fields": [{"name": "note", "label": "Note", "required": False}]} if a != "trial.start" else None)
                      for lbl, a, k in acts)
    if groups and t["status"] == "running":
        actions += U.button("Work out the result", kind="primary", act="/api/v1/opportunity/trial.settle", body={"trial_id": tid_s}, done="Worked out")
    if t["status"] not in ("completed", "inconclusive", "failed", "cancelled"):
        actions += U.button("Cancel", kind="danger-ghost", act="/api/v1/opportunity/trial.cancel", body={"trial_id": tid_s}, done="Cancelled",
                            form={"title": "Cancel this experiment?", "danger": True, "fields": [{"name": "note", "label": "Why", "min": 3}]})
    pred_actual = U.grid(U.stat("Predicted", t["predicted_outcome"] or "—", sub=t["prediction_basis"], ic="target"),
                         U.stat("Actual", t["outcome"] or "not yet", sub=f'confidence {t["confidence"] or "not stated"}', ic="chart-line",
                                tone=U.tone_of(t["outcome"]) if t["outcome"] else None), cols=2)
    plan = U.kv([("Hypothesis", t["hypothesis"]), ("Reason", t["reason"]), ("Changing", t["changing"]), ("Stays the same", "; ".join(t["held_constant"])),
                 *([("Counts as ahead", f'{t["success"]["value"]} or more pairs. {t["success"]["basis"]}'), ("Idea is dropped", f'{t["failure"]["value"]} pairs or fewer')] if groups else
                   [("Success", U.raw(f'<code>{e(json.dumps(t["success"]))}</code>')), ("Failure", U.raw(f'<code>{e(json.dumps(t["failure"]))}</code>'))]),
                 ("Sample", f'{t["min_observations"]} observations over {t["observation_days"]} days'),
                 ("Start / end", f'{t["start_condition"]} / {t["end_condition"]}'), *([] if groups else [("Actual figures", U.raw(f'<code>{e(json.dumps(t["actual"]))}</code>'))]),
                 ("Interpretation", t["interpretation"] or "—"),
                 ("Links", U.raw(", ".join(x for x in (
                     f'<a href="/opportunities/{t["opportunity_id"]}">opportunity</a>' if t["opportunity_id"] else "",
                     f'idea <code>{e(str(t["idea_id"])[:8])}</code>' if t["idea_id"] else "",
                     f'A/B test <code>{e(str(t["ab_experiment_id"])[:8])}</code>' if t["ab_experiment_id"] else "",
                     f'pipeline <code>{e(t["pipeline"])}</code>' if t["pipeline"] else "",
                     f'{len(t["informed_by"] or [])} lesson(s)' if t["informed_by"] else "",
                     f'{len(t["prediction_ids"] or [])} prediction(s)' if t["prediction_ids"] else "") if x) or "none"))])
    rule = (U.card(U.callout(rc["label"], rc["why"], tone="info") + _table(["Effect", "Before", "After", "Reason"],
                   [[e(x["effect"]), e(x["before"]["label"]), e(x["after"]["label"]), e(x["reason"])] for x in ev]),
                   title=f'Rule {t["rule_key"]}', ic="scale") if rc else "")
    hist = U.card(_table(["When", "From", "To", "Note", "Who"], [[_when(h["created_at"]), e(h["from_status"]), e(h["to_status"]), e(h["note"]),
                                                                  f'<span class="meta num">{e(h["author_ref"])[:12]}</span>'] for h in trials.history(conn, tid)]),
                  title="History", ic="history", flush=True)
    side = ""
    if groups:                                       # the two groups as they stand now, or as they stood when the result was worked out
        g = t["actual"] if t["actual"] else learning.pairs(conn, t["channel_id"], groups)
        titles = learning.titles_of(conn, t["channel_id"], [*groups["first"], *groups["second"]])
        side = U.card(_table(["Video", "Group", learning.said_measure(groups).capitalize()],
                             [[e(titles.get(x["slug"]) or x["video"]), e(groups[f'{x["group"]}_name']), e(x["said"] or f'Waiting: {x["why"]}')] for x in g["values"]]), title="The videos, side by side", ic="split", flush=True,
                      sub=f'{groups["first_name"]} is ahead in {g["ahead"]} of the {g["pairs"]} pairs that can be compared ({g["of"]} in all)')
    return (U.header(t["name"], eyebrow="Experiment", badges=" " + U.status(t["status"]), actions=actions)
            + pred_actual + f'<div class="stack section">{U.card(plan, title="Design", ic="flask-conical")}{side}{rule}{hist}</div>')


def render_lessons(conn, actor):
    from ..ui import components as U
    names, xs = _names(conn), lessons.library(conn, actor)
    return (U.header("Lessons", lede="Confirmed needs two or more agreeing tests; one for every channel needs three tests on two channels. One video never becomes a rule.")
            + _lesson_list(conn, xs, names))


def render_comparer(conn, actor):
    from ..ui import components as U
    r = comparer.report(conn, actor=actor, save=False)
    stats = [U.stat(k.replace("_", " ").capitalize(), f'{v["correct"]} of {v["scored"]}', sub=f'accuracy {v["accuracy"] if v["accuracy"] is not None else "not measurable yet"} · {v["inconclusive"]} inconclusive · {v["verdict"]}',
                    ic="target", tone="warn" if v["verdict"] == "insufficient evidence" else None) for k, v in r["by_judge"].items()]
    return (U.header("Comparison accuracy", lede=f'{r["note"]}. Fewer than {r["min_resolved"]} scored comparisons is insufficient evidence.')
            + (U.grid(*stats, cols=min(4, max(1, len(stats)))) if stats else U.empty("Nothing scored yet", "Comparisons are scored once real results exist.", ic="target"))
            + '<div class="stack section">'
            + U.card(_table(["Confidence", "Stated", "Observed", "Scored", "Finding"], [[e(c["band"]), e(c["stated"]), e(c["observed"]), c["scored"], e(c["finding"])]
                                                                                       for c in r["calibration"]]), title="Calibration", ic="gauge", flush=True)
            + U.card(_table(["Factor", "Action", "Weight", "Why"], [[e(x["factor"]), e(x["action"]), e(x["weight"]), e(x["why"])] for x in r["recommendations"]],
                            ("No factor changes suggested", "")), title="Assistant factors", ic="cpu", flush=True)
            + U.card(_table(["Pair", "Judge", "Predicted", "Actual", "Correct", "Confidence", "Note"],
                            [[e(" vs ".join(map(str, x["pair"]))), e(x["judge"]), e(x["predicted"]), e(x["actual"]), e(x["correct"]), e(x["confidence"]), e(x["note"])]
                             for x in r["rows"]], ("No comparisons scored", "")), title="Comparisons", ic="scale", flush=True)
            + "</div>")
