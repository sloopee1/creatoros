"""Per-video pipeline recommender: transparent rules, every figure labelled measured, estimate or unknown.

Each saved pipeline carries a "profile" in its definition (formats it suits, what it needs, its rights risk).
Time comes from this workspace's finished productions when there are any (measured), otherwise from the
registered step runtimes (estimate). Money: what was actually spent (measured), and, for any step that would
use a paid provider, that provider's per-unit list estimate, flagged as a dependency that the current budget
refuses. Nothing here invents a production cost.
"""
from __future__ import annotations

from .engine import rights_problems
from .registry import STEPS, load_all

RISK = {"low": 0, "medium": 1, "high": 2}


def _measured(conn, pipeline_name):
    rows = conn.execute(
        "select p.id, p.params, (select coalesce(sum(wall_ms), 0) from step_run s where s.production_id = p.id and s.status = 'done') as wall,"
        " (select coalesce(sum((cost->>'actual_micros')::bigint), 0) from step_run s where s.production_id = p.id) as spent,"
        " (select (meta->>'frames')::int from artefact a where a.production_id = p.id and a.node_id = 'assemble' and a.slot = 'video'"
        "   order by created_at desc limit 1) as frames"
        " from production p join pipeline_definition d on d.id = p.pipeline_id"
        " where d.name = %s and p.status = 'done' and p.parent_id is null", (pipeline_name,)).fetchall()
    rows = [r for r in rows if r["frames"]]
    if not rows:
        return None
    secs_video = sum(r["frames"] / int(r["params"].get("fps", 24)) for r in rows)
    return {"productions": len(rows), "work_seconds_per_video_minute": round(float(sum(r["wall"] for r in rows)) / 1000 / (secs_video / 60), 1),
            "money_spent_usd": float(sum(r["spent"] for r in rows)) / 1e6, "basis": "measured on this workspace's finished productions"}


def paid_dependencies(body: dict) -> list[dict]:
    """Steps that, with the pipeline's default settings, would call a paid provider."""
    load_all()
    params = body.get("params", {})
    out = []
    for n in body["nodes"]:
        spec = STEPS.get(n["step"])
        if spec is None or "by_config" not in spec.cost:
            continue
        key = spec.cost["by_config"]
        v = n.get("config", {}).get(key, spec.config[key].default)
        if isinstance(v, dict) and "param" in v:
            v = params.get(v["param"])
        opt = spec.cost["options"].get(v, {})
        if opt.get("kind") == "paid_api":
            out.append({"node": n["id"], "step": spec.id, "provider": v, "usd_per_unit_estimate": opt["usd_per_run_estimate"],
                        "basis": opt["basis"]})
    return out


def _estimated_seconds(body) -> float:
    from .pipeline import compile as comp
    return sum(STEPS[n.step].expected_runtime_s for n in comp(body).order)


def recommend(conn, concept: dict) -> dict:
    """concept: {format, needs_show_footage, minutes, rights_risk_tolerance}. Compares every saved pipeline."""
    from .. import finance
    fmt = concept.get("format", "explainer")
    tol = RISK.get(concept.get("rights_risk_tolerance", "low"), 0)
    minutes = float(concept.get("minutes") or 8)
    latest = {}
    for r in conn.execute("select name, version, body from pipeline_definition order by name, version"):
        latest[r["name"]] = r
    assets = conn.execute("select * from asset where source <> 'generated'").fetchall()
    footage_ok = [a for a in assets if a["kind"] == "video" and not rights_problems(a)]
    images_ok = [a for a in assets if a["kind"] == "image" and not rights_problems(a)]
    room = finance.headroom(conn, "USD") / finance.MICROS
    out = []
    for name, r in latest.items():
        prof = r["body"].get("profile", {})
        reasons, tradeoffs, score, blocked = [], [], 0, []
        if fmt in prof.get("formats", []):
            score += 3
            reasons.append(f"made for '{fmt}' videos")
        else:
            reasons.append(f"not designed for '{fmt}' videos")
            tradeoffs.append("format mismatch")
        risk = prof.get("rights_risk", "medium")
        rights = {"risk": risk, "needs": []}
        if RISK[risk] > tol:
            score -= 3
            reasons.append(f"rights risk {risk} is above the tolerance set")
        else:
            reasons.append(f"rights risk {risk}")
        if prof.get("needs_footage"):
            rights["needs"].append("source footage with a verified rights record")
            if not footage_ok:
                blocked.append("no footage with verified rights in the asset registry")
            if concept.get("needs_show_footage") is False:
                score -= 1
                tradeoffs.append("uses footage the idea does not need")
        elif concept.get("needs_show_footage"):
            score -= 2
            reasons.append("the idea needs show footage; this pipeline uses none")
            tradeoffs.append("cannot show the scenes the idea is about")
        if prof.get("needs_images"):
            rights["needs"].append("still images with verified rights records")
            if not images_ok:
                blocked.append("no images with verified rights in the asset registry")
        paid = paid_dependencies(r["body"])
        for p in paid:
            if float(p["usd_per_unit_estimate"]) > room:
                blocked.append(f"{p['step']} uses {p['provider']} (paid, about US${p['usd_per_unit_estimate']} per unit, estimate);"
                               f" the monthly budget left is US${room:.2f}")
        m = _measured(conn, name)
        if m:
            time = {"work_minutes": round(m["work_seconds_per_video_minute"] * minutes / 60, 1), "kind": "estimate from measurements",
                    "basis": f"{m['work_seconds_per_video_minute']} s of work per video minute, measured over {m['productions']}"
                             f" production(s), times {minutes:g} minutes"}
        else:
            secs = _estimated_seconds(r["body"])
            time = {"work_minutes": round(secs * minutes / 60, 1), "kind": "estimate, not measured",
                    "basis": f"registered step runtimes ({secs:.0f} s per video minute) times {minutes:g} minutes; no finished production yet"}
        cost = {"actual_spent_usd": m["money_spent_usd"] if m else None,
                "actual_basis": "measured" if m else "no production yet",
                "paid_dependencies": paid,
                "note": "local steps cost no provider money; paid steps show list-price estimates and are refused at a US$0 cap"}
        if prof.get("quality_note"):
            tradeoffs.append(prof["quality_note"])
        out.append({"pipeline": f"{name} v{r['version']}", "score": score if not blocked else None, "blocked_by": blocked,
                    "reasons": reasons, "tradeoffs": tradeoffs, "rights": rights, "time": time, "cost": cost,
                    "steps": len(r["body"]["nodes"])})
    out.sort(key=lambda x: (x["score"] is None, -(x["score"] or 0), x["time"]["work_minutes"]))
    pick = next((x for x in out if x["score"] is not None), None)
    return {"recommended": pick["pipeline"] if pick else None, "options": out,
            "why": (f"{pick['pipeline']}: " + "; ".join(pick["reasons"])) if pick else "no pipeline can run this idea now",
            "method": "transparent rules over each pipeline's profile and this workspace's measurements; no model involved"}


def for_idea(conn, idea) -> dict:
    return recommend(conn, {"format": idea["format"], "needs_show_footage": idea["needs_show_footage"],
                            "minutes": float(idea["target_minutes"] or 8),
                            "rights_risk_tolerance": "high" if idea["needs_show_footage"] else "low"})
