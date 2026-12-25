"""Phase 3: the universal production engine, both pipelines, and every deliberate defect."""
import json
import os
import pathlib
import subprocess
import sys
import time

import opentimelineio as otio
import psycopg
import pytest

from creatoros import broker, db, finance, policy, storage
from creatoros.production import checks, engine, local, pipeline, registry, timeline
from creatoros.production.registry import STEPS, ConfigField
from creatoros.production.steps_common import parse_script

ROOT = pathlib.Path(__file__).parent.parent
FIX = ROOT / "phase3" / "fixtures"
SMALL = {"fps": 12, "width": 320, "height": 180}
registry.load_all()

CLIP = """TITLE: Test
C[title_card label="TEST"]: THE KEEPER
N[footage from=film shots=1 motion=push]: Everyone trusts the keeper.
B[bite from=film at=11.7-15.4]: Nobody has climbed these stairs in forty years.
N[footage from=film shots=3]: Yet the lamp is lit.
N[footage from=film shots=5,6]: Someone trimmed the wick tonight.
"""
DOC = """TITLE: Lens
C[title_card]: THE LENS
N[generated_image scene=lighthouse seed=2 src=r1]: Lighthouses once burned fires.
N[generated_image scene=lens src=r2]: Fresnel proposed rings of glass in 1822.
N[chart data="Idea:1822,First light:1823" title="Dates" src=r2,r3]: It was installed the next year.
"""


@pytest.fixture(scope="session")
def film(tmp_path_factory):
    p = tmp_path_factory.mktemp("film") / "keeper.mp4"
    subprocess.run([sys.executable, str(FIX / "make_source_film.py"), str(p)], check=True, capture_output=True)
    return str(p)


@pytest.fixture()
def env(conn, two_workspaces, tmp_path, film):
    ws = two_workspaces[0]["ws"]
    store = storage.LocalStore(tmp_path / "files", b"s" * 32)
    with db.tenant(conn, ws):
        film_id = engine.register_asset(conn, store, ws, film, kind="video", title="The Keeper", source="own_work",
                                        rights_basis="own_work", verified_by="owner", verified_note="made by our script")
        for n in ("clip_commentary", "narrated_documentary"):
            engine.save_pipeline(conn, pipeline.load_builtin(n), actor=("person", "t"))
    wid = local.local_worker(conn, ws)
    return {"ws": ws, "store": store, "film": film_id, "wid": wid, "two": two_workspaces}


def research():
    return json.loads((FIX / "documentary_research.json").read_text())


def produce(conn, env, kind="clip", script=None, params=None, assets=None, **kw):
    with db.tenant(conn, env["ws"]):
        if kind == "clip":
            pid = engine.start(conn, env["store"], env["ws"], pipeline="clip_commentary", title="t", script=script or CLIP,
                               assets=assets if assets is not None else {"film": env["film"]}, params={**SMALL, **(params or {})})
        else:
            pid = engine.start(conn, env["store"], env["ws"], pipeline="narrated_documentary", title="d", script=script or DOC,
                               research=kw.get("research", research()), params={**SMALL, **(params or {})})
    st = local.run(conn, env["store"], env["ws"], pid, env["wid"], max_seconds=600)
    return pid, st


def prod_row(conn, env, pid):
    with db.tenant(conn, env["ws"]):
        return conn.execute("select * from production where id = %s", (pid,)).fetchone()


def failed_checks(conn, env, pid):
    with db.tenant(conn, env["ws"]):
        return {r["check_id"]: r for r in conn.execute("select * from check_result where production_id = %s and result = 'fail'", (pid,))}


def runs(conn, env, pid, node=None):
    with db.tenant(conn, env["ws"]):
        q = "select * from step_run where production_id = %s" + (" and node_id = %s" if node else "")
        return conn.execute(q, (pid, node) if node else (pid,)).fetchall()


# -- 1. registered steps --------------------------------------------------------------------------

def test_every_step_is_fully_described():
    for s in STEPS.values():
        assert s.name and s.description and s.version >= 1 and s.retry["max_attempts"] >= 1
        assert s.on_failure in ("stop", "block") and s.expected_runtime_s > 0 and s.resources["tags"]
        assert s.cost.get("kind") or "by_config" in s.cost
        assert len(s.code_hash) == 16
        if s.fan_out:
            assert s.item_fields


def test_registration_refuses_unknown_types_old_versions_and_vague_fan_out():
    with pytest.raises(ValueError, match="unknown artefact type"):
        registry.step("x.bad", name="x", description="x", inputs={"a": "no_such_type"}, outputs={})(lambda c: {})
    with pytest.raises(ValueError, match="already registered"):
        registry.step("script.parse", name="x", description="x", inputs={}, outputs={}, version=1)(lambda c: {})
    with pytest.raises(ValueError, match="item fields"):
        registry.step("x.fan", name="x", description="x", inputs={"b": "beats"}, outputs={}, fan_out="beats")(lambda c: {})


def test_settings_are_checked_against_the_step_schema():
    s = STEPS["narration.line"]
    assert s.check_config({})["provider"] == "placeholder_espeak"
    for bad, msg in [({"nope": 1}, "unknown"), ({"wpm": "fast"}, "must be int"), ({"provider": "acme"}, "one of")]:
        with pytest.raises(ValueError, match=msg):
            s.check_config(bad)


def test_a_worker_runs_only_registered_steps_with_the_same_code():
    from creatoros.production.execute import run_step
    with pytest.raises(RuntimeError, match="not registered"):
        run_step({"step": "rm.rf", "version": 1, "config": {}, "inputs": {}}, None, None)
    with pytest.raises(RuntimeError, match="different code"):
        run_step({"step": "script.parse", "version": 1, "code": "0" * 16, "config": {}, "inputs": {}}, None, None)


