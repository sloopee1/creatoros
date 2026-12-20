"""Opportunities, their evidence, revenue figures, evaluations and pairwise comparisons.

Evidence rules (in code here and as database checks):
- Every item has a source, a timestamp (when it was seen or true), a classification and provenance.
- Classifications: observed, calculated (from permitted first-party data only), qualitative, hypothesis,
  prediction, confirmed_result (a completed, conclusive trial or an approved lesson).
- A hypothesis, judgement, prediction or estimate is never 'verified'. 'Verified' needs a source reference.
- A number needs a source; a hypothesis or judgement may not carry one.
- Competitor API figures may be shown (type competitor_current) and kept for 29 days at most, with the expiry
  of the figure they came from. Nothing calculated from them is kept. Written competitor observations hold
  no figures.
- An opportunity is a hypothesis until it has at least two verified supporting items (observed, calculated or
  confirmed results) from at least two different sources. Two is the smallest check against one source being
  wrong or one moment being a spike.

Evaluation looks at eleven components and reports, for each, the evidence, its source and classification, an
assessment, confidence and what is missing. There is no overall score: the summary says which components are
supported, contested, against or unknown, and whether there is enough evidence to say anything.
"""
from __future__ import annotations

import random
import re
import uuid

from psycopg.types.json import Jsonb

from .. import audit
from ..planning import compare as P4
from .common import OpportunityError, ask, can_see, visible_channels

TYPES = {   # type -> (default classification, verifiable)
    "observed_fact": ("observed", True), "first_party_analytics": ("observed", True), "public_info": ("observed", True),
    "research_finding": ("observed", True), "calculated": ("calculated", True), "competitor_observation": ("qualitative", True),
    "competitor_current": ("observed", True), "ai_hypothesis": ("hypothesis", False), "human_judgement": ("hypothesis", False),
    "prediction": ("prediction", False), "estimate": ("prediction", False), "experiment_result": ("confirmed_result", True),
    "lesson": ("confirmed_result", True),
}
STRONG = {"observed", "calculated", "confirmed_result"}
NUMBER = re.compile(r"\d")
COMPONENTS = [
    ("audience_interest", "Is there evidence that people want this?"),
    ("durability", "Is interest lasting rather than a spike?"),
    ("audience_needs", "Are there unanswered questions or unmet needs?"),
    ("competition", "How crowded is it, and how would we differ?"),
    ("channel_performance", "What do our own channels' results and lessons say?"),
    ("feasibility", "Can our pipelines make it?"),
    ("cost_time", "What would each video cost in money and time?"),
    ("repeatability", "Can it become a repeatable series?"),
    ("rights", "How hard are sourcing and rights?"),
    ("policy_risk", "What platform and policy risks are there?"),
    ("cheap_test", "Can it be tested cheaply first?"),
]
COMPONENT_KEYS = {k for k, _ in COMPONENTS}
KIND_OF = {"observed": "observed", "confirmed_result": "observed", "calculated": "calculated", "qualitative": "inferred",
           "hypothesis": "inferred", "prediction": "predicted"}


