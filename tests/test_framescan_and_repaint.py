"""Every frame looked at, the logo-wipe blocker, frozen last frames, two painters at most, and repairs that repaint only
what they touched."""
import json
import os
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from creatoros import db
from creatoros.production import checks, episode, finish, framescan, render, steps_clip, timeline
from tests.test_pc_episode_and_channels import ROOT, _q, pc  # noqa: F401
from tests.test_studio import CID, H, S, judge, put, settle  # noqa: F401
from creatoros.production import local

FPS = 24
RED, GREEN, GREY, WIPE = (170, 40, 40), (40, 150, 60), (120, 120, 120), (10, 98, 240)


def film(path, *shots, size=(320, 180), fps=FPS):
    """(colour, frames) one after another, each with a small moving mark so no shot is a dead still."""
    w, h = size
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "12",
                          "-pix_fmt", "yuv420p", str(path)], stdin=subprocess.PIPE)
    k = 0
    for colour, n in shots:
        for _ in range(n):
            f = np.empty((h, w, 3), np.uint8)
            f[:] = colour
            f[80:100, k % 200:k % 200 + 20] = 255
            p.stdin.write(f.tobytes())
            k += 1
    p.stdin.close()
    assert p.wait() == 0
    return str(path)


def spans(*ns):
    c, out = 0, []
    for k, n in enumerate(ns):
        out.append((c, c + n, f"s{k + 1:03d}"))
        c += n
    return out


# -- the scan -------------------------------------------------------------------------------------------

def test_leftovers_at_both_ends_of_a_shot_and_a_flash_are_found_and_clean_cuts_are_not(tmp_path):
    clean = framescan.scan(film(tmp_path / "a.mp4", (RED, 40), (GREEN, 40), (RED, 40)), spans(40, 40, 40))
    assert clean["frames"] == 120 and clean["found"] == [] and clean["logo"] == [] and clean["black"] == []
    r = framescan.scan(film(tmp_path / "b.mp4", (RED, 37), (GREY, 3), (GREEN, 2), (RED, 38), (GREEN, 20), (GREY, 1), (GREEN, 19)), spans(40, 40, 40))
    assert [(x["frame"], x["frames"], x["kind"], x.get("edge"), x.get("segment")) for x in r["found"]] == [
        (37, 3, "leftover", "end", "s001"), (40, 2, "leftover", "start", "s002"), (100, 1, "flash", None, None)]


def test_a_shot_that_moves_fast_all_the_time_is_not_called_a_leftover(tmp_path):
    drawn = [(RED if k % 2 else GREEN, 2) for k in range(20)]                      # drawn action: a new picture every second frame
    r = framescan.scan(film(tmp_path / "a.mp4", *drawn), spans(40))
    assert not [x for x in r["found"] if x["kind"] == "leftover"]


def test_a_logo_wipe_is_found_and_a_blue_sky_is_not(tmp_path):
    f = film(tmp_path / "a.mp4", (RED, 72), (WIPE, 10), (GREEN, 62))
    assert framescan.scan(f)["logo"] == [[72, 82]]
    (a, b), = framescan.wipes(f)
    assert abs(a - (3 - .95)) < .1 and abs(b - 3.75) < .1
    sky = np.full((27, 48, 3), 120, np.int16)
    sky[:4] = WIPE                                                                 # 15 percent of the picture
    assert framescan.logo_share(sky) > framescan.LOGO_SHARE and framescan._logos([framescan.logo_share(sky)] * 9, 2, 0.18) == []


def _plan(*ns):
    segs = [{"id": i, "renderer": "footage", "frames": b - a, "params": {}, "t0": a / FPS, "t1": b / FPS} for a, b, i in spans(*ns)]
    return {"fps": FPS, "frames": sum(ns), "segments": segs}