# -- 2/3/4. artefacts, versioned definitions, compiler ------------------------------------------------

def test_both_pipelines_compile_and_conditions_prune_optional_nodes():
    for n in ("clip_commentary", "narrated_documentary"):
        plan = pipeline.compile(pipeline.load_builtin(n))
        assert plan.order[-1].step == "qc.signal"
        assert {x.step for x in plan.order} >= {"timeline.build", "segment.render", "video.assemble"}
    off = pipeline.compile(pipeline.load_builtin("clip_commentary"), {"captions": False})
    assert "captions" not in [n.id for n in off.order]
    assert "captions" not in off.order[-2].inputs   # assemble lost only its optional captions input


@pytest.mark.parametrize("change, message", [
    (lambda d: d["nodes"].append({"id": "x", "step": "no.such.step", "in": {}}), "not registered"),
    (lambda d: d["nodes"][5]["in"].pop("timing"), "required input 'timing'"),
    (lambda d: d["nodes"][5]["in"].__setitem__("timing", "parse.beats"), "wants narration_timing, gets beats"),
    (lambda d: d["nodes"][5]["in"].__setitem__("picks", "render.video"), "wants footage_ref"),
    (lambda d: d["nodes"][9]["in"].__setitem__("mix", "voice.audio"), "wants audio_mix"),
    (lambda d: d["nodes"][2]["in"].__setitem__("lines", "parse.beats"), "wants narration, gets beats"),
    (lambda d: d["nodes"][0]["in"].__setitem__("script", "qc.report"), "cycle|wants script"),
    (lambda d: d["nodes"][7].__setitem__("foreach", {"from": "plan", "list": "segments"}), "cannot take a foreach"),
    (lambda d: d["nodes"][6].pop("foreach"), "needs a foreach"),
    (lambda d: d["nodes"][4].__setitem__("in", {"beats": "parse.beats", "timing": "ghost.timing", "indexes": "index.index"}), "unknown node 'ghost'"),
    (lambda d: d["nodes"][5].__setitem__("config", {"fps": "fast"}), "must be int"),
    (lambda d: d["treatments"].append("hologram"), "treatment 'hologram'"),
    (lambda d: d["nodes"][2].__setitem__("when", {"param": "captions", "equals": False}), "switched off"),
    (lambda d: d["inputs"].__setitem__("script", "poem"), "unknown type"),
    (lambda d: d.__setitem__("version", 0), "version"),
])
def test_the_compiler_refuses_broken_definitions(change, message):
    d = pipeline.load_builtin("clip_commentary")
    change(d)
    with pytest.raises(pipeline.PipelineError, match=message):
        pipeline.compile(d)


def test_a_cycle_is_named():
    d = {"name": "loop", "version": 1, "inputs": {"research": "research"}, "nodes": [
        {"id": "a", "step": "research.check", "in": {"beats": "b.beats", "research": "input.research"}},
        {"id": "b", "step": "research.check", "in": {"beats": "a.beats", "research": "input.research"}}]}
    with pytest.raises(pipeline.PipelineError, match="cycle: a -> b -> a"):
        pipeline.compile(d)


def test_definitions_are_versioned_and_never_edited_in_place(conn, env):
    with db.tenant(conn, env["ws"]):
        d = pipeline.load_builtin("clip_commentary")
        again = engine.save_pipeline(conn, d, actor=("person", "t"))
        assert again["version"] == d["version"] == 2
        d2 = json.loads(json.dumps(d))
        d2["params"]["fps"] = 30
        with pytest.raises(engine.ProductionError, match="new version"):
            engine.save_pipeline(conn, d2, actor=("person", "t"))
        v2 = engine.edit_pipeline(conn, "clip_commentary", lambda b: b["params"].__setitem__("fps", 30), actor=("person", "t"))
        assert v2["version"] == 3
        rows = conn.execute("select version, body->'params'->>'fps' as fps from pipeline_definition where name = 'clip_commentary'"
                            " order by version").fetchall()
        assert [(r["version"], r["fps"]) for r in rows] == [(2, "24"), (3, "30")]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):    # the app role may only add versions
            with conn.transaction():
                conn.execute("update pipeline_definition set description = 'x' where version = 2")


def test_dry_run_plans_without_running(conn, env):
    plan = pipeline.compile(pipeline.load_builtin("narrated_documentary"))
    desc = plan.describe()
    assert [d["node"] for d in desc][:3] == ["parse", "sources", "voice"] and desc[2]["foreach"]
    with db.tenant(conn, env["ws"]):
        assert conn.execute("select count(*) as n from task").fetchone()["n"] == 0


# -- 5/6. treatments per beat, OpenTimelineIO -------------------------------------------------------

def test_every_beat_carries_its_own_treatment_and_bad_ones_are_refused():
    b = parse_script(DOC, "generated_image")
    assert [x["treatment"] for x in b["beats"]] == ["title_card", "generated_image", "generated_image", "chart"]
    assert b["beats"][3]["params"]["data"] == [["Idea", 1822.0], ["First light", 1823.0]]
    with pytest.raises(ValueError, match="unknown treatment 'hologram'"):
        parse_script("N[hologram]: hi", "footage")
    with pytest.raises(ValueError, match="not a beat"):
        parse_script("hello there", "footage")


