"""YouTube connections for the owner's own channels (Phase 2).

One grant per channel and kind of access. Phase 2 creates read grants only, with exactly two
scopes: youtube.readonly (the Data API: the channel's videos and counters) and
yt-analytics.readonly (YouTube Analytics). No write, upload, management or monetary scope is ever
requested; the database refuses to store a read grant carrying one, and the policy engine refuses
any publishing connection.

Tokens are encrypted with AES-GCM before they reach the database. The key is the environment
variable CREATOROS_TOKEN_KEY (32 random bytes, base64) and never enters the database, a log or a
backup. The ciphertext is bound to its grant row, so a copied ciphertext does not decrypt elsewhere.

Every API call goes through GoogleAPI.get, which counts quota per Pacific-time day (YouTube's
reset), stops before the daily limit, and turns errors into a small set of named failures.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
from zoneinfo import ZoneInfo

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import audit, notifications, policy

PT = ZoneInfo("America/Los_Angeles")
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DATA_API = "https://www.googleapis.com/youtube/v3/"
ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2/"
REPORTING_API = "https://youtubereporting.googleapis.com/v1/"
READ_SCOPES = policy.READ_SCOPES
DATA_UNITS = {"channels": 1, "videos": 1, "playlistItems": 1}
DAILY_DATA_LIMIT = int(os.environ.get("CREATOROS_YT_DAILY_UNITS", "9000"))   # of 10,000: leave room for Studio tools
DAILY_ANALYTICS_CALLS = int(os.environ.get("CREATOROS_YT_DAILY_ANALYTICS_CALLS", "2000"))
REAUTH_DAYS = 30


class YouTubeError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, reason: str = ""):
        super().__init__(message)
        self.status, self.reason = status, reason


class NeedsReauth(YouTubeError):
    """The grant no longer works: the owner must connect the channel again."""


class QuotaExhausted(YouTubeError):
    pass


class Unavailable(YouTubeError):
    """YouTube refused this particular query (for example, a metric not offered for this report)."""


# -- token encryption ---------------------------------------------------------------

def _key() -> bytes:
    raw = os.environ.get("CREATOROS_TOKEN_KEY", "")
    try:
        key = base64.b64decode(raw, validate=True)
    except ValueError:
        key = b""
    if len(key) != 32:
        raise RuntimeError("CREATOROS_TOKEN_KEY must be 32 random bytes, base64-encoded")
    return key


def _aad(grant_id, workspace_id) -> bytes:
    return f"youtube_grant:{workspace_id}:{grant_id}".encode()


def seal(grant_id, workspace_id, tokens: dict) -> tuple[bytes, bytes]:
    nonce = secrets.token_bytes(12)
    return AESGCM(_key()).encrypt(nonce, json.dumps(tokens).encode(), _aad(grant_id, workspace_id)), nonce


def unseal(grant: dict) -> dict:
    return json.loads(AESGCM(_key()).decrypt(bytes(grant["token_nonce"]), bytes(grant["token_ciphertext"]),
                                             _aad(grant["id"], grant["workspace_id"])))


# -- quota --------------------------------------------------------------------------

def today_pt() -> dt.date:
    return dt.datetime.now(PT).date()


def _quota(conn, api: str) -> dict:
    return conn.execute(
        "insert into quota_use (workspace_id, day_pt, api, author_kind, author_ref) values (app_workspace(), %s, %s,"
        " 'step', 'youtube') on conflict (workspace_id, day_pt, api) do update set day_pt = excluded.day_pt"
        " returning units, calls, exhausted_at", (today_pt(), api)).fetchone()


def _charge(conn, api: str, units: int) -> None:
    conn.execute("update quota_use set units = units + %s, calls = calls + 1 where day_pt = %s and api = %s",
                 (units, today_pt(), api))


def _exhausted(conn, api: str) -> None:
    conn.execute("update quota_use set exhausted_at = now() where day_pt = %s and api = %s", (today_pt(), api))


# -- the HTTP client ------------------------------------------------------------------

class GoogleAPI:
    """GET-only access to the two read APIs, with quota accounting. Runs inside db.tenant()."""

    def __init__(self, conn, http: httpx.Client | None = None, retries: int = 3, pause: float = 1.0):
        self.conn, self.http, self.retries, self.pause = conn, http or httpx.Client(timeout=30), retries, pause

    def get(self, url: str, params: dict, *, token: str | None = None, api_key: str | None = None,
            raw: bool = False) -> dict:
        api = "analytics" if url.startswith(ANALYTICS_API) else "reporting" if url.startswith(REPORTING_API) else "data"
        endpoint = url.rstrip("/").rsplit("/", 1)[-1]
        units = DATA_UNITS.get(endpoint, 1) if api == "data" else 0
        q = _quota(self.conn, api)
        if q["exhausted_at"] is not None or (api == "data" and q["units"] + units > DAILY_DATA_LIMIT) or \
                (api == "analytics" and q["calls"] >= DAILY_ANALYTICS_CALLS):
            raise QuotaExhausted(f"daily {api} quota used up (resets at midnight Pacific time)", 403, "quotaExceeded")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if api_key:
            params = {**params, "key": api_key}
        last = None
        for attempt in range(self.retries):
            try:
                # An empty dict would wipe the address's own query (httpx 0.28 and later): YouTube's report files need "?alt=media".
                r = self.http.get(url, params=params or None, headers=headers)
            except httpx.HTTPError as e:
                last = YouTubeError(f"network: {type(e).__name__}", None, "network")
                time.sleep(self.pause * (2 ** attempt))
                continue
            _charge(self.conn, api, units)
            if api == "data":                       # one ledger for every Data API request (Phase 6)
                from .publishing.gateway import record
                record(self.conn, method=f"{endpoint}.list", target="youtube", status=r.status_code,
                       outcome="ok" if r.status_code == 200 else "quota_error" if r.status_code == 403 and "quota"
                       in r.text.lower() else "error", actor=("step", "youtube.read"))
            if r.status_code == 200:
                return r.json() if not raw else {"text": r.text, "status": r.status_code, "type": r.headers.get("content-type", "not stated")}
            reason = _reason(r)
            if r.status_code == 401:
                raise NeedsReauth("Google refused the access token", 401, reason)
            if r.status_code == 403 and reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"):
                if reason != "rateLimitExceeded":
                    _exhausted(self.conn, api)
                    raise QuotaExhausted("YouTube says the daily quota is used up", 403, reason)
            elif r.status_code in (400, 403, 404):
                raise Unavailable(f"YouTube refused the query: {reason}", r.status_code, reason)
            last = YouTubeError(f"YouTube answered {r.status_code} ({reason})", r.status_code, reason)
            time.sleep(self.pause * (2 ** attempt))
        raise last


    def reporting_job(self, method: str, *, token: str, job_id: str | None = None, body: dict | None = None) -> dict:
        """The only calls CreatorOS makes to Google that are not GETs: creating or deleting the
        reach reporting job on a channel. Nothing else can be sent this way."""
        _quota(self.conn, "reporting")
        if method == "POST" and job_id is None and isinstance(body, dict) and set(body) == {"reportTypeId", "name"} \
                and body["reportTypeId"] == "channel_reach_basic_a1":
            r = self.http.post(REPORTING_API + "jobs", json=body, headers={"Authorization": f"Bearer {token}"})
        elif method == "DELETE" and job_id and "/" not in job_id:
            r = self.http.delete(REPORTING_API + "jobs/" + job_id, headers={"Authorization": f"Bearer {token}"})
        else:
            raise ValueError("only creating or deleting the reach reporting job is allowed")
        _charge(self.conn, "reporting", 0)
        if r.status_code == 401:
            raise NeedsReauth("Google refused the access token", 401, _reason(r))
        if r.status_code not in (200, 204):
            raise Unavailable(f"YouTube refused: {_reason(r)}", r.status_code, _reason(r))
        return r.json() if r.content else {}


def _reason(r: httpx.Response) -> str:
    try:
        e = r.json().get("error", {})
        if isinstance(e, str):          # the OAuth server's shape: {"error": "invalid_grant", ...}
            return e
        errs = e.get("errors") or []
        code = (errs[0].get("reason") if errs else None) or e.get("status") or ""
        msg = str(e.get("message", ""))[:200]
        return f"{code}: {msg}" if code and msg and code not in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded") \
            else (code or msg[:80])
    except ValueError:
        return r.text[:80]


# -- connecting a channel (OAuth 2.0, authorization code with PKCE) -----------------------

class OAuthApp:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str, state_secret: bytes,
                 http: httpx.Client | None = None):
        self.client_id, self.client_secret, self.redirect_uri = client_id, client_secret, redirect_uri
        self.state_secret, self.http = state_secret, http or httpx.Client(timeout=30)

    @classmethod
    def from_env(cls, http=None):
        return cls(os.environ["CREATOROS_GOOGLE_CLIENT_ID"], os.environ["CREATOROS_GOOGLE_CLIENT_SECRET"],
                   os.environ["CREATOROS_GOOGLE_REDIRECT_URI"], os.environ["CREATOROS_SESSION_SECRET"].encode(), http)

    def _sign(self, body: str) -> str:
        return hmac.new(self.state_secret, body.encode(), "sha256").hexdigest()


def begin_connect(conn, app: OAuthApp, *, user: dict, channel_id) -> str:
    """Start connecting one channel read-only. Returns the Google consent URL. Runs inside db.tenant()."""
    policy.enforce(conn, action="youtube.connect.read", actor_kind="person", actor_ref=str(user["user_id"]),
                   context={"scopes": sorted(READ_SCOPES), "role": user["role"], "channel_id": str(channel_id)})
    old = conn.execute("select id from youtube_grant where channel_id = %s and access = 'read' and status in"
                       " ('pending', 'reauth_needed', 'error')", (channel_id,)).fetchone()
    if old:
        conn.execute("update youtube_grant set status = 'revoked', revoked_at = now(), revoke_reason = 'replaced'"
                     " where id = %s", (old["id"],))
    gid = conn.execute(
        "insert into youtube_grant (workspace_id, channel_id, access, scopes, author_kind, author_ref) values"
        " (app_workspace(), %s, 'read', %s, 'person', %s) returning id",
        (channel_id, sorted(READ_SCOPES), str(user["user_id"]))).fetchone()["id"]
    ws = conn.execute("select app_workspace() ws").fetchone()["ws"]
    verifier = secrets.token_urlsafe(48)
    body = base64.urlsafe_b64encode(json.dumps({"g": str(gid), "w": str(ws), "v": verifier,
                                                "e": int(time.time()) + 900}).encode()).decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"client_id": app.client_id, "redirect_uri": app.redirect_uri, "response_type": "code",
         "scope": " ".join(sorted(READ_SCOPES)), "access_type": "offline", "prompt": "select_account consent",
         "include_granted_scopes": "false", "state": f"{body}.{app._sign(body)}",
         "code_challenge": challenge, "code_challenge_method": "S256"}
    audit.append(conn, actor_kind="person", actor_ref=str(user["user_id"]), action="youtube.connect.begin",
                 subject=str(channel_id), detail={"grant": str(gid), "scopes": sorted(READ_SCOPES)})
    return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"


def read_state(app: OAuthApp, state: str) -> dict:
    body, _, sig = (state or "").rpartition(".")
    if not body or not hmac.compare_digest(app._sign(body), sig):
        raise YouTubeError("connection state missing or altered")
    st = json.loads(base64.urlsafe_b64decode(body))
    if st["e"] < time.time():
        raise YouTubeError("the connection took too long; start again")
    return st


def finish_connect(conn, app: OAuthApp, *, state: dict, code: str, api: GoogleAPI) -> dict:
    """Exchange the code, check what was granted and which channel it is, then store it sealed.
    Runs inside db.tenant() for the workspace named in the state. A refusal is returned, not raised,
    so the record of the refusal is kept when the caller's transaction commits."""
    try:
        return _finish(conn, app, state=state, code=code, api=api)
    except YouTubeError as e:
        return {"error": str(e)}