def test_the_check_says_where_and_an_unreadable_video_fails_it(tmp_path):
    f = film(tmp_path / "a.mp4", (RED, 38), (GREY, 2), (GREEN, 40))
    stray, logo = checks.every_frame(f, _plan(40, 40))
    assert stray["result"] == "fail" and stray["severity"] == "major" and stray["where"] == [
        {"t": 1.58, "frames": 2, "what": "leftover", "segment": "s001", "edge": "end"}]
    assert logo["result"] == "pass" and logo["evidence"]["frames_looked_at"] == 80
    (tmp_path / "bad.mp4").write_bytes(b"not a video")
    assert [r["result"] for r in checks.every_frame(str(tmp_path / "bad.mp4"), _plan(40, 40))] == ["fail", "fail"]
    assert [r["result"] for r in checks.every_frame(f, _plan(40, 60))] == ["fail", "fail"]      # not every planned frame was there


# -- the logo-wipe blocker ------------------------------------------------------------------------------

IDX = {"A": {"sha": "a", "duration": 60.0, "wipes": [[20.0, 21.7]], "shots": [{"n": 1, "start": 15.0, "end": 30.0, "luma": 90}, {"n": 2, "start": 30.0, "end": 45.0, "luma": 90}]}}


def _select(*beats, dur=3.0):
    class In:
        def __init__(self, v, item=None):
            self.v, self.meta = v, {"item": item}

        def json(self):
            return self.v
    cfg = {k: f.default for k, f in steps_clip.STEPS["clip.select"].config.items()} if hasattr(steps_clip, "STEPS") else None
    from creatoros.production.registry import STEPS
    cfg = {k: f.default for k, f in STEPS["clip.select"].config.items()}
    ctx = type("C", (), {"config": cfg, "inputs": {"beats": In({"beats": list(beats)}), "timing": In({"lines": {b["id"]: {"dur": dur} for b in beats}}),
                                                   "indexes": [In(v, k) for k, v in IDX.items()]}})()
    return steps_clip.s_select(ctx)["picks"].json


def beat(i, treatment="footage", **p):
    return {"id": i, "treatment": treatment, "params": {"from": "A", **p}}


def test_shots_picked_by_code_stay_clear_of_a_wipe():
    got = _select(beat("n1"), beat("n2"), beat("n3"))["picks"]
    assert got and all(x["in"] + x["dur"] <= 20.0 or x["in"] >= 21.7 for p in got.values() for x in p)


def test_a_chosen_range_is_frozen_just_before_a_wipe_or_refused():
    r = _select(beat("b1", "bite", at="17-20.8"))
    assert r["picks"]["b1"][0]["hold_from"] == 20.0 and "frozen" in r["notes"][0]
    r = _select(beat("n1", ranges="A@17.4-20.6"))
    assert r["picks"]["n1"][0]["hold_from"] == 20.0
    for bad in (beat("b1", "bite", at="17-25"), beat("b1", "bite", at="20.5-23"), beat("n1", ranges="A@20.1-24"), beat("n1", ranges="freeze:A@20.5-24")):
        with pytest.raises(RuntimeError, match="streaming-logo wipe"):
            _select(bad)
    assert "hold_from" not in _select(beat("b1", "bite", at="17-25", wipe_ok="1"))["picks"]["b1"][0]      # a person looked: it is a blue door


def test_the_index_of_a_real_file_holds_its_wipes(tmp_path):
    f = film(tmp_path / "a.mp4", (RED, 72), (WIPE, 10), (GREEN, 62))
    ctx = type("C", (), {"item": {"sha": "a", "key": "A"}, "file": lambda self, sha: f, "config": {"threshold": .12}})()
    assert len(steps_clip.s_index(ctx)["index"].json["wipes"]) == 1


# -- freezing the last frames ---------------------------------------------------------------------------