def _toy_plan():
    beats = [{"id": "b1", "kind": "C", "text": "HI", "treatment": "title_card", "params": {"seconds": 1.0}},
             {"id": "b2", "kind": "N", "text": "x", "treatment": "footage", "params": {}},
             {"id": "b3", "kind": "N", "text": "y", "treatment": "chart", "params": {"data": [["a", 1.0], ["b", 2.0]]}}]
    timing = {"b2": {"dur": 1.33, "sha": "a" * 64}, "b3": {"dur": 0.9, "sha": "b" * 64}}
    picks = {"b2": [{"key": "film", "sha": "c" * 64, "in": 2.0, "dur": 0.8}, {"key": "film", "sha": "c" * 64, "in": 5.0, "dur": 0.73}]}
    return timeline.build(beats, timing, picks, {}, {"assets": []}, {"fps": 24, "size": [320, 180]})


def test_the_timeline_is_valid_opentimelineio_and_matches_the_plan():
    text, plan = _toy_plan()
    tl = otio.adapters.read_from_string(text, "otio_json")
    v = [t for t in tl.tracks if t.kind == "Video"][0]
    assert [c.name for c in v if isinstance(c, otio.schema.Clip)] == [s["id"] for s in plan["segments"]]
    assert sum(s["frames"] for s in plan["segments"]) == plan["frames"] == round(tl.duration().value)
    assert [m.name for m in v.markers] == ["b1", "b2", "b3"]
    assert all(abs(b["t0"] * 24 - round(b["t0"] * 24)) < 0.01 for b in plan["beats"])    # every beat starts on a frame
    assert timeline.validate(text, plan, {"a" * 64, "b" * 64, "c" * 64}, {"c" * 64: 10.0}) == []


def test_timeline_validation_finds_broken_references_and_ranges():
    text, plan = _toy_plan()
    probs = timeline.validate(text, plan, {"a" * 64, "b" * 64}, {})
    assert {p["check"] for p in probs} == {"media_reference"}
    probs = timeline.validate(text, plan, {"a" * 64, "b" * 64, "c" * 64}, {"c" * 64: 4.0})
    assert [p["check"] for p in probs] == ["media_range"]          # 5.0 s into a 4.0 s file
    plan["segments"][1]["frames"] += 1
    assert "segment_duration" in {p["check"] for p in timeline.validate(text, plan, {"a" * 64, "b" * 64, "c" * 64}, {})}
    assert timeline.validate("{not otio", plan, set(), {})[0]["check"] == "timeline_readable"


# -- end to end: both pipelines -------------------------------------------------------------------

def test_clip_commentary_end_to_end(conn, env):
    pid, st = produce(conn, env)
    p = prod_row(conn, env, pid)
    assert st["status"] == "done" and p["status"] == "done", p["status_reason"]
    assert p["readiness"] == "engineering_complete"                   # placeholder voice, nothing else
    assert set(failed_checks(conn, env, pid)) == {"placeholder_content"}
    with db.tenant(conn, env["ws"]):
        video = conn.execute("select * from artefact where id = %s", (p["final_artefact_id"],)).fetchone()
        assert video["type"] == "video_render" and env["store"].exists(env["ws"], video["sha256"])
        # traceable: every artefact names the step, version and inputs that made it
        for a in conn.execute("select * from artefact where production_id = %s and node_id <> 'input'", (pid,)):
            assert a["provenance"]["step"] in STEPS and a["provenance"]["inputs"] and a["depends_on"]
        kinds = {r["type"] for r in conn.execute("select distinct type from artefact where production_id = %s", (pid,))}
        assert {"script", "asset_manifest", "beats", "narration", "narration_timing", "footage_index", "footage_ref",
                "timeline", "render_plan", "segment_render", "audio_mix", "captions", "video_render", "quality_report"} <= kinds
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json",
                          str(env["store"]._path(env["ws"], video["sha256"]))], capture_output=True, text=True).stdout
    assert {s["codec_type"] for s in json.loads(out)["streams"]} == {"video", "audio", "subtitle"}


def test_narrated_documentary_end_to_end_without_any_footage(conn, env):
    pid, st = produce(conn, env, "doc")
    p = prod_row(conn, env, pid)
    assert p["status"] == "done" and p["readiness"] == "engineering_complete", (p["status_reason"], p["readiness_reasons"])
    assert set(failed_checks(conn, env, pid)) == {"placeholder_content"}
    with db.tenant(conn, env["ws"]):
        steps = {r["step_id"] for r in conn.execute("select step_id from step_run where production_id = %s", (pid,))}
        assert "footage.index" not in steps and "clip.select" not in steps and {"research.check", "visual.generate"} <= steps
        assert p["asset_ids"] == []                                    # no registered footage used at all
        gen = conn.execute("select * from asset where kind = 'generated_visual'").fetchall()
        assert gen and all(a["verification"] == "verified" and a["source_ref"].startswith("step_run:") for a in gen)


def test_unsourced_lines_block_a_documentary(conn, env):
    pid, st = produce(conn, env, "doc", script=DOC.replace(" src=r1]", "]"))
    p = prod_row(conn, env, pid)
    assert p["status"] == "blocked" and "cites no source" in p["status_reason"]
    pid, st = produce(conn, env, "doc", script=DOC.replace("src=r1", "src=r9"))
    assert "unknown source 'r9'" in prod_row(conn, env, pid)["status_reason"]


# -- 7/8/9. segment cache --------------------------------------------------------------------------

