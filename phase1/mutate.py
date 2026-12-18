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
 ("P1 publish connection allowed", "creatoros/policy.py", 'lambda a: a in ("youtube.connect", "youtube.connect.publish")', 'lambda a: a == "youtube.connect"', "tests/test_measurement.py"),
 ("P2 read grant without consent", "creatoros/policy.py", '    if consent is None or consent["kind"] != "grant":', "    if False:", "tests/test_measurement.py"),
 ("P3 extra scopes accepted", "creatoros/youtube.py", 'if granted != set(READ_SCOPES) or "refresh_token" not in tok:', 'if "refresh_token" not in tok:', "tests/test_measurement.py"),
 ("P4 wrong channel accepted", "creatoros/youtube.py", 'if got is None or (expected["youtube_channel_id"] and expected["youtube_channel_id"] != got):', "if got is None:", "tests/test_measurement.py"),
 ("P5 tokens not bound to their row", "creatoros/youtube.py", 'return f"youtube_grant:{workspace_id}:{grant_id}".encode()', 'return b"youtube_grant"', "tests/test_measurement.py"),
 ("P6 lost grant not flagged", "creatoros/youtube.py", "            conn.execute(\"update youtube_grant set status = 'reauth_needed', last_error = %s where id = %s\",\n                         (f\"refresh refused: {reason}\", grant[\"id\"]))", "            pass", "tests/test_measurement.py"),
 ("P7 repeat ingest duplicates (no conflict key)", "creatoros/analytics.py", '" do nothing returning id",\n        (channel_id, yt_video_id, grain', '" do nothing returning id" if False else " returning id",\n        (channel_id, yt_video_id, grain', "tests/test_measurement.py"),
 ("P8 corrections not kept", "creatoros/analytics.py", '    conn.execute("insert into metric_revision', '    if False: conn.execute("insert into metric_revision', "tests/test_measurement.py"),
 ("P9 missing metric stored as zero", "creatoros/analytics.py", "            elif v is not None:\n                mets[h[\"name\"]] = float(v)", "            else:\n                mets[h[\"name\"]] = float(v or 0)", "tests/test_measurement.py"),
 ("P10 provisional days treated as settled", "creatoros/analytics.py", "return day > today_pt() - dt.timedelta(days=PROVISIONAL_DAYS)", "return False", "tests/test_measurement.py"),
 ("P11 quota exhaustion ignored", "creatoros/youtube.py", 'if q["exhausted_at"] is not None or', "if False or", "tests/test_measurement.py"),
 ("P12 missed hours interpolated into comparisons", "creatoros/launch.py", "if all(any(p[\"hour\"] == h and p[metric] is not None for p in c[\"points\"]) for c in usable.values())]", "]", "tests/test_measurement.py"),
 ("P13 predictions allowed after publication", "creatoros/db/migrations/0009_measurement.sql", "  if new.made_after_publication and new.supersedes is null then", "  if false then", "tests/test_measurement.py"),
 ("P14 prediction clock trusted from caller", "creatoros/db/migrations/0009_measurement.sql", "  new.created_at := now();", "", "tests/test_measurement.py"),
 ("P15 autopsy claims without evidence", "creatoros/ledger.py", '                         "evidence": [ev("views", a48["value"], "first 48 h", "hourly snapshot"),\n                                      {"channel_median": med, "videos": n, "calculated_by": "CreatorOS"}]})', '                         "evidence": []})', "tests/test_measurement.py"),
 ("C1 expired competitor stats still readable", "creatoros/competitors.py", '" where s.competitor_id = %s and s.expires_at > now() order by s.fetched_at desc"', '" where s.competitor_id = %s order by s.fetched_at desc"', "tests/test_measurement.py"),
 ("C2 retention skips competitor stats", "creatoros/retention.py", "select id from competitor_stat where expires_at <= now()", "select id from competitor_stat where false", "tests/test_measurement.py"),
 ("C3 derived figures outlive their source", "creatoros/db/migrations/0009_measurement.sql", "  competitor_stat_id uuid not null references competitor_stat (id) on delete cascade,", "  competitor_stat_id uuid not null,", "tests/test_measurement.py"),
 ("C4 figures allowed in observations", "creatoros/competitors.py", "    if FIGURE.search(body):", "    if False:", "tests/test_measurement.py"),
 ("C5 retention deletes own-channel analytics", "creatoros/retention.py", '"select g.id, g.channel_id from youtube_grant g where g.status = \'revoked\' and g.data_deleted_at is null"', '"select g.id, g.channel_id from youtube_grant g where g.data_deleted_at is null"', "tests/test_measurement.py"),
 ("C6 revoked channel data kept", "creatoros/retention.py", '                a = conn.execute("delete from metric_value where channel_id = %s", (g["channel_id"],)).rowcount', "                a = 0", "tests/test_measurement.py"),
 ("C7 retention verification always passes", "creatoros/retention.py", 'return {**r, "ok": not any(r.values())}', 'return {**r, "ok": True}', "tests/test_measurement.py"),
 ("X1 other workspaces' publications visible", "creatoros/api.py", '        if row is None or not auth.may_reach_channel(conn, me["user_id"], row["channel_id"]):\n            raise HTTPException(404, "no such publication")', '        if row is None:\n            raise HTTPException(404, "no such publication")', "tests/test_measurement.py"),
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
