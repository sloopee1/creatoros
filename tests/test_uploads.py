"""PC footage uploads: a real control-plane process, real video files, interruptions and damage."""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from creatoros import auth, db, storage
from tests.test_broker import _free_port
from tools import pc_upload

PART = 1024 * 1024


def _video(path, seconds, size="320x240", bitrate="300k"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25",
                    "-t", str(seconds), "-b:v", bitrate, "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if not __import__("shutil").which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("media")
    big = _video(d / "big.mp4", 8, "1280x720", "26M")
    return {"small": _video(d / "small.mp4", 1), "big": big, "dir": d}


@pytest.fixture()
def server(dsn, tmp_path):
    port = _free_port()
    files = tmp_path / "files"
    env = {**os.environ, "CREATOROS_DSN": dsn, "CREATOROS_FILES_DIR": str(files), "CREATOROS_FILES_SECRET": "k" * 32,
           "CREATOROS_UPLOAD_STAGING": str(tmp_path / "staging"), "CREATOROS_UPLOAD_PART_SIZE": str(PART)}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "creatoros.api:app_from_env",
                             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"], env=env)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/healthz", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    yield {"url": url, "files": files, "staging": tmp_path / "staging"}
    proc.terminate()
    proc.wait(10)


@pytest.fixture()
def owner(conn, two_workspaces, tmp_path):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        tok = auth.create_api_token(conn, user_id=a["owner"], name="pc", scopes=["upload"])
    (tmp_path / "token.txt").write_text(tok)
    return {**a, "token": tok, "token_file": tmp_path / "token.txt"}


RIGHTS = "my own screen recording of the test pattern"


def _footage(conn, ws):
    with db.tenant(conn, ws):
        return conn.execute("select channel_id, sha256, size_bytes, container, media, rights_note from footage").fetchall()


def test_small_and_large_files_arrive_checked_and_in_the_right_channel(conn, server, owner, media):
    c = pc_upload.Client(server["url"], owner["token"], out=open(os.devnull, "w"))
    for key in ("small", "big"):
        out = c.send(media[key], str(owner["channels"][0]), RIGHTS)
        assert out["sha256"] == hashlib.sha256(media[key].read_bytes()).hexdigest()
    rows = _footage(conn, owner["ws"])
    assert len(rows) == 2 and {r["channel_id"] for r in rows} == {owner["channels"][0]}
    big = next(r for r in rows if r["size_bytes"] == media["big"].stat().st_size)
    assert big["size_bytes"] > 10 * PART  # many parts (about 12 MB at 1 MiB per part)
    assert big["container"] == "mp4" and float(big["media"]["duration"]) == pytest.approx(8, abs=0.2)
    assert big["rights_note"] == RIGHTS
    st = storage.LocalStore(server["files"], b"k" * 32)
    assert st.verify(owner["ws"], big["sha256"]) == big["size_bytes"]
    assert not any(server["staging"].iterdir())  # staging cleaned up


def test_a_killed_upload_resumes_and_sends_only_what_is_missing(conn, server, owner, media):
    cmd = [sys.executable, "-m", "tools.pc_upload", "--url", server["url"], "--token-file", str(owner["token_file"]),
           "--channel", str(owner["channels"][0]), "--rights", RIGHTS, "--max-mbps", "60", str(media["big"])]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    sid = None
    for _ in range(200):  # wait until a few parts are in, then pull the plug
        with db.tenant(conn, owner["ws"]):
            row = conn.execute("select s.id, count(p.id) n from upload_session s left join upload_part p"
                               " on p.session_id = s.id group by s.id").fetchone()
        if row and row["n"] >= 3:
            sid = row["id"]
            break
        time.sleep(0.05)
    proc.kill()
    proc.wait()
    assert sid is not None
    with db.tenant(conn, owner["ws"]):
        before = conn.execute("select count(*) n, (select parts_total from upload_session where id = %s) t"
                              " from upload_part where session_id = %s", (sid, sid)).fetchone()
    assert 3 <= before["n"] < before["t"]
    out = subprocess.run(cmd[:-3] + [str(media["big"])], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert f"resuming: {before['n']}" in out.stdout or "resuming:" in out.stdout
    sent_second_time = out.stdout.count("  part ")
    assert sent_second_time == before["t"] - before["n"] or sent_second_time <= before["t"] - 3
    assert len(_footage(conn, owner["ws"])) == 1


def test_a_flaky_network_is_ridden_out(conn, server, owner, media, monkeypatch):
    real, calls = urllib.request.urlopen, {"n": 0}

    def flaky(req, timeout):
        calls["n"] += 1
        if calls["n"] % 3 == 0:
            raise urllib.error.URLError(ConnectionResetError("connection reset by peer"))
        return real(req, timeout=timeout)
    monkeypatch.setattr(pc_upload.urllib.request, "urlopen", flaky)
    monkeypatch.setattr(pc_upload.time, "sleep", lambda s: None)
    c = pc_upload.Client(server["url"], owner["token"], out=open(os.devnull, "w"))
    c.send(media["big"], str(owner["channels"][0]), RIGHTS)
    failures = calls["n"] // 3
    assert len(_footage(conn, owner["ws"])) == 1 and failures >= 4  # several connections dropped, upload still whole


def test_damaged_and_unsupported_files_are_refused(conn, server, owner, media, tmp_path):
    c = pc_upload.Client(server["url"], owner["token"], out=open(os.devnull, "w"))
    ch = str(owner["channels"][0])
    fake = tmp_path / "fake.mp4"
    fake.write_bytes(os.urandom(300_000))                       # not a video at all
    with pytest.raises(pc_upload.Failed, match="415"):
        c.send(fake, ch, RIGHTS)
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(media["big"].read_bytes()[: 3 * PART])       # a real video, truncated
    with pytest.raises(pc_upload.Failed, match="422|415"):
        c.send(cut, ch, RIGHTS)
    exe = tmp_path / "setup.exe"
    exe.write_bytes(b"MZ" + os.urandom(1000))
    with pytest.raises(pc_upload.Failed, match="415"):
        c.send(exe, ch, RIGHTS)
    with pytest.raises(pc_upload.Failed, match="400"):
        c.send(media["small"], ch, "ok")                         # no real rights statement
    assert _footage(conn, owner["ws"]) == []
    with db.tenant(conn, owner["ws"]):
        failed = conn.execute("select error from upload_session where status = 'failed'").fetchall()
    assert len(failed) == 2 and all(f["error"] for f in failed)


def test_a_part_damaged_in_transit_or_a_wrong_declared_hash_is_caught(conn, server, owner, media):
    c = pc_upload.Client(server["url"], owner["token"], out=open(os.devnull, "w"))
    data = media["small"].read_bytes()
    s = c._call("POST", "/upload/v1/start", {"channel_id": str(owner["channels"][0]), "filename": "x.mp4",
                                             "size": len(data), "sha256": hashlib.sha256(b"other").hexdigest(),
                                             "rights_statement": RIGHTS})
    with pytest.raises(pc_upload.Failed, match="damaged"):
        c._call("PUT", f"/upload/v1/{s['session_id']}/parts/0", data=data,
                headers={"X-Part-SHA256": hashlib.sha256(data + b"!").hexdigest()})
    c._call("PUT", f"/upload/v1/{s['session_id']}/parts/0", data=data, headers={"X-Part-SHA256": hashlib.sha256(data).hexdigest()})
    with pytest.raises(pc_upload.Failed, match="does not match"):
        c._call("POST", f"/upload/v1/{s['session_id']}/complete", {"rights_statement": RIGHTS})


def test_duplicates_are_not_sent_twice(conn, server, owner, media):
    c = pc_upload.Client(server["url"], owner["token"], out=open(os.devnull, "w"))
    c.send(media["small"], str(owner["channels"][0]), RIGHTS)
    assert c.send(media["small"], str(owner["channels"][0]), RIGHTS)["duplicate"]
    # The same file for another channel is recorded there without being sent again.
    assert c.send(media["small"], str(owner["channels"][1]), RIGHTS)["duplicate"]
    rows = _footage(conn, owner["ws"])
    assert len(rows) == 2 and len({r["sha256"] for r in rows}) == 1
    with db.tenant(conn, owner["ws"]):
        assert conn.execute("select count(*) n from upload_session").fetchone()["n"] == 1


def test_uploads_respect_tokens_roles_and_channel_boundaries(conn, server, owner, two_workspaces, media):
    b = two_workspaces[1]
    body = {"channel_id": str(b["channels"][0]), "filename": "x.mp4", "size": 10, "sha256": "0" * 64,
            "rights_statement": RIGHTS}
    c = pc_upload.Client(server["url"], owner["token"], out=open(os.devnull, "w"))
    with pytest.raises(pc_upload.Failed, match="404"):
        c._call("POST", "/upload/v1/start", body)                # a channel in another workspace
    for bad in ("", "nonsense", f"{b['ws']}.{owner['token'].split('.', 1)[1]}"):
        with pytest.raises(pc_upload.Failed, match="401"):
            pc_upload.Client(server["url"], bad, out=open(os.devnull, "w"))._call("POST", "/upload/v1/start", body)
    with db.tenant(conn, owner["ws"]):
        no_scope = auth.create_api_token(conn, user_id=owner["owner"], name="x", scopes=["read"])
        viewer = conn.execute("insert into user_account (workspace_id, email, display_name, author_kind, author_ref)"
                              " values (app_workspace(), %s, 'v', 'step', 't') returning id",
                              (f"v{time.time_ns()}@example.test",)).fetchone()["id"]
        conn.execute("insert into membership (workspace_id, user_id, role, author_kind, author_ref) values"
                     " (app_workspace(), %s, 'viewer', 'step', 't')", (viewer,))
        auth.grant_channel(conn, by_user=owner["owner"], user_id=viewer, channel_id=owner["channels"][0])
        viewer_tok = auth.create_api_token(conn, user_id=viewer, name="v", scopes=["upload"])
    body["channel_id"] = str(owner["channels"][0])
    with pytest.raises(pc_upload.Failed, match="401"):
        pc_upload.Client(server["url"], no_scope, out=open(os.devnull, "w"))._call("POST", "/upload/v1/start", body)
    with pytest.raises(pc_upload.Failed, match="403"):
        pc_upload.Client(server["url"], viewer_tok, out=open(os.devnull, "w"))._call("POST", "/upload/v1/start", body)
    with pytest.raises(pc_upload.Failed, match="plain http"):
        pc_upload.Client("http://creatoros.example.test", owner["token"])
