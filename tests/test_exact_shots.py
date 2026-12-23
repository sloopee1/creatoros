"""Exact shot lists, freezes, muted words and case graphics: what a person chose is what is shown and heard."""
import subprocess

import numpy as np
import pytest

from creatoros.production import registry, steps_clip, timeline

registry.load_all()
IDX = {"a": {"sha": "A" * 64, "duration": 20.0}, "b_1": {"sha": "B" * 64, "duration": 5.0}}


def test_ranges_are_used_in_order_and_trimmed_to_the_line():
    got = steps_clip.exact_ranges("a@1-3,b_1@0.5-2,freeze:a@8-12(0.4,0.3,0.1)", 4.5, IDX, "x")
    assert [(g["key"], g["in"], g["dur"]) for g in got] == [("a", 1.0, 2.0), ("b_1", 0.5, 1.5), ("a", 8.0, 1.0)]
    assert got[2]["freeze"] and got[2]["ring"] == [0.4, 0.3, 0.1]


@pytest.mark.parametrize("spec,why", [("a@1-3", "too short"), ("zz@1-9", "not an indexed"), ("b_1@3-9", "outside"), ("a@5-2", "outside"),
                                      ("nonsense", "cannot read")])
def test_a_bad_or_short_list_is_an_error_never_a_filler(spec, why):
    with pytest.raises(RuntimeError, match=why):
        steps_clip.exact_ranges(spec, 5.0, IDX, "x")


def test_freeze_is_planned_as_static_and_a_mute_reaches_the_sound():
    beats = [{"id": "n", "kind": "N", "treatment": "footage", "text": "t", "params": {}}, {"id": "q", "kind": "B", "treatment": "bite", "text": "", "params": {}}]
    picks = {"n": [{"key": "a", "sha": "A" * 64, "in": 1.0, "dur": 1.2, "freeze": True, "ring": None}],
             "q": [{"key": "a", "sha": "A" * 64, "in": 4.0, "dur": 2.0, "mute": [[4.5, 5.0]]}]}
    man = {"assets": [{"key": "a", "sha": "A" * 64}]}
    _, plan = timeline.build(beats, {"n": {"dur": 1.0, "sha": "C" * 64}}, picks, {}, man, {"fps": 24, "size": [640, 360]})
    assert plan["segments"][0]["params"]["freeze"] and plan["static_ranges"]
    assert next(x for x in plan["audio"] if x["kind"] == "bite")["mute"] == [[4.5, 5.0]]
    assert "freeze" not in plan["segments"][1]["params"]                  # ordinary segments keep their old cache key


T = "One|Two|Three"


@pytest.mark.parametrize("params", [dict(kind="tally", n="2", items=T), dict(kind="columns", left="L", right="R", litems=T, ritems="x"),
                                    dict(kind="charge", text="PARANOIA", sub="A v. B", stamp="NOT GUILTY"), dict(kind="nameplate", text="NAME", sub="s")])
def test_case_graphics_draw_the_planned_frames(params, tmp_path):
    out = str(tmp_path / "g.mp4")
    registry.RENDERERS["case_graphic"]({"fps": 24, "size": [640, 360], "frames": 36, "params": params}, {}, out, str(tmp_path))
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", out, "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
    f = np.frombuffer(raw, np.uint8).reshape(-1, 360, 640)
    assert len(f) == 36 and f[-1].std() > 10 and np.abs(f[0].astype(int) - f[-1]).mean() > .3     # something is drawn, and it moves


def test_case_graphics_refuse_bad_input(tmp_path):
    for p in (dict(kind="pie"), dict(kind="tally", n="9", items=T), dict(kind="columns", litems="x")):
        with pytest.raises(RuntimeError):
            registry.RENDERERS["case_graphic"]({"fps": 24, "size": [320, 180], "frames": 5, "params": p}, {}, str(tmp_path / "g.mp4"), str(tmp_path))