def test_changing_one_beat_rerenders_only_its_segments(conn, env):
    pid, _ = produce(conn, env)
    new = CLIP.replace("Yet the lamp is lit.", "Yet somehow, the lamp is already lit.")
    with db.tenant(conn, env["ws"]):
        rev = engine.revise(conn, env["store"], env["ws"], pid, script=new)
    local.run(conn, env["store"], env["ws"], rev, env["wid"])
    render = runs(conn, env, rev, "render")
    redone = {r["item"] for r in render if r["status"] == "done"}
    with db.tenant(conn, env["ws"]):
        plan_sha = conn.execute("select sha256 from artefact where production_id = %s and node_id = 'timeline' and slot = 'plan'",
                                (rev,)).fetchone()["sha256"]
    plan = json.loads(engine._read(env["store"], env["ws"], plan_sha))
    beat_of = {s["id"]: s["beat"] for s in plan["segments"]}
    assert redone and {beat_of[i] for i in redone} == {"b04"}, redone
    assert sum(r["status"] == "reused" for r in render) == len(plan["segments"]) - len(redone)
    voice = runs(conn, env, rev, "voice")
    assert sum(r["status"] == "done" for r in voice) == 1                  # only the changed line is voiced again
    assert all(r["status"] == "reused" for r in runs(conn, env, rev, "index"))
    assert prod_row(conn, env, rev)["readiness"] == "engineering_complete"


def test_changing_one_treatment_setting_rerenders_one_segment(conn, env):
    pid, _ = produce(conn, env)
    with db.tenant(conn, env["ws"]):
        rev = engine.revise(conn, env["store"], env["ws"], pid,
                            script=CLIP.replace("N[footage from=film shots=3]", "N[footage from=film shots=3 motion=none]"))
    local.run(conn, env["store"], env["ws"], rev, env["wid"])
    render = runs(conn, env, rev, "render")
    assert sum(r["status"] == "done" for r in render) == 1
    assert all(r["status"] == "reused" for r in runs(conn, env, rev, "voice"))


def test_a_changed_setting_misses_the_cache(conn, env):
    pid, _ = produce(conn, env, "doc")
    with db.tenant(conn, env["ws"]):
        rev = engine.revise(conn, env["store"], env["ws"], pid, params={"width": 352, "height": 198})
    local.run(conn, env["store"], env["ws"], rev, env["wid"])
    render = runs(conn, env, rev, "render")
    assert render and all(r["status"] == "done" for r in render)          # every segment at the new size
    assert all(r["status"] == "reused" for r in runs(conn, env, rev, "voice"))   # the voice did not change
    assert prod_row(conn, env, rev)["readiness"] == "engineering_complete"


def test_a_missing_or_stale_cache_entry_is_never_reused(conn, env, monkeypatch):
    pid, _ = produce(conn, env)
    with db.tenant(conn, env["ws"]):
        seg = conn.execute("select sha256 from artefact where production_id = %s and node_id = 'render' order by item limit 1",
                           (pid,)).fetchone()["sha256"]
    env["store"].delete(env["ws"], seg)                                  # the cached file is gone
    with db.tenant(conn, env["ws"]):
        rev = engine.revise(conn, env["store"], env["ws"], pid)
    local.run(conn, env["store"], env["ws"], rev, env["wid"])
    assert sum(r["status"] == "done" for r in runs(conn, env, rev, "render")) == 1
    # code changes miss the cache even with the same version number
    monkeypatch.setattr(registry.StepSpec, "code_hash", property(lambda self: "f" * 16))
    with db.tenant(conn, env["ws"]):
        rev2 = engine.revise(conn, env["store"], env["ws"], pid)
        engine.advance(conn, env["store"], env["ws"], rev2)
        assert {r["status"] for r in conn.execute("select status from step_run where production_id = %s", (rev2,))} == {"queued"}


def test_assembly_refuses_a_segment_rendered_for_other_content(conn, env):
    from creatoros.production.ctx import Ctx, In
    from creatoros.production.steps_common import s_assemble
    plan = {"segments": [{"id": "s001", "key": "k1"}]}
    p = env["store"].root / "plan.json"
    p.write_text(json.dumps(plan))
    ctx = Ctx({"plan": In("render_plan", str(p), "x", {}), "segments": [In("segment_render", "/nonexistent", "y",
               {"item": "s001", "segment_key": "OLD", "frames": 1})], "mix": In("audio_mix", "/x", "z", {})},
              {}, str(env["store"].root), None, {})
    with pytest.raises(RuntimeError, match="stale"):
        s_assemble(ctx)


# -- 10. signal checks on deliberately broken videos ---------------------------------------------------

def _clip(path, vf, af="sine=f=440:d=4", d=4.0, extra=()):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", vf, "-f", "lavfi", "-i", af, *extra, "-t", str(d),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24", "-c:a", "aac", "-ar", "48000", "-ac", "2", path],
                   check=True)
    return path


def _plan(d=4.0, segs=None, **kw):
    segs = segs or [{"id": "s001", "beat": "b1", "treatment": "chart", "renderer": "chart_bars", "t0": 0, "t1": d,
                     "frames": round(d * 24), "fps": 24, "size": [320, 180], "media": {}, "params": {}}]
    base = {"fps": 24, "size": [320, 180], "frames": round(d * 24), "duration": d, "segments": segs,
            "audio": [{"kind": "vo", "beat": "b1", "sha": "a", "t": 0, "dur": d}], "beats": [], "files": [],
            "static_ranges": [], "planned_silence": [], "captions_required": True}
    base.update(kw)
    return base


def _by(res):
    return {r["check"]: r for r in res}


CAPS = "1\n00:00:00,000 --> 00:00:03,000\nhello\n"


def test_signal_checks_pass_a_clean_video(tmp_path):
    v = _clip(str(tmp_path / "ok.mp4"), "testsrc2=s=320x180:r=24", "anoisesrc=a=0.05:r=48000")
    res = _by(checks.run(v, _plan(), CAPS))
    bad = {k for k, r in res.items() if r["result"] == "fail"}
    assert bad <= {"captions", "loudness"}            # no subtitle stream muxed and test noise not normalised


