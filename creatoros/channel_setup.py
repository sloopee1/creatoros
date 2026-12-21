"""Set up channels in CreatorOS from a prepared file (run inside the CreatorOS container on the PC).

    python -m creatoros.channel_setup FILE.json

For each channel named in the file: records its CreatorOS settings (pipeline, voice, format, title, thumbnail and
copyright rules) under profile.creatoros, keeping everything imported from the control room; sets the weekly upload
target; and adds its ideas to the inbox. Safe to run twice: existing ideas (same channel and title) are skipped.
It never creates or connects a YouTube channel, and never changes a channel's status.
"""
from __future__ import annotations

import json
import os
import sys

from psycopg.types.json import Jsonb

from . import audit, db
from .jobs import _workspaces
from .planning import capacity, ideas

ACTOR = ("step", "channel-setup")


def run(dsn, path) -> list[str]:
    spec = json.load(open(path))
    ws = _workspaces(dsn)[0]
    out = []
    with db.connect(dsn) as conn, db.tenant(conn, ws):
        for c in spec["channels"]:
            ch = conn.execute("select id, profile from channel where lower(name) = lower(%s)", (c["name"],)).fetchone()
            if ch is None:
                out.append(f"{c['name']}: not in CreatorOS (skipped; channels are never created here)")
                continue
            prof = {**(ch["profile"] or {}), "creatoros": c["creatoros"]}
            conn.execute("update channel set profile = %s where id = %s", (Jsonb(prof), ch["id"]))
            per_week = int(c["creatoros"].get("uploads_per_week_now", 3))
            capacity.set_target(conn, ch["id"], per_week, actor=ACTOR)
            added = 0
            for i in c["ideas"]:
                if conn.execute("select 1 from idea where channel_id = %s and lower(working_title) = lower(%s)",
                                (ch["id"], i["working_title"])).fetchone():
                    continue
                ideas.create(conn, actor=ACTOR, channel_id=ch["id"], **i)
                added += 1
            audit.append(conn, actor_kind=ACTOR[0], actor_ref=ACTOR[1], action="channel.setup", subject=str(ch["id"]),
                         detail={"pipeline": c["creatoros"].get("pipeline"), "ideas_added": added, "uploads_per_week": per_week})
            out.append(f"{c['name']}: settings saved, {added} idea(s) added, target {per_week} a week")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print("\n".join(run(os.environ["CREATOROS_DSN"], sys.argv[1])))
