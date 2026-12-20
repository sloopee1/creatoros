"""Phase 7: the new production methods, each on the universal engine.

Generated video uses the SIMULATED provider (labelled stand-in clips, not generated footage). Capture
footage is an own-work test file made by phase7/fixtures/make_capture.py. 2D and 3D scenes are rendered
by CreatorOS's own local renderers.
"""
import json
import os
import pathlib
import subprocess
import sys

import pytest

from creatoros import db, storage
from creatoros.production import capture, engine, local, pipeline, registry
from creatoros.production.registry import STEPS, TREATMENTS

ROOT = pathlib.Path(__file__).parent.parent
FIX = ROOT / "phase7" / "fixtures"
SMALL = {"fps": 12, "width": 320, "height": 180}
OWNER = ("person", "owner")
registry.load_all()

HYBRID = """TITLE: Rings of light
C[title_card]: RINGS OF LIGHT
N[generated_video prompt="a lighthouse beam sweeping across a stormy sea" seconds=2]: Sailors once feared the dark coast.
N[scene3d scene=lens]: A ring of glass bent the light into one beam.
N[rig2d_scene scene=intro]: The keeper climbed the stairs each night.
N[capture_clip seg=climb]: This is the climb, from our own camera.
"""


def scenes():
    return json.loads((FIX / "scenes.json").read_text())


@pytest.fixture(scope="session")
def capfile(tmp_path_factory):
    p = tmp_path_factory.mktemp("cap") / "climb.mp4"
    subprocess.run([sys.executable, str(FIX / "make_capture.py"), str(p), "6"], check=True, capture_output=True)
    return str(p)


@pytest.fixture()
def M(conn, two_workspaces, tmp_path, capfile):
    ws = two_workspaces[0]["ws"]
    store = storage.LocalStore(tmp_path / "files", b"s" * 32)
    owner = str(two_workspaces[0]["owner"])
    with db.tenant(conn, ws):
        actor = ("person", owner)
        for n in ("hybrid_production", "capture_led", "character_animation", "coded_explainer", "editor_conform"):
            engine.save_pipeline(conn, pipeline.load_builtin(n), actor=actor)
        cap = capture.ingest(conn, store, ws, capfile, title="Stair climb (own camera)", capture_kind="camera",
                             rights_basis="own_work", evidence="Recorded by our own test script; we made it", actor=actor)
        capture.add_segment(conn, cap["asset_id"], "climb", 1.0, 3.5, actor=actor, note="the climb")
        capture.add_segment(conn, cap["asset_id"], "talk", 3.5, 5.0, actor=actor)
    wid = local.local_worker(conn, ws)
    return {"ws": ws, "store": store, "wid": wid, "cap": cap, "actor": actor, "two": two_workspaces, "conn": conn,
            "owner": owner}


def produce(M, pipeline_name, script, *, assets=None, params=None, extra=None, version=None):
    c = M["conn"]
    with db.tenant(c, M["ws"]):
        pid = engine.start(c, M["store"], M["ws"], pipeline=pipeline_name, version=version, title="t", script=script,
                           assets=assets or {}, params={**SMALL, **(params or {})}, extra_inputs=extra, actor=M["actor"])
    st = local.run(c, M["store"], M["ws"], pid, M["wid"], max_seconds=900)
    return pid, st


def rows(M, sql, *a):
    with db.tenant(M["conn"], M["ws"]):
        return M["conn"].execute(sql, a).fetchall()


def verify_capture(M):
    with db.tenant(M["conn"], M["ws"]):
        engine.verify_asset(M["conn"], M["cap"]["asset_id"], by="owner", decision="verified", note="own camera, checked")


# -- every method end to end in one video -------------------------------------------------------------------------