def _event(conn, oid, kind, before, after, actor, note=""):
    conn.execute("insert into opportunity_event (workspace_id, opportunity_id, kind, before, after, note, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)",
                 (oid, kind, Jsonb(before) if before is not None else None, Jsonb(after) if after is not None else None,
                  note, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"opportunity.{kind}", subject=str(oid),
                 detail={"after": after, "note": note[:200]} if after else {"note": note[:200]})


# -- opportunities -------------------------------------------------------------------------------------------

def create(conn, *, actor, kind, name, description, target_audience, direction, channel_id=None, assumptions=(),
           risks=(), pipelines=(), production_estimate=None, next_validation="", origin=None) -> uuid.UUID:
    ask(conn, "opportunity.create" if actor[0] == "person" else "opportunity.suggest", actor, channel_id=channel_id)
    if pipelines:
        known = {r["name"] for r in conn.execute("select distinct name from pipeline_definition where role = 'pipeline'"
                                                 " and name = any(%s)", (list(pipelines),))}
        missing = sorted(set(pipelines) - known)
        if missing:
            raise OpportunityError(f"no saved pipeline named {missing}")
    origin = dict(origin or {})
    origin.setdefault("created_by", f"{actor[0]}:{actor[1]}")
    oid = conn.execute(
        "insert into opportunity (workspace_id, channel_id, kind, name, description, target_audience, direction, assumptions,"
        " risks, pipelines, production_estimate, next_validation, origin, author_kind, author_ref) values (app_workspace(),"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (channel_id, kind, name, description, target_audience, direction, Jsonb(list(assumptions)), Jsonb(list(risks)),
         list(pipelines), Jsonb(production_estimate or {}), next_validation, Jsonb(origin), *actor)).fetchone()["id"]
    _event(conn, oid, "created", None, {"status": "hypothesis", "kind": kind, "origin": origin}, actor)
    return oid


def get(conn, oid, actor=None):
    o = conn.execute("select * from opportunity where id = %s", (oid,)).fetchone()
    if o is None or (actor is not None and not can_see(conn, actor, o["channel_id"])):
        raise OpportunityError("no such opportunity")
    return o


def listing(conn, actor) -> list[dict]:
    vis = visible_channels(conn, actor)
    rows = conn.execute("select o.*, (select count(*) from opportunity_evidence e where e.opportunity_id = o.id) as evidence_n"
                        " from opportunity o order by o.updated_at desc").fetchall()
    return [dict(r) for r in rows if r["channel_id"] is None or vis is None or r["channel_id"] in vis]


def set_status(conn, oid, status, *, actor, note=""):
    o = get(conn, oid, actor)
    if status in ("recommended",):
        raise OpportunityError("an opportunity becomes recommended only when a person accepts a launch-rule recommendation")
    if status == "evidence_backed" and not backed(conn, oid)["backed"]:
        raise OpportunityError("not enough verified evidence: " + backed(conn, oid)["why"])
    ask(conn, "opportunity.status", actor, channel_id=o["channel_id"])
    conn.execute("update opportunity set status = %s, updated_at = now() where id = %s", (status, oid))
    _event(conn, oid, "status", {"status": o["status"]}, {"status": status}, actor, note)


def backed(conn, oid) -> dict:
    ev = conn.execute("select source, classification from opportunity_evidence where opportunity_id = %s and"
                      " verification = 'verified' and stance = 'supports' and classification = any(%s)",
                      (oid, list(STRONG))).fetchall()
    sources = {e["source"].strip().lower() for e in ev}
    ok = len(ev) >= 2 and len(sources) >= 2
    return {"backed": ok, "verified_supporting": len(ev), "distinct_sources": len(sources),
            "why": "two or more verified supporting items from two or more sources" if ok else
                   f"{len(ev)} verified supporting item(s) from {len(sources)} source(s); at least 2 from 2 are needed"}


def _relabel(conn, oid, actor):
    o = conn.execute("select status from opportunity where id = %s", (oid,)).fetchone()
    b = backed(conn, oid)
    if o["status"] == "hypothesis" and b["backed"]:
        conn.execute("update opportunity set status = 'evidence_backed', updated_at = now() where id = %s", (oid,))
        _event(conn, oid, "status", {"status": "hypothesis"}, {"status": "evidence_backed"}, actor, b["why"])
    elif o["status"] == "evidence_backed" and not b["backed"]:
        conn.execute("update opportunity set status = 'hypothesis', updated_at = now() where id = %s", (oid,))
        _event(conn, oid, "status", {"status": "evidence_backed"}, {"status": "hypothesis"}, actor, b["why"])


# -- evidence ------------------------------------------------------------------------------------------------

def add_evidence(conn, oid, *, actor, type, statement, source, observed_at, source_ref="", component=None,
                 stance="supports", verification=None, confidence=None, provenance=None, classification=None) -> uuid.UUID:
    """Store one evidence item after every rule above. Raises OpportunityError with the reason."""
    o = get(conn, oid, actor)
    ask(conn, "opportunity.evidence" if actor[0] == "person" else "opportunity.suggest", actor, channel_id=o["channel_id"])
    if type not in TYPES:
        raise OpportunityError(f"evidence type must be one of {sorted(TYPES)}")
    if component is not None and component not in COMPONENT_KEYS:
        raise OpportunityError(f"component must be one of {sorted(COMPONENT_KEYS)}")
    if not source or not source.strip():
        raise OpportunityError("every evidence item needs a source")
    if observed_at is None:
        raise OpportunityError("every evidence item needs a timestamp: when it was seen or true")
    default_cls, verifiable = TYPES[type]
    cls = classification or default_cls
    if cls != default_cls and not (type == "lesson" and cls == "hypothesis"):
        raise OpportunityError(f"{type} evidence is classified as {default_cls}")
    prov = dict(provenance or {})
    prov.setdefault("recorded_by", f"{actor[0]}:{actor[1]}")
    retention, expires = "keep", None
    if prov.get("competitor_stat_id"):
        if type != "competitor_current" or prov.get("derived"):
            raise OpportunityError("competitor API figures may only be shown as current figures (kept 29 days at most);"
                                   " nothing derived from them is stored")
        s = conn.execute("select expires_at, fetched_at from competitor_stat where id = %s", (prov["competitor_stat_id"],)).fetchone()
        if s is None:
            raise OpportunityError("that competitor figure is no longer held (expired or never fetched)")
        retention, expires = "competitor_stat_29d", s["expires_at"]
        observed_at = s["fetched_at"]
    elif type == "competitor_current":
        raise OpportunityError("current competitor figures must cite the competitor_stat they were fetched as")
    if not verifiable:
        if verification not in (None, "not_verifiable"):
            raise OpportunityError(f"{type.replace('_', ' ')} is not a fact and cannot be recorded as {verification};"
                                   " it is saved as a hypothesis or prediction, not verified evidence")
        verification = "not_verifiable"
        if confidence is None:
            raise OpportunityError("a hypothesis, judgement, prediction or estimate must say how confident it is")
        if NUMBER.search(statement) and type in ("ai_hypothesis", "human_judgement"):
            raise OpportunityError("unsupported numerical claim: a number in a hypothesis needs a source; record it as an"
                                   " estimate or prediction with its basis, or as evidence with a source reference")
        if type in ("estimate", "prediction") and not prov.get("basis"):
            raise OpportunityError("an estimate or prediction must state its basis (provenance.basis)")
        if type == "ai_hypothesis" and not (prov.get("model") or prov.get("rules")):
            raise OpportunityError("a generated hypothesis must name the model and prompt, or the rules, that produced it")
    else:
        verification = verification or "unverified"
        if verification == "verified" and not source_ref:
            raise OpportunityError("verified evidence needs a source reference (a link, a file or a record id)")
        if NUMBER.search(statement) and not source_ref and type not in ("competitor_observation",):
            raise OpportunityError("unsupported numerical claim: give the source reference of the number")
    if type == "first_party_analytics":
        ids = prov.get("metric_value_ids") or []
        rows = conn.execute("select id, channel_id from metric_value where id = any(%s::uuid[])", (ids,)).fetchall() if ids else []
        if verification == "verified" and (not ids or len(rows) != len(ids)):
            raise OpportunityError("first-party analytics evidence must point at the stored YouTube figures it quotes")
        if any(not can_see(conn, actor, r["channel_id"]) for r in rows):
            raise OpportunityError("those figures belong to a channel you cannot reach")
    if type == "calculated":
        calc = prov.get("calculation") or {}
        if not calc.get("formula") or not calc.get("inputs"):
            raise OpportunityError("a calculated value must record its formula and the records it was calculated from")
        if prov.get("competitor_stat_id") or calc.get("competitor_stat_ids") or any(
                str(i).startswith("competitor") for i in calc.get("inputs", [])):
            raise OpportunityError("values calculated from other channels' YouTube statistics are not stored (YouTube"
                                   " API policy); calculate only from first-party data")
        mids = calc.get("metric_value_ids") or []
        if mids:
            rows = conn.execute("select id, channel_id from metric_value where id = any(%s::uuid[])", (mids,)).fetchall()
            if len(rows) != len(mids):
                raise OpportunityError("some records the calculation cites do not exist")
            if any(not can_see(conn, actor, r["channel_id"]) for r in rows):
                raise OpportunityError("the calculation uses a channel you cannot reach")
    if type == "experiment_result":
        t = conn.execute("select status, outcome from trial where id = %s", (prov.get("trial_id"),)).fetchone() \
            if prov.get("trial_id") else None
        if t is None or t["outcome"] not in ("success", "failure"):
            raise OpportunityError("an experiment result must cite a finished trial with a conclusive outcome")
        verification = "verified"
        source_ref = source_ref or f"trial:{prov['trial_id']}"
    if type == "lesson":
        lz = conn.execute("select status, kind from lesson_card where id = %s", (prov.get("lesson_id"),)).fetchone() \
            if prov.get("lesson_id") else None
        if lz is None or lz["status"] not in ("approved", "adopted"):
            raise OpportunityError("lesson evidence must cite an approved or adopted lesson")
        if lz["kind"] != "confirmed":
            cls, verification = "hypothesis", "not_verifiable"
            confidence = confidence or "low"
        else:
            verification = "verified"
        source_ref = source_ref or f"lesson:{prov['lesson_id']}"
    eid = conn.execute(
        "insert into opportunity_evidence (workspace_id, opportunity_id, type, classification, component, stance, statement,"
        " source, source_ref, observed_at, verification, confidence, retention, expires_at, provenance, author_kind,"
        " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (oid, type, cls, component, stance, statement, source.strip(), source_ref, observed_at, verification, confidence,
         retention, expires, Jsonb(prov), *actor)).fetchone()["id"]
    _event(conn, oid, "evidence", None, {"evidence": str(eid), "type": type, "classification": cls,
                                         "verification": verification}, actor)
    _relabel(conn, oid, actor)
    return eid


