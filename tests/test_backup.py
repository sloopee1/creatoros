"""Backup and restore: a real restore into a separate Postgres server, then normal work on the copy.

Locally the restore goes to a second Postgres server (port 5434) that has never seen CreatorOS.
In CI, where there is one server, it goes to a new database on that server.
"""
import json
import os
import pathlib
import shutil
import uuid

import psycopg
import pytest

from creatoros import audit, auth, backup, broker, db, finance, identity, importer, notifications, storage
from creatoros.db.migrate import migrate
from tests.conftest import ADMIN_DSN
from tests.test_import import SNAPSHOT

RESTORE_ADMIN = os.environ.get("CREATOROS_RESTORE_ADMIN_DSN", "postgresql://postgres@127.0.0.1:5434/postgres")


def _restore_admin():
    try:
        psycopg.connect(RESTORE_ADMIN, connect_timeout=3).close()
        return RESTORE_ADMIN
    except psycopg.OperationalError:
        return ADMIN_DSN


@pytest.fixture()
def live(tmp_path):
    """A fresh CreatorOS database with real content in two workspaces, plus its file store."""
    name = f"creatoros_bk_{uuid.uuid4().hex[:8]}"
    base = ADMIN_DSN.rpartition("/")[0]
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f'create database "{name}"')
        a.execute(f'create database "{name}_dbos"')
    dsn = f"{base}/{name}"
    with psycopg.connect(f"{dsn}_dbos", autocommit=True) as d:  # stands in for the workflow engine's own tables
        d.execute("create table workflow_status (id text primary key, state text)")
        d.execute("insert into workflow_status values ('w1', 'PENDING'), ('w2', 'SUCCESS')")
    migrate(dsn)
    store = storage.LocalStore(tmp_path / "files", b"k" * 32)
    out = {"dsn": dsn, "name": name, "store": store, "ws": []}
    with db.connect(dsn) as conn:
        for label in ("a", "b"):
            ws, owner = identity.create_workspace(conn, name=label, owner_email=f"{label}@example.test", owner_name=label)
            with db.tenant(conn, ws):
                identity.create_channel(conn, name="first", actor_ref=str(owner))
                clip = tmp_path / f"clip-{label}.bin"
                clip.write_bytes(os.urandom(200_000))
                sha, _ = store.put_file(ws, clip)
                storage.register(conn, store, ws, sha)
                token = auth.create_api_token(conn, user_id=owner, name="pc", scopes=["upload"])
                finance.set_budget(conn, cap_micros=5_000_000, currency="USD", author_kind="person", author_ref="t")
                broker.enqueue(conn, kind="echo", payload={"text": label}, idempotency_key="k1")
                notifications.emit(conn, kind="job.done", severity="info", title=f"hello {label}")
            out["ws"].append({"ws": ws, "owner": owner, "sha": sha, "token": token})
        importer.import_control_room(conn, out["ws"][0]["ws"], SNAPSHOT, actor="t")
    yield out
    with psycopg.connect(ADMIN_DSN, autocommit=True) as a:
        a.execute(f'drop database if exists "{name}" with (force)')
        a.execute(f'drop database if exists "{name}_dbos" with (force)')


def _drop(admin, name):
    with psycopg.connect(admin, autocommit=True) as a:
        a.execute(f'drop database if exists "{name}" with (force)')
        a.execute(f'drop database if exists "{name}_dbos" with (force)')