def _finish(conn, app: OAuthApp, *, state: dict, code: str, api: GoogleAPI) -> dict:
    grant = conn.execute("select * from youtube_grant where id = %s and status = 'pending'", (state["g"],)).fetchone()
    if grant is None:
        raise YouTubeError("no pending connection matches this sign-in")
    r = app.http.post(TOKEN_URL, data={"grant_type": "authorization_code", "code": code, "code_verifier": state["v"],
                                       "redirect_uri": app.redirect_uri, "client_id": app.client_id,
                                       "client_secret": app.client_secret})
    if r.status_code != 200:
        _fail(conn, grant, f"Google refused the code ({_reason(r)})")
        raise YouTubeError("Google refused the code", r.status_code, _reason(r))
    tok = r.json()
    granted = set(tok.get("scope", "").split())
    if granted != set(READ_SCOPES) or "refresh_token" not in tok:
        _revoke_remote(app, tok.get("refresh_token") or tok.get("access_token"))
        why = "missing offline access" if "refresh_token" not in tok else f"scopes {sorted(granted)} instead of read-only"
        _fail(conn, grant, f"refused and revoked at Google: {why}")
        raise YouTubeError(f"connection refused: {why}")
    mine = api.get(DATA_API + "channels", {"part": "id,snippet", "mine": "true"}, token=tok["access_token"])
    items = mine.get("items") or []
    expected = conn.execute("select youtube_channel_id from channel where id = %s", (grant["channel_id"],)).fetchone()
    got = items[0]["id"] if len(items) == 1 else None
    if got is None or (expected["youtube_channel_id"] and expected["youtube_channel_id"] != got):
        _revoke_remote(app, tok["refresh_token"])
        _fail(conn, grant, f"signed in to the wrong channel ({got}); revoked at Google")
        raise YouTubeError("that Google sign-in has no YouTube channel" if not items else
                           "that Google sign-in is for a different YouTube channel than this CreatorOS channel")
    if expected["youtube_channel_id"] is None:
        # No channel id on record yet (a Brand Account, or the first connection): the chosen channel must own
        # the videos CreatorOS already knows for this channel, so picking the wrong channel at Google's
        # channel chooser cannot link the wrong channel.
        known = [r["yt_video_id"] for r in conn.execute(
            "select yt_video_id from publication where channel_id = %s and yt_video_id is not null limit 50",
            (grant["channel_id"],))]
        if known:
            owners = {v.get("snippet", {}).get("channelId") for v in api.get(
                DATA_API + "videos", {"part": "snippet", "id": ",".join(known)}, token=tok["access_token"]).get("items", [])}
            owners.discard(None)
            if not owners:   # none of them visible any more (deleted): nothing to check against; noted
                audit.append(conn, actor_kind="step", actor_ref="youtube", action="youtube.connect.unverified_channel",
                             subject=str(grant["channel_id"]), detail={"known_videos": len(known), "chosen": got})
            elif got not in owners:
                _revoke_remote(app, tok["refresh_token"])
                _fail(conn, grant, f"the chosen channel ({got}) does not own this channel's known videos; revoked at Google")
                raise YouTubeError("that is not this channel: the YouTube channel you picked does not own its videos. "
                                   "Connect again and pick the right channel")
        taken = conn.execute("select 1 from channel where youtube_channel_id = %s and id <> %s",
                             (got, grant["channel_id"])).fetchone()
        if taken:
            _revoke_remote(app, tok["refresh_token"])
            _fail(conn, grant, "that YouTube channel is already linked to another CreatorOS channel")
            raise YouTubeError("that YouTube channel is already linked to another CreatorOS channel")
        conn.execute("update channel set youtube_channel_id = %s where id = %s", (got, grant["channel_id"]))
    sealed, nonce = seal(grant["id"], grant["workspace_id"], {"refresh_token": tok["refresh_token"],
                                                             "access_token": tok["access_token"]})
    conn.execute("update youtube_grant set status = 'active', youtube_channel_id = %s, token_ciphertext = %s,"
                 " token_nonce = %s, access_expires_at = now() + make_interval(secs => %s), last_ok_at = now(),"
                 " last_authorized_at = now(), last_error = null where id = %s",
                 (got, sealed, nonce, int(tok.get("expires_in", 3600)), grant["id"]))
    audit.append(conn, actor_kind="step", actor_ref="youtube", action="youtube.connect.finish",
                 subject=str(grant["channel_id"]), detail={"grant": str(grant["id"]), "youtube_channel_id": got,
                                                           "scopes": sorted(granted)})
    notifications.emit(conn, kind="security", severity="action", title="A YouTube channel was connected (read-only)",
                       body=f"{items[0]['snippet'].get('title', got)}: analytics and video data, no write access.",
                       dedupe_key=f"yt.connect:{grant['id']}")
    return {"grant_id": str(grant["id"]), "youtube_channel_id": got}


