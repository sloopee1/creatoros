"""Launch and stop rules: versioned, explained, auditable. A recommendation is never an authorisation.

A rule set is a list of rules, each with a kind, its settings and a written reason for existing (the owner
must give one). Evaluating an opportunity or a channel proposal against it records every rule's finding and
one recommendation: launch_candidate, continue, pause, stop or insufficient_evidence. A person may accept or
reject it. Accepting a launch candidate marks the opportunity 'recommended' (more planning time) and nothing
else: no channel is created, nothing is spent. Accepting a stop marks it 'stopped' and deletes nothing.
"""
from __future__ import annotations

import datetime as dt
import uuid

from psycopg.types.json import Jsonb

from .. import audit, clock, finance
from .common import OpportunityError, ask

KINDS = {
    "min_evidence": "verified supporting evidence from distinct sources",
    "min_experiments": "conclusive successful trials of the opportunity",
    "performance": "a first-party measurement against a threshold (only when the owner can justify one)",
    "feasibility": "every listed pipeline is saved and needs no paid provider the budget does not cover",
    "rights": "the rights component is not against, and no listed pipeline carries a high rights risk",
    "resources": "planned uploads fit the weekly capacity the owner set",
    "uncertainty": "no more than N evaluation components unknown or unproven",
    "stop_failed_trials": "stop when this many conclusive trials failed and none succeeded",
}
DEFAULT = [
    {"id": "evidence", "kind": "min_evidence", "min_items": 2, "min_sources": 2,
     "why": "One source can be wrong and one moment can be a spike; two independent sources is the smallest check."},
    {"id": "tested", "kind": "min_experiments", "min_successes": 1,
     "why": "A cheap trial costs less than a series; a planning recommendation should rest on one success at least."},
    {"id": "feasible", "kind": "feasibility",
     "why": "A direction CreatorOS cannot produce without spending money is not ready while the budget is US$0."},
    {"id": "rights", "kind": "rights",
     "why": "Rights problems found after production waste the work and risk the channel (Phase 5 rules)."},
    {"id": "capacity", "kind": "resources", "uploads_per_week": 1,
     "why": "Hamdan's approval time is the scarce resource; new work must fit the capacity he set in Phase 4."},
    {"id": "known_enough", "kind": "uncertainty", "max_unknown": 5,
     "why": "With more than five of eleven components unknown, any recommendation would be mostly guesswork."},
    {"id": "stop", "kind": "stop_failed_trials", "failures": 2,
     "why": "Two conclusive failures and no success is a pattern worth stopping on; one failure may be bad luck."},
]


def set_rules(conn, name, rules, *, actor, review_days=30) -> dict:
    ask(conn, "rules.set", actor)
    ids = set()
    for r in rules:
        if r.get("kind") not in KINDS:
            raise OpportunityError(f"rule kind must be one of {sorted(KINDS)}")
        if not r.get("id") or r["id"] in ids:
            raise OpportunityError("every rule needs a unique id")
        ids.add(r["id"])
        if len((r.get("why") or "").strip()) < 20:
            raise OpportunityError(f"rule '{r['id']}': write why it exists (a documented reason, not a bare number)")
        if r["kind"] == "performance" and not (r.get("metric") and r.get("op") in (">=", "<=") and "value" in r and r.get("source")):
            raise OpportunityError(f"rule '{r['id']}': a performance threshold needs metric, op, value and the first-party"
                                   " evidence that justifies it (source)")
    top = conn.execute("select coalesce(max(version), 0) as v from rule_set where name = %s", (name,)).fetchone()["v"]
    row = conn.execute("insert into rule_set (workspace_id, name, version, rules, review_days, author_kind, author_ref) values"
                       " (app_workspace(), %s, %s, %s, %s, %s, %s) returning *",
                       (name, top + 1, Jsonb(rules), review_days, *actor)).fetchone()
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="rules.set", subject=name,
                 detail={"version": top + 1, "rules": [r["id"] for r in rules]})
    return dict(row)


def current(conn, name):
    r = conn.execute("select * from rule_set where name = %s order by version desc limit 1", (name,)).fetchone()
    if r is None:
        raise OpportunityError(f"no rule set {name}")
    return r


def _subject(conn, subject_type, subject_id, actor):
    from . import intel, proposals
    if subject_type == "opportunity":
        return intel.get(conn, subject_id, actor), None
    p = proposals.get(conn, subject_id, actor)
    return intel.get(conn, p["opportunity_id"], actor), p


