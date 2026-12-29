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
    requires: str = ""          # who must approve, when the outcome is needs_approval
    id: str = ""                # the stored policy_decision row, so later records can point at it


@dataclasses.dataclass(frozen=True)
class Rule:
    key: str
    version: int
    summary: str
    applies: Callable[[str], bool]
    judge: Callable[[psycopg.Connection, str, dict], tuple[str, str] | None]


def _stop_switch_engaged(conn: psycopg.Connection, channel_id) -> bool:
    return bool(conn.execute("select stop_engaged(%s::uuid) as s", (channel_id,)).fetchone()["s"])


def _judge_stop(conn, action, ctx):
    if action in ("stop_switch.release", "stop_switch.engage"):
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


PUBLISH_SCOPES = frozenset({"https://www.googleapis.com/auth/youtube.upload",
                            "https://www.googleapis.com/auth/youtube.force-ssl"})


def _judge_publish(conn, action, ctx):
    """Phase 6: every publishing action. Real uploads stay behind the publishing lock; every gate is one function."""
    if action in PERSON_ONLY:
        return _judge_person_only(conn, action, ctx)
    if action == "publish.package.create":
        return _judge_mode(conn, action, ctx)
    if action == "publish.job.cancel":
        if ctx.get("_actor_kind") == "person":
            return _judge_person_only(conn, "publish.job.create", ctx)
        return ALLOW, "the system may cancel a job it cannot run safely"
    if action in ("publish.execute", "publish.job.queue"):
        from .publishing import gates, jobs
        try:
            job = jobs.get(conn, ctx.get("job_id"))
        except Exception:
            return DENY, "no such upload job"
        if action == "publish.job.queue" and ctx.get("_actor_kind") != "person":
            return DENY, "only a person queues an upload"
        why = gates.check(conn, job)
        if why:
            return DENY, "; ".join(why)
        return ALLOW, ("simulated upload: every gate passed" if job["target"] == "simulator" else
                       "real upload: unlocked, approved, consented, channel and permission confirmed")
    return DENY, f"no publishing action named {action}"


def _judge_youtube_connect(conn, action, ctx):
    if action != "youtube.connect.publish":
        return DENY, "say which kind of connection: youtube.connect.read or youtube.connect.publish"
    if ctx.get("_actor_kind") != "person" or _role_of(conn, ctx.get("_actor_ref")) != "owner":
        return DENY, "only the workspace owner connects publishing"
    if set(ctx.get("scopes") or []) != PUBLISH_SCOPES:
        return DENY, f"a publishing connection asks for exactly {sorted(PUBLISH_SCOPES)}, separate from the read connection"
    ch = conn.execute("select youtube_channel_id from channel where id = %s", (ctx.get("channel_id"),)).fetchone()
    if ch is None or not ch["youtube_channel_id"]:
        return DENY, "connect the channel read-only first, so its YouTube identity is known before any publishing access"
    consent = conn.execute(
        "select kind from consent_record where action_class = 'youtube.connect.publish'"
        " and (expires_at is null or expires_at > now()) order by created_at desc limit 1").fetchone()
    if consent is None or consent["kind"] != "grant":
        return NEEDS_APPROVAL, "the owner records consent for publishing connections once Phase 0 test H is done"
    return ALLOW, "owner, publishing scopes only, channel identity known, consent on record"


# -- Phase 5: channel access, risk limits, operating modes, person-only decisions ---------------------------

MODES = ("manual", "assisted", "supervised", "restricted")
DEFAULT_MODE = "assisted"
# Preparing work: checks, analysis, local model calls, drafting a repair request. Changes nothing anyone sees.
PREPARE = frozenset({"review.run", "similarity.run", "disclosure.assess", "provider.call", "repair.request",
                     "frames.extract", "eval.run", "incident.internal", "publish.package.create",
                     "opportunity.suggest", "opportunity.evaluate", "rules.evaluate", "comparer.evaluate",
                     "derivative.plan", "variant.validate"})
