"""A demonstration copy for looking at phase 17 in a browser. Never his data: a dump without sign-ins, tokens or keys is loaded into
a throwaway database, the migration is tried on it, and sample videos, all titled SAMPLE, are added to Benny Rewinds.

    python phase17/demo.py FOLDER            FOLDER holds copy.sql, episodes/ and research/winning/. Serves http://127.0.0.1:8098
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import uuid

import httpx
import psycopg
import uvicorn

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
F = pathlib.Path(sys.argv[1]).resolve()
PORT = int(os.environ.get("PORT", 8098))
os.environ |= {"CREATOROS_EPISODES": str(F / "episodes"), "CREATOROS_WINNING": str(F / "research/winning"), "CREATOROS_UPLOADED": str(F / "none"), "CREATOROS_CHECKOUT": str(F / "none"), "CREATOROS_CLIPS": str(F / "none")}
(F / "episodes/_control/answers").mkdir(parents=True, exist_ok=True)
(F / "episodes/_jobs").mkdir(exist_ok=True)

from creatoros import analytics, api, auth, clock, db, ledger, learning, storage  # noqa: E402
from creatoros.db.migrate import migrate  # noqa: E402
from tests.test_learning import line, video, window  # noqa: E402
from tests.test_signin import CLIENT, ISSUER, SECRET, FakeIdP  # noqa: E402

ADMIN = "postgresql://postgres@127.0.0.1:5433/postgres"
BR, CT = "Benny Rewinds", "Character Trial"


def counts(dsn):
    with psycopg.connect(dsn) as c:
        ts = [r[0] for r in c.execute("select tablename from pg_tables where schemaname = 'public' order by 1")]
        return {t: c.execute(f'select count(*) from public."{t}"').fetchone()[0] for t in ts}


def load():
    name = f"p17_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN, autocommit=True) as a:
        a.execute(f'create database "{name}"')
    dsn = f"postgresql://postgres@127.0.0.1:5433/{name}"
    r = subprocess.run(["psql", dsn, "-q", "-v", "ON_ERROR_STOP=0", "-f", str(F / "copy.sql")], capture_output=True, text=True)
    bad = [x for x in r.stderr.splitlines() if "ERROR" in x]
    before = counts(dsn)
    migrate(dsn)
    after = counts(dsn)
    diff = {t: (before.get(t), n) for t, n in after.items() if before.get(t) != n}
    print(f"copy loaded: {len(before)} tables, {sum(before.values())} rows; load errors: {len(bad)} {bad[:3]}")
    print(f"after the migration these counts differ: {diff}")
    with psycopg.connect(dsn) as c:
        print("audit chain rows:", c.execute("select count(*) from audit_log").fetchone()[0])
    return dsn


def sample(dsn):
    ws = None
    with db.connect(dsn) as c:
        ws = c.execute("select id from workspace order by created_at limit 1").fetchone()["id"]
        with db.tenant(c, ws):
            ch = c.execute("select id from channel where name = %s", (BR,)).fetchone()["id"]
            x = {"slug": "sample-planned", "title": "SAMPLE: planned, locked, not out yet", "channel": BR, "hours": 24 * 9}
            lines = [line(**x, against="sample-a1", comparison={"metric": "minutes per view from Home, same channel", "day": 28, "expect": "higher than SAMPLE A1", "confidence": "low"})]
            for n, (slug, m) in enumerate((("sample-a1", 4.1), ("sample-a2", 3.2), ("sample-b1", 2.2), ("sample-b2", 3.4))):
                video(c, ch, n, age=40 + n, shown=5000 + 100 * n, clicks=200 + 5 * n, slug=slug, title=f"SAMPLE {slug[-2:].upper()}: made-up figures", home={"RELATED_VIDEO": (400, 8.0), "YT_SEARCH": (30, 3.0)} | {"SUBSCRIBER": (200, m)})
            pid = video(c, ch, 7, age=10, shown=7700, clicks=62, slug="sample-weak", title="SAMPLE: shown widely, almost nobody clicked", home={"SUBSCRIBER": (50, 2.1), "RELATED_VIDEO": (12, 7.5)})
            d0 = clock.today() - dt.timedelta(days=12)
            for k, v in (("SAMPLEaaaaa", 9), ("SAMPLEbbbbb", 3)):
                window(c, ch, "dxVid000007", analytics.SENDERS, k, "views", v, d0)
            # its prediction, as it would have been locked before it went out: the video is put in the future for a moment
            at = c.execute("select published_at from publication where id = %s", (pid,)).fetchone()["published_at"]
            c.execute("update publication set published_at = null where id = %s", (pid,))
            w = line(slug="sample-weak", title="SAMPLE: shown widely, almost nobody clicked", channel=BR, against="sample-a1", comparison={"metric": "click rate at similar showings", "day": 7, "expect": "higher than SAMPLE A1", "confidence": "low"})
            learning._store(c, w)
    with psycopg.connect(dsn, autocommit=True) as c:             # sample only: the clock of a sample prediction is set back so that it reads as made before
        c.execute("alter table prediction disable trigger user")
        c.execute("update prediction set created_at = %s where evidence->>'line_id' = 'sample-weak@1'", (at - dt.timedelta(days=1),))
        c.execute("alter table prediction enable trigger user")
        c.execute("update publication set published_at = %s where id = %s", (at, pid))
        c.execute("update publication set is_sample = true where title like 'SAMPLE%'")
        c.execute("update metric_value set is_sample = true where yt_video_id like 'dxVid%'")
    win = F / "research/winning"
    old = (win / "predictions.jsonl").read_text().rstrip("\n").splitlines() if (win / "predictions.jsonl").is_file() else []
    old = [x for x in old if "sample-" not in x]
    (win / "predictions.jsonl").write_text("\n".join(old + [json.dumps(x) for x in lines]) + "\n")
    t = {"id": "sample-scene-first", "channel": BR, "name": "SAMPLE: the promised scene first", "hypothesis": "Showing the promised scene first holds Home viewers longer", "reason": "made-up example of a test of four videos", "changing": "where the promised scene comes",
         "held_constant": ["voice", "length", "show"], "groups": {"first": ["sample-new-a1", "sample-new-a2"], "second": ["sample-new-b1", "sample-new-b2"], "measure": "home_minutes", "day": 28, "first_name": "Scene first", "second_name": "Rules first"},
         "ahead_if": 3, "dropped_if": 2, "basis": "more than half of the four pairs", "predicted": "success", "prediction_basis": "made up"}
    (win / "trials.jsonl").write_text(json.dumps(t) + "\n")
    ls = {"id": "sample-lesson", "channel": BR, "statement": "SAMPLE: videos that opened on the promised scene held Home viewers longer", "factor": "format", "kind": "tentative", "trials": ["sample-scene-first"],
          "detail": {"format": "childhood belief tested against the scene", "sample": "4 sample videos, 800 views from Home", "alternatives": ["The two shows have different fans", "The first two went out in school holidays"], "use": "Open the next Benny video on the scene its title names",
                     "recheck_by": (clock.today() + dt.timedelta(days=80)).isoformat(), "recheck_how": "Three later videos that open this way and hold no longer"}}
    (win / "lessons.jsonl").write_text(json.dumps(ls) + "\n")
    with db.connect(dsn) as c, db.tenant(c, ws):
        ledger.review_due(c, ch)
    return ws


def main():
    dsn = load()
    if os.environ.get("ONLY_LOAD"):
        return
    ws = sample(dsn)
    with db.connect(dsn) as c, db.tenant(c, ws):
        email = c.execute("select u.email from user_account u join membership m on m.user_id = u.id where m.role = 'owner' order by u.created_at limit 1").fetchone()["email"]
    idp = FakeIdP()
    idp.email = email
    prov = auth.Provider(ISSUER, CLIENT, "x", f"http://127.0.0.1:{PORT}/auth/callback", http=httpx.Client(transport=httpx.MockTransport(idp.handler)))
    app = api.create_app(dsn, store=storage.LocalStore(F / "files", b"s" * 32), provider=prov, session_secret=SECRET, cookie_secure=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(.1)
    with httpx.Client(base_url=f"http://127.0.0.1:{PORT}", follow_redirects=False) as c:
        code, state = idp.approve(c.get("/auth/login").headers["location"])
        r = c.get("/auth/callback", params={"code": code, "state": state})
        (F / "cookie").write_text(r.cookies.get("cos_session") or c.cookies.get("cos_session") or "")
    (F / "dsn").write_text(dsn)
    print(f"READY http://127.0.0.1:{PORT}", flush=True)
    while True:
        time.sleep(3600)


main()