def evidence(conn, oid) -> list[dict]:
    return [dict(r) for r in conn.execute("select * from opportunity_evidence where opportunity_id = %s order by observed_at",
                                          (oid,))]


# -- revenue -------------------------------------------------------------------------------------------------

def record_revenue(conn, *, actor, subject_type, amount_usd, period_start, period_end, scope, classification, source,
                   evidence_date, source_ref="", basis="", subject_id=None, subject_label="", currency="USD",
                   provenance=None) -> uuid.UUID:
    """A revenue figure is saved only with a source and a classification. Refusals say why."""
    from .. import finance
    ask(conn, "revenue.record", actor)
    prov = dict(provenance or {})
    if not source or len(source.strip()) < 3:
        raise OpportunityError("a revenue figure needs a source")
    if classification not in ("actual", "externally_reported", "estimate", "hypothetical"):
        raise OpportunityError("classify the figure: actual, externally_reported, estimate or hypothetical")
    if classification in ("actual", "externally_reported") and not source_ref:
        raise OpportunityError(f"an {classification.replace('_', ' ')} figure needs a source reference (a statement, a"
                               " report, a link)")
    if classification in ("estimate", "hypothetical") and len(basis.strip()) < 10:
        raise OpportunityError("an estimate or a hypothetical scenario must state its basis")
    if subject_type == "competitor" and classification == "actual":
        raise OpportunityError("another channel's revenue cannot be recorded as actual; CreatorOS cannot verify it")
    if prov.get("competitor_stat_id"):
        raise OpportunityError("revenue calculated from other channels' YouTube statistics is not stored")
    if not scope or len(scope.strip()) < 5:
        raise OpportunityError("say what the figure covers (its scope)")
    rid = conn.execute(
        "insert into revenue_figure (workspace_id, subject_type, subject_id, subject_label, amount_micros, currency,"
        " period_start, period_end, scope, classification, source, source_ref, evidence_date, basis, provenance, author_kind,"
        " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (subject_type, subject_id, subject_label, finance.to_micros(str(amount_usd)), currency, period_start, period_end,
         scope.strip(), classification, source.strip(), source_ref, evidence_date, basis.strip(), Jsonb(prov), *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="revenue.recorded", subject=str(rid),
                 detail={"classification": classification, "subject": subject_type, "source": source[:120]})
    return rid


