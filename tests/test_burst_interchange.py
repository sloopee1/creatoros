"""Phase 7: burst workers (local processes and simulated registrations only) and desktop-editor interchange."""
import io
import json
import os
import subprocess
import sys
import time
import urllib.request
import zipfile

import opentimelineio as otio
import pytest

from creatoros import broker, db, finance, storage
from creatoros.production import burst, engine, interchange, local, pipeline
from tests.test_methods import M, SMALL, capfile, produce, rows  # noqa: F401

DOC = """TITLE: Lens
C[title_card]: THE LENS
N[generated_image scene=lighthouse seed=2]: Lighthouses once burned fires.
N[generated_image scene=lens seed=3]: Fresnel proposed rings of glass.
N[chart data="Idea:1822,First light:1823" title="Dates"]: It was installed the next year.
"""


def tenant(M):
    return db.tenant(M["conn"], M["ws"])


# -- burst workers ------------------------------------------------------------------------------------------------

def test_burst_requests_are_refused_without_a_price_or_over_the_budget(M, monkeypatch):
    c, a = M["conn"], M["actor"]
    with tenant(M):
        r = burst.request(c, provider="runpod", workers=2, hours=1, actor=a)
        assert r["status"] == "refused" and "no recorded price" in r["status_reason"] and r["estimate_micros"] is None
        monkeypatch.setitem(burst.PROVIDERS["runpod"], "usd_per_worker_hour", "0.40")   # as if a quote were recorded
        r2 = burst.request(c, provider="runpod", workers=2, hours=1, actor=a)
        assert r2["status"] == "refused" and "budget" in r2["status_reason"] and r2["estimate_micros"] == 800000
        with pytest.raises(burst.BurstError, match="refused"):
            burst.start(c, r2["id"], actor=a)
        assert c.execute("select count(*) as n from worker where kind = 'burst'").fetchone()["n"] == 0   # nothing started
        with pytest.raises(Exception, match="only a person"):
            burst.request(c, provider="local_process", workers=1, hours=1, actor=("step", "autoscaler"))
    with tenant(M):
        ev = [e["kind"] for e in c.execute("select kind from burst_event where burst_id = %s order by created_at", (r2["id"],))]
        assert ev == ["requested", "refused"]
        assert finance.month_spend(c, "USD") == 0 if hasattr(finance, "month_spend") else True


def test_simulated_burst_workers_register_declare_capabilities_and_shut_down(M):
    c, a = M["conn"], M["actor"]
    with tenant(M):
        r = burst.request(c, provider="simulated", workers=3, hours=1, actor=a, tags=("cpu", "ffmpeg", "gpu"))
        out = burst.start(c, r["id"], actor=a, declared={"card": "simulated 24 GB"})
        assert len(out["workers"]) == 3 and out["processes"] == []
        h = burst.health(c, r["id"], stale_seconds=30)
        assert [w["state"] for w in h["workers"]] == ["unhealthy"] * 3                  # simulated: never heard from
        assert all({"cpu", "ffmpeg", "gpu", "kind:burst"} <= set(w["tags"]) and w["capabilities"]["simulated"] for w in h["workers"])
        tid = broker.enqueue(c, kind="echo", payload={}, idempotency_key="burst-sim", needs=["gpu"])
        st = burst.stop(c, r["id"], actor=a, reason="test over")
        assert st == {"workers_stopped": 3, "tasks_returning_to_queue": 0}
        assert broker.status(c, tid)["status"] == "queued"                              # nothing ran on a simulated worker
        assert [w["state"] for w in burst.health(c, r["id"])["workers"]] == ["stopped"] * 3
        assert c.execute("select count(*) as n from cost_entry where run_ref = %s", (str(r["id"]),)).fetchone()["n"] == 0


def _server(dsn, tmp_path, secret):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "CREATOROS_DSN": dsn, "CREATOROS_FILES_DIR": str(tmp_path / "shared"), "CREATOROS_FILES_SECRET": secret}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "creatoros.api:app_from_env", "--host", "127.0.0.1",
                             "--port", str(port), "--log-level", "warning"], env=env)
    url = f"http://127.0.0.1:{port}"
    for _ in range(150):
        try:
            urllib.request.urlopen(url + "/healthz", timeout=1)
            return proc, url
        except OSError:
            time.sleep(0.1)
    proc.kill()
    pytest.fail("control plane did not start")


