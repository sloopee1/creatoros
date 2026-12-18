"""Read-only import: the real control room snapshot, the vault, and YouTube public data (stand-in API)."""
import json
import pathlib
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from creatoros import api, audit, db, importer
from tools import youtube_fetch

SNAPSHOT = pathlib.Path(__file__).parent.parent / "phase1" / "import" / "control-room-2026-12-18.jsonl"


def _count(conn, ws, sql, *args):
    with db.tenant(conn, ws):
        return conn.execute(sql, args).fetchone()["n"]


def test_the_real_control_room_imports_completely_and_once(conn, two_workspaces):
    a, b = two_workspaces
    docs, _ = importer.read_snapshot(SNAPSHOT)
    expect = {c: sum(1 for d in docs if d["collection"] == c) for c in ("channels", "episodes", "runs", "meta")}
    first = importer.import_control_room(conn, a["ws"], SNAPSHOT, actor=str(a["owner"]))
    assert first["status"] == "done" and first["failed"] == 0
    assert first["inserted"] == sum(expect.values())
    assert _count(conn, a["ws"], "select count(*) n from channel where source = 'control_room'") == expect["channels"]
    assert _count(conn, a["ws"], "select count(*) n from video") == expect["episodes"]
    assert _count(conn, a["ws"], "select count(*) n from imported_record where kind = 'run'") == expect["runs"]
    with db.tenant(conn, a["ws"]):
        # Source identifiers kept; the live channel is active, the others planned; videos sit under their channel.
        ct = conn.execute("select id, status, source_key from channel where source_key = 'ct'").fetchone()
        assert ct["status"] == "active"
        n_ct = sum(1 for d in docs if d["collection"] == "episodes" and d["data"].get("ch") == "ct")
        assert conn.execute("select count(*) n from video where channel_id = %s", (ct["id"],)).fetchone()["n"] == n_ct
        posted = {d["data"]["ytId"] for d in docs if d["collection"] == "episodes" and d["data"].get("ytId")}
        assert {r["youtube_video_id"] for r in conn.execute("select youtube_video_id from video where"
                                                            " youtube_video_id is not null")} == posted
    # Importing the same snapshot again changes nothing.
    again = importer.import_control_room(conn, a["ws"], SNAPSHOT, actor=str(a["owner"]))
    assert (again["inserted"], again["updated"], again["unchanged"]) == (0, 0, sum(expect.values()))
    assert _count(conn, a["ws"], "select count(*) n from video") == expect["episodes"]
    # Nothing leaked into the other workspace.
    assert _count(conn, b["ws"], "select count(*) n from video") == 0
    assert _count(conn, b["ws"], "select count(*) n from import_run") == 0


def test_changes_update_in_place_with_history_and_bad_records_are_logged(conn, two_workspaces, tmp_path):
    a = two_workspaces[0]
    importer.import_control_room(conn, a["ws"], SNAPSHOT, actor="t")
    docs, _ = importer.read_snapshot(SNAPSHOT)
    eps = [d for d in docs if d["collection"] == "episodes"]
    eps[0]["data"]["title"] = "A changed title"
    eps[1]["data"]["ch"] = "no-such-channel"
    eps[2]["data"]["title"] = ""
    docs.append({"collection": "ideas", "id": "i1", "data": {"x": 1}})
    docs.append({"collection": "channels", "id": "bad", "data": {"order": 9}})
    edited = tmp_path / "edited.jsonl"
    edited.write_text("\n".join(json.dumps(d) for d in docs))
    res = importer.import_control_room(conn, a["ws"], edited, actor="t")
    assert res["status"] == "partial" and res["updated"] == 1 and res["failed"] == 4
    with db.tenant(conn, a["ws"]):
        v = conn.execute("select title from video where source_key = %s", (eps[0]["id"],)).fetchone()
        assert v["title"] == "A changed title"
        hist = conn.execute("select change, old_hash, new_hash from import_change where source_key = %s"
                            " order by created_at", (eps[0]["id"],)).fetchall()
        assert [h["change"] for h in hist] == ["inserted", "updated"] and hist[1]["old_hash"] == hist[0]["new_hash"]
        reasons = [r["reason"] for r in conn.execute("select reason from import_failure where import_run_id = %s",
                                                    (res["run_id"],))]
        assert any("unknown channel" in r for r in reasons) and any("no title" in r for r in reasons)
        assert any("no importer yet" in r for r in reasons) and any("no id or name" in r for r in reasons)
        # The card that failed keeps its last good version rather than being lost.
        assert conn.execute("select count(*) n from video where source_key = %s", (eps[1]["id"],)).fetchone()["n"] == 1
        assert audit.verify(conn)[0]


