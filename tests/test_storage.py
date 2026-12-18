"""Object storage: content-hash names, workspace prefixes, signed links, refusing bad bytes.
The S3 backend is tested against a local S3 emulator (moto), not against Cloudflare R2."""
import hashlib
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from creatoros import db, storage
from creatoros.worker import runtime


def _bytes(n, seed=b"x"):
    return (hashlib.sha256(seed).digest() * (n // 32 + 1))[:n]


@pytest.fixture()
def sample(tmp_path):
    p = tmp_path / "clip.bin"
    p.write_bytes(_bytes(3_000_000, b"clip"))
    return p, hashlib.sha256(p.read_bytes()).hexdigest()


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def s3_store():
    pytest.importorskip("moto")
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "moto.server", "-p", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            break
        except urllib.error.HTTPError:
            break
        except OSError:
            time.sleep(0.1)
    st = storage.S3Store("creatoros-test", f"http://127.0.0.1:{port}", "test", "test", region="us-east-1")
    st.s3.create_bucket(Bucket="creatoros-test")
    yield st
    proc.terminate()
    proc.wait(10)


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path):
    if request.param == "local":
        return storage.LocalStore(tmp_path / "files", b"k" * 32)
    return request.getfixturevalue("s3_store")


def test_keys_are_content_hashes_inside_the_workspace(two_workspaces):
    a = two_workspaces[0]["ws"]
    sha = "ab" + "0" * 62
    assert storage.key_for(a, sha) == f"ws/{a}/ab/{sha}"
    for bad in ("AB" + "0" * 62, "0" * 63, "../../etc/passwd"):
        with pytest.raises(storage.StorageError):
            storage.key_for(a, bad)


def test_put_is_idempotent_verifies_and_records(conn, two_workspaces, store, sample):
    a, b = two_workspaces[0]["ws"], two_workspaces[1]["ws"]
    path, sha = sample
    assert store.put_file(a, path) == (sha, 3_000_000)
    assert store.put_file(a, path) == (sha, 3_000_000)           # same bytes, stored once
    assert store.exists(a, sha) and not store.exists(b, sha)       # another workspace's prefix is empty
    with db.tenant(conn, a):
        assert storage.register(conn, store, a, sha, "video/mp4") == 3_000_000
        storage.register(conn, store, a, sha, "video/mp4")
        assert conn.execute("select count(*) as n from stored_file where sha256 = %s", (sha,)).fetchone()["n"] == 1
    with db.tenant(conn, b):
        assert not storage.known(conn, sha)


def test_bytes_that_do_not_match_their_name_are_deleted_and_refused(conn, two_workspaces, store, tmp_path):
    a = two_workspaces[0]["ws"]
    wrong = hashlib.sha256(b"what it should have been").hexdigest()
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"something else")
    if isinstance(store, storage.LocalStore):                     # plant a corrupt object, as a fault would
        p = store._path(a, wrong)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(bad.read_bytes())
    else:
        store.s3.put_object(Bucket=store.bucket, Key=storage.key_for(a, wrong), Body=bad.read_bytes())
    with pytest.raises(storage.StorageError):
        with db.tenant(conn, a):
            storage.register(conn, store, a, wrong)
    assert not store.exists(a, wrong)
    with db.tenant(conn, a):
        assert not storage.known(conn, wrong)


def test_worker_round_trip_through_signed_links(two_workspaces, store, sample, tmp_path, server_for_store):
    a = two_workspaces[0]["ws"]
    path, sha = sample
    store = server_for_store(store)
    runtime.upload(store.upload_url(a, sha, 3_000_000), str(path))
    out = tmp_path / "back.bin"
    assert runtime.download(store.download_url(a, sha), str(out), sha) == 3_000_000
    with pytest.raises(ValueError):                               # a worker refuses bytes that do not match
        runtime.download(store.download_url(a, sha), str(tmp_path / "x.bin"), "0" * 64)


def test_local_links_are_bound_to_method_file_size_and_time(two_workspaces, sample, tmp_path, server_for_store):
    a, b = two_workspaces[0]["ws"], two_workspaces[1]["ws"]
    path, sha = sample
    st = server_for_store(storage.LocalStore(tmp_path / "files2", b"s" * 32))
    st.put_file(a, path)
    good = st.download_url(a, sha)
    def code(url, method="GET", data=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method=method, data=data), timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
    assert code(good) == 200
    assert code(good.replace(str(a), str(b))) == 403              # another workspace
    assert code(good.replace("s=", "s=x")) == 403                 # tampered signature
    assert code(st.download_url(a, sha, ttl=-1)) == 403           # expired
    assert code(good, "PUT", b"x") == 403                         # a download link cannot upload
    other = hashlib.sha256(b"short").hexdigest()
    assert code(st.upload_url(a, other, 5), "PUT", b"lies!") == 400   # bytes do not match the signed hash
    assert not st.exists(a, other)


@pytest.fixture()
def server_for_store(dsn):
    """Runs the control plane with a local store when the store is local; S3 needs no server."""
    procs = []

    def start(store):
        if not isinstance(store, storage.LocalStore):
            return store
        port = _free_port()
        env = {**os.environ, "CREATOROS_DSN": dsn, "CREATOROS_FILES_DIR": str(store.root),
               "CREATOROS_FILES_SECRET": store.secret.decode()}
        p = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "creatoros.api:app_from_env",
                              "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"], env=env)
        procs.append(p)
        url = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(url + "/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        return storage.LocalStore(store.root, store.secret, base_url=url)

    yield start
    for p in procs:
        p.terminate()
        p.wait(10)
