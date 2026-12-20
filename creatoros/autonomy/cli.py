"""Advance one supervised run from the command line (the orchestrator side; the same call a schedule makes).

    python -m creatoros.autonomy.cli advance <workspace> <run> <worker> --store <dir>

The database address comes from CREATOROS_DSN and the storage secret from CREATOROS_FILES_SECRET, never from
arguments, so neither shows in a process list. Workers never run this: it holds a database connection.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .. import db, storage
from . import runs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="creatoros.autonomy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("advance")
    a.add_argument("workspace")
    a.add_argument("run")
    a.add_argument("worker")
    a.add_argument("--store", required=True)
    args = ap.parse_args(argv)
    dsn = os.environ["CREATOROS_DSN"]
    store = storage.LocalStore(args.store, os.environ["CREATOROS_FILES_SECRET"].encode())
    with db.connect(dsn) as conn:
        out = runs.advance(conn, store, args.workspace, args.run, args.worker)
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