def evaluate(conn, subject_type, subject_id, *, actor, rule_set="launch_default") -> dict:
    from . import intel
    from ..planning import capacity
    rs = current(conn, rule_set)
    o, prop = _subject(conn, subject_type, subject_id, actor)
    ask(conn, "rules.evaluate", actor, channel_id=o["channel_id"])
    ev = intel.latest_evaluation(conn, o["id"])
    trials = conn.execute("select * from trial where opportunity_id = %s", (o["id"],)).fetchall()
    pipes = prop["pipelines"] if prop else o["pipelines"]
    results = []
    for r in rs["rules"]:
        k, res, why = r["kind"], "unknown", ""
        if k == "min_evidence":
            b = intel.backed(conn, o["id"])
            ok = b["verified_supporting"] >= r.get("min_items", 2) and b["distinct_sources"] >= r.get("min_sources", 2)
            res, why = ("pass" if ok else "fail"), b["why"]
        elif k == "min_experiments":
            succ = [t for t in trials if t["outcome"] == "success"]
            res = "pass" if len(succ) >= r.get("min_successes", 1) else "fail"
            why = f"{len(succ)} successful trial(s) of {len(trials)} registered; {r.get('min_successes', 1)} needed"
        elif k == "feasibility":
            facts = intel._pipeline_facts(conn, pipes)
            if not facts:
                res, why = "unknown", "no production pipeline is named yet"
            else:
                room = finance.headroom(conn, "USD")
                bad = [f["pipeline"] for f in facts if not f["exists"] or (f.get("paid") and room <= 0)]
                res = "fail" if bad else "pass"
                why = ("cannot be produced now: " + ", ".join(bad)) if bad else "every pipeline is saved and free to run"
        elif k == "rights":
            facts = intel._pipeline_facts(conn, pipes)
            comp = {c["component"]: c for c in ev["components"]}.get("rights") if ev else None
            high = [f["pipeline"] for f in facts if f.get("rights_risk") == "high"]
            if comp and comp["assessment"] == "against" or high:
                res, why = "fail", "rights evidence is against it" + (f"; high-risk pipelines: {high}" if high else "")
            elif comp is None:
                res, why = "unknown", "not evaluated yet"
            else:
                res, why = "pass", f"rights component {comp['assessment']}"
        elif k == "resources":
            need = (prop["workload"].get("uploads_per_week") if prop else None) or r.get("uploads_per_week", 1)
            st = capacity.settings(conn)
            per = float((st["per_video"] or {}).get("review_h") or 0)
            have = int(float(st["review_hours_per_week"]) // per) if per > 0 else None
            used = sum(capacity.target(conn, c["id"]) for c in conn.execute("select id from channel"))
            if have is None:
                res, why = "unknown", "no per-video review time is set (Phase 4 capacity settings)"
            else:
                res = "pass" if used + need <= have else "fail"
                why = (f"review capacity {have} videos/week ({st['review_hours_per_week']} h at {per} h a video; {st['basis']});"
                       f" already planned {used}/week; this needs {need}/week")
        elif k == "uncertainty":
            if ev is None:
                res, why = "unknown", "not evaluated yet"
            else:
                n = len(ev["summary"]["unknown"])
                res = "pass" if n <= r.get("max_unknown", 5) else "fail"
                why = f"{n} component(s) unknown or unproven; at most {r.get('max_unknown', 5)} allowed"
        elif k == "performance":
            ids = [e["provenance"].get("metric_value_ids") for e in intel.evidence(conn, o["id"])
                   if e["type"] == "first_party_analytics" and e["verification"] == "verified"]
            vals = [x["value"] for x in conn.execute("select value, metric from metric_value where id = any(%s::uuid[]) and"
                                                     " metric = %s", ([i for l in ids for i in (l or [])], r["metric"]))]
            if not vals:
                res, why = "unknown", f"no verified first-party {r['metric']} evidence"
            else:
                v = sum(vals) / len(vals)
                ok = v >= r["value"] if r["op"] == ">=" else v <= r["value"]
                res, why = ("pass" if ok else "fail"), f"mean {r['metric']} {round(v, 2)} {r['op']} {r['value']} ({r['source']})"
        elif k == "stop_failed_trials":
            fails = [t for t in trials if t["outcome"] == "failure"]
            succ = [t for t in trials if t["outcome"] == "success"]
            res = "trigger" if len(fails) >= r.get("failures", 2) and not succ else "pass"
            why = f"{len(fails)} failed and {len(succ)} successful conclusive trial(s)"
        results.append({"rule": r["id"], "kind": k, "result": res, "why": why, "rule_reason": r["why"]})
    by = {x["rule"]: x for x in results}
    fails = [x for x in results if x["result"] == "fail"]
    if any(x["result"] == "trigger" for x in results):
        rec = "stop"
    elif any(x["kind"] in ("feasibility", "rights") and x["result"] == "fail" for x in results):
        rec = "pause"
    elif any(x["kind"] in ("min_evidence", "uncertainty") and x["result"] in ("fail", "unknown") for x in results):
        rec = "insufficient_evidence"
    elif not fails and all(x["result"] == "pass" for x in results):
        rec = "launch_candidate"
    else:
        rec = "continue"
    expl = {"stop": "a stop rule triggered: " + "; ".join(x["why"] for x in results if x["result"] == "trigger"),
            "pause": "production or rights are blocked: " + "; ".join(x["why"] for x in fails if x["kind"] in ("feasibility", "rights")),
            "insufficient_evidence": "not enough is known: " + "; ".join(x["why"] for x in results if x["kind"] in
                                                                         ("min_evidence", "uncertainty") and x["result"] != "pass"),
            "launch_candidate": "every rule passed. This is a recommendation for more planning time, not an authorisation:"
                                " nothing is created or spent until a person decides",
            "continue": "keep validating: " + "; ".join(f"{x['rule']}: {x['why']}" for x in results if x["result"] != "pass")}[rec]
    review_by = clock.today() + dt.timedelta(days=rs["review_days"])
    did = conn.execute("insert into rule_decision (workspace_id, rule_set_id, subject_type, subject_id, results, recommendation,"
                       " explanation, review_by, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s,"
                       " %s, %s) returning id", (rs["id"], subject_type, subject_id, Jsonb(results), rec, expl, review_by,
                                                 *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="rules.evaluated", subject=str(subject_id),
                 detail={"rule_set": f"{rs['name']}@{rs['version']}", "recommendation": rec, "decision": str(did)})
    del by
    return {"id": did, "recommendation": rec, "explanation": expl, "results": results, "review_by": str(review_by),
            "rule_set": f"{rs['name']}@{rs['version']}"}


def decide(conn, decision_id, verdict, *, actor, note):
    """A person accepts or rejects a recommendation. Only planning status changes; nothing is created or deleted."""
    from . import intel
    d = conn.execute("select * from rule_decision where id = %s", (decision_id,)).fetchone()
    if d is None:
        raise OpportunityError("no such recommendation")
    o, prop = _subject(conn, d["subject_type"], d["subject_id"], actor)
    ask(conn, "rules.decide", actor, channel_id=o["channel_id"])
    if verdict not in ("accepted", "rejected") or len(note or "") < 5:
        raise OpportunityError("accept or reject, with a note")
    conn.execute("update rule_decision set person_decision = %s, decided_by = %s, decision_note = %s where id = %s",
                 (verdict, actor[1], note, decision_id))
    if verdict == "accepted":
        new = {"launch_candidate": "recommended", "stop": "stopped", "pause": "paused"}.get(d["recommendation"])
        if new and o["status"] != new:
            conn.execute("update opportunity set status = %s, updated_at = now() where id = %s", (new, o["id"]))
            intel._event(conn, o["id"], "status", {"status": o["status"]}, {"status": new}, actor,
                         f"accepted rule recommendation {decision_id}: {note}")
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"rules.recommendation_{verdict}",
                 subject=str(decision_id), detail={"recommendation": d["recommendation"], "note": note[:200]})


def seed_default(conn, *, actor):
    if conn.execute("select 1 from rule_set where name = 'launch_default'").fetchone():
        return current(conn, "launch_default")
    return set_rules(conn, "launch_default", DEFAULT, actor=actor)


def decisions(conn, subject_id) -> list[dict]:
    return [dict(r) for r in conn.execute("select d.*, s.name as rule_set, s.version from rule_decision d join rule_set s on"
                                          " s.id = d.rule_set_id where subject_id = %s order by d.created_at desc", (subject_id,))]


__all__ = ["uuid"]