@pytest.mark.parametrize("defect, vf, af, plan_kw, check", [
    ("black frames", "color=black:s=320x180:r=24", "anoisesrc=a=0.05:r=48000", {}, "black_frames"),
    ("frozen picture", "color=gray:s=320x180:r=24", "anoisesrc=a=0.05:r=48000", {}, "frozen_frames"),
    ("missing audio", "testsrc2=s=320x180:r=24", "anullsrc=r=48000:cl=stereo", {}, "audio_silence"),
    ("clipping", "testsrc2=s=320x180:r=24", "sine=f=200:r=48000,volume=40", {}, "audio_clipping"),
    ("wrong duration", "testsrc2=s=320x180:r=24", "anoisesrc=a=0.05:r=48000", {"frames": 150, "duration": 6.25}, "duration"),
    ("wrong size", "testsrc2=s=640x360:r=24", "anoisesrc=a=0.05:r=48000", {}, "output_format"),
])
def test_signal_checks_catch_known_defects(tmp_path, defect, vf, af, plan_kw, check):
    v = _clip(str(tmp_path / "bad.mp4"), vf, af)
    r = _by(checks.run(v, _plan(**plan_kw), CAPS))[check]
    assert r["result"] == "fail" and r["repair"], defect
    assert r["severity"] in ("critical", "major")


def test_a_still_picture_is_a_fault_only_when_the_source_moves(tmp_path):
    moving = _clip(str(tmp_path / "src.mp4"), "testsrc2=s=320x180:r=24", d=6.0)
    still = _clip(str(tmp_path / "still.mp4"), "color=gray:s=320x180:r=24", d=6.0)
    out = _clip(str(tmp_path / "out.mp4"), "color=gray:s=320x180:r=24", "anoisesrc=a=0.05:r=48000")
    for tr, src, expect in (("footage", moving, ("frozen_frames", "critical")), ("footage", still, ("static_shots", "major")),
                            ("bite", still, None)):
        seg = [{"id": "s001", "beat": "b1", "treatment": tr, "renderer": "footage", "t0": 0, "t1": 4.0, "frames": 96, "fps": 24,
                "size": [320, 180], "media": {"src": "S"}, "params": {"in": 1.0}}]
        res = _by(checks.run(out, _plan(segs=seg), CAPS, files={"S": src}))
        failed = {(k, r["severity"]) for k, r in res.items() if r["result"] == "fail" and k in ("frozen_frames", "static_shots")}
        assert failed == ({expect} if expect else set()), (tr, failed)


def test_repeated_shots_and_wrong_segment_order_are_caught(tmp_path):
    v = _clip(str(tmp_path / "v.mp4"), "testsrc2=s=320x180:r=24", "anoisesrc=a=0.05:r=48000")
    seg = lambda i, t0, a: {"id": i, "beat": "b1", "treatment": "footage", "renderer": "footage", "t0": t0, "t1": t0 + 2,  # noqa: E731
                            "frames": 48, "fps": 24, "size": [320, 180], "media": {"src": "S"}, "params": {"in": a}}
    plan = _plan(segs=[seg("s001", 0, 10.0), seg("s002", 2, 11.0)])
    res = _by(checks.run(v, plan, CAPS, {"s002": 48, "s001": 48}))
    assert res["repeated_shots"]["result"] == "fail" and res["repeated_shots"]["where"][0]["segment"] == "s002"
    assert res["segment_order"]["result"] == "fail"
    assert res["captions"]["result"] == "fail"                         # required, but no subtitle stream


def test_an_invalid_file_is_one_critical_failure(tmp_path):
    p = tmp_path / "junk.mp4"
    p.write_bytes(b"not a video")
    res = checks.run(str(p), _plan(), CAPS)
    assert [(r["check"], r["severity"], r["result"]) for r in res] == [("output_valid", "critical", "fail")]


# -- 11. rights enforcement ------------------------------------------------------------------------

def test_unverified_footage_renders_for_review_but_is_never_production_ready(conn, env, film):
    with db.tenant(conn, env["ws"]):
        claim = engine.register_asset(conn, env["store"], env["ws"], film, kind="video", title="Show clip (claimed fair use)",
                                      source="show_footage", rights_basis="commentary_claim")
    pid, _ = produce(conn, env, assets={"film": claim})
    p = prod_row(conn, env, pid)
    assert p["readiness"] == "blocked"
    r = failed_checks(conn, env, pid)["rights_records"]
    assert r["severity"] == "critical" and {x["why"] for x in r["evidence"]["problems"]} == {
        "rights basis 'commentary_claim' is not sufficient for production"}
    with db.tenant(conn, env["ws"]):                      # a person's sign-off cannot turn a claim into a licence
        engine.verify_asset(conn, claim, by="owner", decision="verified", note="I think it is fair use")
        assert engine.rights_problems(conn.execute("select * from asset where id = %s", (claim,)).fetchone())


def test_own_work_still_needs_a_person_to_verify_it(conn, env, film):
    with db.tenant(conn, env["ws"]):
        a = engine.register_asset(conn, env["store"], env["ws"], film, kind="video", title="unchecked", source="own_work",
                                  rights_basis="own_work")
    pid, _ = produce(conn, env, assets={"film": a})
    r = failed_checks(conn, env, pid)["rights_records"]
    assert prod_row(conn, env, pid)["readiness"] == "blocked" and r["evidence"]["problems"][0]["why"] == "rights not verified by a person"


def test_two_beats_cannot_use_the_same_source_range(conn, env):
    pid, _ = produce(conn, env, script=CLIP + "B[bite from=film at=12.0-13.0]: overlapping\n")
    p = prod_row(conn, env, pid)
    assert p["status"] == "failed" and "already used" in p["status_reason"]