# Consequential steps the system may run itself only in supervised (or restricted) mode, within an owner's
# authorisation; inside a supervised run (Phase 9) also only under a live batch consent that covers them.
CONSEQUENTIAL = frozenset({"production.start", "repair.apply", "autonomy.run.start"})
# Decisions only a person makes, in every mode. The value is the least role that may make it.
PERSON_ONLY = {
    "review.comment": "reviewer", "review.status": "reviewer", "finding.decide": "reviewer",
    "repair.update": "editor", "disclosure.decide": "editor", "warning.accept": "editor", "incident.record": "editor",
    "incident.update": "editor", "stop_switch.engage": "editor", "prompt.create": "editor", "eval.set.create": "editor",
    "video.approve": "owner", "video.reject": "owner", "video.request_changes": "owner", "video.defer": "owner",
    "rights.exception": "owner", "check.waive": "owner", "mode.change": "owner", "mode.authorise": "owner",
    "risk.limit.set": "owner", "stop_switch.release": "owner", "prompt.promote": "owner",
    "publish.unlock": "owner", "publish.lock": "editor", "publish.consent": "owner", "publish.package.approve": "owner",
    "publish.translation.approve": "editor", "publish.pace_exception": "owner", "publish.pace.set": "owner",
    "publish.job.create": "editor", "publish.manual.close": "reviewer", "publish.manual.update": "reviewer",
    "publish.quota.config": "owner",
    # Phase 7: pipeline editor, capture intake, burst workers, desktop-editor interchange.
    "pipeline.edit": "editor", "pipeline.save": "editor", "pipeline.activate": "owner", "pipeline.archive": "owner",
    "capture.ingest": "editor", "capture.segment": "editor", "burst.request": "owner", "burst.stop": "editor",
    "timeline.export": "editor", "timeline.import": "editor",
    # Phase 8: opportunity intelligence and experiments (planning only; nothing here creates channels or spends).
    "opportunity.create": "editor", "opportunity.evidence": "editor", "opportunity.status": "editor",
    "opportunity.compare": "editor", "revenue.record": "editor", "proposal.create": "editor", "proposal.review": "owner",
    "rules.set": "owner", "rules.decide": "owner", "trial.create": "editor", "trial.approve": "owner", "trial.update": "editor",
    "publication.match": "editor", "lesson.propose": "editor", "lesson.review": "reviewer", "lesson.approve": "owner", "lesson.adopt": "owner",
    "comparer.rule_change": "owner", "comparer.outcome": "reviewer",
    # Phase 9: derivatives, localisation and supervised autonomy. The system may plan, check and run authorised
    # steps; choosing, reviewing, approving and consenting stay with people.
    "derivative.decide": "editor", "localisation.plan": "editor", "localisation.translate": "editor",
    "glossary.edit": "editor", "voice.register": "editor", "voice.verify": "owner",
    "variant.language_review": "reviewer", "variant.title.approve": "owner", "variant.check.accept": "owner",
    "variant.subtitles.approve": "owner", "batch.consent": "owner", "batch.consent.revoke": "owner",
    "resource.limit.set": "owner", "intervention.resolve": "editor", "intervention.resolve.owner": "owner",
    "autonomy.run.cancel": "editor", "autonomy.run.resume": "editor",
    # Phase 14: the owner's controls on the Morning page. Letting videos be voiced by themselves is the owner's alone.
    "making.control": "editor", "making.plan": "owner", "making.voice": "owner",
    # Phase 18: the chat with Claude. What a card in it asks for is checked again under its own action.
    "chat.use": "owner",
}
SEVERITY_RANK = {"minor": 1, "major": 2, "critical": 3}
# Rights problems a person may accept with a documented decision. Anything else (unknown basis, rejected or
# expired rights, missing attribution, unregistered files) has no exception route.
EXCEPTIONABLE = frozenset({"commentary_claim_unverified"})


def _role_of(conn, user_ref):
    from . import auth
    try:
        return auth._role(conn, str(__import__("uuid").UUID(str(user_ref))))
    except ValueError:
        return None


def _judge_channel(conn, action, ctx):
    ch, kind, ref = ctx.get("channel_id"), ctx.get("_actor_kind"), ctx.get("_actor_ref")
    if ch is None or kind != "person" or action.startswith("read.") or action in ("stop_switch.engage",):
        return None
    if _role_of(conn, ref) is None:
        return None              # not a signed-in member: the person-only rule decides
    from . import auth
    if not auth.may_reach_channel(conn, ref, ch):
        return DENY, "this person has no access to that channel"
    return None


def _judge_risk(conn, action, ctx):
    ch = ctx.get("channel_id")
    rows = conn.execute(
        "select distinct on (coalesce(channel_id::text, '')) channel_id, kind, restricted_actions, trigger from risk_event"
        " where channel_id is null or channel_id = %s::uuid order by coalesce(channel_id::text, ''), created_at desc, id desc",
        (ch,)).fetchall()
    for r in rows:
        if r["kind"] == "threshold_reached" and action in r["restricted_actions"]:
            return DENY, f"risk limit reached ({r['trigger'].get('summary', 'see risk events')}); {action} is restricted"
    return None


def _mode(conn, channel_id, action):
    if channel_id is None:
        return DEFAULT_MODE
    r = conn.execute("select mode from channel_mode where channel_id = %s and action_type in (%s, '*')"
                     " order by (action_type = %s) desc, effective_from desc, created_at desc limit 1",
                     (channel_id, action, action)).fetchone()
    return r["mode"] if r and r["mode"] in MODES else DEFAULT_MODE


