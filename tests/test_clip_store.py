"""The clip store's helper, with a stand-in speech model: new clips become searchable, bad ones do not stop it."""
import json
import os
import shutil
import subprocess
import sys

import pytest

SRC = os.path.join(os.path.dirname(__file__), "../clip-store")
FAKE = '''
import watch, sys
def fake(path):
    if "BAD" in path: raise RuntimeError("bad")
    return [[1.0, 2.0, "Surprise, Sergeant Dokes."]], 3.0
watch.transcribe = fake
watch.once()
'''


@pytest.fixture()
def st(tmp_path):
    d, hq = tmp_path / "store", tmp_path / "hq"
    d.mkdir()
    for f in ("store.py", "page.py", "watch.py"):
        shutil.copy(os.path.join(SRC, f), d)
    (d / "catalogue.json").write_text(json.dumps({"held": {}, "official": {"dexter": {"AAAAAAAAAAA": {"id": "AAAAAAAAAAA", "title": "Doakes finds out"}}}}))
    (d / "fake.py").write_text(FAKE)

    def clip(rel, old=True, size=60000):
        p = hq / "tvclips" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"0" * size)
        if old:
            os.utime(p, (1, 1))

    def run(n=1):
        for _ in range(n):
            subprocess.run([sys.executable, "fake.py"], cwd=d, env={**os.environ, "HQ": str(hq)}, check=True, capture_output=True)
        return json.loads((d / "status.json").read_text())
    st = type("S", (), {})()
    st.d, st.clip, st.run = d, clip, run
    st.find = lambda w: subprocess.run([sys.executable, "store.py", "find", w], cwd=d, capture_output=True, text=True).stdout
    return st


def test_a_new_download_becomes_searchable_by_line_and_name(st):
    st.clip("library/dexter/AAAAAAAAAAA.mp4")
    s = st.run()
    assert s["clips"] == 1 and s["waiting"] == 0
    assert "Doakes finds out" in st.find("doakes") and "library/dexter" in st.find("surprise")
    assert "Sergeant Doakes" in (st.d / "Search my clips.html").read_text()


def test_unfinished_foreign_and_unrelated_files_are_left_alone(st):
    st.clip("library/dexter/AAAAAAAAAAA.mp4", old=False)          # still being written
    st.clip("dexter-ep04/work/BBBBBBBBBBB.mp4")                   # a working file, not a source
    st.clip("arcrecap/ep01/src/CCCCCCCCCCC.mp4")                  # Japanese: listed, not transcribed
    s = st.run()
    assert s["clips"] == 1 and s["waiting"] == 0 and not (st.d / "transcripts").exists()


def test_a_bad_file_is_tried_three_times_and_does_not_block_others(st):
    st.clip("library/dexter/BAD_BAD_BAD.mp4")
    st.clip("library/dexter/AAAAAAAAAAA.mp4")
    s = st.run(6)
    assert s["failed"] == {"BAD_BAD_BAD": 3} and s["waiting"] == 0 and st.find("surprise")