def test_one_video_uses_every_new_method_through_the_universal_engine(M):
    verify_capture(M)
    pid, st = produce(M, "hybrid_production", HYBRID, assets={"cap": M["cap"]["asset_id"]}, extra={"scenes": scenes()})
    p = rows(M, "select * from production where id = %s", pid)[0]
    assert p["status"] == "done", (st, p["status_reason"])
    # the simulated hero shot is a placeholder, so the best it can be is engineering complete, never production ready
    assert p["readiness"] == "engineering_complete" and any("placeholder" in r for r in p["readiness_reasons"]), \
        rows(M, "select check_id, evidence, location from check_result where production_id = %s and result = 'fail'", pid)
    plan = json.loads(open(M["store"]._path(M["ws"], rows(M, "select sha256 from artefact where production_id = %s and type ="
                                                          " 'render_plan'", pid)[0]["sha256"]), "rb").read())
    assert [s["treatment"] for s in plan["segments"]] == ["title_card", "generated_video", "scene3d", "rig2d_scene", "capture_clip"]
    assert {s["renderer"] for s in plan["segments"][1:]} == {"beat_clip"}          # one generic renderer for all of them
    steps = {r["node_id"]: r["step_id"] for r in rows(M, "select node_id, step_id from step_run where production_id = %s", pid)}
    assert {"hero", "scenes3d", "scenes2d", "cuts", "timeline", "render", "assemble", "qc"} <= set(steps)
    failed = rows(M, "select check_id, location, evidence from check_result where production_id = %s and result = 'fail'", pid)
    fails = {r["check_id"] for r in failed}
    assert fails == {"placeholder_content"}, failed
    # provenance and rights for every per-beat file
    media = rows(M, "select a.meta, a.provenance, s.rights_basis, s.source, s.placeholder, s.verification from artefact a"
                    " join asset s on s.id = a.asset_id where a.production_id = %s and a.type = 'beat_media'", pid)
    by = {m["meta"]["item"]: m for m in media}
    assert by["b02"]["source"] == "simulated_fixture" and by["b02"]["placeholder"] and by["b02"]["meta"]["simulated"]
    assert by["b03"]["source"] == "generated" and not by["b03"]["placeholder"]
    assert by["b05"]["source"] == "user_capture" and by["b05"]["rights_basis"] == "own_work"
    assert all(m["provenance"]["step"] in STEPS and m["provenance"]["inputs"] for m in media)
    req = rows(M, "select meta from artefact where production_id = %s and type = 'generation_request'", pid)
    assert len(req) == 1 and req[0]["meta"]["simulated"] is True
    out = os.environ.get("PHASE7_STILLS")
    if out:                                    # evidence: one still from the middle of every segment
        video = M["store"]._path(M["ws"], rows(M, "select sha256 from artefact where id = %s", p["final_artefact_id"])[0]["sha256"])
        for sg in plan["segments"]:
            mid = (sg["t0"] + sg["t1"]) / 2
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{mid:.2f}", "-i", str(video), "-frames:v", "1",
                            f"{out}/{sg['id']}-{sg['treatment']}.png"], check=True)
        subprocess.run(["cp", str(video), f"{out}/hybrid.mp4"], check=True)


def test_a_clip_shorter_than_its_line_holds_by_plan_and_is_not_a_frozen_picture_fault(M):
    script = HYBRID.replace("seconds=2]: Sailors once feared the dark coast.",
                            "seconds=0.5]: Sailors once feared the dark and rocky coast more than any storm at sea.")
    verify_capture(M)
    pid, _ = produce(M, "hybrid_production", script, assets={"cap": M["cap"]["asset_id"]}, extra={"scenes": scenes()})
    plan = json.loads(open(M["store"]._path(M["ws"], rows(M, "select sha256 from artefact where production_id = %s and type ="
                                                          " 'render_plan'", pid)[0]["sha256"]), "rb").read())
    hero = [s for s in plan["segments"] if s["treatment"] == "generated_video"][0]
    held = [r for r in plan["static_ranges"] if abs(r[0] - (hero["t0"] + 0.5)) < 0.05]
    assert held and held[0][1] == pytest.approx(hero["t1"], abs=0.01) and hero["t1"] - hero["t0"] > 2
    failed = rows(M, "select check_id, location, evidence from check_result where production_id = %s and result = 'fail'", pid)
    fails = {r["check_id"] for r in failed}
    assert "frozen_frames" not in fails and fails == {"placeholder_content"}, (failed, plan["segments"], plan["static_ranges"])