# -- evaluation ----------------------------------------------------------------------------------------------

def _pipeline_facts(conn, names):
    """Calculated from CreatorOS's own registry: does the pipeline exist, does it need paid providers, rough time."""
    from ..production import recommend as R
    out = []
    for n in names:
        row = conn.execute("select body, version from pipeline_definition where name = %s and role = 'pipeline' order by"
                           " version desc limit 1", (n,)).fetchone()
        if row is None:
            out.append({"pipeline": n, "exists": False})
            continue
        body = row["body"]
        out.append({"pipeline": n, "version": row["version"], "exists": True, "paid": R.paid_dependencies(body),
                    "machine_seconds_rough": round(R._estimated_seconds(body), 1),
                    "rights_risk": (body.get("profile") or {}).get("rights_risk", "unknown"),
                    "needs_footage": (body.get("profile") or {}).get("needs_footage")})
    return out


def evaluate(conn, oid, *, actor) -> dict:
    """Evaluate every component. Stored as run. No overall score."""
    from . import lessons as L
    from .common import confidence_from_counts
    o = get(conn, oid, actor)
    ask(conn, "opportunity.evaluate", actor, channel_id=o["channel_id"])
    ev = evidence(conn, oid)
    pfacts = _pipeline_facts(conn, o["pipelines"])
    adopted = L.adopted_for(conn, o["channel_id"])
    comps = []
    for key, question in COMPONENTS:
        mine = [e for e in ev if e["component"] == key]
        items = [{"evidence": str(e["id"]), "type": e["type"], "classification": e["classification"],
                  "kind": KIND_OF[e["classification"]], "stance": e["stance"], "verification": e["verification"],
                  "source": e["source"], "source_ref": e["source_ref"], "observed_at": str(e["observed_at"]),
                  # competitor figures expire: the evaluation keeps the reference, never the figure
                  "statement": (e["statement"] if e["retention"] == "keep" else "competitor figure (expires "
                                f"{e['expires_at']:%Y-%m-%d}; not copied here)")} for e in mine]
        calc = []
        if key in ("feasibility", "cost_time", "rights") and o["pipelines"]:
            for f in pfacts:
                if key == "feasibility":
                    calc.append({"pipeline": f["pipeline"], "blocked": not f["exists"] or bool(f.get("paid")),
                                 "fact": "saved and runnable" if f["exists"] and not f.get("paid")
                                 else "needs a paid provider" if f.get("paid") else "not saved"})
                elif key == "cost_time" and f["exists"]:
                    calc.append({"pipeline": f["pipeline"], "blocked": bool(f["paid"]),
                                 "fact": f"about {f['machine_seconds_rough']} s of machine time per"
                                 " run (steps' own rough estimates); paid steps: " + (", ".join(p["step"] for p in f["paid"])
                                                                                  or "none")})
                elif key == "rights" and f["exists"]:
                    calc.append({"pipeline": f["pipeline"], "blocked": f["rights_risk"] == "high",
                                 "fact": f"rights risk '{f['rights_risk']}' (pipeline profile);"
                                 f" needs outside footage: {f['needs_footage']}"})
        lessons_here = [x for x in adopted if L.COMPONENT_OF.get(x["factor"]) == key]
        for x in lessons_here:
            conn.execute("insert into lesson_use (workspace_id, lesson_id, used_in, author_kind, author_ref) values"
                         " (app_workspace(), %s, %s, %s, %s)", (x["id"], f"opportunity_evaluation:{oid}", *actor))
        sup = [i for i in items if i["stance"] == "supports" and i["verification"] == "verified" and i["kind"] in ("observed", "calculated")]
        against = [i for i in items if i["stance"] == "against" and i["verification"] == "verified"]
        weak = [i for i in items if i["verification"] != "verified"]
        conf_lessons = [x for x in lessons_here if x["kind"] == "confirmed"]
        if sup and against:
            assessment = "contested"
        elif sup or conf_lessons:
            assessment = "supported"
        elif against:
            assessment = "against"
        elif calc and key in ("feasibility", "cost_time", "rights"):
            bad = [c for c in calc if c.get("blocked")]
            assessment = "against" if bad else "supported"
        elif weak or lessons_here:
            assessment = "unproven"
        else:
            assessment = "unknown"
        n_sources = len({i["source"].lower() for i in sup})
        confidence = ("high" if len(sup) >= 2 and n_sources >= 2 and not against else
                      "medium" if sup or calc or conf_lessons else "low")
        kinds = sorted({i["kind"] for i in items} | ({"calculated"} if calc else set()) |
                       ({"observed"} if conf_lessons else set()) | ({"inferred"} if lessons_here and not conf_lessons else set()))
        missing = []
        if not sup and not calc and not conf_lessons:
            missing.append("no verified evidence for this component")
        if weak:
            missing.append(f"{len(weak)} item(s) are hypotheses, predictions or unverified and need checking")
        comps.append({"component": key, "question": question, "assessment": assessment, "confidence": confidence,
                      "evidence_kinds": kinds, "evidence": items, "calculated": calc,
                      "lessons": [{"lesson": str(x["id"]), "statement": x["statement"], "kind": x["kind"],
                                   "confidence": x["confidence"], "rule_confidence": confidence_from_counts(
                                       *L.lesson_record(conn, x["id"]))} for x in lessons_here],
                      "missing": missing})
    tally = {}
    for c in comps:
        tally[c["assessment"]] = tally.get(c["assessment"], 0) + 1
    unknown = [c["component"] for c in comps if c["assessment"] in ("unknown", "unproven")]
    b = backed(conn, oid)
    if not b["backed"] or len(unknown) > len(comps) // 2:
        verdict = "insufficient evidence"
        parts = ([f"{len(unknown)} of {len(comps)} components have no verified evidence"] if len(unknown) > len(comps) // 2 else []) \
            + ([] if b["backed"] else [b["why"]])
        why = "; ".join(parts)
    elif tally.get("against", 0) or tally.get("contested", 0):
        verdict = "mixed"
        why = "verified evidence points both ways on: " + ", ".join(c["component"] for c in comps
                                                                    if c["assessment"] in ("against", "contested"))
    else:
        verdict = "promising"
        why = "verified support on " + ", ".join(c["component"] for c in comps if c["assessment"] == "supported")
    summary = {"verdict": verdict, "why": why, "tally": tally, "unknown": unknown, "backed": b,
               "note": "a qualitative summary of the components; there is no overall score"}
    eid = conn.execute("insert into opportunity_evaluation (workspace_id, opportunity_id, method, components, summary,"
                       " author_kind, author_ref) values (app_workspace(), %s, 'components@1', %s, %s, %s, %s) returning id",
                       (oid, Jsonb(comps), Jsonb(summary), *actor)).fetchone()["id"]
    _event(conn, oid, "evaluated", None, {"evaluation": str(eid), "verdict": verdict}, actor)
    return {"id": eid, "components": comps, "summary": summary}


def latest_evaluation(conn, oid):
    return conn.execute("select * from opportunity_evaluation where opportunity_id = %s order by created_at desc limit 1",
                        (oid,)).fetchone()


# -- pairwise comparison (Phase 4 method) ---------------------------------------------------------------------

def compare(conn, a, b, outcome, reasoning, *, actor, factors=None, confidence=None) -> uuid.UUID:
    oa, ob = get(conn, a, actor), get(conn, b, actor)
    ask(conn, "opportunity.compare", actor, channel_id=oa["channel_id"] or ob["channel_id"])
    if factors and set(factors) - COMPONENT_KEYS:
        raise OpportunityError(f"factors are evaluation components: {sorted(COMPONENT_KEYS)}")
    evs = [str(x["id"]) for x in (latest_evaluation(conn, a), latest_evaluation(conn, b)) if x]
    cid = conn.execute("insert into opportunity_comparison (workspace_id, opp_a, opp_b, outcome, reasoning, factors, confidence,"
                       " evaluation_ids, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                       " returning id", (a, b, outcome, reasoning, Jsonb(factors or {}), confidence, Jsonb(evs), *actor)).fetchone()["id"]
    for x in (a, b):
        _event(conn, x, "compared", None, {"comparison": str(cid), "outcome": outcome}, actor)
    return cid


def ranking(conn, actor, resamples=300) -> dict:
    """Bradley-Terry over people's comparisons (Phase 4's fit), with rank ranges from resampling (fixed seed)."""
    opps = {str(r["id"]): r for r in listing(conn, actor) if r["status"] not in ("stopped", "archived")}
    comps = [{"a": str(c["opp_a"]), "b": str(c["opp_b"]), "outcome": c["outcome"], "w": 1.0, "id": str(c["id"]),
              "reasoning": c["reasoning"]} for c in conn.execute("select * from opportunity_comparison order by created_at")
             if str(c["opp_a"]) in opps and str(c["opp_b"]) in opps]
    ids = [i for i in opps if any(i in (c["a"], c["b"]) for c in comps)]
    if not ids:
        return {"order": [], "uncompared": list(opps), "note": "no comparisons yet: no order can be given"}
    s = P4._fit(ids, comps)
    order = sorted(ids, key=lambda i: -s[i])
    rng = random.Random(8)
    ranks = {i: [] for i in ids}
    for _ in range(resamples):
        sample = [comps[rng.randrange(len(comps))] for _ in comps]
        ss = P4._fit(ids, sample, iters=60)
        for k, i in enumerate(sorted(ids, key=lambda i: -ss[i])):
            ranks[i].append(k + 1)
    out = []
    for k, i in enumerate(order):
        r = sorted(ranks[i])
        nxt = order[k + 1] if k + 1 < len(order) else None
        above = None
        if nxt:
            above = round(sum(1 for x, y in zip(ranks[i], ranks[nxt]) if x < y) / resamples, 2)
        out.append({"opportunity": i, "name": opps[i]["name"], "status": opps[i]["status"], "rank": k + 1,
                    "rank_range": [r[int(0.05 * len(r))], r[int(0.95 * len(r)) - 1]], "chance_above_next": above,
                    "too_close": above is not None and above < P4.CLOSE,
                    "comparisons": sum(1 for c in comps if i in (c["a"], c["b"]))})
    return {"order": out, "uncompared": [i for i in opps if i not in ids],
            "note": "an order from people's comparisons with its uncertainty; not a fact about the future"}


def explain(conn, x, y, actor) -> dict:
    """Why x is recommended over y (or not): direct comparisons, then component by component."""
    get(conn, x, actor), get(conn, y, actor)
    direct = [dict(c) for c in conn.execute("select outcome, reasoning, factors, confidence, opp_a, created_at from"
                                            " opportunity_comparison where (opp_a = %s and opp_b = %s) or (opp_a = %s and"
                                            " opp_b = %s) order by created_at", (x, y, y, x))]
    ex, ey = latest_evaluation(conn, x), latest_evaluation(conn, y)
    rows = []
    if ex and ey:
        cx = {c["component"]: c for c in ex["components"]}
        cy = {c["component"]: c for c in ey["components"]}
        for k, _ in COMPONENTS:
            if (cx[k]["assessment"], cx[k]["confidence"]) != (cy[k]["assessment"], cy[k]["confidence"]):
                rows.append({"component": k, "x": [cx[k]["assessment"], cx[k]["confidence"]],
                             "y": [cy[k]["assessment"], cy[k]["confidence"]]})
    for d in direct:
        flip = str(d["opp_a"]) != str(x)
        d["winner"] = "tie" if d["outcome"] == "tie" else ("x" if (d["outcome"] == "a") != flip else "y")
    return {"direct": direct, "component_differences": rows,
            "summaries": {"x": ex["summary"] if ex else None, "y": ey["summary"] if ey else None},
            "note": "" if direct or rows else "no comparison and no evaluated difference: there is no reason on record"}


# -- rule-based suggestions (hypotheses only) -----------------------------------------------------------------

def suggest(conn, *, actor=("step", "opportunity.suggest")) -> list[uuid.UUID]:
    """Hypotheses from CreatorOS's own records: adopted lessons and free, low-risk pipelines. Never evidence-backed
    by themselves; each says which rule produced it."""
    from . import lessons as L
    out = []
    for x in L.adopted_for(conn, None, all_channels=True):
        name = f"Apply lesson: {x['statement'][:60]}"
        if conn.execute("select 1 from opportunity where name = %s", (name,)).fetchone():
            continue
        oid = create(conn, actor=actor, kind="from_lesson", name=name, description=f"Use an adopted lesson more widely:"
                     f" {x['statement']}", target_audience="the lesson's channel audience", direction=x["factor"],
                     channel_id=x["channel_id"], origin={"rules": "suggest@1", "lesson": str(x["id"])},
                     next_validation="a trial on one more video in the same context")
        add_evidence(conn, oid, actor=actor, type="lesson", statement=x["statement"], source="CreatorOS lesson library",
                     observed_at=x["updated_at"], component=L.COMPONENT_OF.get(x["factor"]),
                     provenance={"lesson_id": str(x["id"]), "rules": "suggest@1"}, confidence=x["confidence"])
        out.append(oid)
    return out
