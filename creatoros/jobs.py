"""Scheduled measurement jobs (Phase 2).

    every hour, at minute 5   launch snapshots for every connected channel
    every day, 04:00 UTC      analytics ingestion for every connected channel (after YouTube's daily processing)
    every day, 05:00 UTC      the retention job for every workspace
    every day, 06:00 UTC      a health check of every read connection (also re-confirms authorization)

The schedule runs inside the workflow engine (DBOS schedules) whenever the orchestrator runs with
CREATOROS_SCHEDULES=1; the daily jobs catch up a missed run after a restart. Each job is safe to run twice. They can also be
run by hand:  python -m creatoros.jobs <owner-dsn> retention|ingest|snapshot|health
"""
from __future__ import annotations

import datetime as dt
import os
import sys

from dbos import DBOS

from . import analytics, db, launch, retention, youtube


def _workspaces(dsn) -> list:
    with db.admin_connect(dsn) as c:   # the list of workspaces is the one cross-workspace read
        return [r["id"] for r in c.execute("select id from workspace order by created_at")]


def _channels(conn) -> list:
    return [r["channel_id"] for r in conn.execute("select distinct channel_id from youtube_grant where access = 'read'"
                                                  " and status = 'active'")]


def run_retention(dsn: str) -> dict:
    out = {}
    with db.connect(dsn) as conn:
        for ws in _workspaces(dsn):
            out[str(ws)] = retention.run(conn, ws)["verified"]["ok"]
    return out


def _per_channel(dsn: str, fn) -> dict:
    out = {}
    app = youtube.OAuthApp.from_env()
    with db.connect(dsn) as conn:
        for ws in _workspaces(dsn):
            with db.tenant(conn, ws):
                chans = _channels(conn)
            for ch in chans:
                with db.tenant(conn, ws):
                    out[str(ch)] = fn(conn, app, youtube.GoogleAPI(conn), ch)
    return out


def run_ingest(dsn):
    return _per_channel(dsn, lambda conn, app, api, ch: analytics.ingest_channel(conn, app, api, ch)["status"])


def run_snapshot(dsn):
    return _per_channel(dsn, lambda conn, app, api, ch: launch.snapshot(conn, app, api, ch)["status"])


def run_health(dsn):
    def check(conn, app, api, ch):
        g = youtube.live_read_grant(conn, ch)
        return youtube.health(conn, app, api, g)["ok"] if g else False
    return _per_channel(dsn, check)


def _dsn():
    return os.environ["CREATOROS_DSN"]


@DBOS.workflow()
def hourly_snapshots(scheduled: dt.datetime, context) -> None:
    run_snapshot(_dsn())


@DBOS.workflow()
def daily_ingest(scheduled: dt.datetime, context) -> None:
    run_ingest(_dsn())


@DBOS.workflow()
def daily_retention(scheduled: dt.datetime, context) -> None:
    run_retention(_dsn())


@DBOS.workflow()
def daily_health(scheduled: dt.datetime, context) -> None:
    run_health(_dsn())


SCHEDULES = [  # (name, workflow, cron in UTC, catch up missed runs after downtime)
    ("creatoros-hourly-snapshots", hourly_snapshots, "5 * * * *", False),
    ("creatoros-daily-ingest", daily_ingest, "0 4 * * *", True),
    ("creatoros-daily-retention", daily_retention, "0 5 * * *", True),
    ("creatoros-daily-health", daily_health, "0 6 * * *", True),
]


def install_schedules() -> None:
    """Create or replace the schedules in the workflow engine. Called once the engine is running."""
    DBOS.apply_schedules([{"schedule_name": n, "workflow_fn": f, "schedule": c, "automatic_backfill": b}
                          for n, f, c, b in SCHEDULES])


if __name__ == "__main__":
    dsn, job = sys.argv[1], sys.argv[2]
    print({"retention": run_retention, "ingest": run_ingest, "snapshot": run_snapshot, "health": run_health}[job](dsn))