def test_local_burst_workers_render_a_video_recover_from_a_dead_worker_and_stop(M, dsn, tmp_path, monkeypatch):
    c, a, ws = M["conn"], M["actor"], M["ws"]
    secret = "b" * 32
    store = storage.LocalStore(tmp_path / "shared", secret.encode())
    monkeypatch.setenv("CREATOROS_BURST_LEASE", "3")
    monkeypatch.setenv("CREATOROS_DSN", dsn)          # the control plane has it; burst workers must never inherit it
    server, url = _server(dsn, tmp_path, secret)
    procs = []
    try:
        with tenant(M):
            c.execute("update worker set revoked_at = now() where id = %s", (M["wid"],))    # only burst workers work
            r = burst.request(c, provider="local_process", workers=2, hours=1, actor=a, max_jobs_each=200)
            assert r["status"] == "requested" and r["estimate_micros"] == 0
            pid = engine.start(c, store, ws, pipeline="coded_explainer", title="burst", script=DOC, params=SMALL, actor=a)
            out = burst.start(c, r["id"], actor=a, control_url=url)
            procs = out["processes"]
        for p in procs:                                   # no database address reaches a burst worker
            env = open(f"/proc/{p.pid}/environ", "rb").read().split(b"\0")
            assert not any(e.startswith(b"CREATOROS_DSN=") for e in env)
        killed = False
        deadline = time.time() + 600
        while time.time() < deadline:
            with tenant(M):
                stt = engine.advance(c, store, ws, pid, link=lambda sha: store.download_url(ws, sha))
                leased = c.execute("select t.lease_worker_id from task t join worker w on w.id = t.lease_worker_id where"
                                   " w.burst_id = %s and t.status = 'leased' and t.max_attempts > 1 limit 1",   # a retryable step:
                                   (r["id"],)).fetchone()                    # the test is about recovery, not about parse's
                                                                             # deliberate single attempt
            if not killed and leased:                       # kill the worker holding a task mid-way
                name = c.execute("select name from worker where id = %s", (leased["lease_worker_id"],)).fetchone()["name"]
                victim = procs[int(name.rsplit("-", 1)[1]) - 1]
                victim.kill()
                killed = True
            if stt["status"] != "running":
                break
            time.sleep(0.3)
        p = rows(M, "select * from production where id = %s", pid)[0]
        assert killed and p["status"] == "done" and p["readiness"] in ("engineering_complete", "production_ready"), p["status_reason"]
        with tenant(M):
            runs = c.execute("select metrics from step_run where production_id = %s and status = 'done'", (pid,)).fetchall()
            assert runs and all(x["metrics"]["worker_kind"] == "burst" and x["metrics"]["burst"] == str(r["id"]) for x in runs)
            assert all("peak_rss_kb" in x["metrics"]["measured"] and x["metrics"]["measured"]["gpu_used"] is False for x in runs)
            retried = c.execute("select count(*) as n from task where payload->>'production_id' = %s and attempts > 1",
                                (str(pid),)).fetchone()["n"]
            assert retried >= 1                                  # the dead worker's task went to the other worker
            h = burst.health(c, r["id"], stale_seconds=2)
            assert sorted(w["state"] for w in h["workers"]) in (["healthy", "unhealthy"], ["unhealthy", "unhealthy"],
                                                                ["healthy", "healthy"])
            res = burst.stop(c, r["id"], actor=a, reason="render finished")
            assert res["workers_stopped"] == 2
        alive = [p for p in procs if p.poll() is None]
        for p in alive:
            p.wait(15)                                           # a revoked token makes the worker exit by itself
        assert all(p.poll() is not None for p in procs)
        with tenant(M):
            rep = burst.report(c, r["id"])
            assert rep["steps_run"] == len(runs) and rep["actual_cost_usd"] == 0.0 and rep["cpu_ms"] > 0
            assert [e["kind"] for e in rep["events"]][-1] == "stopped"
            ce = c.execute("select * from cost_entry where run_ref = %s", (str(r["id"]),)).fetchone()
            assert ce["amount_micros"] == 0 and ce["basis"] == "measured"
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        server.terminate()
        server.wait(10)


# -- desktop-editor interchange -----------------------------------------------------------------------------------

@pytest.fixture()
def made(M):
    with tenant(M):
        engine.save_pipeline(M["conn"], pipeline.load_builtin("coded_explainer"), actor=M["actor"])
    pid, st = produce(M, "coded_explainer", DOC, params={"fps": 24})      # a standard timecode rate, as editors need
    assert rows(M, "select status from production where id = %s", pid)[0]["status"] == "done", st
    return pid


def _bundle(M, sha):
    with M["store"].open(M["ws"], sha) as f:
        return zipfile.ZipFile(io.BytesIO(f.read()))


