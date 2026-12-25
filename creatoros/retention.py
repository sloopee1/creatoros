"""The retention job (Phase 2). Run it daily; running it more often, twice, or after a crash is safe.

Classes of data and their rules (YouTube API Developer Policies, read 18 Dec 2026):
  competitor statistics and anything derived from them   Non-Authorized Data: gone within 30 days (we use 29)
  own-channel public data read with an API key (import)   Non-Authorized Data: gone within 30 days (we use 29)
  own-channel analytics and snapshots under a live grant  Authorized Data: kept; the grant is re-checked every 30 days
  own-channel data whose grant was revoked                deleted at the next run (policy deadline: 7 days)
  written observations, channel ids, our own labels       not API data: kept

Each step deletes in batches, each batch its own transaction with its audit entry, so a crash
loses nothing and the next run carries on. The run ends by checking that nothing expired is left,
and records the counts and the check.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from . import audit, db, importer, notifications

BATCH = 500
REAUTH_DAYS = 30


def _batches(conn, ws, label: str, sql: str, counts: dict, crash_after: int | None = None) -> None:
    n_batches = 0
    while True:
        with db.tenant(conn, ws):
            n = conn.execute(sql, (BATCH,)).rowcount
            if n:
                audit.append(conn, actor_kind="step", actor_ref="retention", action=f"retention.delete.{label}",
                             subject=label, detail={"rows": n})
        counts[label] = counts.get(label, 0) + n
        n_batches += 1
        if crash_after is not None and n_batches >= crash_after:
            raise RuntimeError("simulated crash")
        if n < BATCH:
            return


def run(conn, workspace_id, *, actor: str = "retention", _crash_after: int | None = None) -> dict:
    """Run every step for one workspace. Uses its own transactions, so call it outside db.tenant()."""
    with db.tenant(conn, workspace_id):
        rid = conn.execute("insert into retention_run (workspace_id, author_kind, author_ref) values (app_workspace(),"
                           " 'step', %s) returning id", (actor,)).fetchone()["id"]
    counts: dict[str, int] = {}
    try:
        # 1-2. Competitor figures past their window, and everything calculated from them.
        _batches(conn, workspace_id, "competitor_derived",
                 "delete from competitor_derived where id in (select id from competitor_derived where expires_at <= now()"
                 " limit %s)", counts)
        _batches(conn, workspace_id, "competitor_stat",
                 "delete from competitor_stat where id in (select id from competitor_stat where expires_at <= now()"
                 " limit %s)", counts, crash_after=_crash_after)
        # 2a. The same for the figures beside a weekly winning template; our own written breakdown stays.
        _batches(conn, workspace_id, "winning_template_figures",
                 "delete from winning_template_figures where id in (select id from winning_template_figures where expires_at <= now()"
                 " limit %s)", counts)
        # 2b. Planning evidence that quoted a competitor figure leaves with that figure.
        _batches(conn, workspace_id, "evidence_competitor_stat",
                 "delete from evidence where id in (select id from evidence where retention = 'competitor_stat_29d'"
                 " and expires_at <= now() limit %s)", counts)
        # 2c. Opportunity evidence that showed a current competitor figure leaves with it (Phase 8).
        _batches(conn, workspace_id, "opportunity_evidence_competitor_stat",
                 "delete from opportunity_evidence where id in (select id from opportunity_evidence where retention ="
                 " 'competitor_stat_29d' and expires_at <= now() limit %s)", counts)
        with db.tenant(conn, workspace_id):            # an opportunity that lost its support is a hypothesis again
            from .opportunity import intel as _intel
            for o in conn.execute("select id from opportunity where status = 'evidence_backed'").fetchall():
                _intel._relabel(conn, o["id"], ("step", actor))
        # 3. Own-channel public data read with an API key in Phase 1's import.
        with db.tenant(conn, workspace_id):
            counts["imported_youtube_api"] = importer.purge_stale_youtube(conn, days=29)
        # 4. Authorized data of channels whose grant was revoked and that have no live read grant.
        with db.tenant(conn, workspace_id):
            gone = conn.execute(
                "select g.id, g.channel_id from youtube_grant g where g.status = 'revoked' and g.data_deleted_at is null"
                " and g.token_ciphertext is null and g.last_authorized_at is not null and not exists (select 1 from"
                " youtube_grant h where h.channel_id = g.channel_id and h.access = 'read' and h.status = 'active')"
            ).fetchall()
        for g in gone:
            with db.tenant(conn, workspace_id):
                a = conn.execute("delete from metric_value where channel_id = %s", (g["channel_id"],)).rowcount
                b = conn.execute("delete from stat_snapshot where channel_id = %s", (g["channel_id"],)).rowcount
                conn.execute("update youtube_grant set data_deleted_at = now() where channel_id = %s and status ="
                             " 'revoked' and data_deleted_at is null", (g["channel_id"],))
                audit.append(conn, actor_kind="step", actor_ref="retention", action="retention.delete.revoked_channel",
                             subject=str(g["channel_id"]), detail={"metric_values": a, "snapshots": b})
            counts["revoked_channel_rows"] = counts.get("revoked_channel_rows", 0) + a + b
        # 5. Grants not confirmed by Google for 30 days must be confirmed again before their data is used.
        with db.tenant(conn, workspace_id):
            for g in conn.execute("update youtube_grant set status = 'reauth_needed', last_error = 'not confirmed by"
                                  " Google for 30 days' where status = 'active' and last_authorized_at < now() -"
                                  " make_interval(days => %s) returning id, channel_id", (REAUTH_DAYS,)).fetchall():
                notifications.emit(conn, kind="security", severity="action", title="A YouTube connection needs confirming",
                                   body="Google has not confirmed CreatorOS's read access for 30 days. Connect it again.",
                                   dedupe_key=f"yt.reauth30:{g['id']}")
                counts["grants_needing_reauth"] = counts.get("grants_needing_reauth", 0) + 1
        verified = verify(conn, workspace_id)
        with db.tenant(conn, workspace_id):
            conn.execute("update retention_run set status = %s, counts = %s, verified = %s, finished_at = now()"
                         " where id = %s", ("done" if verified["ok"] else "failed", Jsonb(counts), Jsonb(verified), rid))
            audit.append(conn, actor_kind="step", actor_ref=actor, action="retention.run", subject=str(rid),
                         detail={"counts": counts, "verified": verified})
        return {"run_id": str(rid), "counts": counts, "verified": verified}
    except Exception as e:
        with db.tenant(conn, workspace_id):
            conn.execute("update retention_run set status = 'failed', counts = %s, error = %s, finished_at = now()"
                         " where id = %s", (Jsonb(counts), f"{type(e).__name__}: {e}", rid))
        raise


def verify(conn, workspace_id) -> dict:
    """Nothing past its time is left, by direct count (not by trusting the deletes)."""
    with db.tenant(conn, workspace_id):
        r = conn.execute(
            "select (select count(*) from competitor_stat where expires_at <= now()) as stale_stats,"
            " (select count(*) from competitor_derived where expires_at <= now()) as stale_derived,"
            " (select count(*) from winning_template_figures where expires_at <= now()) as stale_template_figures,"
            " (select count(*) from evidence where retention = 'competitor_stat_29d' and expires_at <= now()) as stale_evidence,"
            " (select count(*) from opportunity_evidence where retention = 'competitor_stat_29d' and expires_at <= now())"
            "  as stale_opportunity_evidence,"
            " (select count(*) from competitor_derived d where not exists (select 1 from competitor_stat s where"
            "  s.id = d.competitor_stat_id)) as orphans,"
            " (select count(*) from video where source = 'youtube_api' and fetched_at < now() - interval '29 days')"
            "  as stale_imports,"
            " (select count(*) from metric_value m where exists (select 1 from youtube_grant g where g.channel_id ="
            "  m.channel_id and g.status = 'revoked' and g.data_deleted_at is not null) and not exists (select 1 from"
            "  youtube_grant h where h.channel_id = m.channel_id and h.status = 'active')) as revoked_left").fetchone()
    return {**r, "ok": not any(r.values())}
