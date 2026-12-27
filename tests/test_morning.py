"""The morning page: only a video that passed every check, on this exact file, is ready to schedule."""
import datetime as dt
import hashlib
import json
import os
import shutil
import time

from PIL import Image

from creatoros import db, morning, postplan
from tests.test_studio import OWN, S, _q, plan_file  # noqa: F401
from tests.test_pc_episode_and_channels import pc  # noqa: F401

SYD = morning._tz()
PACK = """# Character Trial: Quinn post pack

**File:** {file} (13:57)
**Slot:** {when} Sydney. Upload Private, wait for YouTube's copyright check, then Schedule.
**Before it goes public:** hold it if the finale <changes> the verdict.

## Title
{title}

## Thumbnails (Test & Compare)
- Upload: THUMB_A.jpg
- Test against: THUMB_B.jpg

## Description (paste exactly)
Joey Quinn watched & "let him go".

Chapters
0:00 The safe

#Dexter

## Tags
dexter, joey quinn

## Settings
- Film & Animation. Not made for kids. Altered content: No
- Pinned comment: "Guilty. Would you?"
"""


def when(hours):
    return (dt.datetime.now(SYD) + dt.timedelta(hours=hours)).replace(second=0, microsecond=0)


def episode(S, at, slug="ep06-quinn", title="Quinn Knew", video=b"the finished video", gates=(("cut", "GO"), ("package", "GO")), age=3600, thumbs=("THUMB_A.jpg", "THUMB_B.jpg")):  # noqa: F811
    d = S.tmp / "prepared" / slug
    d.mkdir(parents=True, exist_ok=True)
    f = d / "q_FINAL.mp4"
    f.write_bytes(video)
    for k, t in enumerate(thumbs):
        Image.new("RGB", (64, 36), (k * 90, 20, 20)).save(d / t)
    (d / "POST-PACK.md").write_text(PACK.format(file=f.name, when=f"{at:%a %-d %b %Y, %H:%M}", title=title))
    sha = hashlib.sha256(video).hexdigest()
    (d / "review.json").write_text(json.dumps({"reviews": [{"gate": g, "sha": sha, "verdict": v, "summary": f"{g} looked at", "not_checked": "Nobody listened by ear.",
                                                           "at": dt.datetime.now(SYD).isoformat()} for g, v in gates]}))
    old = time.time() - age
    for x in d.iterdir():
        os.utime(x, (old, old))
    return d


def plan(S, *slots, template=OWN):  # noqa: F811
    plan_file(S, [{"at": a.isoformat(), "title": t, **({"slug": s} if s else {}), **kw} for a, t, s, kw in slots], template)


def whole(S):  # noqa: F811
    """What the owner can read about his videos: the Morning page, the Videos page and each video's own page."""
    S.cl.get("/")
    ids = [r["id"] for r in _q(S.dsn, "select id from planned_slot where not dropped order by publish_at")]
    return "\n".join(S.cl.get(u).text for u in ("/", "/videos", *(f"/video/{i}" for i in ids)))


def ready(S):  # noqa: F811
    """The pages once every finished file has been read."""
    morning.tick()
    t = whole(S)
    return t, "Ready to schedule</span>" in S.cl.get("/videos").text