def test_a_real_restore_into_a_separate_server_works_and_the_copy_carries_on(live, tmp_path):
    bk = backup.backup(live["dsn"], str(live["store"].root), tmp_path / "backups")
    manifest = backup.verify_backup(bk)
    assert manifest["tables"]["video"] > 0 and len(manifest["files"]) == 2
    assert {"app.dump", "dbos.dump", "config.json"} <= {p.name for p in bk.iterdir()}
    # No secret travels in the backup: tool tokens are stored as hashes only.
    raw = (bk / "app.dump").read_bytes()
    assert all(t["token"].split(".", 1)[1].encode() not in raw for t in live["ws"])

    admin = _restore_admin()
    target = f"creatoros_restored_{uuid.uuid4().hex[:8]}"
    files = tmp_path / "restored-files"
    try:
        report = backup.restore(bk, admin, target, str(files))
        assert report["ok"], report
        assert all(report["checks"].values()), report["checks"]
        tdsn = report["target"]
        with psycopg.connect(f"{tdsn}_dbos") as d:  # the workflow engine's state came back too
            assert d.execute("select count(*) from workflow_status").fetchone()[0] == 2
        store = storage.LocalStore(files, b"k" * 32)
        with db.connect(tdsn) as conn:
            a, b = live["ws"]
            # Stored files are reachable and intact.
            for w in live["ws"]:
                assert store.verify(w["ws"], w["sha"]) == 200_000
            with db.tenant(conn, a["ws"]):
                # Tool tokens issued before the backup still work on the copy; sign-in data came across.
                assert auth.token_user(conn, a["token"].split(".", 1)[1], "upload")["user_id"] == a["owner"]
                # Work resumes: the queued task is handed out and finished, the audit chain continues.
                wid, _ = broker.register_worker(conn, name="after-restore", kind="cloud", actor_ref="t")
                broker.record_probe(conn, wid, {}, ["cpu"])
                t = broker.lease(conn, worker_id=wid, lease_seconds=30)
                assert t["payload"] == {"text": "a"}
                assert broker.complete(conn, task_id=t["id"], lease_token=t["lease_token"], result={},
                                       output_hash="h") == "accepted"
                audit.append(conn, actor_kind="step", actor_ref="t", action="restore.checked", subject="x", detail={})
                assert audit.verify(conn)[0]
                assert finance.current_cap(conn, "USD") == 5_000_000
                # Isolation still holds on the copy.
                assert conn.execute("select count(*) n from video where workspace_id <> app_workspace()"
                                    ).fetchone()["n"] == 0
            with db.tenant(conn, b["ws"]):
                assert conn.execute("select count(*) n from video").fetchone()["n"] == 0
            # Importing the same source again finds everything already there.
            again = importer.import_control_room(conn, a["ws"], SNAPSHOT, actor="t")
            assert again["inserted"] == 0 and again["updated"] == 0
        assert (tmp_path / "backups" / f"restore-report-{target}.json").exists()
    finally:
        _drop(admin, target)


def test_a_damaged_backup_is_caught_before_anything_is_restored(live, tmp_path):
    bk = backup.backup(live["dsn"], str(live["store"].root), tmp_path / "b")
    for damage in ("flip", "remove_file", "extra"):
        copy = tmp_path / f"copy-{damage}"
        shutil.copytree(bk, copy)
        if damage == "flip":
            data = bytearray((copy / "app.dump").read_bytes())
            data[len(data) // 2] ^= 0xFF
            (copy / "app.dump").write_bytes(bytes(data))
        elif damage == "remove_file":
            next(p for p in (copy / "files").rglob("*") if p.is_file()).unlink()
        else:
            (copy / "files" / "stray.bin").write_bytes(b"x")
        with pytest.raises(backup.BackupError):
            backup.restore(copy, _restore_admin(), f"never_{uuid.uuid4().hex[:6]}", str(tmp_path / "x"))


def test_a_backup_with_a_missing_file_is_abandoned(live, tmp_path):
    a = live["ws"][0]
    (live["store"].root / storage.key_for(a["ws"], a["sha"])).unlink()
    with pytest.raises(backup.BackupError):
        backup.backup(live["dsn"], str(live["store"].root), tmp_path / "b")
    assert list((tmp_path / "b").iterdir()) == []  # no half-made backup left looking usable


def test_restore_never_overwrites_and_its_checks_have_teeth(live, tmp_path):
    bk = backup.backup(live["dsn"], str(live["store"].root), tmp_path / "b")
    admin = _restore_admin()
    with pytest.raises(backup.BackupError):
        backup.restore(bk, ADMIN_DSN, live["name"], None)  # the live database's own name
    target = f"creatoros_restored_{uuid.uuid4().hex[:8]}"
    try:
        report = backup.restore(bk, admin, target, None)
        manifest = json.loads((bk / "manifest.json").read_text())
        # Tamper with the copy behind the app's back: the checks must notice.
        with psycopg.connect(report["target"], autocommit=True) as c:
            c.execute("alter table audit_log disable trigger all")
            c.execute("update audit_log set detail = '{\"forged\": true}' where seq = 1")
            c.execute("alter table channel no force row level security")
        again = backup.check_restore(report["target"], manifest, None)
        assert not again["ok"]
        assert again["checks"]["audit_chains_intact"] is False and again["checks"]["isolation_enforced"] is False
    finally:
        _drop(admin, target)
