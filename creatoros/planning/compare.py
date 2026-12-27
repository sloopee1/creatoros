"""Pairwise idea comparison and the ranking built from it.

A person compares two ideas side by side, with their evidence, and records which is better and why. That
is the only input to the ranking. The assistant can suggest an outcome (rule-based, from the recorded
evidence); a suggestion counts only after a person adopts it, which records a new person-made comparison.

Ranking: a Bradley-Terry model (each idea gets a strength; P(a beats b) = s_a / (s_a + s_b)), fitted to
the weighted comparisons, with a weak prior so one comparison cannot make an idea infinitely strong.
Uncertainty comes from re-fitting on resampled comparisons (fixed seed, so the same data gives the same
answer). The ranking reports order with rank ranges and the chance each idea really belongs above the next;
it never presents the order as fact.

Weights: a comparison made before new evidence arrived for either idea is stale (half weight, flagged for a
re-look). A comparison that later real results agreed with counts 1.5; one they contradicted counts 0.5.
"""
from __future__ import annotations

import random
import uuid

from psycopg.types.json import Jsonb

from . import ideas as I

FACTORS = ("audience_interest", "evidence_strength", "channel_relevance", "differentiation", "feasibility", "cost",
           "time", "rights_risk", "strategic_value", "channel_performance")
RESAMPLES = 300
CLOSE = 0.75        # below this chance of being truly above the next idea, the two are called "too close to call"


def _snapshot(conn, ids) -> dict:
    return {str(i): sorted(str(r["id"]) for r in conn.execute("select id from evidence where idea_id = %s", (i,))) for i in ids}


def side_by_side(conn, a, b) -> dict:
    """What a person sees before judging: both ideas, their claims and evidence, and the differences."""
    out = {}
    for i in (a, b):
        idea = I.get(conn, i)
        ev = conn.execute("select type, statement, source, verification, confidence from evidence where idea_id = %s"
                          " order by created_at", (i,)).fetchall()
        out[str(i)] = {"title": idea["working_title"], "status": idea["status"], "format": idea["format"],
                       "needs_show_footage": idea["needs_show_footage"], "evidence": [dict(e) for e in ev],
                       "evidence_status": I.evidence_status(conn, i)}
    A, B = out[str(a)], out[str(b)]
    diffs = []
    va = sum(e["verification"] == "verified" for e in A["evidence"])
    vb = sum(e["verification"] == "verified" for e in B["evidence"])
    if va != vb:
        diffs.append(f"verified evidence: {va} vs {vb}")
    if A["evidence_status"]["evidence_backed"] != B["evidence_status"]["evidence_backed"]:
        diffs.append("only " + (A["title"] if A["evidence_status"]["evidence_backed"] else B["title"]) + " is evidence-backed")
    if A["needs_show_footage"] != B["needs_show_footage"]:
        diffs.append("rights risk differs: " + (A["title"] if A["needs_show_footage"] else B["title"]) + " needs show footage")
    if A["format"] != B["format"]:
        diffs.append(f"format: {A['format']} vs {B['format']}")
    return {"a": A, "b": B, "differences": diffs}


def record(conn, a, b, outcome, reasoning, *, person: str, factors: dict | None = None, accepted_from=None,
           confidence: str | None = None) -> uuid.UUID:
    if outcome not in ("a", "b", "tie"):
        raise I.PlanningError("outcome is a, b or tie")
    factors = factors or {}
    bad = set(factors) - set(FACTORS)
    if bad or any(v not in ("a", "b", "tie") for v in factors.values()):
        raise I.PlanningError(f"factors must be among {FACTORS} with values a, b or tie")
    for i in (a, b):
        if I.get(conn, i)["status"] in ("rejected", "archived"):
            raise I.PlanningError("rejected or archived ideas are not compared")
    cid = conn.execute(
        "insert into comparison (workspace_id, idea_a, idea_b, outcome, judge_kind, judge_ref, accepted_from, reasoning, factors,"
        " evidence_snapshot, confidence, author_kind, author_ref) values (app_workspace(), %s, %s, %s, 'person', %s, %s, %s, %s,"
        " %s, %s, 'person', %s) returning id",
        (a, b, outcome, person, accepted_from, reasoning, Jsonb(factors), Jsonb(_snapshot(conn, (a, b))), confidence,
         person)).fetchone()["id"]
    return cid


