"""Start a real episode on the PC (run inside the CreatorOS container, as the owner).

    python -m creatoros.production.episode import DIR SOURCE_NOTE      register every video in DIR as commentary footage
    python -m creatoros.production.episode start SCRIPT TITLE CHANNEL [VOICE [1080]]

Footage arrives from the separate clip process outside CreatorOS; this only registers files already on the PC.
Each clip is held on a commentary basis (fair dealing for criticism or review). That basis is never sufficient on
its own: the video stays blocked from approval until the owner records a documented exception for each clip in the
review page. Nothing here uploads or publishes.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys

from .. import db
from ..jobs import _workspaces
from . import engine, pipeline
from .demo import _store

VIDEO = {".mp4", ".mkv", ".webm", ".mov"}


def _owner(conn):
    r = conn.execute("select user_id from membership where role = 'owner' and revoked_at is null order by created_at limit 1").fetchone()
    if r is None:
        raise SystemExit("no owner in this workspace")
    return ("person", str(r["user_id"]))


def key_for(path: pathlib.Path) -> str:
    """The script's name for a clip: its file name without extension, letters, digits and _ only."""
    return re.sub(r"[^A-Za-z0-9_]", "_", path.stem.split(".")[0])


def youtube_id(path: pathlib.Path) -> str:
    """The upload a clip was cut from, when its file name says so: ID.mp4 (the video) or ID__part.mp4 (excerpts of it)."""
    m = re.fullmatch(r"([A-Za-z0-9_-]{11})(?:__.*)?", path.stem.split(".")[0])
    return m.group(1) if m else ""


def register(conn, store, ws, path: pathlib.Path, note: str, actor) -> str:
    """One clip file as a commentary asset. The same file is registered once."""
    from .. import storage
    sha, _ = storage.sha256_file(str(path))
    a = conn.execute("select id from asset where sha256 = %s", (sha,)).fetchone()
    if a:
        return str(a["id"])
    yt = youtube_id(path)
    return str(engine.register_asset(
        conn, store, ws, str(path), kind="video", title=path.stem, source="show_footage",
        rights_basis="commentary_claim", source_ref=(f"https://www.youtube.com/watch?v={yt}" if yt else path.name),
        creator="rights holder's official upload", restrictions="commentary use only: short clips, credited, with analysis",
        verified_note=note, actor=actor))


def used_keys(script: str) -> set[str]:
    return set(re.findall(r"from=([A-Za-z0-9_]+)", script)) | {
        k for r in re.findall(r'ranges="([^"]*)"', script) for k in re.findall(r"([A-Za-z0-9_]+)@", r)}


def import_dir(dsn, folder: str, note: str) -> dict:
    store = _store()
    ws = _workspaces(dsn)[0]
    with db.connect(dsn) as conn, db.tenant(conn, ws):
        actor = _owner(conn)
        out = {key_for(p): register(conn, store, ws, p, note, actor) for p in sorted(pathlib.Path(folder).iterdir()) if p.suffix.lower() in VIDEO}
    pathlib.Path(folder, "assets.json").write_text(json.dumps(out, indent=1))
    return out


def look(profile: dict | None) -> dict:
    """The finishing-edit settings of a channel (profile.creatoros.finish). Every episode is finished unless it says off."""
    f = ((profile or {}).get("creatoros") or {}).get("finish") or {}
    return {"finish": f.get("on", True) is not False, "standin_check": True, **{k: f[k] for k in ("accent", "second", "paper", "theme", "ground", "highlight", "edge", "counter", "board", "music") if k in f}}


def launch(conn, store, ws, *, script: str, assets: dict, title: str, channel: str, actor, voice: str = "elevenlabs_prepaid", params: dict | None = None):
    """Start the production. The narration voice comes from the channel's CreatorOS settings (profile.creatoros.voice)."""
    used = used_keys(script)
    missing = used - set(assets)
    if missing:
        raise SystemExit(f"the script names clips that were not imported: {sorted(missing)}")
    ch = conn.execute("select id, profile from channel where lower(name) = lower(%s)", (channel,)).fetchone()
    if ch is None:
        raise SystemExit(f"no channel called {channel!r}")
    spec = ((ch["profile"] or {}).get("creatoros") or {}).get("voice")
    if voice == "elevenlabs_prepaid" and not spec:
        raise SystemExit(f"{channel} has no voice chosen in its CreatorOS settings; nothing was started")
    body = pipeline.load_builtin("clip_commentary")
    engine.save_pipeline(conn, body, actor=("step", "pc-kit"))
    return engine.start(conn, store, ws, pipeline="clip_commentary", version=body["version"], title=title, script=script, assets={k: assets[k] for k in used},
                        params={"voice_provider": voice, **({"voice": spec} if spec else {}), **look(ch["profile"]), **(params or {})}, channel_id=ch["id"], actor=actor)


def start(dsn, script_path: str, title: str, channel: str, voice: str = "elevenlabs_prepaid", assets_json: str | None = None,
          params: dict | None = None) -> str:
    script = pathlib.Path(script_path).read_text()
    assets = json.loads(pathlib.Path(assets_json or pathlib.Path(script_path).with_name("assets.json")).read_text())
    ws = _workspaces(dsn)[0]
    with db.connect(dsn) as conn, db.tenant(conn, ws):
        pid = launch(conn, _store(), ws, script=script, assets=assets, title=title, channel=channel, actor=_owner(conn), voice=voice, params=params)
    return f"started: http://localhost:8000/review/{pid}"


if __name__ == "__main__":
    dsn = os.environ["CREATOROS_DSN"]
    a = sys.argv[1:]
    if a[:1] == ["import"] and len(a) >= 3:
        r = import_dir(dsn, a[1], " ".join(a[2:]))
        print(f"registered {len(r)} clips; keys: {', '.join(r)}")
    elif a[:1] == ["start"] and len(a) >= 4:
        size = {"width": 1920, "height": 1080} if a[5:6] == ["1080"] else None
        print(start(dsn, a[1], a[2], a[3], *(a[4:5]), params=size))
    else:
        sys.exit(__doc__)
