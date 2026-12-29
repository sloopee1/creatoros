"""The experiment registry ("trials").

A trial states a hypothesis, what changes and what stays the same, measurable success and failure criteria,
how many observations over how many days it needs, and a prediction made before it starts. It moves
proposed -> awaiting_approval -> approved (by the owner) -> running -> completed | inconclusive, or failed
(could not be carried out) or cancelled. Every move is a trial_event (the database refuses a status change
without one). Running a trial changes nothing on YouTube: it only marks the observation period.

The result is computed, not typed in: success and failure criteria are checked against cited first-party
figures (metric_value rows of a channel the person can reach), against a linked Phase 4 A/B record's
reported result, or by setting two groups of videos side by side, pair by pair (learning.pairs). Too few observations, or a period that has not run its course, makes it inconclusive.
A finished trial moves the confidence of the rule it tests (supports / contradicts / no change), with the
before and after on record, and tells the lessons that informed it whether they helped.
"""
from __future__ import annotations

import datetime as dt
import uuid

from psycopg.types.json import Jsonb

from .. import audit
from .common import OpportunityError, ask, can_see, confidence_from_counts

PAIRS = "pairs_ahead"      # in how many pairs the first group's video is ahead of the second group's
FINISHED = ("completed", "inconclusive", "failed", "cancelled")
FLOW = {"proposed": {"awaiting_approval", "cancelled"}, "awaiting_approval": {"approved", "proposed", "cancelled"},
        "approved": {"running", "cancelled"}, "running": {"completed", "inconclusive", "failed", "cancelled"}}
OPS = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, "<": lambda a, b: a < b,
       "==": lambda a, b: a == b}


def _crit(c, name):
    if not isinstance(c, dict) or c.get("op") not in OPS or "value" not in c or not c.get("metric"):
        raise OpportunityError(f"{name} criteria need metric, op ({', '.join(OPS)}) and value")
    if c["metric"] != "ab_winner" and c.get("aggregate", "sum") not in ("sum", "mean", "count"):
        raise OpportunityError(f"{name}: aggregate is sum, mean or count")
    if not c.get("basis") or len(c["basis"]) < 5:
        raise OpportunityError(f"{name} criteria must say why that threshold (basis)")
    return c


def _move(conn, t, to, actor, note="", detail=None):
    if to not in FLOW.get(t["status"], set()):
        raise OpportunityError(f"a {t['status']} trial cannot become {to}")
    conn.execute("insert into trial_event (workspace_id, trial_id, from_status, to_status, note, detail, author_kind,"
                 " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s)",
                 (t["id"], t["status"], to, note, Jsonb(detail or {}), *actor))
    conn.execute("update trial set status = %s where id = %s", (to, t["id"]))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"trial.{to}", subject=str(t["id"]),
                 detail={"from": t["status"], "note": note[:200]})


def get(conn, tid, actor=None):
    t = conn.execute("select * from trial where id = %s", (tid,)).fetchone()
    if t is None or (actor is not None and not can_see(conn, actor, t["channel_id"])):
        raise OpportunityError("no such trial")
    return t


