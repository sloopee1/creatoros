"""PC kit helpers for Phase 3 (run inside the CreatorOS container).

    python -m creatoros.production.demo worker-token TOKEN_FILE   first start: register the PC worker once
    python -m creatoros.production.demo run                        make the test episode and start both test productions
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

from .. import broker, db, storage
from ..jobs import _workspaces
from . import engine, pipeline

FIX = pathlib.Path(os.environ.get("CREATOROS_FIXTURES", "/app/phase3/fixtures"))
DATA = os.environ.get("CREATOROS_DATA", "/data")


def _store():
    """The same store CreatorOS uses. `docker compose exec` does not inherit start.sh's settings,
    so fall back to where start.sh keeps them."""
    d = os.environ.get("CREATOROS_FILES_DIR") or os.path.join(os.environ.get("CREATOROS_DATA", DATA), "files")
    secret = os.environ.get("CREATOROS_FILES_SECRET")
    if not secret:
        with open(os.path.join(os.environ.get("CREATOROS_DATA", DATA), "files-secret")) as f:
            secret = f.read().strip()
    return storage.LocalStore(d, secret.encode())


def worker_token(dsn, path):
    if os.path.exists(path):
        return "worker already registered"
    ws = _workspaces(dsn)[0]
    with db.connect(dsn) as conn, db.tenant(conn, ws):
        _, token = broker.register_worker(conn, name="this PC", kind="home", actor_ref="pc-kit")
    tmp = path + ".part"
    with open(tmp, "w") as f:
        f.write(token)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return "registered the PC worker"


def run(dsn):
    store = _store()
    ws = _workspaces(dsn)[0]
    film = os.path.join(DATA, "keeper.mp4")
    if not os.path.exists(film):
        subprocess.run([sys.executable, str(FIX / "make_source_film.py"), film], check=True)
    out = []
    with db.connect(dsn) as conn:
        with db.tenant(conn, ws):
            for n in ("clip_commentary", "narrated_documentary"):
                engine.save_pipeline(conn, pipeline.load_builtin(n), actor=("step", "pc-kit"))
            sha, _ = storage.sha256_file(film)
            a = conn.execute("select id from asset where sha256 = %s and rights_basis = 'own_work'", (sha,)).fetchone()
            film_id = a["id"] if a else engine.register_asset(
                conn, store, ws, film, kind="video", title="The Keeper (test episode)", source="own_work",
                rights_basis="own_work", source_ref="phase3/fixtures/make_source_film.py", creator="CreatorOS test fixture",
                verified_by="pc-kit (made by code)", verified_note="Made by our own script; no third-party material",
                actor=("step", "pc-kit"))
            import json
            p1 = engine.start(conn, store, ws, pipeline="clip_commentary", title="PC test: The Keeper Was Lying",
                              script=(FIX / "clip_commentary_script.txt").read_text(), assets={"film": film_id},
                              actor=("step", "pc-kit"))
            p2 = engine.start(conn, store, ws, pipeline="narrated_documentary", title="PC test: How One Lens Changed Every Lighthouse",
                              script=(FIX / "documentary_script.txt").read_text(),
                              research=json.loads((FIX / "documentary_research.json").read_text()), actor=("step", "pc-kit"))
        out = [f"http://localhost:8000/review/{p1}", f"http://localhost:8000/review/{p2}"]
    return "started two test productions; they render on this PC now. Watch: http://localhost:8000/productions\n" + "\n".join(out)


if __name__ == "__main__":
    dsn = os.environ["CREATOROS_DSN"]
    if sys.argv[1:2] == ["worker-token"]:
        print(worker_token(dsn, sys.argv[2]))
    elif sys.argv[1:2] == ["run"]:
        print(run(dsn))
    else:
        sys.exit(__doc__)