def suggest(conn, a, b) -> dict:
    """The assistant's rule-based suggestion. Stored as an assistant row; it never enters the ranking by itself."""
    s = side_by_side(conn, a, b)
    A, B = s["a"], s["b"]
    factors, why = {}, []

    def pick(name, va, vb, higher_better=True, label=""):
        if va == vb:
            return
        win = "a" if (va > vb) == higher_better else "b"
        factors[name] = win
        why.append(f"{label}: {A['title'] if win == 'a' else B['title']} ({va} vs {vb})")
    pick("evidence_strength", sum(e["verification"] == "verified" for e in A["evidence"]),
         sum(e["verification"] == "verified" for e in B["evidence"]), label="more verified evidence")
    pick("claim_support", len(A["evidence_status"]["unsupported_important_claims"]),
         len(B["evidence_status"]["unsupported_important_claims"]), higher_better=False, label="fewer unsupported claims")
    pick("rights_risk", int(not A["needs_show_footage"]), int(not B["needs_show_footage"]), label="no show footage needed")
    from ..opportunity.comparer import weights        # Phase 8: weights changed only by the owner, citing a calibration run
    w = weights(conn)
    score = sum(w.get(k, 1.0) * (1 if v == "a" else -1) for k, v in factors.items())
    outcome = "a" if score > 0 else "b" if score < 0 else "tie"
    reasoning = ("Rule-based suggestion from recorded evidence only; it cannot judge audience interest, differentiation or"
                 " strategy. " + ("; ".join(why) if why else "No recorded difference between the two."))
    cid = conn.execute(
        "insert into comparison (workspace_id, idea_a, idea_b, outcome, judge_kind, judge_ref, reasoning, factors,"
        " evidence_snapshot, author_kind, author_ref) values (app_workspace(), %s, %s, %s, 'assistant', %s, %s, %s, %s,"
        " 'step', 'planning.assistant') returning id",
        (a, b, outcome, "rules@1" if all(v == 1.0 for v in w.values()) else "rules@1+weights:" +
         ",".join(f"{k}={v}" for k, v in sorted(w.items())), reasoning, Jsonb(factors),
         Jsonb(_snapshot(conn, (a, b))))).fetchone()["id"]
    return {"suggestion_id": str(cid), "outcome": outcome, "reasoning": reasoning, "factors": factors,
            "note": "a suggestion; it counts only if a person adopts it"}


def adopt(conn, suggestion_id, *, person: str, note: str = "") -> uuid.UUID:
    s = conn.execute("select * from comparison where id = %s and judge_kind = 'assistant'", (suggestion_id,)).fetchone()
    if s is None:
        raise I.PlanningError("no such assistant suggestion")
    return record(conn, s["idea_a"], s["idea_b"], s["outcome"], (note + " " if note else "") + "Adopted assistant suggestion: "
                  + s["reasoning"], person=person, factors=s["factors"], accepted_from=suggestion_id)


# -- ranking -----------------------------------------------------------------------------------------------

def _weighted(conn):
    rows = conn.execute("select c.*, (select verdict from comparison_outcome o where o.comparison_id = c.id"
                        " order by created_at desc limit 1) as verdict from comparison c where judge_kind = 'person'"
                        " order by created_at").fetchall()
    out = []
    for r in rows:
        w, notes = 1.0, []
        for idea, ids in r["evidence_snapshot"].items():
            now = {str(x["id"]) for x in conn.execute("select id from evidence where idea_id = %s", (idea,))}
            if now - set(ids):
                w *= 0.5
                notes.append("new evidence since this comparison")
                break
        if r["verdict"] == "agrees":
            w *= 1.5
            notes.append("later results agreed")
        elif r["verdict"] == "disagrees":
            w *= 0.5
            notes.append("later results disagreed")
        out.append({"id": str(r["id"]), "a": str(r["idea_a"]), "b": str(r["idea_b"]), "outcome": r["outcome"], "w": w,
                    "notes": notes, "reasoning": r["reasoning"], "at": r["created_at"]})
    return out