def test_the_last_frames_of_a_shot_can_be_frozen(tmp_path):
    src = film(tmp_path / "s.mp4", (RED, 21), (GREEN, 40))                          # the source cuts 3 frames before the shot ends
    spec = {"fps": FPS, "size": [320, 180], "frames": 24, "params": {"in": 0.0, "motion": "none"}}
    render.r_footage(spec, {"src": src}, str(tmp_path / "plain.mp4"), str(tmp_path))
    assert framescan.scan(str(tmp_path / "plain.mp4"), spans(24))["found"][0]["frames"] == 3
    spec["params"]["hold_frames"] = 3
    render.r_footage(spec, {"src": src}, str(tmp_path / "held.mp4"), str(tmp_path))
    r = framescan.scan(str(tmp_path / "held.mp4"), spans(24))
    assert r["frames"] == 24 and r["found"] == []
    a, b = [list(framescan.thumbs(str(tmp_path / f))) for f in ("plain.mp4", "held.mp4")]
    assert all(np.abs(x - y).mean() < 2 for x, y in zip(a[:21], b[:21])) and np.abs(b[20] - b[23]).mean() < 1


def test_frozen_frames_are_written_in_a_script_and_planned_as_still():
    got = steps_clip.exact_ranges("A@1-3~20,A@5-9", 4.0, IDX, "n1")
    assert got[0]["hold_frames"] == 20 and "hold_frames" not in got[1]
    beats = [{"id": "n1", "kind": "N", "treatment": "footage", "params": {}}]
    cfg = {"fps": FPS, "size": [320, 180]}
    _, plan = timeline.build(beats, {"n1": {"dur": 3.8, "sha": "v"}}, {"n1": got}, {}, {"assets": []}, cfg)
    assert plan["segments"][0]["params"]["hold_frames"] == 20 and plan["static_ranges"] == [[round(2 - 20 / 24, 3), 2.0]]
    assert "hold_frames" not in plan["segments"][1]["params"]                       # nothing else about the plan changed
    with pytest.raises(timeline.TimelineError, match="cannot freeze"):
        timeline.build(beats, {"n1": {"dur": 3.8, "sha": "v"}}, {"n1": [{**got[0], "hold_frames": 48}, got[1]]}, {}, {"assets": []}, cfg)


# -- two painters at most -------------------------------------------------------------------------------

def test_never_more_than_two_painters_at_once_even_across_processes(tmp_path):
    code = ("import sys,time,pathlib\nfrom creatoros.production import finish\nwith finish._slot():\n"
            " f=pathlib.Path(sys.argv[1]);f.write_text(str(time.time()));time.sleep(.5);print(f.read_text(),time.time())")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "TMPDIR": str(tmp_path)}
    ps = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path / f"p{k}")], env=env, stdout=subprocess.PIPE, text=True) for k in range(5)]
    t = [tuple(map(float, p.communicate(timeout=60)[0].split())) for p in ps]
    assert len(t) == 5 and max(sum(a <= x < b for a, b in t) for x, _ in t) == 2


def test_paint_never_starts_more_than_two(monkeypatch, tmp_path):
    live, most, lock = [0], [0], threading.Lock()

    class P:
        returncode = 0

        def __init__(self, *a, **k):
            with lock:
                live[0] += 1
                most[0] = max(most[0], live[0])

        def communicate(self):
            time.sleep(.01)
            live[0] -= 1
            return "", ""
    monkeypatch.setattr(finish.subprocess, "Popen", P)
    monkeypatch.setattr(finish, "join", lambda *a: None)
    finish._paint("v", {"fps": 24}, {}, str(tmp_path), "o", [(k, k + 1) for k in range(9)], procs=8)
    assert most[0] == 2


# -- repainting only what changed -----------------------------------------------------------------------

LOOK = {"accent": "#D62D28", "second": "#285FAC", "paper": "#F4F0E8", "theme": "casefile", "ground": "", "highlight": "", "edge": ""}
COLOURS = [(150, 60, 60), (60, 150, 60), (60, 60, 150), (150, 150, 60), (60, 150, 150), (150, 60, 150), (110, 90, 60), (90, 110, 130)]


