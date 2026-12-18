"""Notifications that reach a person (Phase 1, work package 7).

emit() writes a notification once (a dedupe key stops repeats) and queues one delivery per
enabled destination whose severity floor it meets. deliver_due() sends what is due, outside
any database transaction, and records every attempt. Failures back off and retry; a
destination that refuses for good, or keeps failing, is marked dead and the failure is raised
in the app itself, never sent back to the destination that is failing.

Destinations, both free and open source:
  * ntfy: push to a phone through an ntfy server (ntfy.sh or self-hosted). The topic acts as a
    password, so it lives in an environment variable named by the destination, not in the database.
  * webhook: a JSON POST, for anything else. It carries X-CreatorOS-Delivery so the receiver can
    drop repeats.

Delivery is at least once: if the process dies after a send and before it is recorded, the
notice is sent again when the lease runs out.
"""
from __future__ import annotations

import os
import re
import urllib.parse

import httpx

from . import audit
from .db import tenant

RANK = {"info": 1, "action": 2, "problem": 3}
BACKOFF_SECONDS = [30, 120, 600, 3600, 6 * 3600]
MAX_ATTEMPTS = len(BACKOFF_SECONDS) + 1
LEASE_SECONDS = 60
_ENV = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
NTFY_PRIORITY = {"info": 3, "action": 4, "problem": 5}


class BadDestination(ValueError):
    pass


def emit(conn, *, kind: str, severity: str, title: str, body: str = "", channel_id=None,
         dedupe_key: str | None = None, fan_out: bool = True, author=("step", "notify")):
    """Raise a notification. Returns its id, or None if this dedupe key was raised before."""
    row = conn.execute(
        "insert into notification (workspace_id, kind, severity, title, body, channel_id, dedupe_key, author_kind,"
        " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s)"
        " on conflict (workspace_id, dedupe_key) where dedupe_key is not null do nothing returning id",
        (kind, severity, title[:200], body[:2000], channel_id, dedupe_key, *author)).fetchone()
    if row is None:
        return None
    if fan_out:
        conn.execute(
            "insert into notification_delivery (workspace_id, notification_id, destination_id, author_kind, author_ref)"
            " select app_workspace(), %s, d.id, 'step', 'notify' from notify_destination d where d.enabled"
            " and (case d.min_severity when 'info' then 1 when 'action' then 2 else 3 end) <= %s",
            (row["id"], RANK[severity]))
    return row["id"]


def add_destination(conn, *, name: str, kind: str, target: str, secret_env: str | None, min_severity: str = "info",
                    actor: str, allow_plain_http_to_localhost: bool = False):
    """Validate and save a destination. Runs inside db.tenant()."""
    u = urllib.parse.urlparse(target)
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if u.scheme != "https" and not (allow_plain_http_to_localhost and local and u.scheme == "http"):
        raise BadDestination("destination must use https")
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        raise BadDestination("destination address must be a plain server address, with no credentials or query")
    if kind == "ntfy" and not secret_env:
        raise BadDestination("an ntfy destination needs the name of the variable holding its topic")
    if secret_env is not None and not _ENV.match(secret_env):
        raise BadDestination("secret_env must be an environment variable name, e.g. CREATOROS_NTFY_TOPIC")
    if kind not in ("ntfy", "webhook") or min_severity not in RANK:
        raise BadDestination("unknown destination kind or severity")
    did = conn.execute(
        "insert into notify_destination (workspace_id, name, kind, target, secret_env, min_severity, author_kind,"
        " author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'person', %s) returning id",
        (name, kind, target.rstrip("/"), secret_env, min_severity, actor)).fetchone()["id"]
    audit.append(conn, actor_kind="person", actor_ref=actor, action="notify.destination.add", subject=name,
                 detail={"kind": kind, "target": target, "min_severity": min_severity})
    return did