def test_rejected_rights_cannot_even_start(conn, env, film):
    with db.tenant(conn, env["ws"]):
        a = engine.register_asset(conn, env["store"], env["ws"], film, kind="video", title="x", source="other", rights_basis="unknown")
        engine.verify_asset(conn, a, by="owner", decision="rejected", note="no licence")
        with pytest.raises(engine.ProductionError, match="rejected"):
            engine.start(conn, env["store"], env["ws"], pipeline="clip_commentary", title="t", script=CLIP, assets={"film": a})


def test_rights_records_have_database_guards(conn, env, film):
    with db.tenant(conn, env["ws"]):
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                engine.register_asset(conn, env["store"], env["ws"], film, kind="video", title="x", source="open_licence",
                                      rights_basis="cc_by")                    # CC BY without an attribution
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                conn.execute("update asset set verification = 'verified', verified_by = null")
    pid, _ = produce(conn, env)
    with db.tenant(conn, env["ws"]):
        with pytest.raises(psycopg.errors.RaiseException, match="used by a production"):
            with conn.transaction():
                conn.execute("update asset set rights_basis = 'licensed' where id = %s", (env["film"],))
    with db.tenant(conn, env["ws"]):
        a = conn.execute("select * from asset where id = %s", (env["film"],)).fetchone()
        a = dict(a, expires_at=__import__("datetime").datetime(2020, 1, 1, tzinfo=__import__("datetime").timezone.utc))
        assert ("critical", "licence expired") in engine.rights_problems(a)


# -- failure injection: steps, workers, assembly ---------------------------------------------------------

def test_missing_footage_fails_with_a_reason(conn, env, film):
    with db.tenant(conn, env["ws"]):
        a = engine.register_asset(conn, env["store"], env["ws"], film, kind="video", title="y", source="own_work",
                                  rights_basis="own_work", verified_by="o", verified_note="own")
    env["store"].delete(env["ws"], conn.execute("select 1").fetchone() and _sha_of(conn, env, a))
    pid, st = produce(conn, env, assets={"film": a})
    p = prod_row(conn, env, pid)
    assert p["status"] == "failed" and p["status_reason"].startswith("index/film")


def _sha_of(conn, env, aid):
    with db.tenant(conn, env["ws"]):
        return conn.execute("select sha256 from asset where id = %s", (aid,)).fetchone()["sha256"]


def test_a_script_asking_for_unknown_footage_fails_cleanly(conn, env):
    pid, _ = produce(conn, env, script=CLIP.replace("from=film shots=3", "from=other shots=3"))
    assert "source 'other' is not an indexed asset" in prod_row(conn, env, pid)["status_reason"]


def test_an_invalid_generated_asset_stops_the_documentary(conn, env):
    pid, _ = produce(conn, env, "doc", script=DOC.replace("scene=lens", "scene=volcano"))
    p = prod_row(conn, env, pid)
    assert p["status"] == "failed" and "unknown scene 'volcano'" in p["status_reason"]


def test_a_failing_renderer_is_retried_then_stops_the_production(conn, env):
    registry.TREATMENTS["broken"] = registry.Treatment("broken", "test", (), "narration", ("none",), ("cut",),
                                                      "narration_over", "broken_for_tests", "own_work", ())
    try:
        pid, _ = produce(conn, env, script=CLIP + "N[broken]: this will not render.\n")
        p = prod_row(conn, env, pid)
        assert p["status"] == "failed" and "deliberately broken renderer" in p["status_reason"]
        with db.tenant(conn, env["ws"]):
            t = conn.execute("select attempts, status from task where payload->>'step' = 'segment.render' and"
                             " payload->'item'->>'renderer' = 'broken_for_tests'").fetchone()
        assert (t["attempts"], t["status"]) == (3, "failed")
    finally:
        registry.TREATMENTS.pop("broken")


def test_a_segment_with_the_wrong_frame_count_is_refused(conn, env, monkeypatch):
    from creatoros.production import render
    real = registry.RENDERERS["title_card"]

    def short(spec, media, out, work):
        real({**spec, "frames": spec["frames"] - 3}, media, out, work)
    monkeypatch.setitem(registry.RENDERERS, "title_card", short)
    pid, _ = produce(conn, env)
    assert "frames, planned" in prod_row(conn, env, pid)["status_reason"]
    assert render.RENDERER_VERSION == 1


def test_a_killed_worker_and_an_interrupted_assembly_lose_nothing(conn, env):
    with db.tenant(conn, env["ws"]):
        pid = engine.start(conn, env["store"], env["ws"], pipeline="clip_commentary", title="t", script=CLIP, params=SMALL,
                           assets={"film": env["film"]})
    killed = {"n": 0, "done": set()}

    def crash(p):
        target = "assemble" if p["node"] == "assemble" else ("s002" if p["node"] == "render" and p["item"]["id"] == "s002" else None)
        if target and target not in killed["done"]:
            killed["done"].add(target)
            killed["n"] += 1
            raise KeyboardInterrupt  # stands in for a worker dying: the lease is never completed or failed
    deadline = time.time() + 600
    while time.time() < deadline:
        with db.tenant(conn, env["ws"]):
            st = engine.advance(conn, env["store"], env["ws"], pid)
        if st["status"] != "running":
            break
        try:
            while local.work_one(conn, env["store"], env["ws"], env["wid"], lease_seconds=1, crash=crash):
                pass
        except KeyboardInterrupt:
            time.sleep(1.2)          # the dead worker's lease runs out; the task goes to the next lease
    p = prod_row(conn, env, pid)
    assert killed["n"] == 2 and p["status"] == "done" and p["readiness"] == "engineering_complete"
    with db.tenant(conn, env["ws"]):
        att = {r["payload"]["node"]: r["attempts"] for r in conn.execute(
            "select payload, attempts from task where payload->>'node' in ('assemble') or payload->'item'->>'id' = 's002'")}
        assert att == {"render": 2, "assemble": 2}
        # one video, one registered final artefact: nothing half-written was recorded
        assert conn.execute("select count(*) as n from artefact where production_id = %s and node_id = 'assemble'",
                            (pid,)).fetchone()["n"] == 1