def lay_of(video, beats, params, words):
    t, B, seg, audio, timing = 0, [], [], [], {}
    for i, tr, n in beats:
        B.append({"id": i, "t0": t / FPS, "t1": (t + n) / FPS, "treatment": tr})
        seg.append({"t0": t / FPS, "t1": (t + n) / FPS, "beat": i, "renderer": "card" if tr == "title_card" else "footage", "frames": n, "params": {}, "media": {"src": i}})
        if tr == "footage":
            audio.append({"kind": "vo", "beat": i, "t": t / FPS})
            ws = words.get(i, "One two three.").split()
            timing[i] = {"words": [[w, k * .3, k * .3 + .25] for k, w in enumerate(ws)]}
        t += n
    plan = {"fps": FPS, "frames": t, "size": [320, 180], "duration": t / FPS, "audio": audio, "beats": B, "segments": seg}
    return finish.layout(plan, [{"id": i, "text": i, "params": params.get(i, {})} for i, _, _ in beats], timing, {"board": True, "counter": ""})


BEATS = [("a", "footage", 96), ("b", "footage", 96), ("c1", "title_card", 48), ("d", "footage", 96), ("e", "footage", 96), ("f", "footage", 96), ("g", "footage", 96), ("h", "footage", 96)]


def painted(tmp, name, video, lay, a, b):
    out = str(tmp / f"{name}.mp4")
    w = tmp / f"w{name}"
    w.mkdir()
    return finish.paint_stretch(video, lay, LOOK, a, b, str(w), out)["picture"]


def test_a_stretchs_key_changes_when_its_picture_does_and_only_then(tmp_path, monkeypatch):
    monkeypatch.setattr(finish, "PART_SECONDS", 8)
    v = film(tmp_path / "v.mp4", *[(COLOURS[k], n) for k, (_, _, n) in enumerate(BEATS)])
    base = lay_of(v, BEATS, {}, {})
    parts = finish.split(v, base, LOOK)
    assert len(parts) >= 3 and parts[0]["a"] == 0 and parts[-1]["b"] == base["frames"] and all(x["b"] == y["a"] for x, y in zip(parts, parts[1:]))
    was = {p["id"]: painted(tmp_path, "base" + p["id"], v, base, p["a"], p["b"]) for p in parts}
    k2 = {**dict(enumerate(COLOURS))}
    k2[3] = (30, 60, 200)                                                               # another picture behind beat d
    v2 = film(tmp_path / "v2.mp4", *[(k2[k], n) for k, (_, _, n) in enumerate(BEATS)])
    changes = [("words", v, lay_of(v, BEATS, {}, {"h": "Quite different words here."})), ("tag", v, lay_of(v, BEATS, {"g": {"tag": "QUINN/Detective@0.2-2"}}, {})),
               ("look", v, lay_of(v, BEATS, {"e": {"look": "full", "trans": "cut"}}, {})), ("title", v, lay_of(v, BEATS, {"c1": {"text": "Another title"}}, {})), ("picture", v2, lay_of(v2, BEATS, {}, {}))]
    for name, vid, lay in changes:
        now = finish.split(vid, lay, LOOK)
        assert [(p["a"], p["b"]) for p in now] == [(p["a"], p["b"]) for p in parts], name
        moved = {p["id"] for p, q in zip(now, parts) if p["key"] != q["key"]}
        differs = {p["id"] for p in now if painted(tmp_path, name + p["id"], vid, lay, p["a"], p["b"]) != was[p["id"]]}
        assert differs and differs <= moved, (name, differs, moved)                      # never keeps a stretch that would look different
        assert moved != {p["id"] for p in parts}, name                                   # and never paints it all again for one change
    assert [p["key"] for p in finish.split(v, base, {**LOOK, "accent": "#00FF00"})] != [p["key"] for p in parts]