def test_a_provider_that_returns_the_wrong_format_is_refused(M, monkeypatch):
    from creatoros.production import providers
    real = providers.SimulatedFixture.generate

    def wrong(self, req, out):                        # answers at half the asked size
        return real(self, {**req, "width": req["width"] // 2, "height": req["height"] // 2}, out)
    monkeypatch.setattr(providers.SimulatedFixture, "generate", wrong)
    verify_capture(M)
    pid, _ = produce(M, "hybrid_production", HYBRID, assets={"cap": M["cap"]["asset_id"]}, extra={"scenes": scenes()})
    reason = rows(M, "select status_reason from production where id = %s", pid)[0]["status_reason"]
    assert "hero shot for b02 is 160x90, asked 320x180" in reason


def test_generated_video_records_its_request_and_refuses_unpriced_providers(M):
    pid, st = produce(M, "hybrid_production", HYBRID, assets={"cap": M["cap"]["asset_id"]}, extra={"scenes": scenes()},
                      params={"video_provider": "paid_video_api"})
    p = rows(M, "select * from production where id = %s", pid)[0]
    assert p["status"] == "blocked" and "no price is recorded" in p["status_reason"]
    run = rows(M, "select * from step_run where production_id = %s and node_id = 'hero'", pid)
    assert run[0]["status"] == "refused" and run[0]["task_id"] is None           # nothing was sent anywhere
    # the hero-shot step is optional: with it switched off, a script that still asks for a hero shot fails with a reason
    pid2, st2 = produce(M, "hybrid_production", HYBRID, assets={"cap": M["cap"]["asset_id"]}, extra={"scenes": scenes()},
                        params={"hero_shots": False})
    p2 = rows(M, "select * from production where id = %s", pid2)[0]
    assert p2["status"] == "failed" and "no media made for treatment generated_video" in p2["status_reason"]


# -- capture intake -----------------------------------------------------------------------------------------------

def test_capture_intake_measures_validates_and_refuses_what_it_cannot_vouch_for(M, tmp_path, capfile):
    c, cap = M["conn"], M["cap"]
    meta = cap["meta"]
    assert meta["duration"] == pytest.approx(6.0, abs=0.05) and (meta["width"], meta["height"]) == (640, 360)
    assert meta["fps"] == 30 and meta["audio_tracks"] == 1 and meta["audio"][0]["sample_rate"] == "48000"
    with db.tenant(c, M["ws"]):
        a = c.execute("select * from asset where id = %s", (cap["asset_id"],)).fetchone()
        assert a["source"] == "user_capture" and a["verification"] == "unverified" and a["rights_basis"] == "own_work"
        assert M["store"].exists(M["ws"], meta["preview_sha256"])                   # the contact sheet is stored
        segs = capture.segments(c, cap["asset_id"])
        assert [(s["name"], float(s["t_in"]), float(s["t_out"])) for s in segs] == [("climb", 1.0, 3.5), ("talk", 3.5, 5.0)]
        bad = [dict(path="https://www.youtube.com/watch?v=x", why="does not fetch"),
               dict(rights_basis="unknown", why="refused"), dict(rights_basis="commentary_claim", why="refused"),
               dict(evidence="mine", why="say what shows"), dict(capture_kind="stream_rip", why="capture kind")]
        for b in bad:
            args = dict(path=capfile, title="x", capture_kind="gameplay", rights_basis="own_work",
                        evidence="Recorded by us on our own console")
            why = b.pop("why")
            args.update(b)
            with pytest.raises(capture.CaptureError, match=why):
                capture.ingest(c, M["store"], M["ws"], args.pop("path"), actor=M["actor"], **args)
        junk = tmp_path / "broken.mp4"
        junk.write_bytes(open(capfile, "rb").read()[:20000])                      # a truncated file
        with pytest.raises((capture.CaptureError, RuntimeError)):
            capture.ingest(c, M["store"], M["ws"], str(junk), title="broken", capture_kind="gameplay",
                           rights_basis="own_work", evidence="Recorded by us on our own console", actor=M["actor"])
        with pytest.raises(capture.CaptureError, match="inside the file"):
            capture.add_segment(c, cap["asset_id"], "late", 5.0, 9.0, actor=M["actor"])
        with pytest.raises(Exception):
            capture.add_segment(c, cap["asset_id"], "climb", 0.0, 1.0, actor=M["actor"])     # names are unique per asset
    with db.tenant(c, M["ws"]):
        with pytest.raises(Exception, match="only a person"):
            capture.ingest(c, M["store"], M["ws"], capfile, title="x", capture_kind="gameplay", rights_basis="own_work",
                           evidence="Recorded by us on our own console", actor=("step", "scraper"))


CAPTURE = """TITLE: The climb
C[title_card]: THE CLIMB
N[capture_clip seg=climb]: The keeper starts up the stairs.
B[capture_bite seg=talk]: (the keeper speaks)
"""


def test_capture_led_production_uses_segments_and_its_rights_follow_the_footage(M):
    pid, _ = produce(M, "capture_led", CAPTURE, assets={"cap": M["cap"]["asset_id"]})
    p = rows(M, "select * from production where id = %s", pid)[0]
    assert p["status"] == "done" and p["readiness"] == "blocked"                    # footage not verified yet
    fail = {r["check_id"]: r for r in rows(M, "select * from check_result where production_id = %s and result = 'fail'", pid)}
    assert set(fail) == {"rights_records", "placeholder_content"} or set(fail) == {"rights_records"}
    assert all("unverified" in pr["why"] or "verified" in pr["why"] for pr in fail["rights_records"]["evidence"]["problems"])
    plan = json.loads(open(M["store"]._path(M["ws"], rows(M, "select sha256 from artefact where production_id = %s and"
                                                          " type = 'render_plan'", pid)[0]["sha256"]), "rb").read())
    bite = [s for s in plan["segments"] if s["treatment"] == "capture_bite"][0]
    assert bite["frames"] == round(1.5 * 12)                                       # as long as the segment
    assert [a for a in plan["audio"] if a["kind"] == "bite"][0]["beat"] == bite["beat"]   # with its own sound
    verify_capture(M)
    pid2, _ = produce(M, "capture_led", CAPTURE, assets={"cap": M["cap"]["asset_id"]})
    p2 = rows(M, "select * from production where id = %s", pid2)[0]
    assert p2["readiness"] in ("engineering_complete", "production_ready"), p2["readiness_reasons"]
    reused = {r["node_id"] for r in rows(M, "select node_id from step_run where production_id = %s and status = 'reused'", pid2)}
    assert {"cuts", "bites", "render"} <= reused                                    # the cache served the unchanged work
    with db.tenant(M["conn"], M["ws"]):
        engine.verify_asset(M["conn"], M["cap"]["asset_id"], by="owner", decision="rejected", note="licence withdrawn")
        with pytest.raises(engine.ProductionError, match="rejected"):
            engine.start(M["conn"], M["store"], M["ws"], pipeline="capture_led", title="t", script=CAPTURE,
                         assets={"cap": M["cap"]["asset_id"]}, params=SMALL, actor=M["actor"])


# -- rigged 2D and 3D ---------------------------------------------------------------------------------------------

ANIM = """TITLE: Keeper
C[title_card]: THE KEEPER
N[rig2d_scene scene=intro]: Every night the keeper climbed the tower and lit the lamp.
N[rig2d_scene scene=intro id=wave]: He waved to the boats.
"""


def test_rigged_2d_scenes_render_as_cached_segments_with_lip_sync(M):
    pid, _ = produce(M, "character_animation", ANIM, extra={"scenes": scenes()})
    p = rows(M, "select * from production where id = %s", pid)[0]
    assert p["status"] == "done" and p["readiness"] in ("engineering_complete", "production_ready"), p["readiness_reasons"]
    media = rows(M, "select meta from artefact where production_id = %s and type = 'beat_media'", pid)
    assert len(media) == 2 and all(m["meta"]["lip_sync"] and m["meta"]["characters"] == ["keeper"] for m in media)
    # changing one line re-renders that scene (its length follows the line) and nothing else that is unchanged
    pid2, _ = produce(M, "character_animation", ANIM.replace("He waved to the boats.", "He waved to every boat in the bay."),
                      extra={"scenes": scenes()})
    st = {(r["node_id"], r["item"]): r["status"] for r in rows(M, "select * from step_run where production_id = %s", pid2)}
    assert st[("voice", "b02")] == "reused" and st[("voice", "wave")] == "done"
    assert st[("render", "s001")] == "reused"                                       # the title card
    # a scene that names an undefined pose, rig or scene is refused with the reason
    bad = scenes()
    bad["scenes"]["intro"]["sequence"][1]["pose"] = "moonwalk"
    pid3, _ = produce(M, "character_animation", ANIM, extra={"scenes": bad})
    assert "pose 'moonwalk' is not defined" in rows(M, "select status_reason from production where id = %s", pid3)[0]["status_reason"]


SCENE3D = """TITLE: Lens
C[title_card]: THE LENS
N[scene3d scene=lens]: A ring of glass turns slowly in the light.
"""


def test_3d_scenes_render_through_the_worker_and_validate_their_settings(M):
    pid, _ = produce(M, "hybrid_production", SCENE3D, extra={"scenes": scenes()}, params={"hero_shots": False})
    p = rows(M, "select * from production where id = %s", pid)[0]
    assert p["status"] == "done" and p["readiness"] in ("engineering_complete", "production_ready"), p["readiness_reasons"]
    m = rows(M, "select meta from artefact where production_id = %s and type = 'beat_media'", pid)[0]["meta"]
    assert m["renderer"] == "builtin_raster" and m["objects"] == 3 and m["lights"] == 2 and m["triangles_drawn"] > 1000
    run = rows(M, "select * from step_run where production_id = %s and node_id = 'scenes3d'", pid)[0]
    assert run["metrics"]["measured"]["cpu_ms"] > 0 and run["metrics"]["worker_kind"] in ("home", "cloud", "rented")
    for change, why in ((lambda s: s["scenes3d"]["lens"]["objects"][0].update(mesh="teapot"), "mesh 'teapot'"),
                        (lambda s: s["scenes3d"]["lens"].update(lights=[]), "no lights"),
                        (lambda s: s["scenes3d"]["lens"]["objects"][1].update(material="gold"), "material 'gold'")):
        bad = scenes()
        change(bad)
        pidx, _ = produce(M, "hybrid_production", SCENE3D, extra={"scenes": bad}, params={"hero_shots": False})
        assert why in rows(M, "select status_reason from production where id = %s", pidx)[0]["status_reason"]
    pidb, _ = produce(M, "hybrid_production", SCENE3D, extra={"scenes": scenes()},
                      params={"hero_shots": False, "renderer3d": "blender"})
    assert "Blender is not installed" in rows(M, "select status_reason from production where id = %s", pidb)[0]["status_reason"]
