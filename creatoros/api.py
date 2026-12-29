"""HTTP interface of the control plane: the worker protocol, sign-in and the read-only API.

Workers sit outside the trust boundary. They hold a token and nothing else: no database
address, no provider keys, no channel permissions. Every request names the workspace inside
its token, and the broker checks the token's secret inside that workspace.
"""
from __future__ import annotations

import os

import logging
import uuid

import httpx
import psycopg

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import reach, analytics, audit, auth, board, policy, broker, competitors, db, launch, ledger, storage, uploads as uploads_mod, youtube
from .identity import ROLE_RANK

log = logging.getLogger("creatoros.api")


class Probe(BaseModel):
    capabilities: dict = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list, max_length=32)


class LeaseAsk(BaseModel):
    lease_seconds: float = Field(default=30, gt=0, le=3600)


class Beat(BaseModel):
    task_id: str
    lease_token: str
    lease_seconds: float = Field(default=30, gt=0, le=3600)


class Done(BaseModel):
    task_id: str
    lease_token: str
    result: dict = Field(default_factory=dict)
    output_hash: str = Field(min_length=1, max_length=128)


class UploadStart(BaseModel):
    channel_id: str
    filename: str = Field(min_length=1, max_length=255)
    size: int
    sha256: str
    rights_statement: str = Field(max_length=500)


class UploadFinish(BaseModel):
    rights_statement: str = Field(max_length=500)


class ManualPublication(BaseModel):
    channel_id: str
    title: str = Field(min_length=1, max_length=200)
    yt_video_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{11}$")
    published_at: str | None = None          # ISO 8601 with a time zone
    description: str | None = Field(default=None, max_length=5000)
    thumbnail_ref: str | None = Field(default=None, max_length=500)
    production: dict = Field(default_factory=dict)


class PersonEstimate(BaseModel):
    metric: str = Field(pattern=r"^[A-Za-z]{3,40}$")
    horizon_hours: int = Field(gt=0, le=24 * 90)
    value: float | None
    low: float | None = None
    high: float | None = None
    range_basis: str | None = Field(default=None, max_length=300)
    note: str = Field(default="", max_length=1000)
    supersedes: str | None = None
    correction_reason: str | None = Field(default=None, max_length=500)


class ReadConsent(BaseModel):
    security_checklist_done: bool
    grant: bool = True


class TrackCompetitor(BaseModel):
    yt_channel_id: str = Field(pattern=r"^UC[A-Za-z0-9_-]{22}$")
    label: str = Field(min_length=1, max_length=100)


class Observation(BaseModel):
    aspect: str
    body: str = Field(min_length=3, max_length=4000)
    yt_video_id: str | None = None


class Failed(BaseModel):
    task_id: str
    lease_token: str
    error: str


def provider_from_env() -> auth.Provider | None:
    if not (os.environ.get("CREATOROS_OIDC_ISSUER") and os.environ.get("CREATOROS_OIDC_CLIENT_ID")):
        return None   # sign-in answers "not configured" until the provider's client exists
    return auth.Provider(os.environ["CREATOROS_OIDC_ISSUER"], os.environ["CREATOROS_OIDC_CLIENT_ID"],
                         os.environ["CREATOROS_OIDC_CLIENT_SECRET"], os.environ["CREATOROS_OIDC_REDIRECT_URI"],
                         internal_url=os.environ.get("CREATOROS_OIDC_INTERNAL_URL") or None,
                         trust_email=os.environ.get("CREATOROS_OIDC_TRUST_EMAIL") == "1")


