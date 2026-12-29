"""Episodes and Clips: a clip video made entirely from CreatorOS's own pages."""
import atexit
import datetime as dt
import functools
import json
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import httpx
import pytest

from creatoros import api, auth, channel_setup, db, postplan, retention, storage, studio
from creatoros.production import voice
from tests.test_pc_episode_and_channels import ROOT, _q, pc  # noqa: F401
from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in

H = {"X-Requested-With": "CreatorOS"}
CID = "abcdefghijk"


@functools.cache
def _film():
    """The test film, made once in a run and copied after that."""
    f = pathlib.Path(tempfile.mkdtemp(prefix="creatoros-film-")) / "film.mp4"
    subprocess.run([sys.executable, str(ROOT / "phase3/fixtures/make_source_film.py"), str(f)], check=True, capture_output=True)
    atexit.register(shutil.rmtree, f.parent, True)
    return f


@pytest.fixture
def S(pc, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient
    dsn, tmp = pc
    channel_setup.run(dsn, str(ROOT / "phase10/channels/setup.json"))
    for env, name in (("CREATOROS_CLIPS", "clips"), ("CREATOROS_CLIP_STORE", "store"), ("CREATOROS_EPISODES", "prepared"),
                      ("CREATOROS_CLIP_REQUESTS", "requests"), ("CREATOROS_VOICE_SAVED", "saved")):
        (tmp / name).mkdir()
        monkeypatch.setenv(env, str(tmp / name))
    monkeypatch.setenv("CREATOROS_DOWNLOADER_HEALTH", str(tmp / "health.json"))
    film = tmp / "clips/library/dexter" / f"{CID}.mp4"
    film.parent.mkdir(parents=True)
    shutil.copy(_film(), film)
    q = sqlite3.connect(tmp / "store/clips.sqlite")
    q.executescript("create table clip(id text primary key,title text,channel text,published text,seconds int,file text,rights text,transcribed int);"
                    "create virtual table line using fts5(text,clip unindexed,start unindexed,stop unindexed,tokenize='porter unicode61');")
    q.execute("insert into clip values(?,?,?,?,?,?,?,1)", (CID, "Doakes <b>finds</b> out", "Dexter Official", "", 40, "f", ""))
    q.execute("insert into line values('Surprise, blood slides.',?,3.2,5.0)", (CID,))
    q.commit()
    q.close()
    idp = FakeIdP()
    idp.email = "owner@example.test"
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback", http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    store = storage.LocalStore(str(tmp / "files"), b"s" * 40)
    app = api.create_app(dsn, store=store, provider=prov, session_secret=SECRET, cookie_secure=False)
    with TestClient(app, follow_redirects=False) as cl:
        sign_in(cl, idp)
        yield type("S", (), {"cl": cl, "dsn": dsn, "tmp": tmp, "store": store})


def judge(S, slug, *verdicts, **kw):
    """The stand-in's file: (gate, sha, verdict) each."""
    (S.tmp / "prepared" / slug / "review.json").write_text(json.dumps({"reviews": [
        {"gate": g, "sha": sha, "verdict": v, "summary": f"{g} {v}", "at": f"2026-12-25T10:{k:02d}:00+11:00", **kw} for k, (g, sha, v) in enumerate(verdicts)]}))


OWN = {"week_of": dt.date.today().isoformat(), "url": "https://youtu.be/own", "title": "A winner", "channel": "Them",
       "structure": [{"time": "0:00", "beat": "Hook", "job": "Opens"}]}


def put(S, slug="ep05", script=f"TITLE: t\nN[footage from={CID}]: A first line.\n", passed=True, **meta):
    d = S.tmp / "prepared" / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / "script.txt").write_text(script)
    (d / "episode.json").write_text(json.dumps({"title": "Doakes Was Right", "channel": "Character Trial", **meta}))
    if not (S.tmp / "prepared/_plan/plan.json").exists():
        plan_file(S, [], OWN)
    if passed:
        judge(S, slug, ("script", postplan.script_sha(script), "GO"))
    return d


def settle(S, slug="ep05"):
    for _ in range(100):
        j = studio.job(slug)
        if j.get("state") != "preparing":
            return j
        time.sleep(.1)
    raise AssertionError("still preparing")


