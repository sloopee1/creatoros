"""Cost ledger and budget (blueprint v2, sections 10 and 18).

Money is whole micro-dollars (one millionth of a currency unit) with a currency code.
Every cost row says whether it was measured or estimated. With no budget on record the
headroom is zero, so nothing paid is allowed until a person sets one.
"""
from __future__ import annotations

import datetime as dt

import psycopg

MICROS = 1_000_000


def to_micros(amount: str) -> int:
    """'1.25' -> 1_250_000. Takes text, never a float, so no rounding can creep in."""
    whole, _, frac = amount.strip().partition(".")
    if not (whole.isdigit() and (frac.isdigit() or frac == "") and len(frac) <= 6):
        raise ValueError(f"not a money amount with at most six decimals: {amount!r}")
    return int(whole) * MICROS + int(frac.ljust(6, "0") or 0)


def month_start(now: dt.datetime | None = None) -> dt.datetime:
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def set_budget(conn: psycopg.Connection, *, cap_micros: int, currency: str, author_kind: str, author_ref: str) -> None:
    """Record a new monthly cap. Budgets are versioned: this adds a row and changes none."""
    conn.execute(
        "insert into budget (workspace_id, period, cap_micros, currency, author_kind, author_ref)"
        " values (app_workspace(), 'month', %s, %s, %s, %s)",
        (cap_micros, currency, author_kind, author_ref),
    )


def current_cap(conn: psycopg.Connection, currency: str) -> int | None:
    row = conn.execute(
        "select cap_micros from budget where period = 'month' and currency = %s and effective_from <= now()"
        " order by effective_from desc, created_at desc limit 1",
        (currency,),
    ).fetchone()
    return row["cap_micros"] if row else None


def month_spend(conn: psycopg.Connection, currency: str, now: dt.datetime | None = None) -> int:
    row = conn.execute(
        "select coalesce(sum(amount_micros), 0)::bigint as total from cost_entry"
        " where currency = %s and occurred_at >= %s",
        (currency, month_start(now)),
    ).fetchone()
    return row["total"]


def headroom(conn: psycopg.Connection, currency: str) -> int:
    """What may still be spent this month. Zero when no budget has been set."""
    cap = current_cap(conn, currency)
    if cap is None:
        return 0
    return max(0, cap - month_spend(conn, currency))


def record_cost(conn: psycopg.Connection, *, provider: str, item: str, amount_micros: int, currency: str,
                basis: str, author_kind: str, author_ref: str, channel_id=None, run_ref: str | None = None) -> None:
    conn.execute(
        "insert into cost_entry (workspace_id, provider, item, amount_micros, currency, basis, channel_id, run_ref,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (provider, item, amount_micros, currency, basis, channel_id, run_ref, author_kind, author_ref),
    )
