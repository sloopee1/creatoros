"""Deliberate-breakage round (mutation testing). Each mutant breaks one safeguard; the tests must fail.
    python phase1/mutate.py            -> prints one line per mutant: CAUGHT or MISSED
"""
import pathlib, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
M = [
 ("R1 RLS write check removed (the 17 Dec miss)", "creatoros/db/migrations/0001_foundation.sql",
  " with check (workspace_id = app_workspace())', tbl);", "', tbl);", "tests/test_foundation.py"),
 ("S1 nonce not checked", "creatoros/auth.py", 'if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):', "if False:", "tests/test_signin.py"),
 ("S2 idle sessions never end", "creatoros/auth.py", 's.idle_seconds)) < now() as idle,', 's.idle_seconds)) < now() and false as idle,', "tests/test_signin.py"),
 ("S3 everyone reaches every channel", "creatoros/auth.py", 'if _role(conn, user_id) == "owner":\n        return conn.execute("select id, name', 'if True:\n        return conn.execute("select id, name', "tests/test_signin.py"),
 ("S4 revoked members still signed in", "creatoros/db/migrations/0005_signin.sql",
  "    join membership m on m.workspace_id = i.workspace_id and m.user_id = i.user_id and m.revoked_at is null\n", "", "tests/test_signin.py"),
 ("S5 state cookie signature ignored", "creatoros/auth.py", 'if not body or not hmac.compare_digest(hmac.new(secret, body.encode(), "sha256").hexdigest(), sig):', "if not body:", "tests/test_signin.py"),
 ("I1 repeat import duplicates", "creatoros/importer.py", '    if old and old["content_hash"] == h:\n        run.conn.execute("update video set fetched_at', '    if False:\n        run.conn.execute("update video set fetched_at', "tests/test_import.py"),
 ("I2 YouTube data kept forever", "creatoros/importer.py", 'delete from video where source = \'youtube_api\' and fetched_at <', 'delete from video where false and fetched_at <', "tests/test_import.py"),
 ("I3 bad record aborts silently (no failure logged)", "creatoros/importer.py", '        run.fail(kind, key, f"{type(e).__name__}: {e}")', "        pass", "tests/test_import.py"),
 ("N1 dispatchers double-send", "creatoros/notifications.py", " for update skip locked) returning d.id", ") returning d.id", "tests/test_notifications.py"),
 ("N2 permanent refusals retried forever", "creatoros/notifications.py", "elif permanent or item[\"attempts\"] >= MAX_ATTEMPTS:", "elif False:", "tests/test_notifications.py"),
 ("N3 dedupe key ignored", "creatoros/notifications.py", " on conflict (workspace_id, dedupe_key) where dedupe_key is not null do nothing returning id", " on conflict do nothing returning id\" if False else \" returning id", "tests/test_notifications.py"),
 ("B1 restore skips audit verification", "creatoros/backup.py", 'checks["audit_chains_intact"] = all(chains.values())', 'checks["audit_chains_intact"] = True', "tests/test_backup.py"),
 ("B2 backup integrity not checked", "creatoros/backup.py", "    if bad or extra:\n        raise BackupError", "    if False:\n        raise BackupError", "tests/test_backup.py"),
 ("B3 restore overwrites an existing database", "creatoros/backup.py", 'if admin.execute("select 1 from pg_database where datname = %s", (new_db,)).fetchone():', "if False:", "tests/test_backup.py"),
 ("U1 parts not hash-checked", "creatoros/uploads.py", "        if actual != storage.check_hash(part_sha):", "        if False:", "tests/test_uploads.py"),
 ("U2 truncated video accepted", "creatoros/uploads.py", "            return None\n    return {\"format\"", "            pass\n    return {\"format\"", "tests/test_uploads.py"),
 ("U3 uploads ignore channel access", "creatoros/uploads.py", "        if not auth.may_reach_channel(conn, user[\"user_id\"], channel_id):", "        if False:", "tests/test_uploads.py"),
 ("U4 viewers may upload", "creatoros/uploads.py", 'if ROLE_RANK.get(user["role"], 0) < ROLE_RANK["editor"]:', "if False:", "tests/test_uploads.py"),
 ("A1 respond before commit", "creatoros/api.py", 'Depends(session, scope="function")', "Depends(session)", "tests/test_broker.py"),
]

def main():
    missed = 0
    only = sys.argv[1:]
    for name, rel, old, new, tests in M:
        if only and not any(name.startswith(o) for o in only):
            continue
        p = ROOT / rel
        src = p.read_text()
        if src.count(old) < 1:
            print(f"SKIP   {name}: pattern not found"); missed += 1; continue
        p.write_text(src.replace(old, new))
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", tests],
                               cwd=ROOT, capture_output=True, text=True, timeout=600)
            caught = r.returncode != 0
        finally:
            p.write_text(src)
        print(("CAUGHT " if caught else "MISSED ") + name, flush=True)
        missed += not caught
    n = len([m for m in M if not only or any(m[0].startswith(o) for o in only)])
    print(f"{n - missed}/{n} caught")
    return 1 if missed else 0

if __name__ == "__main__":
    sys.exit(main())
