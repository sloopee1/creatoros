"""Evaluation gates for prompts and models.

An evaluation set is a versioned list of cases for one role: known-good inputs that must not produce a serious
finding, and known-bad inputs where named problems must be found. A prompt version (text plus model) is run
against the newest set; results are scored by code, never by the model's own confidence. Only a version that
passed every mandatory case may be promoted, and only by a person. The database refuses anything else, and the
previous production version is kept, retired, not deleted.
"""
from __future__ import annotations

import hashlib

from psycopg.types.json import Jsonb

from .. import audit
from . import common as C
from .findings import validate_model_findings

SEV = {"minor": 1, "major": 2, "critical": 3}


def create_set(conn, role, cases: list[dict], *, person) -> str:
    C.ask(conn, "eval.set.create", ("person", person), role=role)
    for c in cases:
        if c.get("label") not in ("good", "bad") or "input" not in c or "id" not in c:
            raise C.ReviewError("each case needs an id, a label (good or bad) and an input")
        if c["label"] == "bad" and not c.get("expect", {}).get("must_find"):
            raise C.ReviewError(f"bad case {c['id']} must say what has to be found")
    if not any(c["label"] == "good" for c in cases) or not any(c["label"] == "bad" for c in cases):
        raise C.ReviewError("a set needs at least one known-good and one known-bad case")
    v = conn.execute("select coalesce(max(version), 0) + 1 as v from eval_set where role = %s", (role,)).fetchone()["v"]
    sid = conn.execute("insert into eval_set (workspace_id, role, version, cases, author_kind, author_ref) values"
                       " (app_workspace(), %s, %s, %s, 'person', %s) returning id", (role, v, Jsonb(cases), person)).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=person, action="eval.set_created", subject=role,
                 detail={"version": v, "cases": len(cases)})
    return str(sid)


def create_prompt(conn, role, model, text, *, person) -> str:
    C.ask(conn, "prompt.create", ("person", person), role=role)
    v = conn.execute("select coalesce(max(version), 0) + 1 as v from prompt_version where role = %s and model = %s",
                     (role, model)).fetchone()["v"]
    pid = conn.execute("insert into prompt_version (workspace_id, role, version, model, prompt_text, prompt_sha256, author_kind,"
                       " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'person', %s) returning id",
                       (role, v, model, text, hashlib.sha256(text.encode()).hexdigest(), person)).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=person, action="prompt.created", subject=role,
                 detail={"version": v, "model": model})
    return str(pid)


def score(case: dict, raw: dict) -> dict:
    inp = case["input"]
    kept, refused = validate_model_findings(raw, beats={b["id"] for b in inp.get("beats", [])},
                                            segments={s["id"] for s in inp.get("segments", [])},
                                            frame_ids={f["frame_id"] for f in inp.get("frames", [])},
                                            duration=float(inp.get("duration", 1e9)))
    exp = case.get("expect", {})
    why = []
    for m in exp.get("must_find", []):
        if not any(f["category"] == m["category"] and (not m.get("beat_id") or f.get("beat_id") == m["beat_id"])
                   for f in kept):
            why.append(f"missed {m['category']}" + (f" at {m['beat_id']}" if m.get("beat_id") else ""))
    worst = exp.get("max_severity", "minor" if case["label"] == "good" else "critical")
    over = [f for f in kept if SEV[f["severity"]] > SEV[worst]]
    if over:
        why.append(f"{len(over)} finding(s) above {worst} on a {case['label']} case")
    if refused:
        why.append(f"{len(refused)} claim(s) cited things it was not given")
    return {"case": case["id"], "label": case["label"], "mandatory": case.get("mandatory", True), "pass": not why,
            "why": why, "kept": len(kept), "refused": len(refused)}


def run(conn, prompt_id, *, caller, actor=("step", "review.evals")) -> dict:
    """Run a prompt version over the newest evaluation set for its role. `caller(prompt, model, input)` returns the
    model's raw JSON, so the same scorer serves a real local model and a recorded fixture."""
    pv = conn.execute("select * from prompt_version where id = %s", (prompt_id,)).fetchone()
    es = conn.execute("select * from eval_set where role = %s order by version desc limit 1", (pv["role"],)).fetchone()
    if es is None:
        raise C.ReviewError(f"no evaluation set exists for {pv['role']}")
    C.ask(conn, "eval.run", actor, subject_id=str(prompt_id))
    results = []
    for case in es["cases"]:
        try:
            raw = caller(pv["prompt_text"], pv["model"], case["input"])
            results.append(score(case, raw))
        except Exception as e:                       # a crash is a failure, recorded, not a pass
            results.append({"case": case["id"], "label": case["label"], "mandatory": case.get("mandatory", True),
                            "pass": False, "why": [f"error: {type(e).__name__}: {str(e)[:200]}"]})
    failures = [r for r in results if r["mandatory"] and not r["pass"]]
    prod = conn.execute("select * from prompt_version where role = %s and status = 'production'", (pv["role"],)).fetchone()
    comparison = {}
    if prod is not None and prod["id"] != pv["id"]:
        last = conn.execute("select results from eval_run where prompt_version_id = %s and eval_set_id = %s order by created_at"
                            " desc limit 1", (prod["id"], es["id"])).fetchone()
        if last:
            before = {r["case"]: r["pass"] for r in last["results"]}
            comparison = {"against": f"v{prod['version']} {prod['model']}",
                          "newly_failing": [r["case"] for r in results if before.get(r["case"]) and not r["pass"]],
                          "newly_passing": [r["case"] for r in results if before.get(r["case"]) is False and r["pass"]]}
    rid = conn.execute("insert into eval_run (workspace_id, prompt_version_id, eval_set_id, model, results, passed, failures,"
                       " compared_with, comparison, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s,"
                       " %s, %s, %s, %s) returning id",
                       (prompt_id, es["id"], pv["model"], Jsonb(results), not failures, Jsonb(failures),
                        prod["id"] if prod else None, Jsonb(comparison), *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="eval.run", subject=str(prompt_id),
                 detail={"set": f"{es['role']} v{es['version']}", "passed": not failures, "failures": len(failures)})
    return {"run": str(rid), "passed": not failures, "results": results, "comparison": comparison}


def promote(conn, prompt_id, *, person, note="") -> None:
    pv = conn.execute("select * from prompt_version where id = %s", (prompt_id,)).fetchone()
    d = C.ask(conn, "prompt.promote", ("person", person), subject_id=str(prompt_id))
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, policy_decision_id, author_kind,"
                 " author_ref) values (app_workspace(), 'prompt_promotion', %s, 'approved', %s, %s, 'person', %s)",
                 (prompt_id, note, d.id, person))
    conn.execute("update prompt_version set status = 'retired' where role = %s and status = 'production'", (pv["role"],))
    conn.execute("update prompt_version set status = 'production' where id = %s", (prompt_id,))
    audit.append(conn, actor_kind="person", actor_ref=person, action="prompt.promoted", subject=str(prompt_id),
                 detail={"role": pv["role"], "version": pv["version"], "model": pv["model"]})