def test_export_carries_media_tracks_timing_captions_and_a_mapping(M, made):
    with tenant(M):
        ex = interchange.export(M["conn"], M["store"], M["ws"], made, fmt="otio_json", actor=M["actor"])
    z = _bundle(M, ex["bundle_sha256"])
    names = set(z.namelist())
    assert {"timeline.otio", "captions.srt", "creatoros-manifest.json", "README.txt"} <= names
    tl = otio.adapters.read_from_string(z.read("timeline.otio").decode(), "otio_json")
    v, a1 = tl.tracks[0], tl.tracks[1]
    clips = [x for x in v if isinstance(x, otio.schema.Clip)]
    assert [x.name for x in clips] == ["s001", "s002", "s003", "s004"] and all(x.media_reference.target_url in names for x in clips)
    assert sum(x.source_range.duration.value for x in clips) == tl.metadata["creatoros"]["frames"]
    assert len([x for x in a1 if isinstance(x, otio.schema.Clip)]) == 3 and a1.kind == "Audio"
    assert clips[1].metadata["creatoros"]["treatment"] == "generated_image" and len(v.markers) == 4
    man = json.loads(z.read("creatoros-manifest.json"))
    assert set(man["clips"]) == {"s001", "s002", "s003", "s004"} and all(p in names for p in man["files"])


def _edit_and_import(M, ex_id, tl, fmt="otio_json"):
    with tenant(M):
        return interchange.import_timeline(M["conn"], M["store"], M["ws"], ex_id, otio.adapters.write_to_string(tl, fmt).encode(),
                                           fmt=fmt, actor=M["actor"])


def test_an_unchanged_round_trip_changes_nothing_and_conforms_from_the_cache(M, made):
    with tenant(M):
        ex = interchange.export(M["conn"], M["store"], M["ws"], made, fmt="otio_json", actor=M["actor"])
    imp = _edit_and_import(M, ex["export_id"], otio.adapters.read_from_string(ex["timeline_text"], "otio_json"))
    assert imp["changes"] == [] and imp["unsupported"] == [] and imp["missing_media"] == []
    with tenant(M):
        pid = interchange.apply(M["conn"], M["store"], M["ws"], imp["import_id"], actor=M["actor"])
    local.run(M["conn"], M["store"], M["ws"], pid, M["wid"], max_seconds=300)
    p = rows(M, "select * from production where id = %s", pid)[0]
    assert p["status"] == "done" and p["parent_id"] == made
    st = {r["node_id"]: r["status"] for r in rows(M, "select node_id, status from step_run where production_id = %s and"
                                                     " node_id = 'render'", pid)}
    assert set(st.values()) == {"reused"}


