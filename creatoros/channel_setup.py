"""Set up channels in CreatorOS from a prepared file (run inside the CreatorOS container on the PC).

    python -m creatoros.channel_setup FILE.json

For each channel named in the file: records its preset (identity, voice, tempo, length, clip rules and the rules all
channels share) under profile.creatoros, keeping everything else on the channel; sets the weekly upload target; and
adds its ideas to the inbox. UPDATE.cmd runs it, so a changed preset replaces the saved one. Safe to run twice: what is
already saved is not written again, and existing ideas (same channel and title) are skipped.
It never creates or connects a YouTube channel, and never changes a channel's status.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys

from psycopg.types.json import Jsonb

from . import audit, db
from .jobs import _workspaces
from .planning import capacity, ideas

ACTOR = ("step", "channel-setup")
# Written by earlier versions of the file and no longer true: the preset or the weekly winning template decides these now.
RETIRED = ("lane", "format", "titles", "thumbnails", "cadence", "copyright", "tempo_note", "voice_source")


def preset(spec: dict, c: dict) -> dict:
    """What CreatorOS holds for one channel of the file: its own settings and the rules all four share."""
    return {**c["creatoros"], **({"shared": spec["shared"]} if spec.get("shared") else {})}


def run(dsn, path) -> list[str]:
    spec = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    ws = _workspaces(dsn)[0]
    out = []
    with db.connect(dsn) as conn, db.tenant(conn, ws):
        for c in spec["channels"]:
            ch = conn.execute("select id, profile from channel where lower(name) = lower(%s)", (c["name"],)).fetchone()
            if ch is None:
                out.append(f"{c['name']}: not in CreatorOS (skipped; channels are never created here)")
                continue
            old = (ch["profile"] or {}).get("creatoros") or {}
            new = {**{k: v for k, v in old.items() if k not in RETIRED}, **preset(spec, c)}
            per_week = int(c["creatoros"].get("uploads_per_week_now", 3))
            t = conn.execute("select uploads_per_week from channel_target where channel_id = %s", (ch["id"],)).fetchone()
            changed = new != old or t is None or t["uploads_per_week"] != per_week
            if new != old:
                conn.execute("update channel set profile = %s where id = %s", (Jsonb({**(ch["profile"] or {}), "creatoros": new}), ch["id"]))
            if t is None or t["uploads_per_week"] != per_week:
                capacity.set_target(conn, ch["id"], per_week, actor=ACTOR)
            added = 0
            for i in c["ideas"]:
                if conn.execute("select 1 from idea where channel_id = %s and lower(working_title) = lower(%s)",
                                (ch["id"], i["working_title"])).fetchone():
                    continue
                ideas.create(conn, actor=ACTOR, channel_id=ch["id"], **i)
                added += 1
            if changed or added:
                audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="channel.setup", subject=str(ch["id"]),
                             detail={"pipeline": c["creatoros"].get("pipeline"), "ideas_added": added, "uploads_per_week": per_week,
                                     "settings_changed": sorted(k for k in {*old, *new} if old.get(k) != new.get(k))})
            out.append(f"{c['name']}: {'settings saved' if changed else 'settings already up to date'}, {added} idea(s) added, target {per_week} a week")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print("\n".join(run(os.environ["CREATOROS_DSN"], sys.argv[1])))
