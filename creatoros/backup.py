"""Backup and restore (Phase 1, work package 12).

A backup is a folder:
    app.dump        the CreatorOS database (pg_dump custom format)
    dbos.dump       the workflow engine's database, if there is one
    files/          every file the database says is stored (local store), checked against its hash
    config.json     schema migrations applied (name + hash) and the settings it needs, by NAME only
    manifest.json   row counts per table and per workspace, each workspace's audit-chain head,
                    and the SHA-256 of every file in the folder

The database dump and the counts come from one database snapshot, so they agree exactly.
Nothing secret is in a backup: tokens and sessions are stored as hashes, provider keys live
in the environment. A backup is still private data and must be kept like the database.

restore() puts a backup into a NEW database (on any Postgres 16 server, including one that
has never seen CreatorOS) and a new file folder, then checks it: counts match, every audit
chain verifies, isolation is still enforced, every file is present and intact. Only a restore
that passes those checks counts.

This is a logical backup: it loses whatever happened after it was taken. Point-in-time
recovery (pgBackRest with WAL archiving) belongs to the hosted setup.

    python -m creatoros.backup backup  <owner-dsn> <files-dir|-> <out-dir>
    python -m creatoros.backup restore <backup-dir> <admin-dsn> <new-db-name> <files-dir|->
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys

import psycopg

from . import audit, db
from .db.migrate import migrate
from .storage import key_for, sha256_file

REQUIRED_SETTINGS = ["CREATOROS_DSN", "CREATOROS_FILES_DIR", "CREATOROS_FILES_SECRET", "CREATOROS_SESSION_SECRET",
                     "CREATOROS_OIDC_ISSUER", "CREATOROS_OIDC_CLIENT_ID", "CREATOROS_OIDC_CLIENT_SECRET",
                     "CREATOROS_OIDC_REDIRECT_URI"]


class BackupError(RuntimeError):
    pass


def _sha(path: pathlib.Path) -> str:
    return sha256_file(path)[0]


def _tables(conn) -> list[str]:
    return [r["relname"] for r in conn.execute(
        "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'public' and c.relkind in ('r', 'p') and not c.relispartition order by 1")]


def _facts(conn) -> dict:
    """Counts and chain heads, read as the database owner (the only place outside a tenant block)."""
    tables, per_ws = {}, {}
    for t in _tables(conn):
        tables[t] = conn.execute(f'select count(*) as n from "{t}"').fetchone()["n"]
        has_ws = conn.execute("select 1 from information_schema.columns where table_schema = 'public'"
                              " and table_name = %s and column_name = 'workspace_id'", (t,)).fetchone()
        if has_ws:
            for r in conn.execute(f'select workspace_id::text as ws, count(*) as n from "{t}" group by 1'):
                per_ws.setdefault(r["ws"], {})[t] = r["n"]
    heads = {r["ws"]: {"seq": r["seq"], "hash": r["hash"]} for r in conn.execute(
        "select distinct on (workspace_id) workspace_id::text as ws, seq, hash from audit_log"
        " order by workspace_id, seq desc")}
    files = [dict(r) for r in conn.execute(
        "select workspace_id::text as ws, sha256, size_bytes, backend from stored_file order by 1, 2")]
    migrations = [dict(r) for r in conn.execute("select name, sha256 from schema_migration order by name")]
    return {"tables": tables, "per_workspace": per_ws, "audit_heads": heads, "files": files, "migrations": migrations}


def _pg_tool(name: str, dsn: str) -> str:
    """pg_dump / pg_restore of the same major version as the server. A newer client writes settings an
    older server rejects (for example transaction_timeout, new in 17), so the versions must match."""
    with db.admin_connect(dsn) as c:
        major = int(c.execute("show server_version_num").fetchone()["server_version_num"]) // 10000
    for d in (f"/usr/lib/postgresql/{major}/bin", f"/usr/pgsql-{major}/bin", f"C:/Program Files/PostgreSQL/{major}/bin"):
        p = pathlib.Path(d) / name
        if p.exists() or p.with_suffix(".exe").exists():
            return str(p)
    out = subprocess.run([name, "--version"], capture_output=True, text=True).stdout
    if f" {major}." not in out:
        raise BackupError(f"{name} for Postgres {major} not found (found: {out.strip()}); install the matching client")
    return name


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise BackupError(f"{pathlib.Path(cmd[0]).name} failed: {r.stderr.strip()[-800:]}")


def _dbos_dsn(dsn: str) -> str:
    base, _, name = dsn.rpartition("/")
    name, q, rest = name.partition("?")
    return f"{base}/{name}_dbos{q}{rest}"


def _db_exists(dsn: str) -> bool:
    try:
        db.admin_connect(dsn, timeout=5).close()
        return True
    except psycopg.OperationalError:
        return False


def backup(dsn: str, files_dir: str | None, out_dir: str | os.PathLike) -> pathlib.Path:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    dest = pathlib.Path(out_dir) / f"creatoros-backup-{stamp}"
    (dest / "files").mkdir(parents=True)
    with db.connect(dsn) as conn:
        conn.autocommit = False
        conn.execute("set transaction isolation level repeatable read, read only")
        snapshot = conn.execute("select pg_export_snapshot() as s").fetchone()["s"]
        facts = _facts(conn)
        # The dump reads the very snapshot the counts were taken from, while this transaction holds it.
        _run([_pg_tool("pg_dump", dsn), "--format=custom", f"--snapshot={snapshot}", f"--file={dest / 'app.dump'}", dsn])
        conn.rollback()
    dbos = _dbos_dsn(dsn)
    if _db_exists(dbos):
        _run([_pg_tool("pg_dump", dsn), "--format=custom", f"--file={dest / 'dbos.dump'}", dbos])
    missing = []
    for f in facts["files"]:
        if f["backend"] != "local":
            continue  # S3/R2 objects stay in their bucket; the manifest keeps the reference and hash
        src = pathlib.Path(files_dir or "") / key_for(f["ws"], f["sha256"])
        if not files_dir or not src.is_file() or _sha(src) != f["sha256"]:
            missing.append(f"{f['ws']}/{f['sha256']}")
            continue
        out = dest / "files" / key_for(f["ws"], f["sha256"])
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)
    if missing:
        shutil.rmtree(dest)
        raise BackupError(f"{len(missing)} stored files are missing or damaged, backup abandoned: {missing[:5]}")
    (dest / "config.json").write_text(json.dumps(
        {"migrations": facts["migrations"], "required_settings": REQUIRED_SETTINGS,
         "postgres_major": 16, "note": "settings are listed by name only; their values live in the environment"},
        indent=1))
    manifest = {"created_at": stamp, "snapshot": snapshot, **{k: facts[k] for k in ("tables", "per_workspace",
                                                                                     "audit_heads", "files")}}
    manifest["checksums"] = {str(p.relative_to(dest)).replace("\\", "/"): _sha(p)
                             for p in sorted(dest.rglob("*")) if p.is_file()}
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=1, default=str))
    return dest


def verify_backup(path) -> dict:
    """Integrity check without restoring: every file matches its checksum and the dumps are readable."""
    path = pathlib.Path(path)
    manifest = json.loads((path / "manifest.json").read_text())
    bad = [name for name, sha in manifest["checksums"].items()
           if not (path / name).is_file() or _sha(path / name) != sha]
    extra = [str(p.relative_to(path)) for p in path.rglob("*") if p.is_file()
             and str(p.relative_to(path)).replace("\\", "/") not in manifest["checksums"] and p.name != "manifest.json"]
    if bad or extra:
        raise BackupError(f"backup damaged: changed or missing {bad[:5]}, unexpected {extra[:5]}")
    for dump in ("app.dump", "dbos.dump"):
        if (path / dump).exists():
            r = subprocess.run(["pg_restore", "--list", str(path / dump)], capture_output=True)
            if r.returncode != 0:
                raise BackupError(f"{dump} is not a readable dump")
    return manifest


def restore(path, admin_dsn: str, new_db: str, files_dir: str | None) -> dict:
    """Restore into a new database and file folder, then prove the result. Returns the report."""
    path = pathlib.Path(path)
    manifest = verify_backup(path)
    base, _, _ = admin_dsn.rpartition("/")
    target = f"{base}/{new_db}"
    with db.admin_connect(admin_dsn) as admin:
        if admin.execute("select 1 from pg_database where datname = %s", (new_db,)).fetchone():
            raise BackupError(f"database {new_db} already exists; restore only ever goes into a new one")
        # Roles live outside any one database, so a fresh server needs the app role first.
        admin.execute("do $$ begin if not exists (select from pg_roles where rolname = 'creatoros_app') then"
                      " create role creatoros_app nologin; end if; end $$")
        admin.execute(f'create database "{new_db}"')
        if (path / "dbos.dump").exists():
            admin.execute(f'create database "{new_db}_dbos"')
    restore_tool = _pg_tool("pg_restore", admin_dsn)
    _run([restore_tool, "--exit-on-error", "--no-owner", f"--dbname={target}", str(path / "app.dump")])
    if (path / "dbos.dump").exists():
        _run([restore_tool, "--exit-on-error", "--no-owner", f"--dbname={target}_dbos", str(path / "dbos.dump")])
    if files_dir:
        for f in (path / "files").rglob("*"):
            if f.is_file():
                out = pathlib.Path(files_dir) / f.relative_to(path / "files")
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, out)
    report = check_restore(target, manifest, files_dir)
    report.update(target=target, backup=str(path))
    (path.parent / f"restore-report-{new_db}.json").write_text(json.dumps(report, indent=1, default=str))
    if not report["ok"]:
        raise BackupError(f"restore checks failed: {report['problems']}")
    return report


def check_restore(target: str, manifest: dict, files_dir: str | None) -> dict:
    problems, checks = [], {}
    with db.connect(target) as conn:
        facts = _facts(conn)
        checks["row_counts_match"] = facts["tables"] == manifest["tables"]
        checks["per_workspace_counts_match"] = facts["per_workspace"] == manifest["per_workspace"]
        checks["audit_heads_match"] = facts["audit_heads"] == manifest["audit_heads"]
        chains = {}
        for ws in manifest["audit_heads"]:
            with db.tenant(conn, ws):
                chains[ws] = audit.verify(conn)[0]
        checks["audit_chains_intact"] = all(chains.values())
        isolated = conn.execute(
            "select count(*) filter (where not (c.relrowsecurity and c.relforcerowsecurity)) as open,"
            " count(*) filter (where not exists (select 1 from pg_policies p where p.tablename = c.relname)) as unpoliced"
            " from pg_class c join pg_namespace n on n.oid = c.relnamespace join information_schema.columns i"
            " on i.table_name = c.relname and i.table_schema = 'public' and i.column_name = 'workspace_id'"
            " where n.nspname = 'public' and c.relkind in ('r', 'p')").fetchone()
        checks["isolation_enforced"] = isolated["open"] == 0 and isolated["unpoliced"] == 0
        wss = list(manifest["per_workspace"])
        if len(wss) >= 2:  # a live check, not just flags: one workspace sees none of another's rows
            with db.tenant(conn, wss[0]):
                seen = conn.execute("select count(*) n from channel where workspace_id <> app_workspace()").fetchone()["n"]
            checks["cross_workspace_read_refused"] = seen == 0
    if files_dir:
        bad = [f"{f['ws']}/{f['sha256']}" for f in manifest["files"] if f["backend"] == "local"
               and (not (pathlib.Path(files_dir) / key_for(f["ws"], f["sha256"])).is_file()
                    or _sha(pathlib.Path(files_dir) / key_for(f["ws"], f["sha256"])) != f["sha256"])]
        checks["files_present_and_intact"] = not bad
        problems += [f"file {b} missing or damaged" for b in bad]
    # The schema in the copy is exactly what the code expects: running migrations applies nothing new.
    checks["schema_current"] = migrate(target) == []
    problems += [k for k, v in checks.items() if not v and k != "files_present_and_intact"]
    return {"ok": not problems, "checks": checks, "problems": problems,
            "tables": len(manifest["tables"]), "rows": sum(manifest["tables"].values())}


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    if cmd == "backup":
        print(backup(args[0], None if args[1] == "-" else args[1], args[2]))
    elif cmd == "verify":
        verify_backup(args[0])
        print("backup intact")
    elif cmd == "restore":
        print(json.dumps(restore(args[0], args[1], args[2], None if args[3] == "-" else args[3]), indent=1, default=str))
