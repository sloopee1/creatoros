"""A/B packaging experiments: planned by a person, results recorded as reported, lessons kept narrow.

CreatorOS cannot run a YouTube Test & Compare (publishing is locked) and does not read its results through the API.
So results are entered by a person, with where they came from. The database refuses a winner without YouTube's
own verdict, and first-party analytics alone can never name one. A lesson covers one experiment on one video or
channel; it says "repeated" only when two completed experiments on the same channel and factor agree.
"""
from __future__ import annotations

import uuid

from psycopg.types.json import Jsonb

from . import ideas as I
from . import packaging as P

METRICS_AVAILABLE = ["watch time share (YouTube Test & Compare verdict)"]   # what YouTube's tool reports for a test
NOT_AVAILABLE = "CreatorOS has no API access to Test & Compare results; a person enters them from YouTube Studio."


def _variant(conn, tests, v: dict) -> dict:
    out = {}
    if tests in ("title", "title_and_thumbnail"):
        t = conn.execute("select id, text, status from title_variant where id = %s", (v.get("title"),)).fetchone()
        if t is None or t["status"] in ("rejected", "replaced"):
            raise I.PlanningError("each variant needs a live title")
        out["title"], out["title_text"] = str(t["id"]), t["text"]
    if tests in ("thumbnail", "title_and_thumbnail"):
        t = conn.execute("select * from thumbnail_variant where id = %s", (v.get("thumbnail"),)).fetchone()
        if t is None or t["status"] in ("rejected", "replaced"):
            raise I.PlanningError("each variant needs a live thumbnail")
        out["thumbnail"] = str(t["id"])
    return out


def create(conn, idea_id, *, objective, tests, a: dict, b: dict, actor, start_date=None, end_date=None) -> uuid.UUID:
    idea = I.get(conn, idea_id)
    va, vb = _variant(conn, tests, a), _variant(conn, tests, b)
    if va == vb:
        raise I.PlanningError("the two variants are the same")
    findings = []
    if "title" in va:
        findings += P.title_distinctness(vb["title_text"], va["title_text"])
    if "thumbnail" in va:
        ta, tb = (conn.execute("select * from thumbnail_variant where id = %s", (x["thumbnail"],)).fetchone() for x in (va, vb))
        findings += P.thumbnail_distinctness(tb, ta)
    crit = [f for f in findings if f["severity"] == "critical"]
    if crit:
        raise I.PlanningError("the variants are not genuinely different: " + "; ".join(f["detail"] for f in crit))
    over = P._overrides(conn)
    pairs = {(va.get(k), vb.get(k)) for k in ("title", "thumbnail")}
    open_ = [f for f in findings if not any((x, y, f["check"]) in over or (y, x, f["check"]) in over for x, y in pairs)]
    if open_:
        raise I.PlanningError("distinctness warnings need a person's override first: "
                              + "; ".join(f"{f['check']}: {f['detail']}" for f in open_))
    eid = conn.execute(
        "insert into experiment (workspace_id, idea_id, channel_id, publication_id, objective, tests, variant_a, variant_b,"
        " start_date, end_date, metrics_available, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s) returning id",
        (idea_id, idea["channel_id"], idea.get("publication_id"), objective, tests, Jsonb(va), Jsonb(vb), start_date, end_date,
         Jsonb({"available": METRICS_AVAILABLE, "note": NOT_AVAILABLE}), *actor)).fetchone()["id"]
    I._event(conn, idea_id, "experiment", None, {"experiment": str(eid), "tests": tests}, actor)
    return eid


def approve(conn, experiment_id, *, person, note=""):
    I.approve(conn, "experiment", experiment_id, person=person, note=note)


def set_status(conn, experiment_id, status, *, person):
    e = conn.execute("select * from experiment where id = %s", (experiment_id,)).fetchone()
    if status == "running":
        ap = I.latest_approval(conn, "experiment", experiment_id)
        if ap is None or ap["decision"] != "approved":
            raise I.PlanningError("a person must approve the experiment before it runs")
        if e["publication_id"] is None:
            raise I.PlanningError("an experiment runs on a published video; publishing is locked in this phase")
    conn.execute("update experiment set status = %s where id = %s", (status, experiment_id))


def record_result(conn, experiment_id, *, source, outcome, metrics: dict, evidence_ref, limitations, interpretation="",
                  person) -> uuid.UUID:
    """Store a result exactly as reported. The database checks that a winner has YouTube's verdict behind it."""
    e = conn.execute("select * from experiment where id = %s", (experiment_id,)).fetchone()
    if e is None:
        raise I.PlanningError("no such experiment")
    rid = conn.execute(
        "insert into experiment_result (workspace_id, experiment_id, source, outcome, metrics, evidence_ref, limitations,"
        " interpretation, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, 'person', %s) returning id",
        (experiment_id, source, outcome, Jsonb(metrics), evidence_ref, limitations, interpretation, person)).fetchone()["id"]
    conn.execute("update experiment set status = 'completed' where id = %s", (experiment_id,))
    I._event(conn, e["idea_id"], "experiment", None, {"result": str(rid), "outcome": outcome, "source": source},
             ("person", person))
    return rid


def learn(conn, result_id, *, factor, statement, person) -> uuid.UUID | None:
    """Turn one complete, conclusive result into a lesson limited to that video or channel. Inconclusive teaches nothing."""
    r = conn.execute("select r.*, e.channel_id, e.tests, e.idea_id from experiment_result r join experiment e on"
                     " e.id = r.experiment_id where r.id = %s", (result_id,)).fetchone()
    if r is None or r["outcome"] not in ("a", "b"):
        return None
    prior = conn.execute("select count(*) as n from lesson l join experiment e on e.id = l.experiment_id where"
                         " e.channel_id is not distinct from %s and l.factor = %s", (r["channel_id"], factor)).fetchone()["n"]
    lid = conn.execute(
        "insert into lesson (workspace_id, experiment_id, result_id, tested, statement, scope, strength, factor, author_kind,"
        " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, 'person', %s) returning id",
        (r["experiment_id"], result_id, r["tests"], statement, "this_channel" if r["channel_id"] else "this_video",
         "repeated" if prior else "one_experiment", factor, person)).fetchone()["id"]
    return lid


def published_outcome(conn, comparison_id, verdict, *, basis: dict, person):
    """After both ideas are published and their first-party numbers are complete, a person records whether the
    comparison held. Basis must cite stored metric_value rows, none of them still provisional."""
    from . import compare
    ids = basis.get("metric_value_ids") or []
    if not ids:
        raise I.PlanningError("cite the metric_value rows the verdict rests on")
    rows = conn.execute("select id, provisional from metric_value where id = any(%s::uuid[])", (ids,)).fetchall()
    if len(rows) != len(ids):
        raise I.PlanningError("some cited metric values do not exist")
    if any(r["provisional"] for r in rows):
        raise I.PlanningError("some cited figures are still provisional (YouTube's 48-72 h window); wait until they are final")
    compare.record_outcome(conn, comparison_id, verdict, source="published_results", basis=basis, actor=("person", person))


def lessons_for(conn, channel_id) -> list[dict]:
    """Lessons future planning should see for a channel, each with how much it rests on."""
    return [dict(r) | {"id": str(r["id"])} for r in conn.execute(
        "select l.id, l.statement, l.factor, l.scope, l.strength, l.tested, l.created_at from lesson l join experiment e on"
        " e.id = l.experiment_id where e.channel_id is not distinct from %s order by l.created_at desc", (channel_id,))]
