"""Regenerates phase2/evidence/<date>_mocked_measurement_example.json. MOCKED: uses the stand-in Google.
    CREATOROS_TOKEN_KEY=<32 random bytes, base64> python phase2/make_mocked_example.py <admin-dsn>"""
import json, pathlib, sys, uuid
import psycopg
from creatoros.db.migrate import migrate
from creatoros import db, identity, importer, ledger, youtube, retention, competitors
from tests.fake_google import FakeGoogle
from tests import test_measurement as tm

A = sys.argv[1] if len(sys.argv) > 1 else "postgresql://postgres@127.0.0.1:5433/postgres"
n = "evid_" + uuid.uuid4().hex[:6]
with psycopg.connect(A, autocommit=True) as a:
    a.execute(f'create database "{n}"')
d = A.rpartition("/")[0] + "/" + n
migrate(d)
try:
    with db.connect(d) as conn:
        wsid, owner = identity.create_workspace(conn, name="evidence", owner_email="o@example.test", owner_name="O", is_sample=True)
        importer.import_control_room(conn, wsid, tm.SNAPSHOT, actor="evidence")
        with db.tenant(conn, wsid):
            ct = conn.execute("select id from channel where source_key = 'ct'").fetchone()["id"]
            ledger.import_published_from_control_room(conn, actor="evidence")
            ep02 = conn.execute("select method, source, published_at, published_at_source, title from publication"
                                " where yt_video_id = %s", (tm.EP02,)).fetchone()
        ws = {"ws": wsid, "owner": owner, "ct": ct, "user": {"user_id": owner, "role": "owner"}}
        g = FakeGoogle()
        app_g = youtube.OAuthApp("cid", "cs", "http://x/cb", b"s" * 48, g.client())
        vids = tm._history_channel(conn, ws, g, app_g)
        tvid, tpub, _ = vids[-1]
        with db.tenant(conn, wsid):
            pid = conn.execute("select id from publication where yt_video_id = %s", (tvid,)).fetchone()["id"]
            conn.execute("update publication set published_at = now() + interval '1 hour' where id = %s", (pid,))
            ledger.baseline_predictions(conn, pid)
            conn.execute("update publication set published_at = %s where id = %s", (tpub, pid))
            cmp, aut = ledger.compare(conn, pid), ledger.autopsy(conn, pid)
        g.competitors["UC" + "k" * 22] = {"title": "Rival", "subs": 100, "videos": [("rivalVid001", "r", 5, "2026-12-10T10:00:00Z")]}
        with db.tenant(conn, wsid):
            cid = competitors.track(conn, yt_channel_id="UC" + "k" * 22, label="Rival", actor="e")
            competitors.fetch_now(conn, cid, youtube.GoogleAPI(conn, g.client(), pause=0), api_key=g.api_key)
            competitors.observe(conn, cid, aspect="title", body="Question-led titles about a single character", actor="e")
            own_before = conn.execute("select count(*) n from metric_value").fetchone()["n"]
        old = tm._plant_old(conn, ws, cid)
        before = retention.verify(conn, wsid)
        run = retention.run(conn, wsid)
        with db.tenant(conn, wsid):
            after = {"planted_31_day_record_present": conn.execute("select count(*) n from competitor_stat where id = %s", (old,)).fetchone()["n"],
                     "fresh_competitor_stats": conn.execute("select count(*) n from competitor_stat").fetchone()["n"],
                     "observations_kept": conn.execute("select count(*) n from competitor_observation").fetchone()["n"],
                     "own_analytics_rows_before": own_before,
                     "own_analytics_rows_after": conn.execute("select count(*) n from metric_value").fetchone()["n"],
                     "audit_entries": [r["action"] for r in conn.execute("select action from audit_log where action like 'retention.%%' order by seq")]}
    ev = {"label": "MOCKED: run against the stand-in Google in tests/fake_google.py, not the real YouTube APIs",
          "ep02_publication_record": {k: str(v) for k, v in ep02.items()}, "prediction_vs_actual": cmp, "autopsy": aut,
          "retention": {"before_run_check": before, "run": run, "after": after}}
    out = pathlib.Path(__file__).parent / "evidence" / "2026-12-18_mocked_measurement_example.json"
    out.write_text(json.dumps(ev, indent=1, default=str))
    print(json.dumps({"findings": [f["claim"] for f in aut["findings"]], "retention_after": after,
                      "verified": run["verified"]["ok"]}, indent=1, default=str))
finally:
    with psycopg.connect(A, autocommit=True) as a:
        a.execute(f'drop database "{n}" with (force)')