def test_an_episode_left_on_the_pc_is_made_from_the_page(S):
    put(S)
    page = S.cl.get("/episodes").text
    assert "Doakes Was Right" in page and "Ready to make" in page
    one = S.cl.get("/episodes/ep05").text
    assert "13 of your prepaid" in one                                         # "A first line." is what the voice would use
    assert S.cl.post("/api/v1/episodes/ep05/make").status_code == 403          # no same-site header
    assert S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 200
    j = settle(S)
    assert j["state"] == "started", j
    p = _q(S.dsn, "select title, params, author_kind from production where id = %s", j["production"])[0]
    assert p["title"] == "Doakes Was Right" and p["params"]["width"] == 1920 and p["author_kind"] == "person"
    a = _q(S.dsn, "select rights_basis, verification from asset")
    assert [(x["rights_basis"], x["verification"]) for x in a] == [("commentary_claim", "unverified")]
    assert S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 409   # one at a time
    assert "Being made" in S.cl.get("/episodes").text


def test_what_is_missing_is_said_and_nothing_starts(S):
    put(S, script="N[footage from=ZZZZZZZZZZZ]: One.\nnonsense\n", channel="Nobody")
    page = S.cl.get("/episodes/ep05").text
    assert "ZZZZZZZZZZZ" in page and "no channel called Nobody" in page and "line 2" in page
    r = S.cl.post("/api/v1/episodes/ep05/make", headers=H)
    assert r.status_code == 422 and not _q(S.dsn, "select 1 from production") and studio.job("ep05") == {}
    assert S.cl.get("/episodes/..%2Fsecret").status_code == 404 and S.cl.get("/episodes/none").status_code == 404


def test_lines_already_voiced_are_brought_over_and_cost_nothing(S):
    d = put(S)
    (d / "voice").mkdir()
    spec = _q(S.dsn, "select profile from channel where name = 'Character Trial'")[0]["profile"]["creatoros"]["voice"]
    k = voice.saved_key("A first line.", spec)
    (d / "voice" / f"{k}.wav").write_bytes(b"RIFF")
    (d / "voice" / f"{k}.json").write_text("{}")
    assert "uses no ElevenLabs characters" in S.cl.get("/episodes/ep05").text
    S.cl.post("/api/v1/episodes/ep05/make", headers=H)
    assert settle(S)["state"] == "started" and (S.tmp / "saved" / f"{k}.wav").read_bytes() == b"RIFF"


def test_a_restart_part_way_through_is_reported_and_can_be_repeated(S, monkeypatch):
    put(S)
    studio._set("ep05", state="preparing")
    monkeypatch.setattr(studio, "BOOT", "another")
    assert "Press Make again" in S.cl.get("/episodes/ep05").text
    assert S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 200 and settle(S)["state"] == "started"


def test_a_stopped_studio_refuses_and_says_why(S):
    put(S)
    assert S.cl.post("/api/v1/stop-switch", headers=H, json={"engage": True, "reason": "testing the switch"}).status_code == 200
    S.cl.post("/api/v1/episodes/ep05/make", headers=H)
    j = settle(S)
    assert j["state"] == "failed" and "stop" in j["error"].lower() and not _q(S.dsn, "select 1 from production")


def test_a_script_can_be_written_on_the_page(S):
    r = S.cl.post("/api/v1/episodes", headers=H, json={"title": "My <i>Script", "channel": "Character Trial", "script": f"N[footage from={CID}]: Hello."})
    assert r.status_code == 200
    page = S.cl.get(r.json()["url"]).text
    assert "Ready to make" in page and "My &lt;i&gt;Script" in page and "<i>Script" not in page
    assert S.cl.post("/api/v1/episodes", headers=H, json={"title": "x", "channel": "Nobody", "script": "N: hi"}).status_code == 422