def test_an_unexpected_error_leaves_nothing_half_written(conn, two_workspaces, monkeypatch):
    a = two_workspaces[0]
    calls = {"n": 0}
    real = importer._upsert_video

    def flaky(run, **kw):
        calls["n"] += 1
        if calls["n"] == 5:
            raise RuntimeError("disk on fire")
        return real(run, **kw)
    monkeypatch.setattr(importer, "_upsert_video", flaky)
    with pytest.raises(RuntimeError):
        importer.import_control_room(conn, a["ws"], SNAPSHOT, actor="t")
    with db.tenant(conn, a["ws"]):
        run = conn.execute("select status, error from import_run").fetchone()
        assert run["status"] == "failed" and "disk on fire" in run["error"]
        assert conn.execute("select count(*) n from video").fetchone()["n"] == 0
        assert conn.execute("select count(*) n from channel where source is not null").fetchone()["n"] == 0


def test_a_hand_made_channel_with_the_same_name_is_adopted_not_duplicated(conn, two_workspaces):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        conn.execute("insert into channel (workspace_id, name, author_kind, author_ref) values"
                     " (app_workspace(), 'Character Trial', 'person', 't')")
    importer.import_control_room(conn, a["ws"], SNAPSHOT, actor="t")
    assert _count(conn, a["ws"], "select count(*) n from channel where name = 'Character Trial'") == 1


def test_vault_findings_import_and_bad_files_are_logged(conn, two_workspaces, tmp_path):
    a = two_workspaces[0]
    (tmp_path / "sub").mkdir()
    (tmp_path / "rules.md").write_text("# Machine rules\nClips from official uploads only.\n")
    (tmp_path / "sub" / "psych.md").write_text("Viewer psychology notes\n")
    (tmp_path / "empty.md").write_text("  \n")
    (tmp_path / "latin1.md").write_bytes("caf\xe9".encode("latin-1"))
    res = importer.import_vault(conn, a["ws"], tmp_path, actor="t")
    assert (res["status"], res["inserted"], res["failed"]) == ("partial", 2, 2)
    with db.tenant(conn, a["ws"]):
        titles = {r["source_key"]: r["title"] for r in conn.execute("select source_key, title from imported_record")}
    assert titles == {"rules.md": "Machine rules", "sub/psych.md": "psych"}
    assert importer.import_vault(conn, a["ws"], tmp_path, actor="t")["unchanged"] == 2


# -- YouTube: read-only fetch, import, 30-day retention ------------------------------------

class FakeYouTube:
    def __init__(self, n_videos=73):
        self.calls = []
        self.vids = [f"vid{i:08d}xyz"[:11] for i in range(n_videos)]

    def get(self, url):
        u = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        self.calls.append((u.netloc, u.path, q))
        ep = u.path.rsplit("/", 1)[1]
        if ep == "channels":
            return {"items": [{"id": "UC" + "a" * 22, "snippet": {"title": "Character Trial"},
                               "statistics": {"subscriberCount": "12"},
                               "contentDetails": {"relatedPlaylists": {"uploads": "UU" + "a" * 22}}}]}
        if ep == "playlistItems":
            start = int(q.get("pageToken", 0))
            page = self.vids[start:start + 50]
            out = {"items": [{"contentDetails": {"videoId": v}} for v in page]}
            if start + 50 < len(self.vids):
                out["nextPageToken"] = str(start + 50)
            return out
        if ep == "videos":
            return {"items": [{"id": v, "snippet": {"title": f"Video {v}"}, "statistics": {"viewCount": "5"}}
                              for v in q["id"].split(",")]}
        raise AssertionError(url)


