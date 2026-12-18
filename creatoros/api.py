"""HTTP interface of the control plane: the worker protocol, sign-in and the read-only API.

Workers sit outside the trust boundary. They hold a token and nothing else: no database
address, no provider keys, no channel permissions. Every request names the workspace inside
its token, and the broker checks the token's secret inside that workspace.
"""
from __future__ import annotations

import os

import logging

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import auth, broker, db, storage, uploads as uploads_mod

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


class Failed(BaseModel):
    task_id: str
    lease_token: str
    error: str


def provider_from_env() -> auth.Provider | None:
    if not os.environ.get("CREATOROS_OIDC_ISSUER"):
        return None
    return auth.Provider(os.environ["CREATOROS_OIDC_ISSUER"], os.environ["CREATOROS_OIDC_CLIENT_ID"],
                         os.environ["CREATOROS_OIDC_CLIENT_SECRET"], os.environ["CREATOROS_OIDC_REDIRECT_URI"])


def create_app(dsn: str | None = None, store=None, provider: auth.Provider | None = None,
               session_secret: bytes | None = None, cookie_secure: bool | None = None) -> FastAPI:
    dsn = dsn or os.environ["CREATOROS_DSN"]
    provider = provider or provider_from_env()
    if session_secret is None and os.environ.get("CREATOROS_SESSION_SECRET"):
        session_secret = os.environ["CREATOROS_SESSION_SECRET"].encode()
    if cookie_secure is None:
        cookie_secure = os.environ.get("CREATOROS_COOKIE_SECURE", "1") != "0"
    if store is None and os.environ.get("CREATOROS_FILES_DIR"):
        store = storage.LocalStore(os.environ["CREATOROS_FILES_DIR"], os.environ["CREATOROS_FILES_SECRET"].encode())
    app = FastAPI(title="CreatorOS control plane", docs_url=None, redoc_url=None, openapi_url=None)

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

    app.state.person = person
    app.state.same_site_post = same_site_post
    app.state.channel_guard = _channel

    return app


def app_from_env() -> FastAPI:  # uvicorn --factory creatoros.api:app_from_env
    return create_app()
