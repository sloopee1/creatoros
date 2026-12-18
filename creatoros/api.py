"""HTTP interface of the control plane. For now it holds only the worker protocol.

Workers sit outside the trust boundary. They hold a token and nothing else: no database
address, no provider keys, no channel permissions. Every request names the workspace inside
its token, and the broker checks the token's secret inside that workspace.
"""
from __future__ import annotations

import os

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import broker, db, storage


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


class Failed(BaseModel):
    task_id: str
    lease_token: str
    error: str


def create_app(dsn: str | None = None, store=None) -> FastAPI:
    dsn = dsn or os.environ["CREATOROS_DSN"]
    if store is None and os.environ.get("CREATOROS_FILES_DIR"):
        store = storage.LocalStore(os.environ["CREATOROS_FILES_DIR"], os.environ["CREATOROS_FILES_SECRET"].encode())
    app = FastAPI(title="CreatorOS control plane", docs_url=None, redoc_url=None, openapi_url=None)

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
    def hello(body: Probe, s=Depends(session)):
        conn, worker = s
        broker.record_probe(conn, worker["id"], body.capabilities, body.tags)
        return {"worker_id": str(worker["id"]), "name": worker["name"]}

    @app.post("/worker/v1/lease")
    def lease(body: LeaseAsk, s=Depends(session)):
        conn, worker = s
        task = broker.lease(conn, worker_id=worker["id"], lease_seconds=body.lease_seconds)
        if task is None:
            return {"task": None}
        return {"task": {"id": str(task["id"]), "kind": task["kind"], "payload": task["payload"],
                         "lease_token": str(task["lease_token"]), "attempt": task["attempts"],
                         "idempotency_key": task["idempotency_key"]}}

    @app.post("/worker/v1/heartbeat")
    def heartbeat(body: Beat, s=Depends(session)):
        conn, _ = s
        return {"alive": broker.heartbeat(conn, task_id=body.task_id, lease_token=body.lease_token,
                                          lease_seconds=body.lease_seconds)}

    @app.post("/worker/v1/complete")
    def complete(body: Done, s=Depends(session)):
        conn, _ = s
        return {"outcome": broker.complete(conn, task_id=body.task_id, lease_token=body.lease_token,
                                           result=body.result, output_hash=body.output_hash)}

    @app.post("/worker/v1/fail")
    def fail(body: Failed, s=Depends(session)):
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

    return app


def app_from_env() -> FastAPI:  # uvicorn --factory creatoros.api:app_from_env
    return create_app()