def test_a_video_that_passed_everything_is_ready_with_all_there_is_to_paste(S):  # noqa: F811
    at = when(50)
    episode(S, at)
    plan(S, (at, "Quinn Knew", "ep06-quinn", {}), (when(70), "Open", None, {"note": "Picked by the scan"}))
    page, ok = ready(S)
    assert ok
    for x in ("Quinn Knew", f"{at:%a %-d %b, %H:%M}", r"CreatorOS\phase0\episodes\ep06-quinn", "q_FINAL.mp4", "cut looked at", "package looked at", "Nobody listened by ear",
              'data-copy="Joey Quinn watched &amp; &quot;let him go&quot;.', "dexter, joey quinn", 'data-copy="Guilty. Would you?"', "Before it goes public", "&lt;changes&gt;",
              "Film &amp; Animation", "THUMB_A.jpg", "THUMB_B.jpg"):
        assert x in page, x
    assert "No topic yet" in page and "No topic has been chosen" in page and "At risk" in page      # the open slot, three days out
    r = S.cl.get("/api/v1/morning/ep06-quinn/thumb/THUMB_A.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert not _q(S.dsn, "select 1 from upload_job") and not _q(S.dsn, "select 1 from approval")     # showing it approves and uploads nothing


BROKEN = [
    ("no verdict at all", lambda d: (d / "review.json").unlink(), "has not been checked"),
    ("the package was never checked", lambda d: _gates(d, ("cut", "GO")), "has not been checked"),
    ("the cut needs a fix", lambda d: _gates(d, ("cut", "FIX"), ("package", "GO")), "FIX. cut"),
    ("a later FIX beats the GO", lambda d: _gates(d, ("cut", "GO"), ("package", "GO"), ("cut", "FIX")), "FIX. cut"),
    ("the file changed after it passed", lambda d: _touch(d / "q_FINAL.mp4", b"another render"), "has not been checked"),
    ("an empty file", lambda d: _touch(d / "q_FINAL.mp4", b""), "is empty"),
    ("two finished files", lambda d: _touch(d / "r_FINAL.mp4", b"x"), "more than one finished file"),
    ("no post pack", lambda d: (d / "POST-PACK.md").unlink(), "POST-PACK.md is missing"),
    ("a pack for another file", lambda d: _text(d, "q_FINAL.mp4", "old_FINAL.mp4"), "It is for old_FINAL.mp4"),
    ("a pack with no tags", lambda d: _text(d, "dexter, joey quinn", ""), "no tags"),
    ("a title YouTube refuses", lambda d: _text(d, "\nQuinn Knew\n", "\n" + "Q" * 101 + "\n"), "101 characters"),
    ("a thumbnail that is not there", lambda d: (d / "THUMB_B.jpg").unlink(), "THUMB_B.jpg is not in the folder"),
    ("a thumbnail that does not open", lambda d: _touch(d / "THUMB_A.jpg", b"not a picture"), "is not a picture that opens"),
    ("a thumbnail changed after the check", lambda d: os.utime(d / "THUMB_A.jpg", (time.time() + 3600,) * 2), "changed after the stand-in"),
    ("a verdict file that cannot be read", lambda d: _touch(d / "review.json", b"{broken"), "has not been checked"),
]


def test_a_missing_or_failed_check_is_never_ready(S):  # noqa: F811
    at = when(50)
    plan(S, (at, "Quinn Knew", "ep06-quinn", {}))
    for name, change, says in BROKEN:
        shutil.rmtree(S.tmp / "prepared/ep06-quinn", ignore_errors=True)
        d = episode(S, at, video=name.encode())                       # its own fingerprint, so no earlier verdict counts
        change(d)
        page, ok = ready(S)
        assert not ok and says in page and "At risk" in page and "Nothing is waiting to be uploaded" in page, name


def _gates(d, *gates):
    sha = hashlib.sha256((d / "q_FINAL.mp4").read_bytes()).hexdigest()
    (d / "review.json").write_text(json.dumps({"reviews": [{"gate": g, "sha": sha, "verdict": v, "summary": f"{g} {v}", "at": (dt.datetime.now(SYD) + dt.timedelta(seconds=k)).isoformat()}
                                                           for k, (g, v) in enumerate(gates)]}))


def _touch(f, data):
    f.write_bytes(data)
    os.utime(f, (time.time() - 1800,) * 2)


def _text(d, a, b):
    t = (d / "POST-PACK.md").read_text()
    assert a in t
    (d / "POST-PACK.md").write_text(t.replace(a, b))


def test_a_file_still_being_read_or_copied_is_not_ready_yet(S, monkeypatch):  # noqa: F811
    at = when(50)
    d = episode(S, at)
    plan(S, (at, "Quinn Knew", "ep06-quinn", {}))
    asked = []
    monkeypatch.setattr(morning, "_read_soon", asked.append)
    page = whole(S)
    assert "is being read" in page and asked and "Ready to schedule</span>" not in page
    os.utime(d / "q_FINAL.mp4")                                        # saved just now
    assert morning.tick() == 0 and "less than a minute ago" in whole(S)


def test_the_page_reads_the_file_by_itself(S):  # noqa: F811
    at = when(50)
    episode(S, at)
    plan(S, (at, "Quinn Knew", "ep06-quinn", {}))
    S.cl.get("/")
    for _ in range(50):
        if "Ready to schedule</span>" in S.cl.get("/videos").text:
            return
        time.sleep(.1)
    raise AssertionError("never became ready")


def test_late_at_risk_and_passed_slots_are_told_apart(S):  # noqa: F811
    soon, later, far, gone = when(10), when(100), when(24 * 9), when(-5)
    episode(S, gone, slug="gone", title="Gone")
    (S.tmp / "prepared/_claims").mkdir()
    (S.tmp / "prepared/_claims" / f"character-trial-{soon:%Y-%m-%d}.txt").write_text("run: nightly\n03:15 stage: painting\n")
    plan(S, (gone, "Gone", "gone", {}), (soon, "Soon", "soon", {}), (later, "Later", "later", {"footage": "Asked for"}), (far, "Far", "far", {}))
    morning.tick()
    with db.connect(S.dsn) as c, db.tenant(c, _q(S.dsn, "select id from workspace")[0]["id"]):
        me = {"user_id": _q(S.dsn, "select id from user_account")[0]["id"]}
        items = {x["slot"]["title"]: x for ch in morning.gather(c, me)["channels"] for x in ch["items"]}
    assert {k: v["risk"] and v["risk"][0] for k, v in items.items()} == {"Gone": "Slot passed", "Soon": "Late", "Later": "At risk", "Far": None}
    page = whole(S)
    assert "painting" in page and "missed its time" not in page and "Did <a" in page and "is not finished" in page and "Under 24 hours left" in page
    with db.admin_connect(S.dsn) as c:                                 # CreatorOS saw it go up
        c.execute("insert into publication (workspace_id, channel_id, title, published_at, method, source, author_kind, author_ref) select workspace_id, id, 'gone', now(), 'manual',"
                  " 'youtube_api', 'step', 't' from channel where name = 'Character Trial'")
    page = whole(S)
    assert "On YouTube." in page and "Did <a" not in page and "Overdue" not in page


def test_what_does_not_match_is_said_but_does_not_block(S):  # noqa: F811
    at = when(50)
    d = episode(S, at + dt.timedelta(hours=3))
    os.utime(d / "POST-PACK.md", (time.time() + 3600,) * 2)
    plan(S, (at, "Quinn Knew, Really", "ep06-quinn", {}))
    page, ok = ready(S)
    assert ok and "but the plan says" in page and "edited after the stand-in checked it" in page and "The plan calls it" in page


def test_a_missing_or_broken_plan_is_said_out_loud(S):  # noqa: F811
    assert "posting plan file is missing" in S.cl.get("/").text
    (S.tmp / "prepared/_plan").mkdir()
    (S.tmp / "prepared/_plan/plan.json").write_text("{broken")
    assert "Not read" in S.cl.get("/").text


def test_only_the_episodes_own_pictures_are_served(S):  # noqa: F811
    at = when(50)
    d = episode(S, at)
    (S.tmp / "prepared/secret.jpg").write_bytes(b"x")
    os.symlink(S.tmp / "prepared/secret.jpg", d / "link.jpg")
    episode(S, at, slug="unplanned")
    plan(S, (at, "Quinn Knew", "ep06-quinn", {}))
    S.cl.get("/")
    for bad in ("ep06-quinn/thumb/link.jpg", "ep06-quinn/thumb/review.json", "ep06-quinn/thumb/..%2Fsecret.jpg", "ep06-quinn/thumb/q_FINAL.mp4", "unplanned/thumb/THUMB_A.jpg", "_plan/thumb/plan.json"):
        assert S.cl.get("/api/v1/morning/" + bad).status_code == 404, bad
    S.cl.cookies.clear()
    assert S.cl.get("/api/v1/morning/ep06-quinn/thumb/THUMB_A.jpg").status_code == 401


def test_a_slug_that_is_a_path_is_never_followed(S):  # noqa: F811
    at = when(50)
    plan(S, (at, "X", "../saved", {}))
    assert morning.folder("../saved") is None and "Topic chosen" in S.cl.get("/videos").text


def test_the_page_changes_no_file(S):  # noqa: F811
    at = when(50)
    episode(S, at)
    plan(S, (at, "Quinn Knew", "ep06-quinn", {}))
    snap = lambda: {str(f): (f.stat().st_mtime_ns, f.stat().st_size) for f in (S.tmp / "prepared").rglob("*")}  # noqa: E731
    a = snap()
    ready(S)
    assert snap() == a


def test_the_pc_tick_reads_finished_files_ahead_of_time(S):  # noqa: F811
    episode(S, when(50))
    (S.tmp / "out").mkdir()
    out = postplan.tick(S.dsn, S.store)
    assert out["files_read"] == 1 and postplan.tick(S.dsn, S.store)["files_read"] == 0