def create_app(dsn: str | None = None, store=None, provider: auth.Provider | None = None,
               session_secret: bytes | None = None, cookie_secure: bool | None = None,
               google: "youtube.OAuthApp | None" = None, google_http=None) -> FastAPI:
    dsn = dsn or os.environ["CREATOROS_DSN"]
    provider = provider or provider_from_env()
    if session_secret is None and os.environ.get("CREATOROS_SESSION_SECRET"):
        session_secret = os.environ["CREATOROS_SESSION_SECRET"].encode()
    if cookie_secure is None:
        cookie_secure = os.environ.get("CREATOROS_COOKIE_SECURE", "1") != "0"
    if store is None and os.environ.get("CREATOROS_FILES_DIR"):
        store = storage.LocalStore(os.environ["CREATOROS_FILES_DIR"], os.environ["CREATOROS_FILES_SECRET"].encode())
    app = FastAPI(title="CreatorOS control plane", docs_url=None, redoc_url=None, openapi_url=None)

    from fastapi.exception_handlers import http_exception_handler
    from starlette.exceptions import HTTPException as StarletteHTTPException

    @app.exception_handler(StarletteHTTPException)
    async def _signin_redirect(request: Request, exc: StarletteHTTPException):
        # A person opening a page in the browser without a session is sent to sign in, not shown raw JSON.
        # API calls, workers and scripts still get the plain 401.
        if (exc.status_code == 401 and request.method == "GET" and not request.url.path.startswith(("/api/", "/auth/"))
                and "text/html" in request.headers.get("accept", "")):
            return RedirectResponse("/auth/login", status_code=303)
        return await http_exception_handler(request, exc)

    # Every dependency below holds a database transaction. They are used with scope="function", so
    # the transaction commits before the response leaves: a client is never told "done" for work
    # that is not yet durable. (By default FastAPI would finish them after sending the response.)
    def session(authorization: str = Header(default="")):
        """Open a connection inside the token's workspace and identify the worker."""
        scheme, _, token = authorization.partition(" ")
        parts = broker.split_token(token) if scheme.lower() == "bearer" else None
        if parts is None:
            raise HTTPException(401, "worker token required")
        workspace_id, secret = parts
        with db.connect(dsn) as conn:
            with db.tenant(conn, workspace_id):
                worker = broker.worker_for_secret(conn, secret)
                if worker is None:
                    raise HTTPException(401, "unknown or revoked worker token")
                yield conn, worker

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/worker/v1/hello")
    def hello(body: Probe, s=Depends(session, scope="function")):
        conn, worker = s
        broker.record_probe(conn, worker["id"], body.capabilities, body.tags)
        return {"worker_id": str(worker["id"]), "name": worker["name"]}

    @app.post("/worker/v1/lease")
    def lease(body: LeaseAsk, s=Depends(session, scope="function")):
        conn, worker = s
        task = broker.lease(conn, worker_id=worker["id"], lease_seconds=body.lease_seconds)
        if task is None:
            return {"task": None}
        return {"task": {"id": str(task["id"]), "kind": task["kind"], "payload": task["payload"],
                         "lease_token": str(task["lease_token"]), "attempt": task["attempts"],
                         "idempotency_key": task["idempotency_key"]}}

    @app.post("/worker/v1/heartbeat")
    def heartbeat(body: Beat, s=Depends(session, scope="function")):
        conn, _ = s
        return {"alive": broker.heartbeat(conn, task_id=body.task_id, lease_token=body.lease_token,
                                          lease_seconds=body.lease_seconds)}

    @app.post("/worker/v1/complete")
    def complete(body: Done, s=Depends(session, scope="function")):
        conn, _ = s
        return {"outcome": broker.complete(conn, task_id=body.task_id, lease_token=body.lease_token,
                                           result=body.result, output_hash=body.output_hash)}

    @app.post("/worker/v1/fail")
    def fail(body: Failed, s=Depends(session, scope="function")):
        conn, _ = s
        return {"outcome": broker.fail(conn, task_id=body.task_id, lease_token=body.lease_token, error=body.error)}

    # Signed, expiring links for the local file store. Only served when the local store is in use;
    # with S3-compatible storage the links point at the storage service itself.
    if isinstance(store, storage.LocalStore):
        def _checked(method, workspace_id, sha, e, n, s):
            try:
                ok = store.check_link(method, workspace_id, sha, int(e), int(n), s)
            except (ValueError, storage.StorageError):
                ok = False
            if not ok:
                raise HTTPException(403, "link invalid or expired")

        @app.get("/files/v1/{workspace_id}/{sha}")
        def download(workspace_id: str, sha: str, e: str, n: str, s: str):
            _checked("GET", workspace_id, sha, e, n, s)
            if not store.exists(workspace_id, sha):
                raise HTTPException(404, "no such file")
            f = store.open(workspace_id, sha)
            return StreamingResponse(iter(lambda: f.read(storage.CHUNK), b""), media_type="application/octet-stream")

        @app.put("/files/v1/{workspace_id}/{sha}")
        async def upload(workspace_id: str, sha: str, e: str, n: str, s: str, request: Request):
            _checked("PUT", workspace_id, sha, e, n, s)
            body = await request.body()
            import io
            try:
                store.receive(workspace_id, sha, int(n), io.BytesIO(body))
            except storage.StorageError as err:
                raise HTTPException(400, str(err))
            return {"stored": sha}

    # -- sign-in -----------------------------------------------------------------------
    # Only offered when a provider and a session secret are configured. Without them the
    # control plane serves workers only and every person-facing route is refused.

    def _need_signin():
        if provider is None or not session_secret or len(session_secret) < 32:
            raise HTTPException(503, "sign-in is not configured")

    def _cookie(resp, name, value, max_age, path="/"):
        resp.set_cookie(name, value, max_age=max_age, path=path, httponly=True, secure=cookie_secure, samesite="lax")

    @app.get("/auth/login")
    def login(workspace: str | None = None):
        _need_signin()
        packed, st = auth.pack_login(session_secret, workspace)
        resp = RedirectResponse(provider.authorize_url(st["state"], st["nonce"], st["verifier"]), status_code=303)
        _cookie(resp, "cos_login", packed, auth.LOGIN_SECONDS, path="/auth")
        return resp

    @app.get("/auth/callback")
    def callback(state: str = "", code: str = "", error: str = "", cos_login: str = Cookie(default="")):
        _need_signin()
        try:
            if error or not code:
                raise auth.SignInError(f"the provider did not sign you in ({error or 'no code'})")
            st = auth.unpack_login(session_secret, cos_login, state)
            claims = provider.exchange(code, st["verifier"], st["nonce"])
            if provider.trust_email and claims.get("email"):
                claims = {**claims, "email_verified": True}
            with db.connect(dsn) as conn:
                pick = auth.choose_workspace(conn, claims, st["ws"])
                with db.tenant(conn, pick["workspace_id"]):
                    token = auth.start_session(conn, user_id=pick["user_id"], claims=claims, link=not pick["linked"])
        except auth.SignInError as e:
            log.warning("sign-in refused: %s", e)
            resp = JSONResponse({"detail": str(e)}, status_code=401)
            resp.delete_cookie("cos_login", path="/auth")
            return resp
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie("cos_login", path="/auth")
        _cookie(resp, "cos_session", token, auth.SESSION_HOURS * 3600)
        return resp

    def person(cos_session: str = Cookie(default="")):
        """Open a connection inside the session's workspace and identify the person."""
        parts = auth.split_token(cos_session)
        if parts is None:
            raise HTTPException(401, "sign in first")
        workspace_id, secret = parts
        with db.connect(dsn) as conn:
            with db.tenant(conn, workspace_id):
                me = auth.session_user(conn, secret)
            if me is None:  # outside the transaction, so an expiry recorded above is kept
                raise HTTPException(401, "session ended; sign in again")
            with db.tenant(conn, workspace_id):
                yield conn, {**me, "workspace_id": workspace_id, "secret": secret}

    def same_site_post(x_requested_with: str = Header(default="")):
        # A custom header cannot be sent cross-site without the browser asking first.
        if x_requested_with != "CreatorOS":
            raise HTTPException(403, "missing request header")

    @app.post("/auth/logout", dependencies=[Depends(same_site_post)])
    def logout(everywhere: bool = False, p=Depends(person, scope="function")):
        conn, me = p
        auth.end_session(conn, me["secret"], everywhere=everywhere)
        resp = JSONResponse({"signed_out": True})
        resp.delete_cookie("cos_session", path="/")
        return resp

    @app.get("/api/v1/me")
    def whoami(p=Depends(person, scope="function")):
        conn, me = p
        u = conn.execute("select email, display_name from user_account where id = %s", (me["user_id"],)).fetchone()
        return {"workspace_id": str(me["workspace_id"]), "user_id": str(me["user_id"]), "role": me["role"], **u}

    @app.get("/api/v1/channels")
    def my_channels(p=Depends(person, scope="function")):
        conn, me = p
        return {"channels": [{**c, "id": str(c["id"])} for c in auth.channels_for(conn, me["user_id"])]}

    def _channel(conn, me, channel_id):
        if not auth.may_reach_channel(conn, me["user_id"], channel_id):
            raise HTTPException(404, "no such channel")  # the same answer whether it exists elsewhere or not

    @app.get("/api/v1/channels/{channel_id}")
    def one_channel(channel_id: str, p=Depends(person, scope="function")):
        conn, me = p
        _channel(conn, me, channel_id)
        c = conn.execute("select id, name, youtube_channel_id, status from channel where id = %s", (channel_id,)).fetchone()
        return {**c, "id": str(c["id"])}

    @app.get("/api/v1/channels/{channel_id}/videos")
    def channel_videos(channel_id: str, p=Depends(person, scope="function")):
        conn, me = p
        _channel(conn, me, channel_id)
        rows = conn.execute("select id, title, status, youtube_video_id, source, source_key, fetched_at from video"
                            " where channel_id = %s order by title", (channel_id,)).fetchall()
        return {"videos": [{**r, "id": str(r["id"]), "fetched_at": r["fetched_at"].isoformat()} for r in rows]}

    # -- footage uploads from the PC tool (tool token with the "upload" scope) -----------
    staging = os.environ.get("CREATOROS_UPLOAD_STAGING")
    up = uploads_mod.Uploads(store, staging, int(os.environ.get("CREATOROS_UPLOAD_PART_SIZE", uploads_mod.PART_SIZE))) \
        if store is not None and staging else None

    def uploader(authorization: str = Header(default="")):
        if up is None:
            raise HTTPException(503, "uploads are not configured")
        scheme, _, token = authorization.partition(" ")
        parts = auth.split_token(token) if scheme.lower() == "bearer" else None
        if parts is None:
            raise HTTPException(401, "tool token required")
        with db.connect(dsn) as conn:
            with db.tenant(conn, parts[0]):
                who = auth.token_user(conn, parts[1], "upload")
                if who is None:
                    raise HTTPException(401, "unknown, expired or revoked token, or no upload scope")
                yield conn, who

    def _up(fn):
        try:
            return fn()
        except uploads_mod.UploadError as e:
            raise HTTPException(e.status, str(e))

    @app.post("/upload/v1/start")
    def up_start(body: UploadStart, u=Depends(uploader, scope="function")):
        conn, who = u
        return _up(lambda: up.start(conn, user=who, channel_id=body.channel_id, filename=body.filename, size=body.size,
                                    sha256=body.sha256, rights_statement=body.rights_statement))

    @app.get("/upload/v1/{sid}")
    def up_state(sid: str, u=Depends(uploader, scope="function")):
        conn, _ = u
        return _up(lambda: up.state(conn, sid))

    @app.put("/upload/v1/{sid}/parts/{n}")
    async def up_part(sid: str, n: int, request: Request, x_part_sha256: str = Header(default=""), u=Depends(uploader, scope="function")):
        conn, _ = u
        data = await request.body()
        _up(lambda: up.put_part(conn, sid, n, data, x_part_sha256))
        return {"received": n}

    @app.post("/upload/v1/{sid}/complete")
    def up_complete(sid: str, body: UploadFinish, u=Depends(uploader, scope="function")):
        conn, who = u
        out = _up(lambda: up.complete(conn, sid, user=who, rights_statement=body.rights_statement))
        if "error" in out:
            return JSONResponse({"detail": out["error"]}, status_code=out["status"])
        return out

    # -- Phase 2: YouTube read connections and measurement ------------------------------
    if google is None and os.environ.get("CREATOROS_GOOGLE_CLIENT_ID") and os.environ.get("CREATOROS_GOOGLE_CLIENT_SECRET"):
        google = youtube.OAuthApp.from_env(google_http)

    def _need(me, role):
        if ROLE_RANK.get(me["role"], 0) < ROLE_RANK[role]:
            raise HTTPException(403, f"needs the {role} role")

    def _gapi(conn):
        return youtube.GoogleAPI(conn, google_http)

    def _publication(conn, me, pid):
        try:
            row = conn.execute("select * from publication where id = %s", (str(uuid.UUID(pid)),)).fetchone()
        except ValueError:
            row = None
        if row is None or not auth.may_reach_channel(conn, me["user_id"], row["channel_id"]):
            raise HTTPException(404, "no such publication")
        return row

    @app.post("/api/v1/channels/{channel_id}/youtube/connect", dependencies=[Depends(same_site_post)])
    def yt_connect(channel_id: str, p=Depends(person, scope="function")):
        conn, me = p
        _channel(conn, me, channel_id)
        if google is None:
            raise HTTPException(503, "Google sign-in is not configured (see phase2/YOUTUBE_SETUP.md)")
        try:
            return {"consent_url": youtube.begin_connect(conn, google, user=me, channel_id=channel_id)}
        except policy.PolicyDenied as e:
            # Answer without raising, so the stored refusal is committed with this request.
            return JSONResponse({"detail": str(e), "outcome": e.decision.outcome}, status_code=403)

    @app.post("/api/v1/consents/youtube-read", dependencies=[Depends(same_site_post)])
    def youtube_read_consent(body: ReadConsent, p=Depends(person, scope="function")):
        """The owner's consent to read-only channel connections (or its withdrawal). A Phase 0 condition:
        given only once the account security checklist is done."""
        conn, me = p
        _need(me, "owner")
        if body.grant and not body.security_checklist_done:
            raise HTTPException(400, "finish the account security checklist first (phase0/test-h-security/CHECKLIST.md)")
        kind = "grant" if body.grant else "revoke"
        conn.execute("insert into consent_record (workspace_id, kind, action_class, user_id, author_kind, author_ref)"
                     " values (app_workspace(), %s, 'youtube.connect.read', %s, 'person', %s)",
                     (kind, me["user_id"], str(me["user_id"])))
        audit.append(conn, actor_kind="person", actor_ref=str(me["user_id"]), action=f"consent.{kind}",
                     subject="youtube.connect.read", detail={"security_checklist_done": body.security_checklist_done})
        return {"consent": kind}

    @app.get("/youtube/callback")
    def yt_callback(request: Request, state: str = "", code: str = "", error: str = "", p=Depends(person, scope="function")):
        """Google sends the owner back here. A browser gets a page in plain words; a script gets the same outcome as data."""
        conn, me = p
        status, out, st = _finish_connection(conn, me, state, code, error)
        if "text/html" not in request.headers.get("accept", ""):
            return JSONResponse(out, status_code=status)
        from . import connect_page
        from .publishing import controls
        from .ui.web import render
        ch = conn.execute("select c.id, c.name from youtube_grant g join channel c on c.id = g.channel_id where g.id = %s", (st["g"],)).fetchone() if st else None
        body = connect_page.body(ch, out.get("detail"), owner=me["role"] == "owner", publish=bool(st and st.get("p")), locked=controls.locked(conn))
        page = render(conn, str(me["user_id"]), title="YouTube connection", body=body, active="measure", crumbs=[("YouTube connection", None)])
        page.status_code = status
        return page

    def _finish_connection(conn, me, state, code, error):
        """(status, outcome, the checked state or None). Refusals are returned, so their record commits with this request."""
        if google is None:
            return 503, {"detail": "Google sign-in is not configured"}, None
        try:
            st = youtube.read_state(google, state)
        except youtube.YouTubeError as e:
            return 400, {"detail": str(e)}, None
        if st["w"] != str(me["workspace_id"]) or me["role"] != "owner":
            return 403, {"detail": "this connection was started in another workspace or by someone else"}, None
        if error or not code:
            conn.execute("update youtube_grant set status = 'error', last_error = %s where id = %s and status = 'pending'",
                         (f"Google: {error or 'no code'}"[:300], st["g"]))
            return 400, {"detail": f"Google did not grant access ({error or 'no code'})"}, st
        try:
            if st.get("p"):                               # Phase 6: the separate publishing connection
                from .publishing import connect as pub_connect
                out = pub_connect.finish(conn, google, state=st, code=code)
            else:
                out = youtube.finish_connect(conn, google, state=st, code=code, api=_gapi(conn))
        except httpx.HTTPError as e:                      # no answer from Google: say so, keep the record, connect nothing
            conn.execute("update youtube_grant set status = 'error', last_error = %s where id = %s and status = 'pending'",
                         (f"Google could not be reached ({type(e).__name__})", st["g"]))
            out = {"error": "Google could not be reached"}
        return (400, {"detail": out["error"]}, st) if "error" in out else (200, out, st)

    @app.get("/api/v1/youtube/grants")
    def yt_grants(p=Depends(person, scope="function")):
        conn, me = p
        rows = conn.execute("select id, channel_id, access, scopes, status, youtube_channel_id, last_ok_at,"
                            " last_authorized_at, last_error, revoked_at, created_at from youtube_grant"
                            " order by created_at").fetchall()   # the sealed token columns are never selected
        return {"grants": [{k: (str(v) if k in ("id", "channel_id") else v.isoformat() if hasattr(v, "isoformat") else v)
                            for k, v in r.items()} for r in rows
                           if auth.may_reach_channel(conn, me["user_id"], r["channel_id"])]}

    @app.post("/api/v1/youtube/grants/{grant_id}/revoke", dependencies=[Depends(same_site_post)])
    def yt_revoke(grant_id: str, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "owner")
        try:
            gid = str(uuid.UUID(grant_id))
            row = conn.execute("select channel_id, status from youtube_grant where id = %s", (gid,)).fetchone()
            if row is not None and row["status"] == "active" and google is not None and reach.job(conn, row["channel_id"]):
                reach.switch_off(conn, google, _gapi(conn), row["channel_id"], user=me)   # while access still works
            return youtube.revoke(conn, google or youtube.OAuthApp("", "", "", b"", google_http), gid,
                                  actor=str(me["user_id"]))
        except (ValueError, youtube.YouTubeError):
            raise HTTPException(404, "no such connection")

    @app.post("/api/v1/channels/{channel_id}/youtube/reach/{state}", dependencies=[Depends(same_site_post)])
    def yt_reach(channel_id: str, state: str, p=Depends(person, scope="function")):
        """Switch YouTube's daily impressions report (Reporting API job) on or off for one channel."""
        conn, me = p
        _need(me, "owner")
        _channel(conn, me, channel_id)
        if google is None:
            raise HTTPException(503, "Google sign-in is not configured")
        if state not in ("on", "off"):
            raise HTTPException(404, "no such action")
        try:
            fn = reach.switch_on if state == "on" else reach.switch_off
            return fn(conn, google, _gapi(conn), channel_id, user=me)
        except reach.ReachError as e:
            raise HTTPException(409, str(e))
        except youtube.YouTubeError as e:
            raise HTTPException(502, f"YouTube: {e}")

    @app.get("/api/v1/measure/channels/{channel_id}")
    def measure_channel(channel_id: str, p=Depends(person, scope="function")):
        conn, me = p
        _channel(conn, me, channel_id)
        recent = conn.execute("select period_start, metric, value, provisional from metric_value where channel_id = %s"
                              " and yt_video_id = '' and grain = 'day' and period_start > current_date - 35"
                              " order by period_start", (channel_id,)).fetchall()
        runs = conn.execute("select kind, status, created_at, unavailable, error from ingest_run where channel_id = %s"
                            " order by created_at desc limit 5", (channel_id,)).fetchall()
        return {"freshness": analytics.freshness(conn, channel_id),
                "channel_daily": [{**r, "period_start": r["period_start"].isoformat()} for r in recent],
                "last_runs": [{**r, "created_at": r["created_at"].isoformat()} for r in runs]}

    @app.get("/api/v1/measure/videos/{yt_video_id}")
    def measure_video(yt_video_id: str, p=Depends(person, scope="function")):
        conn, me = p
        pub = conn.execute("select id from publication where yt_video_id = %s", (yt_video_id,)).fetchone()
        if pub is None:
            raise HTTPException(404, "no such video")
        _publication(conn, me, str(pub["id"]))
        return {"hourly": launch.hourly_curve(conn, yt_video_id), "daily": launch.daily_curve(conn, yt_video_id)}

    @app.get("/api/v1/measure/compare")
    def measure_compare(ids: str, metric: str = "views", p=Depends(person, scope="function")):
        conn, me = p
        vids = [v for v in ids.split(",") if v][:10]
        for v in vids:
            pub = conn.execute("select id from publication where yt_video_id = %s", (v,)).fetchone()
            if pub is None:
                raise HTTPException(404, f"no such video {v}")
            _publication(conn, me, str(pub["id"]))
        if metric not in ("views", "likes", "comments"):
            raise HTTPException(400, "hourly comparison covers views, likes and comments")
        return launch.compare(conn, vids, metric)

    @app.post("/api/v1/publications", dependencies=[Depends(same_site_post)])
    def add_publication(body: ManualPublication, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "editor")
        _channel(conn, me, body.channel_id)
        import datetime as _dt
        when = None
        if body.published_at:
            try:
                when = _dt.datetime.fromisoformat(body.published_at.replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(400, "published_at must be ISO 8601")
        try:
            pid = ledger.register_manual(conn, channel_id=body.channel_id, title=body.title, actor=str(me["user_id"]),
                                         yt_video_id=body.yt_video_id, published_at=when, description=body.description,
                                         thumbnail_ref=body.thumbnail_ref, production=body.production)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"publication_id": str(pid)}

    @app.get("/api/v1/publications/{pid}")
    def get_publication(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        row = _publication(conn, me, pid)
        last = conn.execute("select id, created_at, findings, uncertainties, rule_version from autopsy where"
                            " publication_id = %s order by created_at desc limit 1", (row["id"],)).fetchone()
        return {"publication": {k: (str(v) if k.endswith("id") and v is not None else v.isoformat() if hasattr(v, "isoformat") else v)
                                for k, v in row.items()},
                "predictions_vs_actual": ledger.compare(conn, row["id"]),
                "latest_autopsy": last and {**last, "id": str(last["id"]), "created_at": last["created_at"].isoformat()}}

    @app.post("/api/v1/publications/{pid}/predictions", dependencies=[Depends(same_site_post)])
    def add_estimate(pid: str, body: PersonEstimate, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "editor")
        row = _publication(conn, me, pid)
        try:
            r = ledger.predict(conn, row["id"], kind="person", metric=body.metric, horizon_hours=body.horizon_hours,
                               value=body.value, low=body.low, high=body.high, range_basis=body.range_basis,
                               evidence={"note": body.note}, actor=str(me["user_id"]), supersedes=body.supersedes,
                               correction_reason=body.correction_reason)
        except psycopg.Error as e:
            raise HTTPException(409, getattr(e.diag, "message_primary", None) or "refused")
        return {"prediction_id": str(r["id"]), "made_after_publication": r["made_after_publication"]}

    @app.post("/api/v1/publications/{pid}/predictions/baseline", dependencies=[Depends(same_site_post)])
    def add_baseline(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "editor")
        row = _publication(conn, me, pid)
        try:
            made = ledger.baseline_predictions(conn, row["id"], actor=str(me["user_id"]))
        except psycopg.Error as e:
            raise HTTPException(409, getattr(e.diag, "message_primary", None) or "refused")
        return {"made": len(made)}

    @app.post("/api/v1/publications/{pid}/autopsy", dependencies=[Depends(same_site_post)])
    def run_autopsy(pid: str, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "editor")
        return ledger.autopsy(conn, _publication(conn, me, pid)["id"], actor=str(me["user_id"]))

    @app.post("/api/v1/competitors", dependencies=[Depends(same_site_post)])
    def add_competitor(body: TrackCompetitor, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "editor")
        return {"competitor_id": str(competitors.track(conn, yt_channel_id=body.yt_channel_id, label=body.label,
                                                        actor=str(me["user_id"])))}

    def _competitor(conn, cid):
        try:
            row = conn.execute("select * from competitor where id = %s", (str(uuid.UUID(cid)),)).fetchone()
        except ValueError:
            row = None
        if row is None:
            raise HTTPException(404, "no such competitor")
        return row

    @app.post("/api/v1/competitors/{cid}/fetch", dependencies=[Depends(same_site_post)])
    def fetch_competitor(cid: str, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "editor")
        c = _competitor(conn, cid)
        if not os.environ.get("CREATOROS_YT_API_KEY"):
            raise HTTPException(503, "no YouTube API key configured on the server")
        try:
            return competitors.fetch_now(conn, c["id"], _gapi(conn))
        except youtube.YouTubeError as e:
            raise HTTPException(502, str(e))

    @app.post("/api/v1/competitors/{cid}/observations", dependencies=[Depends(same_site_post)])
    def add_observation(cid: str, body: Observation, p=Depends(person, scope="function")):
        conn, me = p
        _need(me, "editor")
        c = _competitor(conn, cid)
        try:
            oid = competitors.observe(conn, c["id"], aspect=body.aspect, body=body.body, actor=str(me["user_id"]),
                                      yt_video_id=body.yt_video_id)
        except competitors.ObservationRefused as e:
            raise HTTPException(422, str(e))
        except psycopg.errors.CheckViolation:
            raise HTTPException(422, "observation refused")
        return {"observation_id": str(oid)}

    @app.get("/api/v1/competitors/{cid}")
    def get_competitor(cid: str, p=Depends(person, scope="function")):
        conn, me = p
        c = _competitor(conn, cid)
        obs = conn.execute("select aspect, body, yt_video_id, created_at from competitor_observation where competitor_id"
                           " = %s order by created_at desc", (c["id"],)).fetchall()
        stats = competitors.readable_stats(conn, c["id"])
        return {"label": c["label"], "yt_channel_id": c["yt_channel_id"],
                "observations": [{**o, "created_at": o["created_at"].isoformat()} for o in obs],
                "statistics_within_30_days": [{"fetched_at": s["fetched_at"].isoformat(), "expires_at": s["expires_at"].isoformat(),
                                               "yt_video_id": s["yt_video_id"], "payload": s["payload"],
                                               "derived": {s["derived_kind"]: s["derived_value"]} if s["derived_kind"] else {}}
                                              for s in stats]}

    from .ui import web as ui_web                       # the application shell, home control room and overview pages
    ui_web.mount(app, store=store, person=person, same_site_post=same_site_post)

    @app.post("/api/v1/measure/channels/{channel_id}/refresh", dependencies=[Depends(same_site_post)])
    def refresh_now(channel_id: str, p=Depends(person, scope="function")):
        """Fetch now instead of waiting for the schedule: analytics, then this hour's launch snapshot."""
        conn, me = p
        _need(me, "editor")
        _channel(conn, me, channel_id)
        if google is None:
            raise HTTPException(503, "Google sign-in is not configured")
        a = analytics.ingest_channel(conn, google, _gapi(conn), channel_id, actor=str(me["user_id"]))
        s_ = launch.snapshot(conn, google, _gapi(conn), channel_id)
        return {"analytics": {k: (str(v) if k == "run_id" else v) for k, v in a.items()},
                "snapshot": {k: (str(v) if k == "run_id" else v) for k, v in s_.items()}}

    from .production import web as production_web   # Phase 3: production routes and the review player
    production_web.mount(app, store=store, person=person, same_site_post=same_site_post, need=_need,
                         worker_session=session)
    from .acquisition import web as acquisition_web     # autonomous footage sourcing and recovery
    acquisition_web.mount(app, person=person, same_site_post=same_site_post)
    from . import morning                                # the first page: what is ready to schedule
    morning.mount(app, person=person)
    from . import control                                # the owner's controls: pause, move, refuse, ask for a change
    control.mount(app, person=person, same_site_post=same_site_post)
    from . import chat                                   # talk to Claude, on his own plan, through the helper on the PC
    chat.mount(app, person=person, same_site_post=same_site_post)
    from . import studio                                # episodes and the clip library: load, check, make, search, request
    studio.mount(app, dsn=dsn, store=store, person=person, same_site_post=same_site_post)
    from .planning import web as planning_web           # Phase 4: planning and packaging
    planning_web.mount(app, store=store, person=person, same_site_post=same_site_post, need=_need)
    from .review import web as review_web               # Phase 5: review, compliance and gates
    review_web.mount(app, store=store, person=person, same_site_post=same_site_post)
    from .production import editor_web                  # Phase 7: the visual pipeline editor
    editor_web.mount(app, store=store, person=person, same_site_post=same_site_post)
    from .opportunity import web as opportunity_web     # Phase 8: opportunity intelligence and experiments
    opportunity_web.mount(app, person=person, same_site_post=same_site_post)
    from .autonomy import web as phase9_web             # Phase 9: derivatives, localisation and supervised autonomy
    phase9_web.mount(app, store=store, person=person, same_site_post=same_site_post)
    from .publishing import web as publishing_web       # Phase 6: publishing, locked
    publishing_web.mount(app, store=store, person=person, same_site_post=same_site_post, google=lambda: google)

    @app.get("/measure", response_class=HTMLResponse)
    def dashboard(p=Depends(person, scope="function")):
        conn, me = p
        from .ui.web import render
        return render(conn, str(me["user_id"]), title="Analytics", body=render_dashboard(conn, me), active="measure")

    app.state.person = person
    app.state.same_site_post = same_site_post
    app.state.channel_guard = _channel

    return app


SOURCE_LABEL = {"youtube_api": "time from YouTube", "control_room_slot": "time from the control room schedule",
                "person": "time typed in by you", None: "publish time unknown"}


def days_text(v) -> str:
    """Plain words for how many settled days we hold, and what the absent ones are."""
    n, of, gap = v["days_settled"], v["days_expected_settled"], v.get("absent_days")
    if gap == "none":
        return f"{n} of {of}"
    if gap == "no_views":
        k = v["days_absent"]
        return f"{of} of {of} ({k} day{'s' if k != 1 else ''} with no views, confirmed by YouTube's total)"
    if gap == "missing":
        diff = round((v["settled_views_youtube"] or 0) - v["settled_views_held"])
        return f"{n} of {of}: data missing (YouTube's total is {diff} views higher than the days held)"
    return f"{n} of {of}: not yet checked whether the other days had no views (fetch again)"


def pub_last(v):
    import datetime as _dt
    return _dt.datetime.fromisoformat(v["last_retrieved"]) if v["last_retrieved"] else None


def render_dashboard(conn, me, only=None) -> str:
    """Analytics: per channel, the read connection and its controls, daily views (actual, labelled by source), every
    published video's data completeness, and each prediction against what actually happened. Returns a page body.
    For all channels: one line each, with the detail folded away. `only`: one channel, in full."""
    from html import escape as e
    from . import clock, connect_page, diagnosis
    from .ui import charts as CH
    from .ui import results_block
    from .ui import components as U
    from .ui.web import channel_views
    from .ui import parts as P

    def when(t):
        return clock.at(t) if t else "never"
    owner = me["role"] == "owner"
    out = [U.header("Analytics", lede="Views and results, only as YouTube reports them. YouTube counts its days in Pacific time and is 2 to 3 days behind;"
                                      f" every other time here is {clock.place()} time.")]
    chans = [c for c in auth.channels_for(conn, me["user_id"]) if only in (None, c["id"], str(c["id"]))]
    looks = {c["id"]: c for c in board.channels(conn, me["user_id"])}
    if only is None:
        rows = []
        for ch in chans:
            g = conn.execute("select status, last_ok_at from youtube_grant where channel_id = %s and access = 'read' order by created_at desc limit 1", (ch["id"],)).fetchone()
            vals, _, sample, has = channel_views(conn, ch["id"], 28)
            pub = conn.execute("select title, published_at from publication where channel_id = %s and published_at is not null order by published_at desc", (ch["id"],)).fetchall()
            rows.append([U.raw(f'<a href="{P.area_href("analytics", ch["id"])}">{P.tag(looks[ch["id"]])}</a>'),
                         U.raw(f'<b class="num">{sum(v for v in vals if v is not None):,.0f}</b>{" " + U.sample_badge() if sample else ""}') if has else "No figures yet",
                         U.raw(f'<div style="min-width:120px">{CH.spark(vals, title="daily views, 28 days")}</div>') if has else "", U.num(len(pub)),
                         U.raw(f'{e(pub[0]["title"])}<div class="meta">{e(when(pub[0]["published_at"]))}</div>') if pub else "None yet",
                         U.raw(U.status(g["status"]) + f'<div class="meta">read {U.time_rel(g["last_ok_at"])}</div>') if g else U.badge("Not connected", "idle", ic="unplug")])
        out.append(U.card(U.table(["Channel", "Views, 28 days (YouTube is 2 to 3 days behind)", "Day by day", "Videos out", "Newest", "YouTube"], rows, numeric=(3,), empty_state=U.empty("No channels you can reach", "An owner grants access to channels.", ic="tv")), flush=True))
    if owner:
        c = conn.execute("select kind from consent_record where action_class = 'youtube.connect.read'"
                         " order by created_at desc limit 1").fetchone()
        if c is None or c["kind"] != "grant":
            out.append(U.callout("Channel connections are locked", "Until you confirm the account security checklist is done for every channel's"
                                 " Gmail (2-step verification on each).", tone="warn", ic="lock",
                                 actions=U.button("I have done the security checklist", kind="primary", act="/api/v1/consents/youtube-read",
                                                  body={"security_checklist_done": True}, done="Recorded",
                                                  confirm={"title": "Is the security checklist done for every channel Gmail?",
                                                           "body": "This unlocks connecting YouTube read-only. It is written to the audit log."})))
    for ch in chans:
        g = conn.execute("select status, last_ok_at, last_authorized_at from youtube_grant where channel_id = %s and"
                         " access = 'read' order by created_at desc limit 1", (ch["id"],)).fetchone()
        cid = str(ch["id"])
        active = g is not None and g["status"] == "active"
        btns = ""
        if owner and not active:
            btns += connect_page.connect_button(ch, size="sm")        # the channel's name, so the right Google account is picked
        if active:
            btns += U.button("Fetch now", ic="refresh-cw", size="sm", act=f"/api/v1/measure/channels/{cid}/refresh", done="Fetched")
        conn_kv = [("YouTube read connection", U.raw(U.badge("not connected", "idle") if g is None else
                                                     U.status(g["status"]) + f' <span class="meta">last OK {e(when(g["last_ok_at"]))}</span>'))]
        if active:
            rs = reach.status(conn, ch["id"])
            if not rs["on"]:
                rb = U.button("Switch on impressions report", size="sm", act=f"/api/v1/channels/{cid}/youtube/reach/on", done="Switched on",
                              confirm={"title": "Switch on YouTube's daily impressions report for this channel?",
                                       "body": "It needs no new permission and can be switched off."}) if owner else ""
                conn_kv.append(("Impressions and CTR", U.raw(U.badge("off", "idle") + " " + rb)))
            else:
                upto = f"figures up to {when(rs['data_up_to'])}" if rs["data_up_to"] else \
                    "no files yet: YouTube takes up to 2 days for the first ones, then adds the previous 30 days"
                ob = U.button("Switch off", size="sm", kind="ghost", act=f"/api/v1/channels/{cid}/youtube/reach/off", done="Switched off",
                              confirm="Switch the impressions report off?") if owner else ""
                chk = (f'{rs["files_with_figures"]} with figures, {rs["empty_files"]} with no rows for that day'
                       + (f', {rs["unread_files"]} could not be read (0 bytes) and will be fetched again' if rs["unread_files"] else "")
                       + (f', {rs["unchecked_files"]} to re-check on the next fetch' if rs["unchecked_files"] else "")
                       + (f', {rs["unrecognised_rows"]} row(s) in a format CreatorOS did not recognise' if rs["unrecognised_rows"] else ""))
                conn_kv.append(("Impressions and CTR", U.raw(U.badge(f"on since {when(rs['since'])}", "ok")
                                                             + f' <span class="meta">{rs["files"]} file(s) from YouTube ({e(chk)}); {e(upto)}.'
                                                               f' Fetch now picks up new files.</span> ' + ob)))
            last = conn.execute("select status, unavailable, error, created_at from ingest_run where channel_id = %s"
                                " and kind = 'analytics' order by created_at desc limit 1", (ch["id"],)).fetchone()
            if last:
                conn_kv.append(("Last fetch", U.raw(f'{e(when(last["created_at"]))} {U.status(last["status"])}'
                                                    + (f'<div class="meta">not available from YouTube: {e(", ".join(last["unavailable"]))}</div>' if last["unavailable"] else "")
                                                    + (f'<div class="meta">{e(last["error"])}</div>' if last["error"] else ""))))
        upto_day = conn.execute("select max(period_end) as d from metric_value where channel_id = %s and grain = 'day' and"
                                " not provisional and not is_sample", (ch["id"],)).fetchone()["d"]
        live = launch.live_views(conn, ch["id"])
        lv_rows = [[U.raw(f'<b>{e(x["title"])}</b><div class="meta num">{e(x["yt_video_id"])}</div>'),
                    U.raw(f'<span class="num" style="font-size:16px;font-weight:600">{x["views"]:,}</span>') if x["views"] is not None else
                    U.badge("not read yet", "idle"),
                    U.raw(f'<span class="num">{"+" if (x["change_24h"] or 0) >= 0 else ""}{x["change_24h"]:,}</span>') if x["change_24h"] is not None else "—",
                    U.raw(CH.spark(x["series"])) if len(x["series"]) > 1 else "—",
                    U.raw(f'<span class="meta">{e(when(x["taken_at"]))}</span>') if x["taken_at"] else "—"] for x in live]
        live_card = U.card(U.table(["Video", "Views now", "Last 24 h", "Last 7 days", "Read at"], lv_rows,
                                   empty_state=U.empty("No published videos", "", compact=True)),
                           title="Views now", ic="activity", flush=True, sub="public counter · near live",
                           foot="YouTube's public view count, read every hour in a video's first week and every 6 hours after."
                                " The detailed figures below are settled and arrive 2–3 days later.")
        vals, labels, sample, has = channel_views(conn, ch["id"], 28)
        chart = CH.line([{"name": "views (sample data)" if sample else "views", "values": vals, "slot": 1}],
                        [d.strftime("%-d %b") for d in labels], height=200, title=f"Daily views, {ch['name']}",
                        empty_title="No daily figures yet", empty_body="Connect this channel to YouTube and fetch; YouTube reports 2–3 days behind.")
        fr = analytics.freshness(conn, ch["id"])["videos"]
        outs = conn.execute("select * from publication where channel_id = %s and yt_video_id is not null and published_at is not null order by published_at desc limit 12", (ch["id"],)).fetchall() if only is not None else []
        v_rows, v_cls, pva = [], [], []
        for v in fr:
            pub = conn.execute("select id, published_at, published_at_source, method from publication where id = %s",
                               (v["publication_id"],)).fetchone()
            preds = ledger.compare(conn, pub["id"])
            measured = [x for x in preds if x["status"] == "measured"]
            look = next(iter(diagnosis.kept(conn, pub["id"])), None)
            bad = not (v["complete"] and not v["stale"])
            days = ("too recent: YouTube runs 2–3 days behind" if v["days_expected_settled"] == 0 else days_text(v))
            last_dt = pub_last(v)
            v_rows.append([U.raw(f'<b>{e(v["title"])}</b><div class="meta num">{e(v["yt_video_id"])} · {e(pub["method"])}</div>'),
                           U.raw(f'{e(when(pub["published_at"]))}<div class="meta">{e(SOURCE_LABEL.get(pub["published_at_source"], "?"))}</div>'),
                           U.raw((U.badge("incomplete", "warn") + " " if bad and v["days_expected_settled"] else "") + f'<span class="small">{e(days)}</span>'),
                           U.raw(e(when(last_dt) if last_dt else "never") + (" " + U.badge("stale", "warn") if v["stale"] else "")),
                           U.raw(f'<span class="num">{len(preds)} made, {len(measured)} measured</span>'), U.raw(f'{e(look["title"])}<div class="meta">{e(when(look["at"]))}</div>') if look else "Not looked at yet"])
            v_cls.append("row-warn" if bad and v["days_expected_settled"] else "")
            for x in [x for x in preds if x["metric"] == "views"]:      # one scale: views. The rest is in each video's own fold
                pva.append({"label": f'{v["title"][:18]} · day {x["horizon_hours"] / 24:g}', "low": x["low"], "high": x["high"],
                            "predicted": x["predicted"], "actual": x["actual"], "note": x["status"]})
        vids = U.table(["Video", "Published (source)", "Days settled", "Last data", "Predictions", "Last look"], v_rows, row_cls=v_cls,
                       empty_state=U.empty("No published videos recorded", "Published videos appear here once YouTube reports them.", ic="film", compact=True))
        lag = (U.callout(f"Detailed figures up to {upto_day:%-d %b %Y}",
                         "YouTube releases each day's analytics 2–3 days after it ends, so the newest days are in Studio first."
                         " Views now (above) is current.", tone="info", ic="clock") if upto_day else "")
        full = U.section(ch["name"] if only is None else "Results", f'<div class="stack">{live_card}{lag}{U.grid(U.card(U.kv(conn_kv), title="Connection", ic="link"), U.card(chart, title="Daily views", ic="chart-line", sub="last 28 days" + (" · sample data" if sample else "")), cols=2, cls="g-side")}'
                             + U.card(vids, title="Published videos", ic="film", flush=True)
                             + U.card(CH.predicted_vs_actual(pva), title="Views: predicted against what happened", ic="target",
                                      sub="Ranges are the prediction's own; nothing here is estimated after the fact.")
                             + (U.section("Each video", results_block.each_video(conn, outs), sub="Where the first weak step was, who sent the viewers, and what was said before. Newest first.") if outs else "") + "</div>",
                         actions=btns + (" " + U.sample_badge() if sample else ""))
        out.append(full if only is not None else f'<details class="fold"><summary>{P.tag(looks[ch["id"]])} in detail</summary>{full}</details>')
    comps = conn.execute("select id, label, yt_channel_id from competitor order by label").fetchall() if only is None else []
    if comps:
        rows = []
        for c in comps:
            n_obs = conn.execute("select count(*) n from competitor_observation where competitor_id = %s", (c["id"],)).fetchone()["n"]
            stats = competitors.readable_stats(conn, c["id"])
            oldest = min((x["fetched_at"] for x in stats), default=None)
            rows.append([c["label"], U.raw(f'<span class="num">{n_obs}</span>'), U.raw(f'<span class="num">{len(stats)}</span>'
                                                                                      + (f' <span class="meta">oldest {e(when(oldest))}</span>' if oldest else ""))])
    out.append(f'<p class="meta" style="margin-top:20px">{e(ledger.DISCLOSURE)}</p>')
    if comps:
        out.append(U.section("Competitors", U.card(U.table(["Competitor", "Observations kept", "API figures held (each kept 29 days at most)"], rows), flush=True)))
    return "".join(out)


def app_from_env() -> FastAPI:  # uvicorn --factory creatoros.api:app_from_env
    return create_app()