def _fail(conn, grant, why: str) -> None:
    conn.execute("update youtube_grant set status = 'error', last_error = %s where id = %s", (why, grant["id"]))
    audit.append(conn, actor_kind="step", actor_ref="youtube", action="youtube.connect.refused",
                 subject=str(grant["channel_id"]), detail={"grant": str(grant["id"]), "why": why})


def _revoke_remote(app: OAuthApp, token: str | None) -> bool:
    if not token:
        return False
    try:
        return app.http.post(REVOKE_URL, data={"token": token}).status_code == 200
    except httpx.HTTPError:
        return False


def access_token(conn, app: OAuthApp, grant: dict) -> str:
    """A working access token for the grant, refreshed if it is about to expire."""
    if grant["status"] != "active":
        raise NeedsReauth(f"channel connection is {grant['status']}")
    tokens = unseal(grant)
    fresh = conn.execute("select access_expires_at > now() + interval '60 seconds' as ok from youtube_grant"
                         " where id = %s", (grant["id"],)).fetchone()["ok"]
    if fresh:
        return tokens["access_token"]
    r = app.http.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                                       "client_id": app.client_id, "client_secret": app.client_secret})
    if r.status_code != 200:
        reason = _reason(r)
        if reason in ("invalid_grant", "unauthorized_client", "UNAUTHENTICATED") or r.status_code in (400, 401):
            conn.execute("update youtube_grant set status = 'reauth_needed', last_error = %s where id = %s",
                         (f"refresh refused: {reason}", grant["id"]))
            audit.append(conn, actor_kind="step", actor_ref="youtube", action="youtube.grant.lost",
                         subject=str(grant["channel_id"]), detail={"grant": str(grant["id"]), "reason": reason})
            notifications.emit(conn, kind="security", severity="action",
                               title="A YouTube channel must be connected again",
                               body=f"Google no longer accepts CreatorOS's access ({reason}). Measurement has paused.",
                               dedupe_key=f"yt.reauth:{grant['id']}")
            raise NeedsReauth(f"refresh refused: {reason}", r.status_code, reason)
        raise YouTubeError(f"token refresh failed ({r.status_code})", r.status_code, reason)
    tok = r.json()
    tokens["access_token"] = tok["access_token"]
    sealed, nonce = seal(grant["id"], grant["workspace_id"], tokens)
    conn.execute("update youtube_grant set token_ciphertext = %s, token_nonce = %s,"
                 " access_expires_at = now() + make_interval(secs => %s) where id = %s",
                 (sealed, nonce, int(tok.get("expires_in", 3600)), grant["id"]))
    grant["token_ciphertext"], grant["token_nonce"] = sealed, nonce
    return tok["access_token"]


