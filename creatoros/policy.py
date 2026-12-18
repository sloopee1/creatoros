"""Policy engine skeleton (blueprint v2: one engine for permissions, budgets and platform rules).

Every action that matters asks `decide` first. The answer is allow, deny or needs_approval,
and every answer is stored with the inputs it was made from. An action no rule speaks for is
denied. Rules live in code; the `policy_rule` table records which rule versions are in force
so a stored decision can always be traced to the rule text that produced it.
"""
from __future__ import annotations

import dataclasses
from typing import Callable

import psycopg
from psycopg.types.json import Jsonb

from . import finance
from .db import Refused

ALLOW, DENY, NEEDS_APPROVAL = "allow", "deny", "needs_approval"


class PolicyDenied(Refused):
    """The action is refused. The refusal itself is kept on record even though the action is undone."""

    def __init__(self, decision: "Decision", stored_inputs: dict, actor: tuple[str, str], channel_id=None):
        super().__init__("; ".join(decision.reasons))
        self.decision = decision
        self._stored = (stored_inputs, actor, channel_id)

    def after_rollback(self, conn: psycopg.Connection) -> None:
        inputs, actor, channel_id = self._stored
        try:
            with conn.transaction():
                _store(conn, self.decision, inputs, actor, channel_id)
        except psycopg.errors.ForeignKeyViolation:
            # The channel was created inside the action that was just undone.
            _store(conn, self.decision, inputs, actor, None)
        if self.decision.action == "spend.commit" and any(k.startswith("spend.budget") for k in self.decision.rule_keys):
            from . import notifications
            month = conn.execute("select to_char(now(), 'YYYY-MM') as m").fetchone()["m"]
            notifications.emit(conn, kind="budget.warning", severity="action", title="A spend was refused: over budget",
                               body="; ".join(self.decision.reasons), dedupe_key=f"budget:{month}:refused")


@dataclasses.dataclass(frozen=True)
class Decision:
    action: str
    outcome: str
    reasons: tuple[str, ...]
    rule_keys: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Rule:
    key: str
    version: int
    summary: str
    applies: Callable[[str], bool]
    judge: Callable[[psycopg.Connection, str, dict], tuple[str, str] | None]


def _stop_switch_engaged(conn: psycopg.Connection, channel_id) -> bool:
    row = conn.execute(
        "select state from stop_switch where channel_id is null order by created_at desc, id desc limit 1"
    ).fetchone()
    if row and row["state"] == "engaged":
        return True
    if channel_id is not None:
        row = conn.execute(
            "select state from stop_switch where channel_id = %s order by created_at desc, id desc limit 1",
            (channel_id,),
        ).fetchone()
        return bool(row and row["state"] == "engaged")
    return False


def _judge_stop(conn, action, ctx):
    if action == "stop_switch.release":
        return None
    if _stop_switch_engaged(conn, ctx.get("channel_id")):
        return DENY, "the stop switch is engaged"
    return None


def _judge_spend(conn, action, ctx):
    amount, currency = ctx.get("amount_micros"), ctx.get("currency")
    if not isinstance(amount, int) or amount < 0 or not isinstance(currency, str):
        return DENY, "a spend needs a whole amount_micros and a currency"
    if finance.current_cap(conn, currency) is None:
        return DENY, f"no monthly budget is set in {currency}, so nothing paid is authorised"
    room = finance.headroom(conn, currency)
    if amount > room:
        return DENY, f"spend of {amount} micros exceeds the {room} micros left this month"
    return ALLOW, "inside the monthly budget"


def _judge_publish(conn, action, ctx):
    return DENY, "publishing is not built before phase 6 and always needs a recorded consent"


def _judge_youtube_connect(conn, action, ctx):
    return DENY, "no publishing connection exists before phase 6; read access uses youtube.connect.read"


READ_SCOPES = frozenset({"https://www.googleapis.com/auth/youtube.readonly",
                         "https://www.googleapis.com/auth/yt-analytics.readonly"})


def _judge_youtube_read(conn, action, ctx):
    scopes = set(ctx.get("scopes") or [])
    if not scopes or not scopes <= READ_SCOPES:
        return DENY, f"a read connection may ask only for {sorted(READ_SCOPES)}"
    if ctx.get("role") != "owner":
        return DENY, "only the workspace owner connects a channel"
    consent = conn.execute(
        "select kind from consent_record where action_class = 'youtube.connect.read'"
        " and (expires_at is null or expires_at > now()) order by created_at desc limit 1").fetchone()
    if consent is None or consent["kind"] != "grant":
        return NEEDS_APPROVAL, ("the owner records consent for read connections once the account security"
                                " checklist (Phase 0 test H) is done")
    return ALLOW, "read-only scopes, owner, consent on record"


def _judge_read(conn, action, ctx):
    return ALLOW, "reads inside the caller's own workspace"