# -- 18/19. cost metering ---------------------------------------------------------------------------

def test_costs_are_metered_and_paid_steps_are_refused_under_a_zero_cap(conn, env):
    pid, _ = produce(conn, env, "doc")
    with db.tenant(conn, env["ws"]):
        rep = engine.cost_report(conn, pid)
        assert rep["total"]["actual_micros"] == 0 and rep["total"]["wall_ms"] > 0 and rep["total"]["cpu_ms"] > 0
        assert all("measured" in r["cost"]["actual_basis"] for r in conn.execute(
            "select cost from step_run where production_id = %s and status = 'done'", (pid,)))
        e = conn.execute("select * from cost_entry where run_ref = %s", (str(pid),)).fetchone()
        assert (e["amount_micros"], e["basis"]) == (0, "measured")
        assert finance.headroom(conn, "USD") == 0
    pid, st = produce(conn, env, "doc", params={"voice_provider": "elevenlabs"})
    p = prod_row(conn, env, pid)
    assert p["status"] == "blocked" and "exceeds this month's remaining budget of US$0.00" in p["status_reason"]
    refused = [r for r in runs(conn, env, pid, "voice") if r["status"] == "refused"]
    assert refused and refused[0]["cost"]["estimate_micros"] > 0 and "estimate" in refused[0]["cost"]["estimate_basis"]
    with db.tenant(conn, env["ws"]):
        assert conn.execute("select count(*) as n from task where payload->'config'->>'provider' = 'elevenlabs'").fetchone()["n"] == 0


def test_the_stop_switch_holds_a_production(conn, env):
    with db.tenant(conn, env["ws"]):
        pid = engine.start(conn, env["store"], env["ws"], pipeline="narrated_documentary", title="d", script=DOC,
                           research=research(), params=SMALL)
        conn.execute("insert into stop_switch (workspace_id, state, reason, author_kind, author_ref) values"
                     " (app_workspace(), 'engaged', 'test', 'person', 't')")
        assert engine.advance(conn, env["store"], env["ws"], pid)["status"] == "held"
        assert conn.execute("select count(*) as n from task").fetchone()["n"] == 0


def test_the_recommender_explains_itself_and_labels_its_numbers(conn, env):
    with db.tenant(conn, env["ws"]):
        r = __import__("creatoros.production.recommend", fromlist=["x"]).recommend(conn, {"format": "explainer"})
        assert r["recommended"].startswith("narrated_documentary") and "rights risk low" in r["why"]
        assert all(o["time"]["kind"] == "estimate, not measured" and "no finished production yet" in o["time"]["basis"]
                   for o in r["options"])
    produce(conn, env, "doc")
    with db.tenant(conn, env["ws"]):
        r = __import__("creatoros.production.recommend", fromlist=["x"]).recommend(conn, {"format": "commentary",
                                                                                         "rights_risk_tolerance": "high"})
        doc = next(o for o in r["options"] if o["pipeline"].startswith("narrated"))
        assert doc["time"]["work_minutes"] > 0 and doc["time"]["kind"] == "estimate from measurements"
        assert "measured over 1 production" in doc["time"]["basis"]
        clip = next(o for o in r["options"] if o["pipeline"].startswith("clip"))
        assert clip["time"]["kind"] == "estimate, not measured"
        assert r["recommended"].startswith("clip_commentary")


__all__ = ["broker", "policy", "os", "ConfigField"]


# -- a real worker process over HTTP ----------------------------------------------------------------

