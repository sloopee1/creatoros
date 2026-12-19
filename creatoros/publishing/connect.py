"""Publishing connections: a separate grant from the read connection, with exactly two scopes.

youtube.upload (videos.insert, thumbnails.set) and youtube.force-ssl (captions, playlist items); nothing broader.
The read connection must exist first, so the channel's YouTube identity is already known: the publishing sign-in
must return that same channel, whatever Brand Account Google's chooser offers first, or it is refused and the
token handed back to Google. A simulated grant is the same flow against the built-in simulator; it can only ever
be used with the simulator.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import urllib.parse

from .. import audit, notifications, policy, youtube
from ..youtube import AUTH_URL, TOKEN_URL, YouTubeError

PUBLISH_SCOPES = policy.PUBLISH_SCOPES


def begin(conn, app: youtube.OAuthApp, *, user: dict, channel_id, simulated=False) -> str:
    policy.enforce(conn, action="youtube.connect.publish", actor_kind="person", actor_ref=str(user["user_id"]),
                   context={"scopes": sorted(PUBLISH_SCOPES), "channel_id": str(channel_id), "simulated": simulated})
    old = conn.execute("select id from youtube_grant where channel_id = %s and access = 'publish' and simulated = %s and status"
                       " in ('pending', 'reauth_needed', 'error')", (channel_id, simulated)).fetchone()
    if old:
        conn.execute("update youtube_grant set status = 'revoked', revoked_at = now(), revoke_reason = 'replaced' where id = %s",
                     (old["id"],))
    gid = conn.execute("insert into youtube_grant (workspace_id, channel_id, access, scopes, simulated, author_kind, author_ref)"
                       " values (app_workspace(), %s, 'publish', %s, %s, 'person', %s) returning id",
                       (channel_id, sorted(PUBLISH_SCOPES), simulated, str(user["user_id"]))).fetchone()["id"]
    ws = conn.execute("select app_workspace() ws").fetchone()["ws"]
    verifier = secrets.token_urlsafe(48)
    body = base64.urlsafe_b64encode(json.dumps({"g": str(gid), "w": str(ws), "v": verifier, "p": 1,
                                                "e": int(time.time()) + 900}).encode()).decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"client_id": app.client_id, "redirect_uri": app.redirect_uri, "response_type": "code",
         "scope": " ".join(sorted(PUBLISH_SCOPES)), "access_type": "offline", "prompt": "select_account consent",
         "include_granted_scopes": "false", "state": f"{body}.{app._sign(body)}",
         "code_challenge": challenge, "code_challenge_method": "S256"}
    audit.append(conn, actor_kind="person", actor_ref=str(user["user_id"]), action="youtube.publish_connect.begin",
                 subject=str(channel_id), detail={"grant": str(gid), "scopes": sorted(PUBLISH_SCOPES), "simulated": simulated})
    return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"


def finish(conn, app: youtube.OAuthApp, *, state: dict, code: str) -> dict:
    """Returned, not raised, so the refusal record commits with the caller's transaction."""
    grant = conn.execute("select * from youtube_grant where id = %s and status = 'pending' and access = 'publish'",
                         (state["g"],)).fetchone()
    if grant is None:
        return {"error": "no pending publishing connection matches this sign-in"}
    r = app.http.post(TOKEN_URL, data={"grant_type": "authorization_code", "code": code, "code_verifier": state["v"],
                                       "redirect_uri": app.redirect_uri, "client_id": app.client_id,
                                       "client_secret": app.client_secret})
    if r.status_code != 200:
        youtube._fail(conn, grant, f"Google refused the code ({youtube._reason(r)})")
        return {"error": "Google refused the code"}
    tok = r.json()
    granted = set(tok.get("scope", "").split())
    if granted != set(PUBLISH_SCOPES) or "refresh_token" not in tok:
        youtube._revoke_remote(app, tok.get("refresh_token") or tok.get("access_token"))
        why = "missing offline access" if "refresh_token" not in tok else f"scopes {sorted(granted)} instead of the two publishing scopes"
        youtube._fail(conn, grant, f"refused and revoked at Google: {why}")
        return {"error": f"connection refused: {why}"}
    r2 = app.http.get(youtube.DATA_API + "channels", params={"part": "id", "mine": "true"},
                      headers={"Authorization": f"Bearer {tok['access_token']}"})
    from .gateway import record
    record(conn, method="channels.list", target="simulator" if grant["simulated"] else "youtube",
           outcome="ok" if r2.status_code == 200 else "error", status=r2.status_code, channel_id=grant["channel_id"],
           actor=("step", "youtube"))
    items = (r2.json().get("items") or []) if r2.status_code == 200 else []
    got = items[0]["id"] if len(items) == 1 else None
    want = conn.execute("select youtube_channel_id from channel where id = %s", (grant["channel_id"],)).fetchone()["youtube_channel_id"]
    if got is None or got != want:
        youtube._revoke_remote(app, tok["refresh_token"])
        youtube._fail(conn, grant, f"signed in to channel {got}, but this CreatorOS channel is {want}; revoked at Google")
        notifications.emit(conn, kind="security", severity="action", title="Publishing connection refused: wrong channel",
                           body=f"The sign-in reached {got}; this channel is {want}. Nothing was connected.",
                           channel_id=grant["channel_id"])
        return {"error": "that sign-in is for a different YouTube channel (check which Brand Account you picked)"}
    sealed, nonce = youtube.seal(grant["id"], grant["workspace_id"], {"refresh_token": tok["refresh_token"],
                                                                     "access_token": tok["access_token"]})
    conn.execute("update youtube_grant set status = 'active', youtube_channel_id = %s, token_ciphertext = %s, token_nonce = %s,"
                 " access_expires_at = now() + make_interval(secs => %s), last_ok_at = now(), last_authorized_at = now(),"
                 " last_error = null where id = %s", (got, sealed, nonce, int(tok.get("expires_in", 3600)), grant["id"]))
    audit.append(conn, actor_kind="step", actor_ref="youtube", action="youtube.publish_connect.finish",
                 subject=str(grant["channel_id"]), detail={"grant": str(grant["id"]), "youtube_channel_id": got,
                                                           "simulated": grant["simulated"]})
    notifications.emit(conn, kind="security", severity="action",
                       title="Publishing access connected" + (" (simulator)" if grant["simulated"] else ""),
                       body=f"Channel {got}. Real uploads still need the owner to unlock publishing and consent per video.",
                       channel_id=grant["channel_id"], dedupe_key=f"yt.pub:{grant['id']}")
    return {"grant_id": str(grant["id"]), "youtube_channel_id": got}


def status(conn, channel_id) -> dict:
    """What CreatorOS may do on this channel, for display."""
    rows = conn.execute("select access, simulated, status, youtube_channel_id, scopes, last_ok_at, last_error, access_expires_at"
                        " from youtube_grant where channel_id = %s and status <> 'revoked' order by created_at",
                        (channel_id,)).fetchall()
    ch = conn.execute("select name, youtube_channel_id from channel where id = %s", (channel_id,)).fetchone()
    return {"channel": ch["name"], "youtube_channel_id": ch["youtube_channel_id"],
            "grants": [{k: (str(v) if k in ("last_ok_at", "access_expires_at") and v else v) for k, v in dict(r).items()}
                       for r in rows],
            "publishing_locked": bool(conn.execute("select publishing_locked() as l").fetchone()["l"])}


__all__ = ["begin", "finish", "status", "YouTubeError"]