def test_the_join_is_proved_frame_by_frame(tmp_path):
    a, b = film(tmp_path / "a.mp4", (RED, 30)), film(tmp_path / "b.mp4", (GREEN, 30))
    P = [{"a": 0, "b": 30, "picture": finish.digest_of(finish.frame_hashes(a))}, {"a": 30, "b": 60, "picture": finish.digest_of(finish.frame_hashes(b))}]
    finish.join([a, b], [30, 30], FPS, str(tmp_path), str(tmp_path / "ab.mp4"))
    finish.prove(str(tmp_path / "ab.mp4"), P)
    finish.join([b, a], [30, 30], FPS, str(tmp_path), str(tmp_path / "ba.mp4"))
    with pytest.raises(finish.FinishError, match="not the ones that were painted"):
        finish.prove(str(tmp_path / "ba.mp4"), P)
    with pytest.raises(finish.FinishError):
        finish.prove(a, P)


def test_a_repair_in_creatoros_paints_one_part_again_and_shows_the_rest_is_the_same(S, monkeypatch):  # noqa: F811
    """The whole way: make an episode, repair one line on its review page's terms, and read the proof."""
    from creatoros.review import repairs
    monkeypatch.setattr(finish, "PART_SECONDS", 3)
    real = episode.launch
    monkeypatch.setattr(episode, "launch", lambda *a, params=None, **k: real(*a, **{**k, "voice": "placeholder_espeak"}, params={**(params or {}), "voice": "en-us+m3", "width": 640, "height": 360}))
    lines = [f"N[footage from={CID}]: Line number {w} is about the old keeper and the light he kept." for w in ("one", "two", "three", "four")]
    first = "TITLE: t\n" + "\n".join(lines) + "\n"
    put(S, script=first, hd=False)
    assert S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 200
    j = settle(S)
    ws = _q(S.dsn, "select id from workspace")[0]["id"]
    with db.connect(S.dsn) as c:
        w = local.local_worker(c, ws)
        assert local.run(c, S.store, ws, j["production"], w)["status"] == "done"
        with db.tenant(c, ws):
            assert repairs.unchanged(c, j["production"]) is None                          # nothing before it
            m = c.execute("select a.meta from production p join artefact a on a.id = p.final_artefact_id where p.id = %s", (j["production"],)).fetchone()["meta"]
            assert m["finished"] and len(m["stretches"]) >= 3 and m["stretches"][-1][1] == m["frames"]
            owner = ("person", str(_q(S.dsn, "select id from user_account")[0]["id"]))
            from creatoros.production import engine
            new = engine.revise(c, S.store, ws, j["production"], actor=owner, script=first.replace(lines[3], lines[3].replace("[footage ", '[footage tag="THE KEEPER@0.3-1.5" ')))
        assert local.run(c, S.store, ws, new, w)["status"] == "done"
        with db.tenant(c, ws):
            r = repairs.unchanged(c, new)
            runs = {x["status"]: x["n"] for x in c.execute("select status, count(*) n from step_run where production_id = %s and node_id = 'paint' group by status", (new,))}
    assert r["same_length"] and 0 < r["changed"] < r["stretches"] and r["changed"] == runs["done"] and runs["reused"] == r["stretches"] - r["changed"]
    assert 0 < r["frames_same"] < r["frames"] and r["where"][0][0] > 0
    page = S.cl.get(f"/review/{new}").text
    assert "What this version changed" in page and f"{r['changed']} of {r['stretches']} stretches changed" in page and f"{r['frames_same']:,} of {r['frames']:,} frames" in page


def test_chapter_lines_come_from_the_cards():
    from creatoros.review.web import chapters
    lay = {"fps": 24, "frames": 24 * 90, "beats": [{"id": x, "f0": f} for x, f in (("a", 0), ("c1", 24 * 22 + 5), ("b", 600), ("c2", 24 * 62))],
           "chapters": [{"beat": "c1", "title": "The safe"}, {"beat": "c2", "title": "The tape"}]}
    assert chapters(lay) == (["0:00 Start", "0:22 The safe", "1:02 The tape"], "")
    lay["frames"] = 24 * 65
    assert "10 seconds" in chapters(lay)[1]
