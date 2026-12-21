"""PC commands: channel setup from the prepared file, and starting a real episode from imported clips."""
import pathlib
import subprocess
import sys
import uuid

import psycopg
import pytest

from creatoros import db
from creatoros.db.migrate import migrate
from creatoros.local import bootstrap
from tests.conftest import ADMIN_DSN

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A fresh database laid out as on the PC: one workspace, the control room imported."""
    name = f"creatoros_pc_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f'create database "{name}"')
    dsn = ADMIN_DSN.rpartition("/")[0] + "/" + name
    migrate(dsn)
    bootstrap(dsn, "owner@example.test", str(ROOT / "phase1/import/control-room-2026-12-18.jsonl"))
    (tmp_path / "files-secret").write_text("s" * 40)
    monkeypatch.setenv("CREATOROS_DATA", str(tmp_path))
    monkeypatch.delenv("CREATOROS_FILES_DIR", raising=False)
    monkeypatch.delenv("CREATOROS_FILES_SECRET", raising=False)
    yield dsn, tmp_path
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f'drop database "{name}" with (force)')


def _q(dsn, sql, *args):
    with db.admin_connect(dsn) as c:
        return c.execute(sql, args).fetchall()


def test_channel_setup_saves_settings_targets_and_ideas_once(pc):
    from creatoros import channel_setup
    dsn, _ = pc
    out = channel_setup.run(dsn, str(ROOT / "phase10/channels/setup.json"))
    assert len(out) == 4 and all("settings saved" in x for x in out)
    again = channel_setup.run(dsn, str(ROOT / "phase10/channels/setup.json"))
    assert all("0 idea(s) added" in x for x in again)                       # safe to run twice
    rows = {r["name"]: r for r in _q(dsn, "select c.name, c.status, c.profile, t.uploads_per_week, (select count(*) from idea i"
                                          " where i.channel_id = c.id) as ideas from channel c left join channel_target t"
                                          " on t.channel_id = c.id")}
    assert rows["Kenji Rambles"]["ideas"] == 6 and rows["Character Trial"]["ideas"] == 8
    assert rows["Benny Rewinds"]["uploads_per_week"] == 1 and rows["Character Trial"]["uploads_per_week"] == 3
    assert rows["Benny Rewinds"]["status"] == "planned"                      # never created or activated here
    assert rows["Marlo Does Lore"]["profile"]["creatoros"]["voice"].startswith("TWUKKXAylkYxxlPe4gx0;model=eleven_v4")
    assert "audience" in rows["Marlo Does Lore"]["profile"]                  # the imported profile is kept
    assert "voice" not in rows["Character Trial"]["profile"]["creatoros"]     # not guessed: waits for Hamdan


def test_an_episode_imports_clips_as_commentary_and_needs_a_channel_voice(pc):
    from creatoros import channel_setup
    from creatoros.production import episode
    dsn, tmp = pc
    clips = tmp / "clips"
    clips.mkdir()
    subprocess.run([sys.executable, str(ROOT / "phase3/fixtures/make_source_film.py"), str(clips / "abcdefghijk.mp4")], check=True,
                   capture_output=True)
    keys = episode.import_dir(dsn, str(clips), "official Paramount+ upload")
    assert list(keys) == ["abcdefghijk"]
    assert episode.import_dir(dsn, str(clips), "again") == keys                # the same file is registered once
    a = _q(dsn, "select rights_basis, verification, source_ref from asset")[0]
    assert (a["rights_basis"], a["verification"]) == ("commentary_claim", "unverified")
    assert a["source_ref"] == "https://www.youtube.com/watch?v=abcdefghijk"
    (clips / "script.txt").write_text("TITLE: t\nN[footage from=abcdefghijk]: A first line.\nN[footage from=nothere]: Two.\n")
    with pytest.raises(SystemExit, match="not imported"):
        episode.start(dsn, str(clips / "script.txt"), "Test", "Character Trial")
    (clips / "script.txt").write_text("TITLE: t\nN[footage from=abcdefghijk]: A first line.\n")
    channel_setup.run(dsn, str(ROOT / "phase10/channels/setup.json"))
    with pytest.raises(SystemExit, match="no voice chosen"):                  # Character Trial's voice isn't set yet
        episode.start(dsn, str(clips / "script.txt"), "Test", "Character Trial")
    msg = episode.start(dsn, str(clips / "script.txt"), "Test", "Benny Rewinds")
    pid = msg.rsplit("/", 1)[1]
    p = _q(dsn, "select params, channel_id, author_kind from production where id = %s", pid)[0]
    assert p["params"]["voice_provider"] == "elevenlabs_prepaid" and p["params"]["voice"].startswith("c6SfcYrb2t09NHXiT80T")
    assert p["author_kind"] == "person"
