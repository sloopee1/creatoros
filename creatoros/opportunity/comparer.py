"""How often the pairwise comparer's preferences matched what later happened.

Inputs are Phase 4 comparisons and the outcomes people recorded for them from first-party results
(comparison_outcome: agrees, disagrees or inconclusive, citing final metric_value rows). No competitor data.

For each resolved pair the real winner is known when a person's comparison was confirmed (agrees: their pick
won) or refuted (disagrees: the other idea won); a tie or an inconclusive outcome gives no winner. Every
comparison of that pair, by a person or by the assistant's rules, is then scored: correct, wrong, or not
scored (it predicted a tie, or the outcome was inconclusive). Inconclusive cases are counted apart, never as
successes or failures.

Below MIN_RESOLVED scored comparisons the report says "insufficient evidence": with fewer than ten, a 95%
interval on accuracy is wider than about ±0.3, so no conclusion or weight change is drawn. Agreement between
a pick and a result is correlation, not proof that the pick's reasons caused the result.

A calibration run is stored. Changing the assistant comparer's factor weights is a separate, owner-only step
that cites the run; compare.suggest reads the latest weights.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from .. import audit
from ..planning import compare as P4
from .common import OpportunityError, ask, wilson

MIN_RESOLVED = 10


def weights(conn) -> dict:
    w = {f: 1.0 for f in ("evidence_strength", "claim_support", "rights_risk")}
    for r in conn.execute("select factor, weight_after from comparer_rule_change order by created_at"):
        w[r["factor"]] = r["weight_after"]
    return w


def _rows(conn):
    comps = conn.execute("select c.*, (select row_to_json(o) from comparison_outcome o where o.comparison_id = c.id order by"
                         " o.created_at desc limit 1) as resolved from comparison c order by c.created_at").fetchall()
    titles = {r["id"]: r["working_title"] for r in conn.execute("select id, working_title, channel_id from idea")}
    chans = {r["id"]: r["channel_id"] for r in conn.execute("select id, channel_id from idea")}
    truth = {}          # frozenset(pair) -> {"winner": idea | None, "inconclusive": bool, "basis": ..., "from": id}
    for c in comps:
        o = c["resolved"]
        if not o or c["judge_kind"] != "person":
            continue
        pair = frozenset((c["idea_a"], c["idea_b"]))
        pick = c["idea_a"] if c["outcome"] == "a" else c["idea_b"] if c["outcome"] == "b" else None
        if o["verdict"] == "inconclusive":
            truth.setdefault(pair, {"winner": None, "inconclusive": True, "basis": o["basis"], "from": str(c["id"])})
        elif pick is None:              # a tie that results bore out (or not): there is still no winner to score against
            truth.setdefault(pair, {"winner": None, "inconclusive": False, "basis": o["basis"], "from": str(c["id"])})
        else:
            other = c["idea_b"] if pick == c["idea_a"] else c["idea_a"]
            truth[pair] = {"winner": pick if o["verdict"] == "agrees" else other, "inconclusive": False,
                           "basis": o["basis"], "from": str(c["id"])}
    out = []
    for c in comps:
        t = truth.get(frozenset((c["idea_a"], c["idea_b"])))
        if t is None:
            continue
        pick = c["idea_a"] if c["outcome"] == "a" else c["idea_b"] if c["outcome"] == "b" else None
        if t["inconclusive"]:
            correct, note = None, "real results were inconclusive"
        elif pick is None:
            correct, note = None, "the comparison was a tie; it predicted no winner"
        elif t["winner"] is None:
            correct, note = None, "the pair was resolved only as a tie; there is no winner to score against"
        else:
            correct, note = pick == t["winner"], ""
        factors = {}
        for f, side in (c["factors"] or {}).items():
            fp = c["idea_a"] if side == "a" else c["idea_b"] if side == "b" else None
            factors[f] = None if (t["winner"] is None or fp is None) else fp == t["winner"]
        out.append({"comparison": str(c["id"]), "judge": c["judge_kind"], "judge_ref": c["judge_ref"],
                    "pair": [titles.get(c["idea_a"]), titles.get(c["idea_b"])],
                    "predicted": titles.get(pick) if pick else "tie", "actual": titles.get(t["winner"]) if t["winner"] else None,
                    "correct": correct, "inconclusive": t["inconclusive"], "note": note,
                    "confidence": c["confidence"] or "not recorded",
                    "context": {"channel": str(chans.get(c["idea_a"])) if chans.get(c["idea_a"]) else None,
                                "factors": c["factors"], "made_at": str(c["created_at"])},
                    "factor_hits": factors, "reasoning": c["reasoning"], "basis": t["basis"]})
    return out


def _summary(rows):
    scored = [r for r in rows if r["correct"] is not None]
    k = sum(r["correct"] for r in scored)
    n = len(scored)
    return {"comparisons": len(rows), "scored": n, "correct": k, "wrong": n - k,
            "inconclusive": sum(r["inconclusive"] for r in rows),
            "not_scored_ties": sum(1 for r in rows if r["correct"] is None and not r["inconclusive"]),
            "accuracy": round(k / n, 3) if n else None, "interval_95": wilson(k, n),
            "verdict": "insufficient evidence" if n < MIN_RESOLVED else
                       ("better than chance" if wilson(k, n)[0] > 0.5 else "not shown to beat chance")}


def report(conn, *, actor=("step", "comparer.calibration"), save=True) -> dict:
    ask(conn, "comparer.evaluate", actor)
    rows = _rows(conn)
    by_judge = {j: _summary([r for r in rows if r["judge"] == j]) for j in ("person", "assistant")}
    bands = {b: _summary([r for r in rows if r["confidence"] == b]) for b in ("high", "medium", "low", "not recorded")}
    calib = []
    expected = {"high": 0.8, "medium": 0.65, "low": 0.55}
    for b, s in bands.items():
        if b in expected and s["scored"]:
            calib.append({"band": b, "stated": f"about {expected[b]:.0%} (CreatorOS's reading of '{b}')",
                          "observed": s["accuracy"], "scored": s["scored"],
                          "finding": "insufficient evidence" if s["scored"] < MIN_RESOLVED else
                                     ("overconfident" if s["interval_95"][1] < expected[b] else
                                      "underconfident" if s["interval_95"][0] > expected[b] else "consistent")})
    factors, recs = {}, []
    cur = weights(conn)
    for r in rows:
        if r["judge"] != "assistant":
            continue
        for f, hit in r["factor_hits"].items():
            if hit is None:
                continue
            x = factors.setdefault(f, {"hits": 0, "n": 0})
            x["hits"] += hit
            x["n"] += 1
    for f, x in factors.items():
        x["rate"] = round(x["hits"] / x["n"], 3)
        x["interval_95"] = wilson(x["hits"], x["n"])
        if x["n"] < MIN_RESOLVED:
            recs.append({"factor": f, "action": "keep", "weight": cur.get(f, 1.0),
                         "why": f"insufficient evidence ({x['n']} scored, {MIN_RESOLVED} needed)"})
        elif x["interval_95"][1] < 0.5:
            recs.append({"factor": f, "action": "lower", "weight": round(cur.get(f, 1.0) * 0.5, 2),
                         "why": f"right {x['hits']} of {x['n']} times; worse than chance at 95%"})
        elif x["interval_95"][0] > 0.6:
            recs.append({"factor": f, "action": "raise", "weight": min(3.0, round(cur.get(f, 1.0) * 1.5, 2)),
                         "why": f"right {x['hits']} of {x['n']} times; clearly better than chance"})
        else:
            recs.append({"factor": f, "action": "keep", "weight": cur.get(f, 1.0), "why": "no clear signal"})
    wrong = [{"comparison": r["comparison"], "pair": r["pair"], "predicted": r["predicted"], "actual": r["actual"],
              "reasoning": r["reasoning"], "lesson_prompt": "what did the reasoning miss?"} for r in rows if r["correct"] is False]
    rep = {"rows": rows, "by_judge": by_judge, "by_confidence": bands, "calibration": calib, "factors": factors,
           "recommendations": recs, "incorrect": wrong, "current_weights": cur, "min_resolved": MIN_RESOLVED,
           "note": "agreement between a pick and later results is correlation, not proof that the pick's reasons caused them"}
    if save:
        rep["id"] = str(conn.execute("insert into comparer_calibration (workspace_id, report, author_kind, author_ref) values"
                                     " (app_workspace(), %s, %s, %s) returning id", (Jsonb(rep), *actor)).fetchone()["id"])
    return rep


def change_weight(conn, factor, weight, *, calibration_id, reason, actor):
    """The owner changes one assistant comparer weight, citing a calibration run that recommended it."""
    ask(conn, "comparer.rule_change", actor)
    cal = conn.execute("select report from comparer_calibration where id = %s", (calibration_id,)).fetchone()
    if cal is None:
        raise OpportunityError("cite a calibration run")
    rec = next((r for r in cal["report"]["recommendations"] if r["factor"] == factor), None)
    if rec is None or rec["action"] == "keep":
        raise OpportunityError("that calibration run did not recommend changing this factor; the evidence is not there")
    before = weights(conn).get(factor, 1.0)
    conn.execute("insert into comparer_rule_change (workspace_id, factor, weight_before, weight_after, calibration_id, reason,"
                 " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)",
                 (factor, before, weight, calibration_id, reason, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="comparer.weight_changed", subject=factor,
                 detail={"before": before, "after": weight, "calibration": str(calibration_id)})


def record_outcome(conn, comparison_id, verdict, *, basis, actor):
    """A person says what real results showed: agrees, disagrees or inconclusive. Cites final first-party figures."""
    ask(conn, "comparer.outcome", actor)
    if verdict not in ("agrees", "disagrees", "inconclusive"):
        raise OpportunityError("agrees, disagrees or inconclusive")
    ids = basis.get("metric_value_ids") or []
    if verdict != "inconclusive" or ids:
        rows = conn.execute("select id, provisional from metric_value where id = any(%s::uuid[])", (ids,)).fetchall() if ids else []
        if not ids or len(rows) != len(ids):
            raise OpportunityError("cite the stored first-party figures the verdict rests on")
        if any(r["provisional"] for r in rows):
            raise OpportunityError("some cited figures are still provisional; wait until they are final")
    if not basis.get("why") or len(basis["why"]) < 10:
        raise OpportunityError("say what the figures showed (basis.why)")
    P4.record_outcome(conn, comparison_id, verdict, source="published_results", basis=basis, actor=actor)