def test_clips_are_searched_and_watched(S):
    page = S.cl.get("/clips", params={"q": "blood slide"}).text
    assert "Surprise, blood slides." in page and f"{CID}@3.2-5.0" in page and f"/clips/{CID}?t=3" in page
    assert "&lt;b&gt;finds" in page and "<b>finds" not in page
    assert S.cl.get("/clips", params={"q": '" OR *'}).status_code == 200       # search text is never query syntax
    assert "<video" in S.cl.get(f"/clips/{CID}?t=3").text
    r = S.cl.get(f"/api/v1/clips/{CID}/file", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    assert S.cl.get("/clips/ZZZZZZZZZZZ").status_code == 404
    S.cl.cookies.clear()
    assert S.cl.get(f"/api/v1/clips/{CID}/file").status_code in (302, 303, 307, 401)


def test_a_request_only_leaves_a_line_for_the_separate_fetcher(S):
    (S.tmp / "clips/queue.txt").write_text("https://www.youtube.com/watch?v=QQQQQQQQQQQ | tvclips/library/dexter\n")
    links = f"https://youtu.be/BBBBBBBBBBB?t=3 https://www.youtube.com/watch?v=QQQQQQQQQQQ https://www.youtube.com/watch?v={CID}"
    r = S.cl.post("/api/v1/clips/requests", headers=H, json={"links": links, "show": "dexter"})
    assert r.json() == {"added": 1}
    f = list((S.tmp / "requests").glob("*.txt"))
    assert len(f) == 1 and f[0].read_text().split() == ["https://www.youtube.com/watch?v=BBBBBBBBBBB", "|", "tvclips/library/dexter"]
    for bad, show in (("https://evil.example/watch?v=BBBBBBBBBBB", "dexter"), ("https://youtu.be/BBBBBBBBBBB", "../../x")):
        assert S.cl.post("/api/v1/clips/requests", headers=H, json={"links": bad, "show": show}).status_code == 422
    assert "Waiting to download" in S.cl.get("/clips").text


def test_the_studio_module_cannot_reach_the_internet():
    src = (ROOT / "creatoros/studio.py").read_text()
    assert not any(x in src for x in ("httpx", "requests.", "urllib", "yt_dlp", "yt-dlp", "subprocess"))


# -- posting plan, weekly template and the stand-in -----------------------------------------------------

def plan_file(S, slots, template=None):
    d = S.tmp / "prepared" / "_plan"
    d.mkdir(exist_ok=True)
    (d / "plan.json").write_text(json.dumps({"channels": {"Character Trial": {"slots": slots, **({"template": template} if template else {})}}}))


def test_a_prepared_script_cannot_be_made_until_the_stand_in_passes_that_exact_script(S):
    d = put(S, passed=False)
    assert "Not ready" in S.cl.get("/episodes").text
    assert S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 422
    sha = postplan.script_sha((d / "script.txt").read_text())
    judge(S, "ep05", ("script", sha, "FIX"))
    assert "script FIX" in S.cl.get("/episodes/ep05").text and S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 422
    judge(S, "ep05", ("script", sha, "FIX"), ("script", sha, "GO"))
    assert "Ready to make" in S.cl.get("/episodes").text
    (d / "script.txt").write_text(f"TITLE: t\nN[footage from={CID}]: Another line.\n")          # changed after it passed
    assert "Not ready" in S.cl.get("/episodes").text
    (d / "script.txt").write_text(f"TITLE: t\r\nN[footage from={CID}]: A first line.\r\n")      # the same words, saved by Windows
    assert "Ready to make" in S.cl.get("/episodes").text


def test_every_channel_needs_a_winning_template_of_its_own(S):
    plan_file(S, [])
    put(S)
    assert "no winning template of its own yet" in S.cl.get("/episodes/ep05").text
    assert S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 422
    names = [c["name"] for c in _q(S.dsn, "select name from channel order by name")]
    other = next(n for n in names if n != "Character Trial")
    (S.tmp / "prepared/_plan/plan.json").write_text(json.dumps({"channels": {n: {"template": OWN} for n in (other, "Character Trial")}}))
    assert "needs one from its own niche" in S.cl.get("/episodes/ep05").text                   # borrowed from another channel
    plan_file(S, [], {**OWN, "url": "https://youtu.be/dexter-niche"})
    assert "Ready to make" in S.cl.get("/episodes").text


def test_the_plan_shows_what_is_really_true_and_figures_expire(S):
    now = dt.datetime.now(dt.timezone.utc)
    at = [(now + dt.timedelta(days=k)).replace(microsecond=0).isoformat() for k in (1, 2, 3)]
    put(S)
    t = {"week_of": now.date().isoformat(), "url": "https://youtu.be/x", "title": "He Knew <b>", "channel": "Them", "structure": [{"time": "0:00", "beat": "Hook", "job": "Opens"}],
         "craft": ["Captions word by word"], "figures": {"views": 334496}, "figures_read_at": now.isoformat()}
    slots = [{"at": at[0], "title": "One", "slug": "ep05"}, {"at": at[1], "title": "Two"}, {"at": at[2], "title": "Three", "outside": True}]
    plan_file(S, slots, t)
    page = S.cl.get("/videos").text
    assert "Ready to make" in page and "Topic chosen" in page and "Made outside CreatorOS" in page and "Needs a script" not in page
    page = S.cl.get("/winning-videos").text                                                  # research has its own page, out of the way
    assert "334,496" in page and "He Knew &lt;b&gt;" in page and "Captions word by word" in page
    plan_file(S, slots[:1], t)
    assert "Two" not in S.cl.get("/videos").text                                            # it left the plan
    assert len(_q(S.dsn, "select 1 from winning_template where source_url = 'https://youtu.be/x'")) == 1                               # read twice, stored once
    with db.admin_connect(S.dsn) as c:
        c.execute("update winning_template_figures set read_at = now() - interval '30 days', expires_at = now() - interval '1 day'")
    assert "334,496" not in S.cl.get("/winning-videos").text                                        # unreadable once expired
    with db.connect(S.dsn) as c:
        assert retention.run(c, _q(S.dsn, "select id from workspace")[0]["id"])["verified"]["ok"]
    assert not _q(S.dsn, "select 1 from winning_template_figures") and _q(S.dsn, "select 1 from winning_template")
    plan_file(S, slots[:1], {**t, "craft": ["It got 334,496 views"]})                          # a number hidden in the notes
    assert "under &#x27;figures&#x27;" in S.cl.get("/winning-videos").text or "under 'figures'" in S.cl.get("/winning-videos").text


def test_a_finished_episode_is_held_until_the_stand_in_passes_that_exact_video(S, monkeypatch):
    from creatoros.review import readiness
    (S.tmp / "out").mkdir()
    monkeypatch.setenv("CREATOROS_CHECKOUT", str(S.tmp / "out"))
    d = put(S, script=(f"TITLE: t\nN[footage from={CID} look=framed tag=\"THE KEEPER/Runs the light@0.2-1.5\"]: A first line about the keeper.\n"
                       f"C[title_card id=c1 seconds=2 label=\"No. 1\"]: The first clue\nN[footage from={CID} trans=slide]: And a second line to end on.\n"
                       f"B[from={CID} at=20-23]: x\n"), hd=False)
    pid = _finished(S, monkeypatch)
    with db.connect(S.dsn) as c, db.tenant(c, S.ws):
        v = postplan.video_state(c, pid)
        f = c.execute("select meta from artefact where sha256 = %s and node_id = 'assemble'", (v["sha"],)).fetchone()["meta"]
        assert f["finished"] and f["finish"]["framed"] >= 1 and f["finish"]["chapters"] == 1 and f["finish"]["labels"] == 1
        checks = {r["check_id"]: r["result"] for r in c.execute("select check_id, result from check_result where production_id = %s", (pid,))}
        assert checks["show_line_captions"] == "fail"                                          # the show line has no words written
        assert all(checks[k] == "pass" for k in ("output_valid", "duration", "black_frames", "audio_clipping", "loudness", "captions", "repeated_shots")), json.dumps(checks)
        assert any("stand-in has not checked" in r for r in readiness.compute(c, pid)["blocked_by"])
        assert postplan.export(c, S.store, S.ws) == [v["sha"]] and (S.tmp / "out" / f"{v['sha']}.mp4").stat().st_size > 1000
    assert "waiting for the stand-in" in S.cl.get("/episodes").text and "Not checked yet" in S.cl.get(f"/review/{pid}").text
    page = S.cl.get(f"/review/{pid}").text
    assert "Chapters to paste" in page and "0:00 Start\n0:0" in page and "The first clue</pre>" in page and "at least three" in page
    s0 = postplan.script_sha((d / "script.txt").read_text())
    judge(S, "ep05", ("script", s0, "GO"), ("cut", v["sha"], "FIX"), ("package", v["sha"], "GO"))
    assert "Stand-in wants fixes" in S.cl.get("/episodes").text
    judge(S, "ep05", ("script", s0, "GO"), ("cut", v["sha"], "FIX"), ("package", v["sha"], "GO"), ("cut", v["sha"], "GO"))
    assert "Made, ready to review" in S.cl.get("/episodes").text
    with db.connect(S.dsn) as c, db.tenant(c, S.ws):
        r = readiness.compute(c, pid)
        assert not any("stand-in" in x for x in r["reasons"]) and r["state"] == "blocked"      # a pass is not an approval
        postplan.export(c, S.store, S.ws)
    assert not (S.tmp / "out" / f"{v['sha']}.mp4").exists()
    with db.connect(S.dsn) as c, db.tenant(c, S.ws), pytest.raises(Exception, match="permission|append|change"):
        c.execute("update standin_review set verdict = 'GO'")


def _finished(S, monkeypatch):
    """Make the episode with the free placeholder voice and work it to the end here."""
    from creatoros.production import episode, local
    real = episode.launch
    monkeypatch.setattr(episode, "launch", lambda *a, params=None, **k: real(*a, **{**k, "voice": "placeholder_espeak"},
                                                                           params={**(params or {}), "voice": "en-us+m3", "width": 640, "height": 360}))
    assert S.cl.post("/api/v1/episodes/ep05/make", headers=H).status_code == 200
    j = settle(S)
    assert j["state"] == "started", j
    S.ws = _q(S.dsn, "select id from workspace")[0]["id"]
    with db.connect(S.dsn) as c:
        st = local.run(c, S.store, S.ws, j["production"], local.local_worker(c, S.ws))
    assert st["status"] == "done", st
    return j["production"]