# Order matters: the first rule that gives a verdict decides, and the stop switch is asked first.
RULES: tuple[Rule, ...] = (
    Rule("stop_switch", 1, "An engaged stop switch denies every action except its own release.",
         lambda a: True, _judge_stop),
    Rule("spend.budget", 1, "A paid action must fit the monthly budget. No budget means no spend.",
         lambda a: a == "spend.commit", _judge_spend),
    Rule("publish.closed", 1, "No publishing action is allowed in this phase.",
         lambda a: a.startswith("publish."), _judge_publish),
    Rule("youtube.connect.closed", 2, "No publishing connection, and no connection of unspecified kind.",
         lambda a: a in ("youtube.connect", "youtube.connect.publish"), _judge_youtube_connect),
    Rule("youtube.connect.read", 1, "Read-only connections: read scopes only, by the owner, after recorded consent.",
         lambda a: a == "youtube.connect.read", _judge_youtube_read),
    Rule("read.own_workspace", 1, "Reading inside the caller's workspace is allowed.",
         lambda a: a.startswith("read."), _judge_read),
)
DEFAULT_RULE = Rule("default.deny", 1, "An action no rule speaks for is denied.", lambda a: True,
                    lambda c, a, x: (DENY, "no rule allows this action"))


def seed_rules(conn: psycopg.Connection, *, author_kind: str, author_ref: str) -> None:
    """Record the rule versions in force for the current workspace. Safe to run again."""
    for rule in RULES + (DEFAULT_RULE,):
        conn.execute(
            "insert into policy_rule (workspace_id, rule_key, version, summary, author_kind, author_ref)"
            " values (app_workspace(), %s, %s, %s, %s, %s) on conflict do nothing",
            (rule.key, rule.version, rule.summary, author_kind, author_ref),
        )


def decide(conn: psycopg.Connection, *, action: str, actor_kind: str, actor_ref: str,
           context: dict | None = None) -> Decision:
    """Judge one action for the current workspace and store the decision. Call inside `tenant()`."""
    ctx = dict(context or {})
    verdict, rule = None, DEFAULT_RULE
    for candidate in RULES:
        if candidate.applies(action):
            verdict = candidate.judge(conn, action, ctx)
            if verdict is not None:
                rule = candidate
                break
    if verdict is None:
        verdict = DEFAULT_RULE.judge(conn, action, ctx)
    outcome, reason = verdict
    decision = Decision(action, outcome, (reason,), (f"{rule.key}@{rule.version}",))
    _store(conn, decision, _storable(ctx), (actor_kind, actor_ref), ctx.get("channel_id"))
    return decision


def _storable(ctx: dict) -> dict:
    return {k: (str(v) if k.endswith("_id") and v is not None else v) for k, v in ctx.items()}


def _store(conn: psycopg.Connection, decision: Decision, inputs: dict, actor: tuple[str, str], channel_id) -> None:
    conn.execute(
        "insert into policy_decision (workspace_id, action, outcome, reasons, rule_keys, inputs, channel_id,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s)",
        (decision.action, decision.outcome, list(decision.reasons), list(decision.rule_keys), Jsonb(inputs),
         channel_id, actor[0], actor[1]),
    )


def enforce(conn: psycopg.Connection, *, action: str, actor_kind: str, actor_ref: str,
            context: dict | None = None) -> Decision:
    """Like `decide`, but a refusal stops the caller: its work is undone and only the refusal is kept."""
    decision = decide(conn, action=action, actor_kind=actor_kind, actor_ref=actor_ref, context=context)
    if decision.outcome != ALLOW:
        ctx = dict(context or {})
        raise PolicyDenied(decision, _storable(ctx), (actor_kind, actor_ref), ctx.get("channel_id"))
    return decision


def commit_spend(conn: psycopg.Connection, *, provider: str, item: str, amount_micros: int, currency: str,
                 basis: str, actor_kind: str, actor_ref: str, channel_id=None, run_ref: str | None = None) -> Decision:
    """Check the budget and write the cost row as one step, so two spends cannot both slip under the cap."""
    conn.execute("select pg_advisory_xact_lock(hashtextextended(app_workspace()::text, 7002))")
    decision = enforce(conn, action="spend.commit", actor_kind=actor_kind, actor_ref=actor_ref,
                       context={"amount_micros": amount_micros, "currency": currency, "provider": provider,
                                "item": item, "channel_id": channel_id})
    finance.record_cost(conn, provider=provider, item=item, amount_micros=amount_micros, currency=currency,
                        basis=basis, author_kind=actor_kind, author_ref=actor_ref, channel_id=channel_id,
                        run_ref=run_ref)
    cap = finance.current_cap(conn, currency)
    if cap:
        used = finance.month_spend(conn, currency)
        for pct in (80, 100):
            if used * 100 >= cap * pct:
                from . import notifications
                month = conn.execute("select to_char(now(), 'YYYY-MM') as m").fetchone()["m"]
                notifications.emit(conn, kind="budget.warning", severity="action" if pct == 80 else "problem",
                                   title=f"{pct}% of this month's {currency} budget is used",
                                   body=f"{used / 1e6:.2f} of {cap / 1e6:.2f} {currency}",
                                   dedupe_key=f"budget:{month}:{currency}:{pct}")
    return decision