def _judge_mode(conn, action, ctx):
    kind = ctx.get("_actor_kind")
    mode = _mode(conn, ctx.get("channel_id"), action)
    if kind == "person":
        if action.startswith("autonomy."):
            from .identity import ROLE_RANK
            if ROLE_RANK.get(_role_of(conn, ctx.get("_actor_ref")) or "", 0) < ROLE_RANK["editor"]:
                return DENY, f"{action} needs the editor role"
        return ALLOW, f"{mode} mode: a person may {action}"
    if mode == "manual":
        return DENY, f"manual mode: only a person may {action}"
    if action in PREPARE:
        return ALLOW, f"{mode} mode: the system may prepare work ({action})"
    if mode == "assisted":
        return NEEDS_APPROVAL, f"assisted mode: {action} needs a person"
    if mode == "restricted" and not ctx.get("autonomy_run_id"):
        return DENY, f"restricted automation: the system may {action} only inside a supervised run under a batch consent"
    a = conn.execute("select * from mode_authorisation where channel_id = %s and action = %s and not revoked"
                     " order by created_at desc limit 1", (ctx.get("channel_id"), action)).fetchone()
    if a is None:
        if mode == "restricted":
            return DENY, f"restricted automation: {action} is not on this channel's authorised list"
        return NEEDS_APPROVAL, f"supervised mode, but {action} is not authorised for this channel"
    if SEVERITY_RANK.get(ctx.get("severity", "minor"), 3) > SEVERITY_RANK[a["max_severity"]]:
        return NEEDS_APPROVAL, f"supervised mode allows {action} only up to {a['max_severity']} severity"
    used = conn.execute("select count(*) as n from policy_decision where action = %s and channel_id = %s and outcome = 'allow'"
                        " and author_kind = 'step' and created_at >= date_trunc('day', now()) and coalesce(inputs->>'dry_run', '') <> 'true'",
                        (action, ctx.get("channel_id"))).fetchone()["n"]
    if used >= a["max_per_day"]:
        return NEEDS_APPROVAL, f"supervised mode: today's limit of {a['max_per_day']} {action} is used"
    return ALLOW, f"supervised mode: {action} authorised ({used + 1} of {a['max_per_day']} today)"


def _judge_sourcing_run(conn, action, ctx):
    """A sourcing run continues a production a person asked for. The system may start its revisions, and nothing else:
    same channel, run still open, asked for by someone who is still an editor, channel not in manual mode."""
    rid = ctx.get("acquisition_run_id")
    if ctx.get("_actor_kind") != "step" or not rid:
        return None
    r = conn.execute("select * from acquisition_run where id = %s", (rid,)).fetchone()
    from .identity import ROLE_RANK
    if r is None or r["status"] not in ("sourcing", "producing"):
        return DENY, "no open sourcing run covers this"
    if str(r["channel_id"]) != str(ctx.get("channel_id")):
        return DENY, "the sourcing run belongs to another channel"
    if ROLE_RANK.get(_role_of(conn, r["authorised_by"]) or "", 0) < ROLE_RANK["editor"]:
        return DENY, "the person who asked for this run is no longer an editor here"
    if _mode(conn, ctx.get("channel_id"), action) == "manual":
        return DENY, f"manual mode: only a person may {action}"
    return ALLOW, "continues a production a person asked for, through its sourcing run"


def _judge_batch_consent(conn, action, ctx):
    """Phase 9: inside a supervised run, every consequential step needs a live batch consent that covers it."""
    if ctx.get("_actor_kind") != "step" or not ctx.get("autonomy_run_id") or action not in CONSEQUENTIAL:
        return None
    from .autonomy import consent
    why = consent.problems(conn, action, ctx)
    if why:
        return DENY, "batch consent: " + "; ".join(why[:3])
    return None