def revoke(conn, app: OAuthApp, grant_id, *, actor: str, reason: str = "disconnected by the owner") -> dict:
    """Disconnect: revoke at Google at once, wipe the sealed tokens, and queue the channel's authorized
    data for deletion (the retention job deletes it; policy deadline 7 days)."""
    grant = conn.execute("select * from youtube_grant where id = %s", (grant_id,)).fetchone()
    if grant is None:
        raise YouTubeError("no such connection")
    remote = False
    if grant["token_ciphertext"] is not None:
        try:
            remote = _revoke_remote(app, unseal(grant)["refresh_token"])
        except Exception:  # an undecryptable token cannot be used by anyone either
            remote = False
    conn.execute("update youtube_grant set status = 'revoked', revoked_at = now(), revoke_reason = %s,"
                 " token_ciphertext = null, token_nonce = null, access_expires_at = null where id = %s",
                 (reason, grant_id))
    audit.append(conn, actor_kind="person", actor_ref=actor, action="youtube.grant.revoke",
                 subject=str(grant["channel_id"]), detail={"grant": str(grant_id), "revoked_at_google": remote,
                                                           "reason": reason})
    return {"revoked_at_google": remote}


def health(conn, app: OAuthApp, api: GoogleAPI, grant: dict) -> dict:
    """Confirm the grant still works and still belongs to the same channel (one quota unit)."""
    try:
        token = access_token(conn, app, grant)
        mine = api.get(DATA_API + "channels", {"part": "id", "mine": "true"}, token=token)
        got = (mine.get("items") or [{}])[0].get("id")
        if got != grant["youtube_channel_id"]:
            raise NeedsReauth(f"the grant now reaches channel {got}, not {grant['youtube_channel_id']}")
    except NeedsReauth as e:
        conn.execute("update youtube_grant set status = 'reauth_needed', last_error = %s where id = %s",
                     (str(e), grant["id"]))
        return {"ok": False, "error": str(e)}
    except YouTubeError as e:
        conn.execute("update youtube_grant set last_error = %s where id = %s", (str(e), grant["id"]))
        return {"ok": False, "error": str(e)}
    conn.execute("update youtube_grant set last_ok_at = now(), last_authorized_at = now(), last_error = null"
                 " where id = %s", (grant["id"],))
    return {"ok": True}


def live_read_grant(conn, channel_id) -> dict | None:
    return conn.execute("select * from youtube_grant where channel_id = %s and access = 'read' and status = 'active'",
                        (channel_id,)).fetchone()

