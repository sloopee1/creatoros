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

from .. import policy
from . import comparer, intel, lessons, proposals, rules, trials
from .common import OpportunityError


def _j(x):
    return json.loads(json.dumps(x, default=str))


def e(x):
    return html.escape(str(x if x is not None else ""))


def _date(v):
    return dt.datetime.fromisoformat(v) if isinstance(v, str) else v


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
    "lesson.propose": lambda c, a, b: {"id": lessons.propose(c, actor=a, **b)},
    "lesson.submit": lambda c, a, b: lessons.submit(c, b["lesson_id"], actor=a),
    "lesson.review": lambda c, a, b: lessons.review(c, b["lesson_id"], actor=a, note=b.get("note", "")),
    "lesson.decide": lambda c, a, b: lessons.decide(c, b["lesson_id"], b["decision"], actor=a, note=b.get("note", "")),
    "lesson.adopt": lambda c, a, b: lessons.adopt(c, b["lesson_id"], actor=a),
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

    def page(title, body):
        from ..production.web import PAGE
        nav = ('<p class=muted><a href="/opportunities">Opportunities</a> · <a href="/proposals">Channel proposals</a> · '
               '<a href="/rules">Launch and stop rules</a> · <a href="/experiments">Experiments</a> · '
               '<a href="/lessons">Lessons</a> · <a href="/comparer">Comparer accuracy</a></p>')
        js = """<script>async function act(a,b){const r=await fetch('/api/v1/opportunity/'+a,{method:'POST',headers:{
'X-Requested-With':'CreatorOS','Content-Type':'application/json'},body:JSON.stringify(b||{})});const j=await r.json();
if(!r.ok){alert(j.detail||r.status);throw j}return j}</script>"""
        return HTMLResponse(PAGE.format(title=title, body=nav + body + js))

    def guard(fn):
        try:
            return fn()
        except OpportunityError:
            raise HTTPException(404, "not found") from None

    @app.get("/opportunities", response_class=HTMLResponse)
    def dash(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Opportunities", render_dashboard(conn, actor))

    @app.get("/opportunities/compare", response_class=HTMLResponse)
    def cmp(a: str, b: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Compare opportunities", guard(lambda: render_compare(conn, actor, _uuid(a), _uuid(b))))

    @app.get("/opportunities/{oid}", response_class=HTMLResponse)
    def detail(oid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Opportunity", guard(lambda: render_opportunity(conn, actor, _uuid(oid))))

    @app.get("/proposals", response_class=HTMLResponse)
    def props(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Channel proposals", render_proposals(conn, actor))

    @app.get("/proposals/{pid}", response_class=HTMLResponse)
    def prop(pid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Channel proposal", guard(lambda: render_proposal(conn, actor, _uuid(pid))))

    @app.get("/rules", response_class=HTMLResponse)
    def rls(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Launch and stop rules", render_rules(conn, actor))

    @app.get("/experiments", response_class=HTMLResponse)
    def exps(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Experiments", render_trials(conn, actor))

    @app.get("/experiments/{tid}", response_class=HTMLResponse)
    def exp(tid: str, p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Experiment", guard(lambda: render_trial(conn, actor, _uuid(tid))))

    @app.get("/lessons", response_class=HTMLResponse)
    def les(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Lessons", render_lessons(conn, actor))

    @app.get("/comparer", response_class=HTMLResponse)
    def acc(p=Depends(person, scope="function")):
        conn, actor = who(p)
        return page("Comparer accuracy", render_comparer(conn, actor))


def _uuid(x):
    try:
        return uuid.UUID(x)
    except ValueError:
        raise HTTPException(404, "not found") from None


CLS = {"observed": "#286", "calculated": "#286", "confirmed_result": "#286", "qualitative": "#777", "hypothesis": "#a40",
       "prediction": "#a40"}


def _table(head, rows):
    return "<table><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr>" + "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"


def render_dashboard(conn, actor):
    opps = intel.listing(conn, actor)
    rk = intel.ranking(conn, actor)
    rows = []
    for o in opps:
        ev = intel.latest_evaluation(conn, o["id"])
        verdict = ev["summary"]["verdict"] if ev else "not evaluated"
        rows.append([f'<a href="/opportunities/{o["id"]}">{e(o["name"])}</a>', e(o["kind"]),
                     f'<b>{e(o["status"])}</b>' + (' <span class=fail>(hypothesis: not enough verified evidence)</span>'
                                                  if o["status"] == "hypothesis" else ""),
                     o["evidence_n"], e(verdict), e(o["target_audience"])])
    rank = [[r["rank"], e(r["name"]), f'{r["rank_range"][0]}–{r["rank_range"][1]}',
             e(r["chance_above_next"]) + (" <b>too close to call</b>" if r["too_close"] else ""), r["comparisons"]]
            for r in rk["order"]]
    return ("<h1>Opportunities</h1><p class=muted>Every opportunity starts as a hypothesis. It is labelled evidence-backed only"
            " with two verified supporting items from two sources. Evaluations show components, never one score.</p>" +
            _table(["Opportunity", "Kind", "Status", "Evidence", "Latest evaluation", "Audience"], rows) +
            "<h2>Ranking from people's comparisons</h2><p class=muted>" + e(rk["note"]) + "</p>" +
            _table(["Rank", "Opportunity", "Plausible rank", "Chance above the next", "Comparisons"], rank))


def render_opportunity(conn, actor, oid):
    o = intel.get(conn, oid, actor)
    ev = intel.evidence(conn, oid)
    evl = intel.latest_evaluation(conn, oid)
    erows = [[f'<span style="color:{CLS[x["classification"]]}">{e(x["classification"])}</span>', e(x["type"]), e(x["component"]),
              e(x["stance"]), e(x["statement"]), e(x["source"]) + (f'<br><span class=muted>{e(x["source_ref"])}</span>'
                                                                    if x["source_ref"] else ""),
              e(f'{x["observed_at"]:%Y-%m-%d}'), e(x["verification"]), e(x["confidence"]),
              e(x["retention"]) + (f' until {x["expires_at"]:%Y-%m-%d}' if x["expires_at"] else ""),
              f'<span class=muted>{e(json.dumps(x["provenance"])[:160])}</span>'] for x in ev]
    comp = ""
    if evl:
        comp = (f'<h2>Evaluation ({e(evl["created_at"]):.16})</h2><p><b>{e(evl["summary"]["verdict"])}</b>: '
                f'{e(evl["summary"]["why"])}. <span class=muted>{e(evl["summary"]["note"])}</span></p>' +
                _table(["Component", "Question", "Assessment", "Confidence", "Evidence kinds", "Evidence and calculations",
                        "Missing"], [[e(c["component"]), e(c["question"]), f'<b>{e(c["assessment"])}</b>', e(c["confidence"]),
                                      e(", ".join(c["evidence_kinds"])),
                                      "<br>".join(f'{e(i["classification"])}: {e(i["statement"])[:90]} — {e(i["source"])}'
                                                  for i in c["evidence"]) +
                                      "<br>".join(f'calculated: {e(x["fact"])}' for x in c["calculated"]) +
                                      "<br>".join(f'lesson ({e(x["kind"])}): {e(x["statement"])[:90]}' for x in c["lessons"]),
                                      e("; ".join(c["missing"]))] for c in evl["components"]]))
    dec = _table(["When", "Rule set", "Recommendation", "Why", "Person"],
                 [[e(f'{d["created_at"]:%Y-%m-%d %H:%M}'), e(f'{d["rule_set"]}@{d["version"]}'), f'<b>{e(d["recommendation"])}</b>',
                   e(d["explanation"]) + "<br>" + "<br>".join(f'{e(r["rule"])}: {e(r["result"])} — {e(r["why"])}'
                                                             for r in d["results"]),
                   e(d["person_decision"] or "not decided")] for d in rules.decisions(conn, oid)])
    tr = _table(["Experiment", "Status", "Outcome"], [[f'<a href="/experiments/{t["id"]}">{e(t["name"])}</a>', e(t["status"]),
                                                       e(t["outcome"])] for t in conn.execute(
        "select id, name, status, outcome from trial where opportunity_id = %s", (oid,))])
    rev = _table(["Amount", "Period", "Scope", "Classification", "Source", "Evidence date"],
                 [[e(f'{r["amount_micros"] / 1e6:,.2f} {r["currency"]}'), e(f'{r["period_start"]}–{r["period_end"]}'), e(r["scope"]),
                   f'<b>{e(r["classification"])}</b>', e(r["source"]) + " " + e(r["source_ref"] or r["basis"]), e(r["evidence_date"])]
                  for r in conn.execute("select * from revenue_figure where subject_type = 'opportunity' and subject_id = %s", (oid,))])
    return (f'<h1>{e(o["name"])}</h1><p><b>{e(o["status"])}</b> · {e(o["kind"])} · audience: {e(o["target_audience"])} · '
            f'direction: {e(o["direction"])}</p><p>{e(o["description"])}</p>'
            f'<p>Assumptions: {e("; ".join(o["assumptions"]) or "none stated")}<br>Risks: {e("; ".join(o["risks"]) or "none stated")}'
            f'<br>Pipelines: {e(", ".join(o["pipelines"]) or "none")}<br>Next validation step: {e(o["next_validation"] or "not set")}'
            f'<br>Origin: {e(json.dumps(o["origin"]))}</p>'
            f'<p><button onclick="act(\'opportunity.evaluate\',{{opportunity_id:\'{o["id"]}\'}}).then(()=>location.reload())">Evaluate'
            f'</button> <button onclick="act(\'rules.evaluate\',{{subject_type:\'opportunity\',subject_id:\'{o["id"]}\'}}).then(()=>'
            f'location.reload())">Check launch and stop rules</button></p>'
            "<h2>Evidence</h2>" + _table(["Class", "Type", "Component", "Stance", "Statement", "Source", "Seen", "Verification",
                                          "Confidence", "Retention", "Provenance"], erows) + comp +
            "<h2>Rule recommendations</h2><p class=muted>A recommendation is not an authorisation. Nothing is created or spent"
            " by accepting one.</p>" + dec + "<h2>Experiments</h2>" + tr + "<h2>Revenue figures</h2>" + rev)


def render_compare(conn, actor, a, b):
    x = intel.explain(conn, a, b, actor)
    oa, ob = intel.get(conn, a, actor), intel.get(conn, b, actor)
    rows = [[e(r["component"]), e(" / ".join(r["x"])), e(" / ".join(r["y"]))] for r in x["component_differences"]]
    direct = [[e(d["winner"]), e(d["reasoning"]), e(d["confidence"])] for d in x["direct"]]
    return (f'<h1>{e(oa["name"])} (x) vs {e(ob["name"])} (y)</h1><p class=muted>{e(x["note"])}</p><h2>People\'s comparisons</h2>' +
            _table(["Winner", "Reasoning", "Confidence"], direct) + "<h2>Where their evaluations differ</h2>" +
            _table(["Component", "x: assessment / confidence", "y: assessment / confidence"], rows))


def render_proposals(conn, actor):
    return ("<h1>Channel proposals</h1><p class=muted>Planning artefacts only: no proposal creates, connects or launches a"
            " channel.</p>" + _table(["Proposal", "Opportunity", "Status", "Pipelines"],
                                     [[f'<a href="/proposals/{p["id"]}">{e(p["concept"][:80])}</a>', e(p["opportunity"]),
                                       e(p["status"]), e(", ".join(p["pipelines"]))] for p in proposals.listing(conn, actor)]))


def render_proposal(conn, actor, pid):
    p = proposals.get(conn, pid, actor)
    ev = {str(x["id"]): x for x in intel.evidence(conn, p["opportunity_id"])}
    li = lambda xs: "<ul>" + "".join(f"<li>{e(x)}</li>" for x in xs) + "</ul>"  # noqa: E731
    return (f'<h1>Proposal: {e(p["concept"])}</h1><p><b>{e(p["status"])}</b> · audience {e(p["target_audience"])}</p>'
            f'<p>{e(p["positioning"])}</p><h2>Demand evidence</h2>' +
            li([f'{ev[i]["classification"]}, {ev[i]["verification"]}: {ev[i]["statement"]} ({ev[i]["source"]})' for i in p["demand_evidence"] if i in ev]) +
            f'<h2>Differentiation</h2><p>{e(p["differentiation"])}</p><h2>Formats and pipelines</h2>' + li(p["formats"]) +
            f'<p>{e(", ".join(p["pipelines"]))}</p><h2>Example videos</h2>' + li(p["example_concepts"]) +
            f'<h2>Workload (estimate)</h2><p>{e(json.dumps(p["workload"]))}</p><h2>Risks</h2>' + li(p["risks"]) +
            "<h2>Uncertainties</h2>" + li(p["uncertainties"]) + "<h2>Launch conditions</h2>" + li(p["launch_conditions"]) +
            "<h2>Reasons not to launch</h2>" + li(p["reasons_not_to_launch"]) + "<h2>History</h2>" +
            _table(["When", "What", "Who"], [[e(f'{h["created_at"]:%Y-%m-%d %H:%M}'), e(h["kind"]), e(h["author_ref"])[:12]]
                                            for h in proposals.history(conn, pid)]))


def render_rules(conn, actor):
    sets = conn.execute("select * from rule_set order by name, version desc").fetchall()
    out = ["<h1>Launch and stop rules</h1><p class=muted>Every rule states why it exists. A recommendation is never an"
           " authorisation to launch or spend.</p>"]
    for s in sets:
        out.append(f'<h2>{e(s["name"])} v{s["version"]} <span class=muted>review every {s["review_days"]} days</span></h2>' +
                   _table(["Rule", "Kind", "Settings", "Why it exists"],
                          [[e(r["id"]), e(r["kind"]), e(json.dumps({k: v for k, v in r.items() if k not in ("id", "kind", "why")})),
                            e(r["why"])] for r in s["rules"]]))
    ds = conn.execute("select d.*, s.name, s.version from rule_decision d join rule_set s on s.id = d.rule_set_id order by"
                      " d.created_at desc limit 50").fetchall()
    out.append("<h2>Recent recommendations</h2>" + _table(["When", "Subject", "Recommendation", "Explanation", "Person"],
               [[e(f'{d["created_at"]:%Y-%m-%d %H:%M}'), e(f'{d["subject_type"]} {str(d["subject_id"])[:8]}'),
                 f'<b>{e(d["recommendation"])}</b>', e(d["explanation"]), e(d["person_decision"] or "not decided")] for d in ds]))
    return "".join(out)


def render_trials(conn, actor):
    return ("<h1>Experiments</h1><p class=muted>Results are computed from cited first-party figures or a linked YouTube"
            " test; too little data is inconclusive. Running an experiment changes nothing on YouTube.</p>" +
            _table(["Experiment", "Status", "Predicted", "Outcome", "Confidence", "Rule tested"],
                   [[f'<a href="/experiments/{t["id"]}">{e(t["name"])}</a>', e(t["status"]), e(t["predicted_outcome"]),
                     e(t["outcome"]), e(t["confidence"]), e(t["rule_key"])] for t in trials.listing(conn, actor)]))


def render_trial(conn, actor, tid):
    t = trials.get(conn, tid, actor)
    rc = trials.rule_confidence(conn, t["rule_key"]) if t["rule_key"] else None
    ev = conn.execute("select * from rule_confidence_event where source_id = %s", (tid,)).fetchall()
    return (f'<h1>{e(t["name"])}</h1><p><b>{e(t["status"])}</b> · outcome {e(t["outcome"] or "not yet")} · confidence'
            f' {e(t["confidence"])}</p>' + _table(["Field", "Value"], [
                ["Hypothesis", e(t["hypothesis"])], ["Reason", e(t["reason"])], ["Changing", e(t["changing"])],
                ["Held constant", e("; ".join(t["held_constant"]))], ["Success", e(json.dumps(t["success"]))],
                ["Failure", e(json.dumps(t["failure"]))], ["Sample", e(f'{t["min_observations"]} observations over'
                                                                       f' {t["observation_days"]} days')],
                ["Start / end", e(f'{t["start_condition"]} / {t["end_condition"]}')],
                ["Predicted", e(f'{t["predicted_outcome"]} — {t["prediction_basis"]}')],
                ["Actual", e(json.dumps(t["actual"]))], ["Interpretation", e(t["interpretation"])],
                ["Links", e(f'opportunity {t["opportunity_id"]}, idea {t["idea_id"]}, A/B {t["ab_experiment_id"]},'
                            f' pipeline {t["pipeline"]}, lessons {t["informed_by"]}, predictions {t["prediction_ids"]}')]]) +
            (f'<h2>Rule {e(t["rule_key"])}</h2><p>{e(rc["label"])}: {e(rc["why"])}</p>' +
             _table(["Effect", "Before", "After", "Reason"], [[e(x["effect"]), e(x["before"]["label"]), e(x["after"]["label"]),
                                                              e(x["reason"])] for x in ev]) if rc else "") +
            "<h2>History</h2>" + _table(["When", "From", "To", "Note", "Who"],
                                        [[e(f'{h["created_at"]:%Y-%m-%d %H:%M}'), e(h["from_status"]), e(h["to_status"]),
                                          e(h["note"]), e(h["author_ref"])[:12]] for h in trials.history(conn, tid)]))


def render_lessons(conn, actor):
    return ("<h1>Lessons</h1><p class=muted>Confirmed needs two or more agreeing trials; workspace-wide needs three trials on"
            " two channels. One video never becomes a rule.</p>" +
            _table(["Lesson", "Kind", "Scope", "Status", "Confidence", "Evidence", "Record when used"],
                   [[e(x["statement"]), e(x["kind"]), e(x["scope"]), f'<b>{e(x["status"])}</b>', e(x["confidence"]),
                     e(f'{len(x["trial_ids"])} trial(s), {len(x["legacy_lesson_ids"])} Phase 4 lesson(s)'),
                     e("helped {} / did not help {}".format(*lessons.lesson_record(conn, x["id"])))]
                    for x in lessons.library(conn, actor)]))


def render_comparer(conn, actor):
    r = comparer.report(conn, actor=actor, save=False)
    s = lambda d: f'{d["correct"]} of {d["scored"]} right ({d["accuracy"]}), {d["inconclusive"]} inconclusive, {d["verdict"]}'  # noqa: E731
    return ("<h1>Comparer accuracy</h1><p class=muted>" + e(r["note"]) + f'. Fewer than {r["min_resolved"]} scored'
            " comparisons is insufficient evidence.</p>" +
            _table(["Judge", "Result"], [[k, e(s(v))] for k, v in r["by_judge"].items()]) + "<h2>Calibration</h2>" +
            _table(["Confidence", "Stated", "Observed", "Scored", "Finding"],
                   [[e(c["band"]), e(c["stated"]), e(c["observed"]), c["scored"], e(c["finding"])] for c in r["calibration"]]) +
            "<h2>Assistant factors</h2>" + _table(["Factor", "Action", "Weight", "Why"],
                                                  [[e(x["factor"]), e(x["action"]), e(x["weight"]), e(x["why"])]
                                                   for x in r["recommendations"]]) +
            "<h2>Comparisons</h2>" + _table(["Pair", "Judge", "Predicted", "Actual", "Correct", "Confidence", "Note"],
                                            [[e(" vs ".join(map(str, x["pair"]))), e(x["judge"]), e(x["predicted"]), e(x["actual"]),
                                              e(x["correct"]), e(x["confidence"]), e(x["note"])] for x in r["rows"]]))