def _judge_person_only(conn, action, ctx):
    if ctx.get("_actor_kind") != "person":
        return DENY, f"only a person may {action}; the system can recommend but not decide"
    need = PERSON_ONLY[action]
    role = _role_of(conn, ctx.get("_actor_ref"))
    from .identity import ROLE_RANK
    if role is None:
        return DENY, "not a member of this workspace"
    if ROLE_RANK.get(role, 0) < ROLE_RANK[need]:
        return DENY, f"{action} needs the {need} role"
    if action == "video.approve":
        from .review import readiness
        st = readiness.compute(conn, ctx["subject_id"])
        if st["state"] != "ready_for_approval":
            return DENY, f"the video is {st['state'].replace('_', ' ')}: " + "; ".join(st["reasons"][:4])
    if action == "rights.exception" and ctx.get("problem") not in EXCEPTIONABLE:
        return DENY, f"no exception exists for this rights problem ({ctx.get('problem')})"
    if action in ("check.waive", "warning.accept") and ctx.get("severity") == "critical":
        return DENY, "a critical failure cannot be waived or accepted"
    if action == "publish.unlock":
        real = conn.execute("select 1 from youtube_grant where access = 'publish' and not simulated and status = 'active'"
                            " limit 1").fetchone()
        if real is None:
            return DENY, ("no real publishing connection exists yet; Phase 0 test H (account security) and test G (one"
                          " private test upload) come first")
    if action == "prompt.promote":
        ok = conn.execute("select 1 from eval_run r join prompt_version p on p.id = r.prompt_version_id where p.id = %s"
                          " and r.passed and r.model = p.model and r.eval_set_id = (select id from eval_set where role = p.role"
                          " order by version desc limit 1)", (ctx["subject_id"],)).fetchone()
        if ok is None:
            return DENY, "no passing evaluation on the newest evaluation set"
    return ALLOW, f"a person with the {role} role"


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
    Rule("stop_switch", 2, "An engaged stop switch denies every action except engaging or releasing it.",
         lambda a: True, _judge_stop),
    Rule("channel.access", 1, "A person acts only on channels they can reach.", lambda a: True, _judge_channel),
    Rule("risk.limits", 1, "A reached risk limit restricts the actions the owner listed for it.", lambda a: True, _judge_risk),
    Rule("spend.budget", 1, "A paid action must fit the monthly budget. No budget means no spend.",
         lambda a: a == "spend.commit", _judge_spend),
    Rule("publishing", 2, "Publishing: real uploads only when unlocked by the owner, approved, consented exactly, on the"
         " confirmed channel with its publishing permission; simulated uploads pass the same gates.",
         lambda a: a.startswith("publish."), _judge_publish),
    Rule("youtube.connect.publish", 1, "A publishing connection: owner, publishing scopes only, after the read connection"
         " and recorded consent. No connection of unspecified kind.",
         lambda a: a in ("youtube.connect", "youtube.connect.publish"), _judge_youtube_connect),
    Rule("youtube.connect.read", 1, "Read-only connections: read scopes only, by the owner, after recorded consent.",
         lambda a: a == "youtube.connect.read", _judge_youtube_read),
    Rule("person.decides", 1, "Approvals, waivers, exceptions, modes and promotions are made by a person with the role.",
         lambda a: a in PERSON_ONLY, _judge_person_only),
    Rule("sourcing.run", 1, "The system may start a production, or a revision of it, only to carry out a sourcing run a person asked"
         " for: same channel, run still open, that person still an editor, channel not in manual mode.",
         lambda a: a == "production.start", _judge_sourcing_run),
    Rule("batch.consent", 1, "Inside a supervised run, a consequential step needs a live batch consent for this channel,"
         " action, pipeline version and unchanged subject, with uses left.", lambda a: a in CONSEQUENTIAL, _judge_batch_consent),
    Rule("operating.mode", 2, "Manual: a person runs each step. Assisted: the system prepares, a person runs consequential"
         " steps. Supervised: authorised routine steps within limits. Restricted: authorised steps only, only inside a"
         " supervised run under a batch consent; anything else is refused, not queued.", lambda a: a in PREPARE or a in CONSEQUENTIAL, _judge_mode),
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
    ctx["_actor_kind"], ctx["_actor_ref"] = actor_kind, actor_ref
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
    requires = "a person" if outcome == NEEDS_APPROVAL else ""
    decision = Decision(action, outcome, (reason,), (f"{rule.key}@{rule.version}",), requires)
    did = _store(conn, decision, _storable(ctx), (actor_kind, actor_ref), ctx.get("channel_id"))
    return dataclasses.replace(decision, id=did)


def _storable(ctx: dict) -> dict:
    return {k: (str(v) if k.endswith("_id") and v is not None else v) for k, v in ctx.items() if not k.startswith("_")}


def _store(conn: psycopg.Connection, decision: Decision, inputs: dict, actor: tuple[str, str], channel_id) -> str:
    did = conn.execute(
        "insert into policy_decision (workspace_id, action, outcome, reasons, rule_keys, inputs, channel_id,"
        " author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (decision.action, decision.outcome, list(decision.reasons), list(decision.rule_keys), Jsonb(inputs),
         channel_id, actor[0], actor[1]),
    ).fetchone()["id"]
    if decision.outcome != ALLOW:
        from . import audit
        audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"policy.{decision.outcome}",
                     subject=decision.action, detail={"reasons": list(decision.reasons), "rules": list(decision.rule_keys),
                                                      "decision": str(did)})
    return str(did)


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