def _fit(ids, comps, iters=200):
    """Bradley-Terry by the MM algorithm. Prior: half a tie against an average opponent."""
    s = {i: 1.0 for i in ids}
    wins = {i: 0.5 for i in ids}
    for c in comps:
        if c["outcome"] == "a":
            wins[c["a"]] += c["w"]
        elif c["outcome"] == "b":
            wins[c["b"]] += c["w"]
        else:
            wins[c["a"]] += c["w"] / 2
            wins[c["b"]] += c["w"] / 2
    for _ in range(iters):
        new = {}
        for i in ids:
            den = 1.0 / (s[i] + 1.0)        # the prior's average opponent, strength 1
            for c in comps:
                if i in (c["a"], c["b"]):
                    j = c["b"] if i == c["a"] else c["a"]
                    den += c["w"] / (s[i] + s[j])
            new[i] = wins[i] / den
        g = sum(new.values()) / len(new)
        s = {i: v / g for i, v in new.items()}
    return s


def ranking(conn, channel_id=None) -> dict:
    """With a channel, only that channel's ideas and the comparisons between them."""
    ideas = {str(r["id"]): r for r in conn.execute("select id, working_title, status from idea where status not in"
                                                   " ('rejected', 'archived', 'published') and (%s::uuid is null or channel_id = %s::uuid)",
                                                   (channel_id, channel_id))}
    comps = [c for c in _weighted(conn) if c["a"] in ideas and c["b"] in ideas]
    compared = {x for c in comps for x in (c["a"], c["b"])}
    ids = sorted(compared)
    if not ids:
        return {"ranked": [], "not_compared": [ideas[i]["working_title"] for i in ideas], "conflicts": [], "next": [],
                "method": "no comparisons yet"}
    base = _fit(ids, comps)
    order = sorted(ids, key=lambda i: -base[i])
    rng = random.Random(4)
    ranks = {i: [] for i in ids}
    above = {(order[k], order[k + 1]): 0 for k in range(len(order) - 1)}
    for _ in range(RESAMPLES):
        sample = [rng.choice(comps) for _ in comps]
        st = _fit(ids, sample, iters=60)
        o = sorted(ids, key=lambda i: -st[i])
        for k, i in enumerate(o):
            ranks[i].append(k + 1)
        for (x, y) in above:
            above[(x, y)] += st[x] > st[y]
    n_by = {i: sum(i in (c["a"], c["b"]) for c in comps) for i in ids}
    rows = []
    for k, i in enumerate(order):
        rr = sorted(ranks[i])
        lo, hi = rr[int(0.05 * len(rr))], rr[int(0.95 * len(rr)) - 1]
        nxt = order[k + 1] if k + 1 < len(order) else None
        p = above[(i, nxt)] / RESAMPLES if nxt else None
        rows.append({"idea": i, "title": ideas[i]["working_title"], "position": k + 1, "plausible_positions": [lo, hi],
                     "comparisons": n_by[i], "under_compared": n_by[i] < 3,
                     "chance_above_next": round(p, 2) if p is not None else None,
                     "vs_next": None if p is None else ("clearly above" if p >= 0.9 else "probably above" if p >= CLOSE
                                                        else "too close to call")})
    return {"ranked": rows, "not_compared": [ideas[i]["working_title"] for i in ideas if i not in compared],
            "conflicts": conflicts(comps, ideas), "next": next_comparisons(rows, comps, conn),
            "method": "Bradley-Terry on person-made comparisons only, weighted for staleness and later results;"
                      f" positions and chances from {RESAMPLES} resamples. An ordering of judgements, not a measurement."}