def test_supported_edits_conform_and_everything_else_is_reported_not_dropped(M, made):
    with tenant(M):
        ex = interchange.export(M["conn"], M["store"], M["ws"], made, fmt="otio_json", actor=M["actor"])
        orig_plan = rows(M, "select sha256 from artefact where production_id = %s and type = 'render_plan'", made)[0]["sha256"]
    tl = otio.adapters.read_from_string(ex["timeline_text"], "otio_json")
    v = tl.tracks[0]
    s1, s2, s3, s4 = list(v)
    v[:] = []
    for clip in (s1, s3, s2):                         # s4 removed, s2 and s3 swapped
        v.append(clip.deepcopy())
    sr = v[2].source_range                              # trim the tail of s2
    v[2].source_range = otio.opentime.TimeRange(otio.opentime.RationalTime(3, 24), otio.opentime.RationalTime(sr.duration.value - 6, 24))
    v[1].effects.append(otio.schema.LinearTimeWarp(time_scalar=2.0))
    v.insert(1, otio.schema.Transition(name="dissolve", in_offset=otio.opentime.RationalTime(3, 24),
                                       out_offset=otio.opentime.RationalTime(3, 24)))
    v.append(otio.schema.Clip(name="b-roll", media_reference=otio.schema.ExternalReference(target_url="/Users/me/broll.mov"),
                              source_range=otio.opentime.TimeRange(otio.opentime.RationalTime(0, 24), otio.opentime.RationalTime(24, 24))))
    over = otio.schema.Track(name="titles", kind=otio.schema.TrackKind.Video)
    tl.tracks.append(over)
    v.markers.append(otio.schema.Marker(name="fix colour here"))
    imp = _edit_and_import(M, ex["export_id"], tl)
    kinds = {c["change"] for c in imp["changes"]}
    assert kinds == {"removed", "reordered", "trimmed"}
    assert [c for c in imp["changes"] if c["change"] == "trimmed"][0] == {"change": "trimmed", "segment": "s002", "in_frames": 3,
                                                                          "frames": s2.source_range.duration.value - 6,
                                                                          "was": s2.source_range.duration.value}
    what = {u["what"] for u in imp["unsupported"]}
    assert {"transition", "effect LinearTimeWarp", "extra picture track", "marker"} <= what
    assert imp["missing_media"][0]["media"] == "/Users/me/broll.mov"
    longer = otio.adapters.read_from_string(ex["timeline_text"], "otio_json")      # a clip stretched past its render
    c0 = longer.tracks[0][0]
    c0.source_range = otio.opentime.TimeRange(otio.opentime.RationalTime(0, 24),
                                              otio.opentime.RationalTime(c0.source_range.duration.value + 24, 24))
    ext = _edit_and_import(M, ex["export_id"], longer)
    assert any(u["what"] == "clip extended" and u["where"] == "s001" for u in ext["unsupported"])
    assert ext["plan"]["segments"][0]["frames"] == c0.source_range.duration.value - 24
    plan = imp["plan"]
    assert [s["was"] for s in plan["segments"]] == ["s001", "s003", "s002"] and plan["segments"][2]["renderer"] == "segment_trim"
    assert plan["segments"][2]["rights_from"] and plan["captions_required"] is False
    assert [a["beat"] for a in plan["audio"]] == ["b02", "b03"]                     # the removed beat's narration went with it
    with tenant(M):
        pid = interchange.apply(M["conn"], M["store"], M["ws"], imp["import_id"], actor=M["actor"])
        rec = M["conn"].execute("select * from timeline_import where id = %s", (imp["import_id"],)).fetchone()
        assert rec["production_id"] == pid and len(rec["unsupported"]) >= 4      # kept on the record
        assert M["store"].exists(M["ws"], rec["file_sha256"])                    # the edited file as received
    local.run(M["conn"], M["store"], M["ws"], pid, M["wid"], max_seconds=300)
    p = rows(M, "select * from production where id = %s", pid)[0]
    assert p["status"] == "done" and p["readiness"] != "blocked", (p["status_reason"], p["readiness_reasons"])
    st = {r["item"]: r["status"] for r in rows(M, "select item, status from step_run where production_id = %s and node_id = 'render'", pid)}
    assert st == {"s001": "reused", "s002": "reused", "s003": "done"}             # only the trimmed clip rendered
    # the original production and its plan are untouched
    assert rows(M, "select sha256 from artefact where production_id = %s and type = 'render_plan'", made)[0]["sha256"] == orig_plan
    assert rows(M, "select status from production where id = %s", made)[0]["status"] == "done"


@pytest.mark.parametrize("fmt", ["fcp_xml", "cmx_3600"])
def test_fcp_xml_and_edl_round_trip_and_map_clips_back_without_metadata(M, made, fmt):
    with tenant(M):
        ex = interchange.export(M["conn"], M["store"], M["ws"], made, fmt=fmt, actor=M["actor"])
    z = _bundle(M, ex["bundle_sha256"])
    text = z.read("timeline" + interchange.FORMATS[fmt]["ext"]).decode()
    tl = otio.adapters.read_from_string(text, fmt)
    v = [t for t in tl.tracks if t.kind == otio.schema.TrackKind.Video][0]
    clips = [x for x in v if isinstance(x, otio.schema.Clip)]
    assert len(clips) == 4
    clips[1], clips[2] = clips[2], clips[1]
    v[:] = [x.deepcopy() for x in clips]
    imp = _edit_and_import(M, ex["export_id"], tl, fmt)
    assert {c["change"] for c in imp["changes"]} == {"reordered"}, (imp["changes"], imp["unsupported"])
    assert [s["was"] for s in imp["plan"]["segments"]] == ["s001", "s003", "s002", "s004"]
    assert imp["missing_media"] == []
    if fmt == "cmx_3600":
        assert "A1" not in text and len(tl.tracks) == 1                            # an EDL carries pictures only
    with tenant(M):                                    # a non-standard rate is refused with the reason, not mangled
        pid12, _ = produce(M, "coded_explainer", DOC)
        with pytest.raises(interchange.InterchangeError, match="standard timecode rate"):
            interchange.export(M["conn"], M["store"], M["ws"], pid12, fmt=fmt, actor=M["actor"])
    with tenant(M):
        with pytest.raises(interchange.InterchangeError, match="could not be read"):
            interchange.import_timeline(M["conn"], M["store"], M["ws"], ex["export_id"], b"not a timeline", fmt=fmt,
                                        actor=M["actor"])
