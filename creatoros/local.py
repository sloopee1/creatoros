"""First start on a single machine (the PC kit): create the owner's workspace once and bring in the
control room's channels and published videos. Safe to run on every start; it does nothing the second time.

    python -m creatoros.local bootstrap        (reads CREATOROS_DSN, CREATOROS_OWNER_EMAIL, CREATOROS_SNAPSHOT)
"""
from __future__ import annotations

import os
import sys

from . import db, identity, importer, ledger


def bootstrap(dsn: str, owner_email: str, snapshot: str | None) -> str:
    with db.admin_connect(dsn) as c:   # is there a workspace yet? (the one cross-workspace read, once at start)
        row = c.execute("select id from workspace order by created_at limit 1").fetchone()
    if row:
        return f"workspace {row['id']} already exists; nothing to do"
    with db.connect(dsn) as conn:
        ws, owner = identity.create_workspace(conn, name="Hamdan", owner_email=owner_email, owner_name="Owner")
        msg = f"created workspace {ws} with owner {owner_email}"
        if snapshot and os.path.exists(snapshot):
            res = importer.import_control_room(conn, ws, snapshot, actor=str(owner))
            with db.tenant(conn, ws):
                pubs = ledger.import_published_from_control_room(conn, actor=str(owner))
            msg += f"; imported the control room ({res['inserted']} records, {pubs['recorded']} published videos)"
    return msg


if __name__ == "__main__":
    if sys.argv[1:] != ["bootstrap"]:
        sys.exit("usage: python -m creatoros.local bootstrap")
    print(bootstrap(os.environ["CREATOROS_DSN"], os.environ["CREATOROS_OWNER_EMAIL"].strip().lower(),
                    os.environ.get("CREATOROS_SNAPSHOT")))
