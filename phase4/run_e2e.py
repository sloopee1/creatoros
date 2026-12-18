"""Phase 4 end-to-end run on a throwaway database: ideas -> evidence -> comparisons -> ranking -> pipeline choice ->
calendar at 4 channels x 3 uploads a week -> treatment plan -> production -> packaging lab -> experiment record.

Everything is sample data in a sample workspace, labelled as such. No YouTube account is touched.
    python phase4/run_e2e.py OUT_DIR
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import uuid

import psycopg
from PIL import Image, ImageDraw

from creatoros import db, identity, storage
from creatoros.db.migrate import migrate
from creatoros.planning import capacity, compare, experiments, ideas as I, packaging as P, treatments as T
from creatoros.production import engine, local, pipeline, recommend, registry

ROOT = pathlib.Path(__file__).resolve().parent.parent
ADMIN = os.environ.get("CREATOROS_TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:5433/postgres")
SCRIPT = (ROOT / "phase3/fixtures/clip_script.txt")
ACT = ("person", "hamdan (sample run)")


def log(f, title, obj):
    f.write(f"\n## {title}\n{json.dumps(obj, indent=1, default=str)}\n")
    print("-", title)


def thumb(path, colour, text, rect=False):
    im = Image.new("RGB", (1280, 720), (18, 18, 28))
    d = ImageDraw.Draw(im)
    (d.rectangle if rect else d.ellipse)((640, 120, 1180, 640), fill=colour)
    d.rectangle((60, 500, 620, 680), fill=(250, 250, 250))
    d.text((90, 570), text, fill=(0, 0, 0))
    im.save(path)
    return str(path)


def main(out):
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    registry.load_all()
    name = f"creatoros_p4_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN, autocommit=True) as a:
        a.execute(f'create database "{name}"')
    dsn = ADMIN.rpartition("/")[0] + "/" + name
    try:
        migrate(dsn)
        conn = db.connect(dsn)
        ws, owner = identity.create_workspace(conn, name="Phase 4 sample", owner_email=f"p4-{uuid.uuid4().hex[:6]}@example.test",
                                              owner_name="Owner", is_sample=True)
        store = storage.LocalStore(out / "store", b"p" * 32)
        film = out / "keeper.mp4"
        subprocess.run([sys.executable, str(ROOT / "phase3/fixtures/make_source_film.py"), str(film)], check=True)
        with db.tenant(conn, ws):
            chans = [identity.create_channel(conn, name=n, actor_ref=str(owner), is_sample=True)
                     for n in ("Character Trial", "Arc Recap", "Lore Drop", "The Whole Show")]
            fid = engine.register_asset(conn, store, ws, str(film), kind="video", title="The Keeper (test episode)",
                                        source="own_work", rights_basis="own_work", verified_by="owner",
                                        verified_note="made by our own script")
            for n in ("clip_commentary", "narrated_documentary", "still_image_story", "generated_hybrid"):
                engine.save_pipeline(conn, pipeline.load_builtin(n), actor=ACT)
        wid = local.local_worker(conn, ws)
        f = open(out / "run.md", "w")
        f.write("# Phase 4 end-to-end run (sample data, sample workspace)\n")

        # 1. a real production, so the recommender and the calendar have a measured render time
        script = SCRIPT.read_text() if SCRIPT.exists() else None
        with db.tenant(conn, ws):
            i0 = I.create(conn, actor=ACT, working_title="Why the Keeper Lied", format="commentary", channel_id=chans[0],
                          needs_show_footage=True, target_minutes=10, description="The keeper lied about the lamp",
                          topic="lighthouse keeper")
            from tests.test_production import CLIP
            plan0 = T.build(conn, i0, CLIP, "clip_commentary", assets={"film": fid}, actor=ACT)
            log(f, "Treatment plan v1 (per beat)", T.plan(conn, plan0))
            b = T.plan(conn, plan0)["beats"][2]["beat_id"]
            plan1 = T.change_treatment(conn, plan0, b, "text_on_screen", actor=ACT)
            log(f, "Treatment changed on one beat -> plan v2", {k: v for k, v in T.plan(conn, plan1).items() if k != "beats"}
                | {"changed_beat": next(x for x in T.plan(conn, plan1)["beats"] if x["beat_id"] == b)})
            plan2 = T.build(conn, i0, CLIP, "clip_commentary", assets={"film": fid}, actor=ACT)     # back to footage
            I.set_status(conn, i0, "ready", actor=ACT)
            I.approve(conn, "idea", i0, person="hamdan")
            rec = recommend.for_idea(conn, I.get(conn, i0))
            log(f, "Pipeline recommender: every saved pipeline for one idea (before any production)", rec)
            I.approve(conn, "pipeline_choice", i0, person="hamdan", detail={"pipeline": rec["recommended"]}, ai_recommended=True)
            T.approve(conn, plan2, person="hamdan")
            prod = T.produce(conn, store, ws, plan2, person="hamdan")
        st = local.run(conn, store, ws, prod, wid, max_seconds=900)
        with db.tenant(conn, ws):
            log(f, "Production from the approved plan", {"production": prod, "status": st,
                                                         "idea_status": I.get(conn, i0)["status"]})
            log(f, "Recommender after one measured production", recommend.for_idea(conn, I.get(conn, i0))["options"][:2])

            # 2. ideas, evidence, comparisons, ranking
            titles = ["The lamp nobody lit", "Every lie the keeper told", "Who climbed the stairs", "The keeper's last log",
                      "Forty years of silence", "The second keeper", "Why the light changed colour", "The missing logbook"]
            ids = []
            for k, t in enumerate(titles):
                x = I.create(conn, actor=ACT, working_title=t, format="commentary", channel_id=chans[k % 4], target_minutes=10,
                             needs_show_footage=True, description=t, topic="lighthouse keeper")
                cl = I.add_claim(conn, x, f"{t}: the scene exists in the source episode", actor=ACT)
                if k % 3 != 2:
                    I.add_evidence(conn, x, actor=ACT, type="observed_fact", statement="Scene confirmed in the episode",
                                   source="The Keeper test episode", source_ref=f"keeper.mp4 {10 + k}s", verification="verified",
                                   claim_id=cl)
                I.add_evidence(conn, x, actor=ACT, type="human_judgement", statement="Strong mystery hook", confidence="medium")
                I.set_status(conn, x, "ready", actor=ACT)
                ids.append(x)
            try:
                I.add_evidence(conn, ids[0], actor=ACT, type="ai_hypothesis", statement="This will get 1M views", confidence="high")
            except I.PlanningError as e:
                log(f, "Refused: an unsupported number from a hypothesis", str(e))
            sg = compare.suggest(conn, ids[0], ids[2])
            log(f, "Assistant suggestion (counts for nothing until adopted)", sg)
            order = [0, 1, 3, 4, 2, 5, 6, 7]                 # the sample person's preference order, for the demo
            pairs = [(order[k], order[k + 1]) for k in range(7)] + [(order[k], order[k + 2]) for k in range(6)] + [(0, 7), (1, 6)]
            for a_, b_ in pairs:
                compare.record(conn, ids[a_], ids[b_], "a", f"Sample judgement: '{titles[a_]}' has the stronger mystery.",
                               person="hamdan")
            compare.record(conn, ids[5], ids[2], "a", "Sample judgement that contradicts an earlier one.", person="hamdan")
            rk = compare.ranking(conn)
            log(f, "Ranking with uncertainty, conflicts and what to compare next", rk)
            log(f, "Why one idea is above another", compare.explain(conn, ids[0], ids[1]))

            # 3. calendar: 4 channels x 3 a week
            for c in chans:
                capacity.set_target(conn, c, 3, actor=ACT)
            more = []
            for k in range(13):
                x = I.create(conn, actor=ACT, working_title=f"Calendar sample {k + 1}", format="commentary",
                             channel_id=chans[k % 4], target_minutes=10)
                I.set_status(conn, x, "ready", actor=ACT)
                I.approve(conn, "idea", x, person="hamdan")
                I.approve(conn, "pipeline_choice", x, person="hamdan", detail={"pipeline": rec["recommended"]})
                more.append(x)
            day = capacity.week_of(dt.date.today()) + dt.timedelta(days=14 + 2)
            results = []
            for k, x in enumerate(more):
                try:
                    r = capacity.schedule(conn, x, day + dt.timedelta(days=k % 3), actor=ACT)
                    results.append({"idea": k + 1, "scheduled": True, "warnings": r["warnings"]})
                except capacity.CapacityError as e:
                    results.append({"idea": k + 1, "scheduled": False, "refused": str(e)})
            log(f, "Scheduling 13 videos into one week (target 12: 4 channels x 3)", results)
            log(f, "Workload of one video", capacity.workload(conn, more[0]))
            log(f, "Calendar", capacity.calendar(conn, day, 2))

            # 4. packaging lab
            ts = [P.add_title(conn, i0, t, actor=ACT) for t in (
                "Why the Keeper Lied About the Lamp", "The Keeper Lied About the Lamp Why",
                "Why The Keeper REALLY Lied About The Lamp", "Nobody Climbed These Stairs in Forty Years",
                "The Keeper Died in 1987 and Was Banned")]
            th = [P.add_thumbnail(conn, store, ws, i0, thumb(out / f"t{k}.png", c, txt, r), actor=ACT, subject=s,
                                  overlay_text=txt, overlay_box=[0.05, 0.69, 0.44, 0.25]) for k, (c, txt, r, s) in enumerate([
                                      ((230, 60, 40), "HE LIED", False, "keeper lamp"),
                                      ((40, 90, 230), "HE LIED", False, "keeper lamp"),
                                      ((240, 200, 30), "40 YEARS", True, "empty stairs")])]
            log(f, "Title checks (first variant)", conn.execute("select checks from title_variant where id = %s",
                                                                 (ts[0],)).fetchone()["checks"])
            log(f, "Thumbnail checks (first variant)", conn.execute("select checks->'checks' as c from thumbnail_variant"
                                                                     " where id = %s", (th[0],)).fetchone()["c"])
            log(f, "Distinctness across all variants", P.distinct_set(conn, i0))
            try:
                P.override(conn, th[0], th[1], "colour_swap", person="hamdan", reason="Colour is the variable we want to test")
                log(f, "Override recorded for a colour-swap warning", "ok")
            except I.PlanningError as e:
                log(f, "Override refused", str(e))
            log(f, "Context test: honest title + thumbnail", P.context_test(conn, ts[0], th[0], actor=ACT))
            log(f, "Context test: misleading title", P.context_test(conn, ts[4], th[0], actor=ACT))

            # 5. experiment
            e = experiments.create(conn, i0, objective="Mystery question title against a factual title", tests="title",
                                   a={"title": ts[0]}, b={"title": ts[3]}, actor=ACT)
            experiments.approve(conn, e, person="hamdan")
            try:
                experiments.set_status(conn, e, "running", person="hamdan")
            except I.PlanningError as x:
                log(f, "Experiment cannot run", str(x))
            r = experiments.record_result(conn, e, source="first_party_analytics", outcome="inconclusive", metrics={},
                                          evidence_ref="sample: no publication", limitations="Sample run; nothing was published.",
                                          person="hamdan")
            log(f, "Inconclusive result teaches nothing", {"lesson": experiments.learn(conn, r, factor="title_style",
                                                                                      statement="Not applicable here.",
                                                                                      person="hamdan")})
        f.close()
        print("wrote", out / "run.md")
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as a:
            a.execute(f'drop database if exists "{name}" with (force)')


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    main(sys.argv[1])