def test_the_fetch_is_read_only_and_never_keeps_the_key(tmp_path):
    yt = FakeYouTube()
    snap = youtube_fetch.fetch(key="SECRET-KEY-123", handle="@x", get=yt.get)
    assert len(snap["videos"]) == 73
    for host, path, q in yt.calls:
        assert host == "www.googleapis.com" and path.split("/")[-1] in youtube_fetch.ALLOWED
        assert q["key"] == "SECRET-KEY-123" and "access_token" not in q
        assert set(q.get("part", "").split(",")) <= {"snippet", "statistics", "contentDetails"}
    assert "SECRET-KEY-123" not in json.dumps(snap)
    assert len(yt.calls) == 1 + 2 + 2  # channel, two pages of uploads, two batches of videos


def test_fetch_errors_do_not_reveal_the_key(monkeypatch):
    import io
    import urllib.error

    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {},
                                     io.BytesIO(b'{"error":{"errors":[{"reason":"quotaExceeded"}]}}'))
    monkeypatch.setattr(youtube_fetch.urllib.request, "urlopen", boom)
    with pytest.raises(youtube_fetch.FetchError) as e:
        youtube_fetch.fetch(key="SECRET-KEY-123", handle="@x")
    assert "quotaExceeded" in str(e.value) and "SECRET" not in str(e.value)


def test_youtube_import_needs_a_linked_channel_and_honours_retention(conn, two_workspaces, tmp_path):
    a = two_workspaces[0]
    snap = youtube_fetch.fetch(key="k", handle="@x", get=FakeYouTube(7).get)
    path = tmp_path / "yt.json"
    path.write_text(json.dumps(snap))
    unlinked = importer.import_youtube(conn, a["ws"], path, actor="t")
    assert unlinked["status"] == "partial" and unlinked["inserted"] == 0
    with db.tenant(conn, a["ws"]):
        with pytest.raises(ValueError):
            importer.link_youtube_channel(conn, channel_id=a["channels"][0], youtube_channel_id="not-an-id", actor="t")
        importer.link_youtube_channel(conn, channel_id=a["channels"][0], youtube_channel_id="UC" + "a" * 22, actor="t")
    res = importer.import_youtube(conn, a["ws"], path, actor="t")
    assert (res["status"], res["inserted"]) == ("done", 8)  # the channel record and 7 videos
    with db.tenant(conn, a["ws"]):
        assert importer.purge_stale_youtube(conn) == 0
        conn.execute("update video set fetched_at = now() - interval '31 days' where source = 'youtube_api'")
        assert importer.purge_stale_youtube(conn) == 7
        assert conn.execute("select count(*) n from import_change where change = 'purged'").fetchone()["n"] == 7


def test_imported_videos_are_only_served_to_people_with_channel_access(dsn, conn, two_workspaces):
    from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP, sign_in
    import httpx
    from creatoros import auth
    a, b = two_workspaces
    importer.import_control_room(conn, a["ws"], SNAPSHOT, actor="t")
    with db.tenant(conn, a["ws"]):
        ct = conn.execute("select id from channel where source_key = 'ct'").fetchone()["id"]
        n = conn.execute("select count(*) n from video where channel_id = %s", (ct,)).fetchone()["n"]
    idp = FakeIdP()
    idp.email = a["email"]
    prov = auth.Provider(ISSUER, CLIENT, "x", "http://testserver/auth/callback",
                         http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    with TestClient(api.create_app(dsn, provider=prov, session_secret=SECRET, cookie_secure=False),
                    follow_redirects=False) as c:
        assert c.get(f"/api/v1/channels/{ct}/videos").status_code == 401
        sign_in(c, idp)
        assert len(c.get(f"/api/v1/channels/{ct}/videos").json()["videos"]) == n
        assert c.get(f"/api/v1/channels/{b['channels'][0]}/videos").status_code == 404
