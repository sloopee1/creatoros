"""Object storage, addressed by content hash (blueprint v2, sections 7 and 10).

A file's name is the SHA-256 of its bytes, inside its workspace's own prefix:
`ws/<workspace id>/<first two hex>/<hash>`. The same bytes are stored once, a stored file can
be checked against its name, and nothing can be overwritten with different content.

Two backends share one interface:
- `LocalStore`: a folder on disk, for development and tests. Workers reach it through signed,
  expiring links served by the control plane (`api.py`).
- `S3Store`: any S3-compatible service. Cloudflare R2 is the blueprint's choice; links are the
  service's own pre-signed URLs, so workers never hold storage keys.

Workers and the PC upload with a link bound to the expected hash, then the control plane checks
the stored bytes before recording the file. A file whose bytes do not match its hash is deleted
and refused.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import pathlib
import shutil
import tempfile
import time
import uuid

import psycopg

CHUNK = 1 << 20


class StorageError(RuntimeError):
    pass


def sha256_file(path: str | os.PathLike) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while b := f.read(CHUNK):
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def check_hash(sha: str) -> str:
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise StorageError("not a lowercase SHA-256 hex digest")
    return sha


def key_for(workspace_id, sha: str) -> str:
    sha = check_hash(sha)
    return f"ws/{uuid.UUID(str(workspace_id))}/{sha[:2]}/{sha}"


# -- local backend -------------------------------------------------------------------

class LocalStore:
    backend = "local"

    def __init__(self, root: str | os.PathLike, secret: bytes, base_url: str = ""):
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.secret, self.base_url = secret, base_url.rstrip("/")

    def _path(self, workspace_id, sha) -> pathlib.Path:
        return self.root / key_for(workspace_id, sha)

    def exists(self, workspace_id, sha) -> bool:
        return self._path(workspace_id, sha).is_file()

    def put_file(self, workspace_id, path) -> tuple[str, int]:
        sha, size = sha256_file(path)
        dest = self._path(workspace_id, sha)
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + f".{uuid.uuid4().hex}.part")
            shutil.copyfile(path, tmp)
            os.replace(tmp, dest)
        return sha, size

    def open(self, workspace_id, sha):
        return open(self._path(workspace_id, sha), "rb")

    def verify(self, workspace_id, sha) -> int:
        """Size of the stored file if its bytes match its name. Deletes it and raises if not."""
        p = self._path(workspace_id, sha)
        if not p.is_file():
            raise StorageError("no such file")
        got, size = sha256_file(p)
        if got != sha:
            p.unlink()
            raise StorageError("stored bytes do not match their hash; the file was deleted")
        return size

    def delete(self, workspace_id, sha) -> None:
        self._path(workspace_id, sha).unlink(missing_ok=True)

    # signed links, served by api.py
    def _sign(self, method: str, workspace_id, sha: str, expires: int, size: int) -> str:
        msg = f"{method}|{uuid.UUID(str(workspace_id))}|{check_hash(sha)}|{expires}|{size}".encode()
        return base64.urlsafe_b64encode(hmac.new(self.secret, msg, hashlib.sha256).digest()).decode().rstrip("=")

    def _link(self, method, workspace_id, sha, ttl, size=-1) -> str:
        exp = int(time.time() + ttl)
        sig = self._sign(method, workspace_id, sha, exp, size)
        return f"{self.base_url}/files/v1/{uuid.UUID(str(workspace_id))}/{sha}?e={exp}&n={size}&s={sig}"

    def download_url(self, workspace_id, sha, ttl: int = 900) -> str:
        return self._link("GET", workspace_id, sha, ttl)

    def upload_url(self, workspace_id, sha, size: int, ttl: int = 3600) -> str:
        return self._link("PUT", workspace_id, sha, ttl, size)

    def check_link(self, method, workspace_id, sha, expires: int, size: int, sig: str) -> bool:
        if expires < time.time():
            return False
        return hmac.compare_digest(self._sign(method, workspace_id, sha, expires, size), sig)

    def receive(self, workspace_id, sha, size: int, stream) -> None:
        """Write an upload, checking size and hash as it arrives. Nothing partial is ever visible."""
        dest = self._path(workspace_id, sha)
        if dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        h, n = hashlib.sha256(), 0
        fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                while n < size:
                    b = stream.read(min(CHUNK, size - n))
                    if not b:
                        break
                    f.write(b)
                    h.update(b)
                    n += len(b)
            if n != size or h.hexdigest() != sha:
                raise StorageError("upload does not match the hash or size it was signed for")
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


# -- S3-compatible backend ---------------------------------------------------------------

class S3Store:
    backend = "s3"

    def __init__(self, bucket: str, endpoint_url: str | None, access_key: str, secret_key: str, region: str = "auto"):
        import boto3
        from botocore.config import Config
        self.bucket = bucket
        self.s3 = boto3.client("s3", endpoint_url=endpoint_url, aws_access_key_id=access_key,
                               aws_secret_access_key=secret_key, region_name=region,
                               config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))

    def exists(self, workspace_id, sha) -> bool:
        from botocore.exceptions import ClientError
        try:
            self.s3.head_object(Bucket=self.bucket, Key=key_for(workspace_id, sha))
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def put_file(self, workspace_id, path) -> tuple[str, int]:
        sha, size = sha256_file(path)
        if not self.exists(workspace_id, sha):
            with open(path, "rb") as f:
                self.s3.put_object(Bucket=self.bucket, Key=key_for(workspace_id, sha), Body=f,
                                   ChecksumSHA256=base64.b64encode(bytes.fromhex(sha)).decode())
        return sha, size

    def open(self, workspace_id, sha):
        return self.s3.get_object(Bucket=self.bucket, Key=key_for(workspace_id, sha))["Body"]

    def verify(self, workspace_id, sha) -> int:
        """Reads the stored bytes back and checks them. Costs one download; done once per upload."""
        h, n = hashlib.sha256(), 0
        body = self.open(workspace_id, sha)
        for b in iter(lambda: body.read(CHUNK), b""):
            h.update(b)
            n += len(b)
        if h.hexdigest() != sha:
            self.delete(workspace_id, sha)
            raise StorageError("stored bytes do not match their hash; the file was deleted")
        return n

    def delete(self, workspace_id, sha) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=key_for(workspace_id, sha))

    def download_url(self, workspace_id, sha, ttl: int = 900) -> str:
        return self.s3.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key_for(workspace_id, sha)},
                                              ExpiresIn=ttl)

    def upload_url(self, workspace_id, sha, size: int, ttl: int = 3600) -> str:
        return self.s3.generate_presigned_url("put_object", Params={"Bucket": self.bucket, "Key": key_for(workspace_id, sha),
                                                                    "ContentLength": size}, ExpiresIn=ttl)


# -- records ----------------------------------------------------------------------------

def register(conn: psycopg.Connection, store, workspace_id, sha: str, content_type: str = "application/octet-stream",
             actor: tuple[str, str] = ("step", "storage")) -> int:
    """Check an uploaded file and record it. Call inside `tenant()` for the same workspace."""
    size = store.verify(workspace_id, sha)
    conn.execute(
        "insert into stored_file (workspace_id, sha256, size_bytes, content_type, backend, author_kind, author_ref)"
        " values (app_workspace(), %s, %s, %s, %s, %s, %s) on conflict (workspace_id, sha256) do nothing",
        (sha, size, content_type, store.backend, *actor))
    return size


def known(conn: psycopg.Connection, sha: str) -> bool:
    return conn.execute("select 1 from stored_file where sha256 = %s", (check_hash(sha),)).fetchone() is not None
