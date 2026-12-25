"""Episodes and Clips: a clip video made entirely from CreatorOS's own pages."""
import json
import sqlite3
import subprocess
import sys
import time

import httpx
import pytest

from creatoros import api, auth, channel_setup, db, storage, studio
from creatoros.production import voice
from tests.test_pc_episode_and_channels import ROOT, _q, pc  # noqa: F401
from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in

H = {"X-Requested-With": "CreatorOS"}
CID = "abcdefghijk"


@pytest.fixture
def S(pc, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient
    dsn, tmp = pc
    channel_setup.run(dsn, str(ROOT / "phase10/channels/setup.json"))
    for env, name in (("CREATOROS_CLIPS", "clips"), ("CREATOROS_CLIP_STORE", "store"), ("CREATOROS_EPISODES", "episodes"),
                      ("CREATOROS_CLIP_REQUESTS", "requests"), ("CREATOROS_VOICE_SAVED", "saved")):
        (tmp / name).mkdir()
        monkeypatch.setenv(env, str(tmp / name))
    monkeypatch.setenv("CREATOROS_DOWNLOADER_HEALTH", str(tmp / "health.json"))
    film = tmp / "clips/library/dexter" / f"{CID}.mp4"
    film.parent.mkdir(parents=True)
    subprocess.run([sys.executable, str(ROOT / "phase3/fixtures/make_source_film.py"), str(film)], check=True, capture_output=True)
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


def put(S, slug="ep05", script=f"TITLE: t\nN[footage from={CID}]: A first line.\n", **meta):
    d = S.tmp / "episodes" / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / "script.txt").write_text(script)
    (d / "episode.json").write_text(json.dumps({"title": "Doakes Was Right", "channel": "Character Trial", **meta}))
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