def test_a_remote_worker_produces_a_video_through_signed_links(conn, dsn, env, tmp_path):
    import socket
    import urllib.error
    import urllib.request
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    files_secret = "w" * 32
    store = storage.LocalStore(tmp_path / "shared", files_secret.encode())
    senv = {**os.environ, "CREATOROS_DSN": dsn, "CREATOROS_FILES_DIR": str(tmp_path / "shared"),
            "CREATOROS_FILES_SECRET": files_secret}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "creatoros.api:app_from_env", "--host", "127.0.0.1",
                               "--port", str(port), "--log-level", "warning"], env=senv)
    url = f"http://127.0.0.1:{port}"
    worker = None
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(url + "/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        ws = env["ws"]
        with db.tenant(conn, ws):
            _, token = broker.register_worker(conn, name="remote", kind="rented", actor_ref="t")
            conn.execute("update worker set revoked_at = now() where id = %s", (env["wid"],))   # only the remote one works
            pid = engine.start(conn, store, ws, pipeline="narrated_documentary", title="remote", script=DOC,
                               research=research(), params=SMALL)
        worker = subprocess.Popen([sys.executable, "-m", "creatoros.worker.runtime"],
                                  env={**os.environ, "CREATOROS_URL": url, "CREATOROS_WORKER_TOKEN": token,
                                       "CREATOROS_LEASE_SECONDS": "30", "CREATOROS_CACHE_DIR": str(tmp_path / "wcache")},
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 600
        while time.time() < deadline:
            with db.tenant(conn, ws):
                st = engine.advance(conn, store, ws, pid, link=lambda sha: store.download_url(ws, sha))
            if st["status"] != "running":
                break
            time.sleep(0.3)
        p = prod_row(conn, env, pid)
        assert p["status"] == "done" and p["readiness"] == "engineering_complete", (p["status_reason"], p["readiness_reasons"])
        with db.tenant(conn, ws):
            who = {r["worker_ref"] for r in conn.execute("select worker_ref from step_run where production_id = %s and status = 'done'", (pid,))}
            assert len(who) == 1 and not next(iter(who)).startswith("local:")
            assert conn.execute("select count(*) as n from task where payload->>'production_id' = %s and status = 'done'",
                                (str(pid),)).fetchone()["n"] > 10
        # a worker without the current lease cannot get an upload link
        req = urllib.request.Request(url + "/worker/v1/upload-url", method="POST", data=json.dumps(
            {"task_id": str(__import__("uuid").uuid4()), "lease_token": str(__import__("uuid").uuid4()), "sha": "a" * 64,
             "size": 1}).encode(), headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        assert e.value.code == 409
    finally:
        if worker:
            worker.kill()
        server.terminate()
        server.wait(10)


# -- the review player and the production API ------------------------------------------------------

def test_review_player_shows_everything_and_takes_notes_but_cannot_publish(conn, dsn, env):
    import httpx
    from fastapi.testclient import TestClient
    from creatoros import api, auth
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    pid, _ = produce(conn, env, script=CLIP.replace("Yet the lamp is lit.", "Yet the lamp is lit, which nobody explains."))
    idp = FakeIdP()
    idp.email = env["two"][0]["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    app = api.create_app(dsn, store=env["store"], provider=prov, session_secret=SECRET, cookie_secure=False)
    H = {"X-Requested-With": "CreatorOS"}
    with TestClient(app, follow_redirects=False) as c:
        sign_in(c, idp)
        page = c.get(f"/review/{pid}").text
        for want in ("engineering complete", "<video", "s001", "b04", "footage", "own_work, verified", "placeholder_content",
                     "timeline (OpenTimelineIO)", "publishing is switched off", "Request repair"):
            assert want in page, want
        v = c.get(f"/api/v1/productions/{pid}/video", headers={"Range": "bytes=0-99"})
        assert v.status_code == 206 and v.headers["content-type"] == "video/mp4" and len(v.content) == 100
        tl = c.get(f"/api/v1/productions/{pid}/timeline.otio")
        assert otio.adapters.read_from_string(tl.text, "otio_json").tracks
        r = c.post(f"/api/v1/productions/{pid}/notes", headers=H,
                   json={"kind": "repair_request", "body": "Beat b04 needs a moving shot", "beat_id": "b04", "segment_id": "s005", "at_seconds": 9.5})
        assert r.status_code == 200
        assert "Beat b04 needs a moving shot" in c.get(f"/review/{pid}").text
        info = c.get(f"/api/v1/productions/{pid}").json()
        assert info["readiness"] == "engineering_complete" and info["cost"]["total"]["actual_micros"] == 0
        assert c.post(f"/api/v1/productions/{pid}/notes", json={"kind": "note", "body": "x"}).status_code == 403   # no header
        assert c.post("/api/v1/pipelines/compile", headers=H, json={"definition": {"name": "x"}}).status_code == 422
        ok = c.post("/api/v1/pipelines/compile", headers=H, json={"definition": pipeline.load_builtin("clip_commentary")}).json()
        assert ok["ok"] and ok["plan"][-1]["node"] == "qc"
        rec = c.post("/api/v1/recommend", headers=H, json={"concept": {"format": "explainer"}}).json()
        assert rec["recommended"].startswith("narrated_documentary")
        paths = {r.path for r in app.routes}
        assert all(p.startswith(("/api/v1/publishing", "/publishing")) or p.endswith("/youtube/connect-publish")
                   for p in paths if "publish" in p)           # publishing lives only in the gated module
    other = env["two"][1]
    with db.tenant(conn, other["ws"]):                                    # row-level security, directly
        for t in ("production", "artefact", "step_run", "check_result", "review_note", "asset", "pipeline_definition"):
            assert conn.execute(f"select count(*) as n from {t}").fetchone()["n"] == 0, t
    idp2 = FakeIdP()                                                      # a different person
    idp2.email = other["email"]
    prov2 = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                          http=httpx.Client(transport=httpx.MockTransport(idp2.handler)))
    with TestClient(api.create_app(dsn, store=env["store"], provider=prov2, session_secret=SECRET, cookie_secure=False),
                    follow_redirects=False) as c:
        sign_in(c, idp2)
        assert c.get("/api/v1/me").json()["workspace_id"] == str(other["ws"])
        assert c.get(f"/review/{pid}").status_code == 404                 # another workspace sees nothing
        assert c.get(f"/api/v1/productions/{pid}/video").status_code == 404


def test_loud_but_unclipped_stereo_is_not_called_clipped(tmp_path):
    """Both channels peak at about -1.4 dBFS: no clipping. A mixdown would add them and report false clipping."""
    v = _clip(str(tmp_path / "loud.mp4"), "testsrc2=s=320x180:r=24",
              "sine=f=220:r=48000,volume=9.2,aformat=channel_layouts=stereo", extra=())
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", v, "-vn", "-f", "f32le", "-"], capture_output=True).stdout
    import numpy as np
    peak = float(np.abs(np.frombuffer(raw, np.float32)).max())
    assert 0.75 < peak < 0.99, peak                # a mixdown of this would pass 1.0
    assert _by(checks.run(v, _plan(), CAPS))["audio_clipping"]["result"] == "pass"