def create(conn, *, actor, name, hypothesis, reason, changing, success, failure, min_observations, observation_days,
           start_condition, end_condition, predicted_outcome, prediction_basis="", held_constant=(), channel_id=None,
           context="", opportunity_id=None, idea_id=None, publication_ids=(), packaging=None, ab_experiment_id=None,
           pipeline=None, informed_by=(), prediction_ids=(), rule_key=None, evidence_sources=()) -> uuid.UUID:
    ask(conn, "trial.create", actor, channel_id=channel_id)
    _crit(success, "success")
    _crit(failure, "failure")
    if opportunity_id is not None:
        from .intel import get as oget
        o = oget(conn, opportunity_id, actor)
        channel_id = channel_id or o["channel_id"]
    for lid in informed_by:
        if conn.execute("select 1 from lesson_card where id = %s", (lid,)).fetchone() is None:
            raise OpportunityError("a lesson this trial builds on does not exist")
    for pid in prediction_ids:
        if conn.execute("select 1 from prediction where id = %s", (pid,)).fetchone() is None:
            raise OpportunityError("a linked prediction does not exist")
    for pid in publication_ids:
        p = conn.execute("select channel_id from publication where id = %s", (pid,)).fetchone()
        if p is None or (channel_id and p["channel_id"] != uuid.UUID(str(channel_id))):
            raise OpportunityError("a linked video is not a publication of this channel")
    if ab_experiment_id is not None:
        e = conn.execute("select channel_id from experiment where id = %s", (ab_experiment_id,)).fetchone()
        if e is None:
            raise OpportunityError("no such Phase 4 A/B experiment")
    if (success["metric"] == "ab_winner") != (ab_experiment_id is not None):
        raise OpportunityError("'ab_winner' criteria go with a linked Phase 4 A/B experiment, and only with one")
    if (success["metric"] == PAIRS) != bool((packaging or {}).get("groups")) or (success["metric"] == PAIRS) != (failure["metric"] == PAIRS):
        raise OpportunityError(f"'{PAIRS}' criteria go with two named groups of videos, and only with them")
    tid = conn.execute(
        "insert into trial (workspace_id, name, hypothesis, reason, changing, held_constant, channel_id, context, opportunity_id,"
        " idea_id, publication_ids, packaging, ab_experiment_id, pipeline, informed_by, prediction_ids, rule_key, success,"
        " failure, min_observations, observation_days, start_condition, end_condition, evidence_sources, predicted_outcome,"
        " prediction_basis, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (name, hypothesis, reason, changing, Jsonb(list(held_constant)), channel_id, context, opportunity_id, idea_id,
         Jsonb([str(x) for x in publication_ids]), Jsonb(packaging or {}), ab_experiment_id, pipeline,
         Jsonb([str(x) for x in informed_by]), Jsonb([str(x) for x in prediction_ids]), rule_key, Jsonb(success),
         Jsonb(failure), min_observations, observation_days, start_condition, end_condition, Jsonb(list(evidence_sources)),
         predicted_outcome, prediction_basis, *actor)).fetchone()["id"]
    conn.execute("insert into trial_event (workspace_id, trial_id, from_status, to_status, note, author_kind, author_ref)"
                 " values (app_workspace(), %s, null, 'proposed', 'registered', %s, %s)", (tid, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="trial.proposed", subject=str(tid),
                 detail={"name": name, "rule_key": rule_key, "predicted": predicted_outcome})
    return tid


def submit(conn, tid, *, actor, note=""):
    t = get(conn, tid, actor)
    ask(conn, "trial.update", actor, channel_id=t["channel_id"])
    _move(conn, t, "awaiting_approval", actor, note)


def approve(conn, tid, *, actor, note=""):
    t = get(conn, tid, actor)
    ask(conn, "trial.approve", actor, channel_id=t["channel_id"])
    _move(conn, t, "approved", actor, note or "approved")


def start(conn, tid, *, actor, note=""):
    """Marks the start of the observation period. Nothing is uploaded, changed or published."""
    t = get(conn, tid, actor)
    ask(conn, "trial.update", actor, channel_id=t["channel_id"])
    if t["status"] != "approved":
        raise OpportunityError("only an approved trial can start")
    _move(conn, t, "running", actor, note or t["start_condition"])
    conn.execute("update trial set started_at = now() where id = %s", (tid,))


def cancel(conn, tid, *, actor, note):
    t = get(conn, tid, actor)
    ask(conn, "trial.update", actor, channel_id=t["channel_id"])
    if len(note or "") < 5:
        raise OpportunityError("say why the trial is cancelled")
    _move(conn, t, "cancelled", actor, note)
    conn.execute("update trial set ended_at = now() where id = %s", (tid,))


def mark_failed(conn, tid, *, actor, note):
    """The trial could not be carried out properly (not: the hypothesis was wrong)."""
    t = get(conn, tid, actor)
    ask(conn, "trial.update", actor, channel_id=t["channel_id"])
    if len(note or "") < 10:
        raise OpportunityError("say what went wrong")
    _move(conn, t, "failed", actor, note)
    conn.execute("update trial set ended_at = now() where id = %s", (tid,))


def _observe(conn, t, metric_value_ids, actor):
    ids = [str(x) for x in metric_value_ids]
    rows = conn.execute("select * from metric_value where id = any(%s::uuid[]) order by period_start", (ids,)).fetchall() if ids else []
    if len(rows) != len(ids):
        raise OpportunityError("some cited figures do not exist")
    for r in rows:
        if not can_see(conn, actor, r["channel_id"]):
            raise OpportunityError("a cited figure belongs to a channel you cannot reach")
        if t["channel_id"] and r["channel_id"] != t["channel_id"]:
            raise OpportunityError("a cited figure is from another channel than the trial's")
    return rows


def _check(crit, rows):
    vals = [r["value"] for r in rows if r["metric"] == crit["metric"]]
    if not vals:
        return None, None
    agg = crit.get("aggregate", "sum")
    v = sum(vals) if agg == "sum" else (sum(vals) / len(vals) if agg == "mean" else float(len(vals)))
    return OPS[crit["op"]](v, float(crit["value"])), v


def complete(conn, tid, *, actor, interpretation, metric_value_ids=(), ab_result_id=None, confidence=None) -> dict:
    """Decide the outcome from cited records. Too little data is inconclusive, never a success or a failure."""
    t = get(conn, tid, actor)
    ask(conn, "trial.update", actor, channel_id=t["channel_id"])
    if t["status"] != "running":
        raise OpportunityError("only a running trial can be completed")
    if len(interpretation or "") < 10:
        raise OpportunityError("write the interpretation: what the result means and what it does not")
    reasons, observed = [], {}
    if t["success"]["metric"] == "ab_winner":
        r = conn.execute("select * from experiment_result where id = %s and experiment_id = %s",
                         (ab_result_id, t["ab_experiment_id"])).fetchone() if ab_result_id else None
        if r is None:
            raise OpportunityError("cite the linked A/B experiment's recorded result")
        observed = {"ab_result": str(r["id"]), "reported_outcome": r["outcome"], "source": r["source"],
                    "limitations": r["limitations"]}
        if r["outcome"] == "inconclusive":
            outcome = "inconclusive"
            reasons.append("YouTube's test reported no winner")
        else:
            ok_s = OPS[t["success"]["op"]](r["outcome"], t["success"]["value"])
            ok_f = OPS[t["failure"]["op"]](r["outcome"], t["failure"]["value"])
            outcome = "success" if ok_s and not ok_f else "failure" if ok_f and not ok_s else "inconclusive"
        n = 1
    elif t["success"]["metric"] == PAIRS:
        from .. import learning
        observed = learning.pairs(conn, t["channel_id"], t["packaging"]["groups"])
        n = observed["videos"]
        if n < t["min_observations"]:
            gaps = [f"{x['video']}: {x['why']}" for x in observed["values"] if x["value"] is None]
            raise OpportunityError(f"{n} of {t['min_observations']} videos have their figures. Still missing: " + "; ".join(gaps))
        ok_s, ok_f = (OPS[t[k]["op"]](observed["ahead"], float(t[k]["value"])) for k in ("success", "failure"))
        outcome = "success" if ok_s and not ok_f else "failure" if ok_f and not ok_s else "inconclusive"
        if outcome == "inconclusive":
            reasons.append(f"ahead in {observed['ahead']} of {observed['pairs']} pairs, between the two marks set beforehand")
        n = t["min_observations"]                    # a handful of videos stays a weak sign, however the count falls
    else:
        rows = _observe(conn, t, metric_value_ids, actor)
        if any(r["provisional"] for r in rows):
            reasons.append("some cited figures are still provisional (YouTube's 48-72 h window)")
        n = len([r for r in rows if r["metric"] == t["success"]["metric"]])
        days = (dt.datetime.now(dt.timezone.utc) - t["started_at"]).days if t["started_at"] else 0
        span = (max(r["period_end"] for r in rows) - min(r["period_start"] for r in rows)).days + 1 if rows else 0
        if n < t["min_observations"]:
            reasons.append(f"{n} observation(s) of {t['success']['metric']}; the trial needs {t['min_observations']}")
        if max(days, span) < t["observation_days"]:
            reasons.append(f"observed over {max(days, span)} day(s); the trial needs {t['observation_days']}")
        s_ok, s_val = _check(t["success"], rows)
        f_ok, f_val = _check(t["failure"], rows)
        observed = {"metric_value_ids": [str(r["id"]) for r in rows], "observations": n, "success_value": s_val,
                    "failure_value": f_val, "period": [str(min(r["period_start"] for r in rows)),
                                                       str(max(r["period_end"] for r in rows))] if rows else None}
        if reasons:
            outcome = "inconclusive"
        elif s_ok and not f_ok:
            outcome = "success"
        elif f_ok and not s_ok:
            outcome = "failure"
        else:
            outcome = "inconclusive"
            reasons.append("neither criterion was met cleanly (or both were)")
    observed["inconclusive_because"] = reasons
    conf = "low" if outcome == "inconclusive" else (confidence or ("medium" if n >= 2 * t["min_observations"] else "low"))
    status = "inconclusive" if outcome == "inconclusive" else "completed"
    conn.execute("update trial set actual = %s, outcome = %s, interpretation = %s, confidence = %s, ended_at = now()"
                 " where id = %s", (Jsonb(observed), outcome, interpretation, conf, tid))
    _move(conn, {**t, "status": "running"}, status, actor, interpretation[:200], {"outcome": outcome, "reasons": reasons})
    effect = None
    if t["rule_key"]:
        effect = move_confidence(conn, t["rule_key"], "trial", tid, outcome, t["predicted_outcome"], actor)
    from . import lessons as L
    L.trial_finished(conn, tid, outcome, actor)
    if t["opportunity_id"] and outcome in ("success", "failure"):     # the result becomes evidence on its opportunity
        from . import intel
        intel.add_evidence(conn, t["opportunity_id"], actor=actor, type="experiment_result", component="cheap_test",
                           stance="supports" if outcome == "success" else "against",
                           statement=f"Trial '{t['name']}': {outcome}. {interpretation}"[:1000], source="CreatorOS experiment registry",
                           observed_at=dt.datetime.now(dt.timezone.utc), provenance={"trial_id": str(tid)})
    return {"outcome": outcome, "status": status, "observed": observed, "confidence": conf, "rule_effect": effect}


def settle(conn, tid, *, actor) -> dict:
    """Work out a test of two groups of videos from the stored figures, and write down what the count means and does not mean."""
    from .. import learning
    t = get(conn, tid, actor)
    if t["success"]["metric"] != PAIRS:
        raise OpportunityError("only a test of two groups of videos can be worked out from here")
    g, r = t["packaging"]["groups"], learning.pairs(conn, t["channel_id"], t["packaging"]["groups"])
    return complete(conn, tid, actor=actor, interpretation=f"{g['first_name']} was ahead in {r['ahead']} of {r['pairs']} pairs on {learning.said_measure(g)}."
                    f" It needed {t['success']['value']} or more. {r['videos']} videos can give a lead, not a proof: they differ in topic too, and the same crowd may have seen several of them.")


def rule_confidence(conn, rule_key) -> dict:
    s = c = 0
    for e in conn.execute("select effect from rule_confidence_event where rule_key = %s", (rule_key,)):
        s += e["effect"] == "supports"
        c += e["effect"] == "contradicts"
    return confidence_from_counts(s, c)


def move_confidence(conn, rule_key, source_type, source_id, outcome, predicted, actor) -> dict:
    """A finished trial supports the rule when its prediction came true, contradicts it when it did not, and
    changes nothing when inconclusive or when nothing was predicted."""
    before = rule_confidence(conn, rule_key)
    if outcome == "inconclusive" or predicted == "unknown":
        effect, reason = "no_change", ("inconclusive result" if outcome == "inconclusive" else "no prediction was made")
    elif outcome == predicted:
        effect, reason = "supports", f"predicted {predicted}, observed {outcome}"
    else:
        effect, reason = "contradicts", f"predicted {predicted}, observed {outcome}"
    s, c = before["supports"] + (effect == "supports"), before["contradicts"] + (effect == "contradicts")
    after = confidence_from_counts(s, c)
    conn.execute("insert into rule_confidence_event (workspace_id, rule_key, source_type, source_id, effect, before, after,"
                 " reason, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (rule_key, source_type, source_id, effect, Jsonb(before), Jsonb(after), reason, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="rule.confidence", subject=rule_key,
                 detail={"effect": effect, "source": f"{source_type}:{source_id}", "after": after["label"]})
    return {"effect": effect, "before": before, "after": after, "reason": reason}


def history(conn, tid) -> list[dict]:
    return [dict(r) for r in conn.execute("select from_status, to_status, note, detail, author_kind, author_ref, created_at"
                                          " from trial_event where trial_id = %s order by created_at, id", (tid,))]


def listing(conn, actor) -> list[dict]:
    from .common import visible_channels
    vis = visible_channels(conn, actor)
    return [dict(r) for r in conn.execute("select * from trial order by created_at desc")
            if r["channel_id"] is None or vis is None or r["channel_id"] in vis]