def conflicts(comps, ideas) -> list[dict]:
    out = []
    pair = {}
    for c in comps:
        key = tuple(sorted((c["a"], c["b"])))
        win = c["a"] if c["outcome"] == "a" else c["b"] if c["outcome"] == "b" else None
        if win:
            pair.setdefault(key, set()).add(win)
    for (x, y), wins in pair.items():
        if len(wins) == 2:
            out.append({"kind": "contradiction", "ideas": [ideas[x]["working_title"], ideas[y]["working_title"]],
                        "detail": "each has been judged better than the other"})
    beats = {}
    for (x, y), wins in pair.items():
        if len(wins) == 1:
            w = next(iter(wins))
            beats.setdefault(w, set()).add(y if w == x else x)
    seen = set()
    for a in beats:
        for b in beats[a]:
            for c in beats.get(b, ()):
                if a in beats.get(c, ()) and frozenset((a, b, c)) not in seen:
                    seen.add(frozenset((a, b, c)))
                    out.append({"kind": "cycle", "ideas": [ideas[a]["working_title"], ideas[b]["working_title"],
                                                           ideas[c]["working_title"]],
                                "detail": "A beat B, B beat C, C beat A"})
    return out


def next_comparisons(rows, comps, conn) -> list[dict]:
    """What would make the ranking more reliable: compare close neighbours, compare under-compared ideas,
    and add evidence where important claims are unsupported."""
    out = []
    direct = {}
    for c in comps:
        k = tuple(sorted((c["a"], c["b"])))
        direct[k] = direct.get(k, 0) + 1
    for k in range(len(rows) - 1):
        a, b = rows[k], rows[k + 1]
        if a["vs_next"] == "too close to call":
            n = direct.get(tuple(sorted((a["idea"], b["idea"]))), 0)
            out.append({"compare": [a["title"], b["title"]],
                        "why": f"too close to call (chance {a['chance_above_next']}); {n} direct comparison(s) between them"})
    for r in rows:
        if r["under_compared"]:
            out.append({"compare": [r["title"], "any idea it has not met"], "why": f"only {r['comparisons']} comparison(s)"})
        gaps = I.evidence_status(conn, r["idea"])["unsupported_important_claims"]
        if gaps:
            out.append({"evidence_for": r["title"], "why": "important claims without verified evidence: " + "; ".join(gaps[:3])})
    return out


def explain(conn, x, y) -> dict:
    """Why x ranks above (or below) y: their direct comparisons, then shared opponents."""
    comps = _weighted(conn)
    x, y = str(x), str(y)
    direct = [c for c in comps if {c["a"], c["b"]} == {x, y}]
    def res(c, me):
        return "tie" if c["outcome"] == "tie" else ("won" if (c["outcome"] == "a") == (c["a"] == me) else "lost")
    common = []
    opp = lambda me: {(c["b"] if c["a"] == me else c["a"]): res(c, me) for c in comps if me in (c["a"], c["b"])}  # noqa: E731
    ox, oy = opp(x), opp(y)
    for o in set(ox) & set(oy) - {x, y}:
        common.append({"opponent": o, x: ox[o], y: oy[o]})
    return {"direct": [{"outcome": res(c, x), "reasoning": c["reasoning"], "weight": c["w"], "notes": c["notes"]} for c in direct],
            "shared_opponents": common,
            "note": "no direct or shared comparisons: the order between these two is a guess" if not direct and not common else ""}


def record_outcome(conn, comparison_id, verdict, *, source, basis: dict, actor) -> None:
    """Real results say a past judgement was right or wrong. Only with real, complete data (checked by the caller)."""
    conn.execute("insert into comparison_outcome (workspace_id, comparison_id, verdict, source, basis, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, %s, %s)", (comparison_id, verdict, source, Jsonb(basis), *actor))
