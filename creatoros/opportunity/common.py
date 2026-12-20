"""Shared helpers: policy checks, events, channel visibility, confidence from counts."""
from __future__ import annotations

import math
import uuid

from psycopg.types.json import Jsonb

from .. import audit, auth, policy

LOW_N = 3          # fewer resolved observations than this: "insufficient evidence", whatever the rate looks like


class OpportunityError(ValueError):
    pass


def ask(conn, action, actor, **ctx):
    """The central policy engine decides; a refusal raises policy.PolicyDenied and is audited by it."""
    ctx = {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in ctx.items()}
    return policy.enforce(conn, action=action, actor_kind=actor[0], actor_ref=actor[1], context=ctx)


def log(conn, table, key, subject_id, kind, actor, **cols):
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    vals = [Jsonb(v) if isinstance(v, (dict, list)) else v for v in cols.values()]
    conn.execute(f"insert into {table} (workspace_id, {key}, kind{', ' + names if cols else ''}, author_kind, author_ref)"
                 f" values (app_workspace(), %s, %s{', ' + marks if cols else ''}, %s, %s)", (subject_id, kind, *vals, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"{table}.{kind}", subject=str(subject_id),
                 detail={k: v for k, v in cols.items() if k != "before"})


def visible_channels(conn, actor) -> set | None:
    """Channels a person may see; None means every channel (system steps inside a workspace)."""
    if actor[0] != "person":
        return None
    return {c["id"] for c in auth.channels_for(conn, actor[1])}


def can_see(conn, actor, channel_id) -> bool:
    if channel_id is None:
        return True
    vis = visible_channels(conn, actor)
    return vis is None or uuid.UUID(str(channel_id)) in vis


def wilson(k: int, n: int, z: float = 1.96):
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0, c - h), 3), round(min(1, c + h), 3)]


def confidence_from_counts(supports: int, contradicts: int) -> dict:
    """A label from how often a rule held. Fewer than LOW_N resolved cases is insufficient evidence."""
    n = supports + contradicts
    if n < LOW_N:
        return {"supports": supports, "contradicts": contradicts, "n": n, "rate": None, "interval": wilson(supports, n),
                "label": "insufficient evidence", "why": f"{n} resolved case(s); at least {LOW_N} are needed before any label"}
    rate = supports / n
    iv = wilson(supports, n)
    label = "high" if iv[0] >= 0.6 else "low" if iv[1] <= 0.5 else "medium"
    return {"supports": supports, "contradicts": contradicts, "n": n, "rate": round(rate, 3), "interval": iv, "label": label,
            "why": f"held {supports} of {n} times; 95% interval {iv[0]}-{iv[1]} (Wilson)"}
