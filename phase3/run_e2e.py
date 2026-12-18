"""Phase 3 end-to-end run: both pipelines, real renders, on this machine.

Makes a throwaway database from the migrations, a local file store, registers the test assets with
their rights, saves both pipeline definitions, and runs one production through each with the
in-process worker. Copies the finished videos, timelines, check results and cost reports to OUT.

    python phase3/run_e2e.py OUT_DIR [--keep-db]
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import uuid

import psycopg

from creatoros import db, identity, storage
from creatoros.db.migrate import migrate
from creatoros.production import engine, local, pipeline

HERE = pathlib.Path(__file__).parent
ADMIN = os.environ.get("CREATOROS_TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:5433/postgres")


def setup(out: pathlib.Path):
    name = f"creatoros_p3_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN, autocommit=True) as a:
        a.execute(f'create database "{name}"')
    dsn = ADMIN.rpartition("/")[0] + "/" + name
    migrate(dsn)
    conn = db.connect(dsn)
    ws, owner = identity.create_workspace(conn, name="Phase 3 test", owner_email=f"p3-{uuid.uuid4().hex[:6]}@example.test",
                                          owner_name="Owner", is_sample=True)
    store = storage.LocalStore(out / "store", b"p" * 32)
    return name, conn, ws, owner, store


def export(conn, store, ws, prod, out: pathlib.Path, label: str) -> dict:
    with db.tenant(conn, ws):
        p = conn.execute("select * from production where id = %s", (prod,)).fetchone()
        arts = {(a["node_id"], a["slot"]): a for a in conn.execute(
            "select * from artefact where production_id = %s order by created_at", (prod,))}
        checks = conn.execute("select check_id, source, result, severity, location, evidence, repair from check_result"
                              " where production_id = %s order by source, check_id", (prod,)).fetchall()
        runs = conn.execute("select node_id, item, step_id, status, wall_ms, cpu_ms, cost from step_run where production_id = %s"
                            " order by created_at", (prod,)).fetchall()
        cost = engine.cost_report(conn, prod)
    d = out / label
    d.mkdir(parents=True, exist_ok=True)
    for (node, slot), fname in {("assemble", "video"): "video.mp4", ("timeline", "timeline"): "timeline.otio",
                                ("timeline", "plan"): "render_plan.json", ("captions", "captions"): "captions.srt",
                                ("qc", "report"): "quality_report.json", ("parse", "beats"): "beats.json"}.items():
        a = arts.get((node, slot))
        if a:
            with store.open(ws, a["sha256"]) as f, open(d / fname, "wb") as g:
                g.write(f.read())
    summary = {"production": str(prod), "status": p["status"], "status_reason": p["status_reason"],
               "readiness": p["readiness"], "readiness_reasons": p["readiness_reasons"],
               "checks": [dict(c) for c in checks], "cost": cost,
               "runs": {s: sum(1 for r in runs if r["status"] == s) for s in ("done", "reused", "failed", "refused", "queued")}}
    (d / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
    return summary


def register_assets(conn, store, ws, film: str):
    with db.tenant(conn, ws):
        film_id = engine.register_asset(conn, store, ws, film, kind="video", title="The Keeper (test episode)",
                                        source="own_work", rights_basis="own_work",
                                        source_ref="phase3/fixtures/make_source_film.py", creator="CreatorOS test fixture",
                                        permitted_usage="any use", verified_by="owner (test fixture made by code)",
                                        verified_note="Made by our own script; no third-party material")
        for name in ("clip_commentary", "narrated_documentary"):
            engine.save_pipeline(conn, pipeline.load_builtin(name), actor=("person", "owner"))
    return film_id


def run(conn, store, ws, wid, **kw):
    with db.tenant(conn, ws):
        prod = engine.start(conn, store, ws, **kw)
    t0 = time.time()
    st = local.run(conn, store, ws, prod, wid)
    return prod, st, time.time() - t0


def main():
    out = pathlib.Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    name, conn, ws, owner, store = setup(out)
    film = out / "keeper.mp4"
    if not film.exists():
        subprocess.run([sys.executable, str(HERE / "fixtures" / "make_source_film.py"), str(film)], check=True)
    film_id = register_assets(conn, store, ws, str(film))
    wid = local.local_worker(conn, ws)
    res = {}
    prod, st, secs = run(conn, store, ws, wid, pipeline="clip_commentary", title="The Keeper Was Lying",
                         script=(HERE / "fixtures" / "clip_commentary_script.txt").read_text(), assets={"film": film_id})
    res["clip"] = {"status": st, "seconds": round(secs, 1), **export(conn, store, ws, prod, out, "clip_commentary")}
    prod2, st2, secs2 = run(conn, store, ws, wid, pipeline="narrated_documentary", title="How One Lens Changed Every Lighthouse",
                            script=(HERE / "fixtures" / "documentary_script.txt").read_text(),
                            research=json.loads((HERE / "fixtures" / "documentary_research.json").read_text()), assets={})
    res["documentary"] = {"status": st2, "seconds": round(secs2, 1), **export(conn, store, ws, prod2, out, "narrated_documentary")}
    # change one beat and measure what runs again
    old = (HERE / "fixtures" / "clip_commentary_script.txt").read_text()
    line = "N[footage from=film shots=4,5]: Someone trimmed that wick tonight, and the only person in the tower is him."
    assert line in old
    new = old.replace(line, "N[footage from=film shots=4,5]: Someone trimmed that wick tonight. Only one person was in that tower.")
    with db.tenant(conn, ws):
        rev = engine.revise(conn, store, ws, prod, script=new)
    t0 = time.time()
    st3 = local.run(conn, store, ws, rev, wid)
    secs3 = time.time() - t0
    res["clip_changed_beat"] = {"status": st3, "seconds": round(secs3, 1), **export(conn, store, ws, rev, out, "clip_commentary_rev2")}
    with db.tenant(conn, ws):
        rows = conn.execute("select node_id, item, status from step_run where production_id = %s order by node_id, item", (rev,)).fetchall()
        segs_new = [r["item"] for r in rows if r["node_id"] == "render" and r["status"] == "done"]
        segs_reused = [r["item"] for r in rows if r["node_id"] == "render" and r["status"] == "reused"]
        by_node = {}
        for r in rows:
            by_node.setdefault(r["node_id"], {"done": 0, "reused": 0})
            by_node[r["node_id"]][r["status"]] = by_node[r["node_id"]].get(r["status"], 0) + 1
        plan_old = json.loads((out / "clip_commentary" / "render_plan.json").read_text())
        plan_new = json.loads((out / "clip_commentary_rev2" / "render_plan.json").read_text())
    changed_beats = sorted({s["beat"] for s in plan_new["segments"] if s["id"] in segs_new})
    (out / "change_one_beat.json").write_text(json.dumps({
        "changed": "beat b06 narration text (clip commentary)", "first_render_seconds": res["clip"]["seconds"],
        "revision_seconds": round(secs3, 1), "per_node": by_node, "segments_rendered_again": segs_new,
        "segments_reused": segs_reused, "beats_of_rerendered_segments": changed_beats,
        "segments_before": len(plan_old["segments"]), "segments_after": len(plan_new["segments"])}, indent=1))
    print(json.dumps({"per_node": by_node, "rerendered": segs_new, "beats": changed_beats}, indent=0))
    (out / "run.json").write_text(json.dumps({k: {x: v[x] for x in ("status", "seconds", "readiness", "runs")} for k, v in res.items()},
                                             indent=1, default=str))
    print(json.dumps({k: {x: v[x] for x in ("status", "seconds", "readiness", "readiness_reasons", "runs")} for k, v in res.items()},
                     indent=1, default=str))
    if "--keep-db" not in sys.argv:
        conn.close()
        with psycopg.connect(ADMIN, autocommit=True) as a:
            a.execute(f'drop database "{name}" with (force)')
    else:
        print("database", name, "workspace", ws)


if __name__ == "__main__":
    main()