def _send(http: httpx.Client, item: dict) -> tuple[bool, int | None, str | None, bool]:
    """One attempt. Returns (ok, http status, error, permanent)."""
    secret = os.environ.get(item["secret_env"]) if item["secret_env"] else None
    if item["secret_env"] and not secret:
        return False, None, f"environment variable {item['secret_env']} is not set", False
    try:
        if item["dkind"] == "ntfy":
            r = http.post(item["target"] + "/", json={
                "topic": secret, "title": item["title"], "message": item["body"] or item["title"],
                "priority": NTFY_PRIORITY[item["severity"]], "tags": [item["kind"].replace(".", "_")]})
        else:
            headers = {"X-CreatorOS-Delivery": str(item["delivery_id"])}
            if secret:
                headers["Authorization"] = "Bearer " + secret
            r = http.post(item["target"], headers=headers, json={
                "id": str(item["notification_id"]), "kind": item["kind"], "severity": item["severity"],
                "title": item["title"], "body": item["body"], "created_at": item["created_at"].isoformat()})
    except httpx.HTTPError as e:
        return False, None, f"{type(e).__name__}: {e}"[:300], False
    if 200 <= r.status_code < 300:
        return True, r.status_code, None, False
    permanent = 400 <= r.status_code < 500 and r.status_code not in (408, 425, 429)
    return False, r.status_code, f"HTTP {r.status_code}: {r.text[:200]}", permanent


def deliver_due(conn, workspace_id, *, http: httpx.Client | None = None, limit: int = 50) -> dict:
    """Send what is due in one workspace. Safe to run from several processes at once."""
    http = http or httpx.Client(timeout=10)
    with tenant(conn, workspace_id):
        revived = conn.execute("update notification_delivery set status = 'pending' where status = 'sending'"
                               " and lease_until < now()").rowcount
        claimed = conn.execute(
            "update notification_delivery d set status = 'sending', attempts = d.attempts + 1,"
            " lease_until = now() + make_interval(secs => %s) where d.id in (select id from notification_delivery"
            " where status = 'pending' and next_attempt_at <= now() order by next_attempt_at limit %s"
            " for update skip locked) returning d.id", (LEASE_SECONDS, limit)).fetchall()
        items = conn.execute(
            "select d.id as delivery_id, d.attempts, n.id as notification_id, n.kind, n.severity, n.title, n.body,"
            " n.created_at, t.id as destination_id, t.name as dname, t.kind as dkind, t.target, t.secret_env"
            " from notification_delivery d join notification n on n.id = d.notification_id"
            " join notify_destination t on t.id = d.destination_id where d.id = any(%s)",
            ([c["id"] for c in claimed],)).fetchall()
    out = {"revived": revived, "delivered": 0, "retrying": 0, "dead": 0}
    for item in items:
        ok, status, error, permanent = _send(http, item)
        with tenant(conn, workspace_id):
            conn.execute("insert into delivery_attempt (workspace_id, delivery_id, attempt, ok, http_status, error,"
                         " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, 'step', 'notify')",
                         (item["delivery_id"], item["attempts"], ok, status, error))
            if ok:
                conn.execute("update notification_delivery set status = 'delivered', delivered_at = now(),"
                             " last_error = null, lease_until = null where id = %s and status = 'sending'",
                             (item["delivery_id"],))
                out["delivered"] += 1
            elif permanent or item["attempts"] >= MAX_ATTEMPTS:
                conn.execute("update notification_delivery set status = 'dead', last_error = %s, lease_until = null"
                             " where id = %s and status = 'sending'", (error, item["delivery_id"]))
                emit(conn, kind="delivery.failing", severity="problem", fan_out=False,
                     title=f"Notifications to {item['dname']} are not getting through",
                     body=f"Last error: {error}", dedupe_key=f"dead:{item['destination_id']}:{item['notification_id']}")
                out["dead"] += 1
            else:
                wait = BACKOFF_SECONDS[min(item["attempts"], len(BACKOFF_SECONDS)) - 1]
                conn.execute("update notification_delivery set status = 'pending', last_error = %s, lease_until = null,"
                             " next_attempt_at = now() + make_interval(secs => %s) where id = %s and status = 'sending'",
                             (error, wait, item["delivery_id"]))
                out["retrying"] += 1
    return out


def history(conn, limit: int = 100) -> list[dict]:
    """Recent notifications with where each went. Runs inside db.tenant()."""
    return conn.execute(
        "select n.id, n.kind, n.severity, n.title, n.created_at, n.read_at,"
        " coalesce(json_agg(json_build_object('destination', t.name, 'status', d.status, 'attempts', d.attempts,"
        " 'last_error', d.last_error)) filter (where d.id is not null), '[]') as deliveries"
        " from notification n left join notification_delivery d on d.notification_id = n.id"
        " left join notify_destination t on t.id = d.destination_id"
        " group by n.id order by n.created_at desc limit %s", (limit,)).fetchall()
