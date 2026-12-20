"""Standing tests for the foundation. Several of these are Phase 1 exit tests
(blueprint v2, sections 17 and 19): cross-workspace and cross-channel reads must be refused."""
import ast
import pathlib

import psycopg
import pytest
from psycopg import sql

from creatoros import audit, db, finance, identity, policy
from creatoros.db import scope
from creatoros.db.migrate import MigrationError, migrate

CONVENTION_COLUMNS = {"id", "workspace_id", "created_at", "author_kind", "author_ref", "is_sample"}
NOT_WORKSPACE_DATA = {"schema_migration"}
APPEND_ONLY = {"stored_file", "effect_record", "event", "channel_mode", "consent_record", "policy_rule", "policy_decision", "stop_switch",
               "cost_entry", "provider_price", "budget", "audit_log"}


def all_tables(conn, partitions=False):
    rows = conn.execute(
        "select c.relname, c.relispartition from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = current_schema() and c.relkind in ('r', 'p')").fetchall()
    return {r["relname"] for r in rows if partitions or not r["relispartition"]} - NOT_WORKSPACE_DATA


# -- schema rules --------------------------------------------------------------

def test_migrations_apply_once_and_detect_edits(dsn, tmp_path):
    assert migrate(dsn) == []
    src = pathlib.Path(db.__file__).parent / "migrations"
    for f in src.glob("*.sql"):
        (tmp_path / f.name).write_text(f.read_text() + "\n-- edited after the fact\n")
    with pytest.raises(MigrationError):
        migrate(dsn, tmp_path)


def test_every_table_follows_the_conventions(conn):
    tables = all_tables(conn, partitions=True)
    assert len(all_tables(conn)) >= 18
    for table in tables:
        cols = {r["column_name"] for r in conn.execute(
            "select column_name from information_schema.columns where table_schema = current_schema()"
            " and table_name = %s", (table,))}
        assert CONVENTION_COLUMNS <= cols, f"{table} is missing {CONVENTION_COLUMNS - cols}"
        flags = conn.execute("select relrowsecurity, relforcerowsecurity from pg_class where oid = %s::regclass",
                             (table,)).fetchone()
        assert flags["relrowsecurity"] and flags["relforcerowsecurity"], f"{table} is not isolated"
        assert conn.execute("select count(*) as n from pg_policies where tablename = %s", (table,)).fetchone()["n"] == 1


def test_partitions_are_reached_only_through_their_parent(conn, two_workspaces):
    parts = all_tables(conn, partitions=True) - all_tables(conn)
    assert len(parts) == 24
    granted = {g["table_name"] for g in conn.execute(
        "select table_name from information_schema.role_table_grants where grantee = %s", (db.APP_ROLE,))}
    assert not parts & granted


def test_app_role_cannot_weaken_the_schema(conn, two_workspaces):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant(conn, two_workspaces[0]["ws"]):
            conn.execute("alter table channel disable row level security")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant(conn, two_workspaces[0]["ws"]):
            conn.execute("select * from schema_migration")


# -- workspace isolation (exit test) ---------------------------------------------

def test_cross_workspace_reads_return_nothing(conn, two_workspaces):
    a, b = two_workspaces
    for table in all_tables(conn):
        with db.tenant(conn, a["ws"]):
            foreign = conn.execute(
                sql.SQL("select count(*) as n from {} where workspace_id <> %s").format(sql.Identifier(table)),
                (a["ws"],)).fetchone()["n"]
        assert foreign == 0, f"{table} leaked rows from another workspace"
    with db.tenant(conn, a["ws"]):
        names = {r["name"] for r in conn.execute("select name from workspace")}
        assert names == {"sample a"}
        assert conn.execute("select count(*) as n from channel where id = %s", (b["channels"][0],)).fetchone()["n"] == 0


def test_no_workspace_named_means_no_rows(conn, two_workspaces):
    with conn.transaction():
        conn.execute(f"set local role {db.APP_ROLE}")
        for table in all_tables(conn):
            n = conn.execute(sql.SQL("select count(*) as n from {}").format(sql.Identifier(table))).fetchone()["n"]
            assert n == 0, f"{table} is readable without a workspace"


def test_cross_workspace_writes_are_refused(conn, two_workspaces):
    a, b = two_workspaces
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant(conn, a["ws"]):
            conn.execute("insert into channel (workspace_id, name, author_kind, author_ref) values (%s, 'x', 'person', 't')",
                         (b["ws"],))
    with db.tenant(conn, a["ws"]):
        changed = conn.execute("update channel set name = 'taken' where id = %s", (b["channels"][0],)).rowcount
    assert changed == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):    # since the final audit: channels are never deleted
        with db.tenant(conn, a["ws"]):
            conn.execute("delete from channel where id = %s", (b["channels"][0],))
    # A row may not point at another workspace's record either.
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with db.tenant(conn, a["ws"]):
            conn.execute("insert into channel_mode (workspace_id, channel_id, action_type, mode, author_kind, author_ref)"
                         " values (%s, %s, 'publish', 'manual', 'person', 't')", (a["ws"], b["channels"][0]))


# -- channel isolation (exit test) -------------------------------------------------

def test_cross_channel_reads_are_refused(conn, two_workspaces):
    a = two_workspaces[0]
    first, second = a["channels"]
    with db.tenant(conn, a["ws"]):
        for ch, mode in ((first, "manual"), (second, "supervised")):
            conn.execute("insert into channel_mode (workspace_id, channel_id, action_type, mode, author_kind, author_ref)"
                         " values (%s, %s, 'publish', %s, 'person', 't')", (a["ws"], ch, mode))
        in_first = scope.Scope(a["ws"], first)
        rows = scope.select(conn, in_first, "channel_mode")
        assert {r["channel_id"] for r in rows} == {first}
        # Asking the first channel's scope for the second channel's rows returns nothing.
        assert scope.select(conn, in_first, "channel_mode", sql.SQL("channel_id = %s"), (second,)) == []
        # Channel records cannot be read without naming a channel.
        with pytest.raises(scope.ScopeError):
            scope.select(conn, scope.Scope(a["ws"]), "channel_mode")
        with pytest.raises(scope.ScopeError):
            scope.select(conn, in_first, "no_such_table")
    # A scope for one workspace cannot be used on a connection inside another.
    with db.tenant(conn, two_workspaces[1]["ws"]):
        with pytest.raises(scope.ScopeError):
            scope.select(conn, in_first, "channel_mode")


# -- append-only records and the audit chain -----------------------------------------

def test_append_only_tables_refuse_change(conn, two_workspaces):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        finance.set_budget(conn, cap_micros=5 * finance.MICROS, currency="USD", author_kind="person", author_ref="t")
        policy.commit_spend(conn, provider="sample", item="x", amount_micros=1, currency="USD", basis="estimated",
                            actor_kind="step", actor_ref="t")
    for table in ("cost_entry", "audit_log", "policy_decision", "budget", "policy_rule"):
        for statement in ("update {} set author_ref = 'changed'", "delete from {}"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with db.tenant(conn, a["ws"]):
                    conn.execute(sql.SQL(statement).format(sql.Identifier(table)))
    # Even the owner of the tables is stopped by the guard.
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("update audit_log set subject = 'changed'")
    granted = conn.execute(
        "select table_name, privilege_type from information_schema.role_table_grants"
        " where grantee = %s and privilege_type in ('UPDATE', 'DELETE', 'TRUNCATE')", (db.APP_ROLE,)).fetchall()
    assert not {g["table_name"] for g in granted} & APPEND_ONLY


def test_audit_chain_detects_tampering(conn, two_workspaces):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        for i in range(5):
            audit.append(conn, actor_kind="person", actor_ref="t", action="sample.event", subject=f"s{i}",
                         detail={"n": i, "nested": {"b": [1, 2], "a": "é"}})
        assert audit.verify(conn) == (True, None)
        target = conn.execute("select seq from audit_log order by seq limit 1 offset 3").fetchone()["seq"]
    # Tamper the only way left: as the database superuser with the guards switched off.
    with conn.transaction():
        conn.execute("set local session_replication_role = replica")
        conn.execute("update audit_log set subject = 'rewritten' where workspace_id = %s and seq = %s", (a["ws"], target))
    with db.tenant(conn, a["ws"]):
        assert audit.verify(conn) == (False, target)
    with conn.transaction():
        conn.execute("set local session_replication_role = replica")
        conn.execute("delete from audit_log where workspace_id = %s and seq = 2", (a["ws"],))
    with db.tenant(conn, a["ws"]):
        assert audit.verify(conn) == (False, 2)
    # The other workspace's chain is untouched.
    with db.tenant(conn, two_workspaces[1]["ws"]):
        assert audit.verify(conn) == (True, None)


# -- money and policy ------------------------------------------------------------------

def test_money_is_whole_micros():
    assert finance.to_micros("1.25") == 1_250_000
    assert finance.to_micros("0.000001") == 1
    assert finance.to_micros("12") == 12_000_000
    for bad in ("1.2345678", "-1", "1e3", "", "abc"):
        with pytest.raises(ValueError):
            finance.to_micros(bad)


def test_no_budget_means_no_spend_and_the_cap_holds(conn, two_workspaces):
    a = two_workspaces[0]
    spend = dict(provider="sample", item="render minute", currency="USD", basis="measured",
                 actor_kind="step", actor_ref="t")
    with pytest.raises(policy.PolicyDenied, match="no monthly budget"):
        with db.tenant(conn, a["ws"]):
            policy.commit_spend(conn, amount_micros=1, **spend)
    with db.tenant(conn, a["ws"]):
        assert finance.month_spend(conn, "USD") == 0          # the refused spend left no cost row
        kept = conn.execute("select outcome, rule_keys, inputs from policy_decision").fetchall()
        assert len(kept) == 1 and kept[0]["outcome"] == "deny" and kept[0]["inputs"]["amount_micros"] == 1
        finance.set_budget(conn, cap_micros=finance.to_micros("5"), currency="USD", author_kind="person", author_ref="t")
        policy.commit_spend(conn, amount_micros=finance.to_micros("3"), **spend)
        assert finance.headroom(conn, "USD") == finance.to_micros("2")
    with pytest.raises(policy.PolicyDenied, match="exceeds"):
        with db.tenant(conn, a["ws"]):
            policy.commit_spend(conn, amount_micros=finance.to_micros("2.000001"), **spend)
    with db.tenant(conn, a["ws"]):
        policy.commit_spend(conn, amount_micros=finance.to_micros("2"), **spend)
        assert finance.headroom(conn, "USD") == 0
        # A budget in one currency authorises nothing in another.
        assert policy.decide(conn, action="spend.commit", actor_kind="step", actor_ref="t",
                             context={"amount_micros": 1, "currency": "AUD"}).outcome == policy.DENY
    # The other workspace has no budget and no spend.
    with db.tenant(conn, two_workspaces[1]["ws"]):
        assert finance.headroom(conn, "USD") == 0 and finance.month_spend(conn, "USD") == 0


def test_denied_decisions_are_kept_even_when_the_action_is_abandoned(conn, two_workspaces):
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        d = policy.decide(conn, action="spend.commit", actor_kind="step", actor_ref="t",
                          context={"amount_micros": 7, "currency": "USD"})
        assert d.outcome == policy.DENY
        row = conn.execute("select outcome, inputs, rule_keys from policy_decision order by created_at desc limit 1").fetchone()
    assert row["outcome"] == "deny" and row["inputs"]["amount_micros"] == 7 and row["rule_keys"] == ["spend.budget@1"]


def test_policy_denies_by_default_and_the_stop_switch_wins(conn, two_workspaces):
    a = two_workspaces[0]
    ch = a["channels"][0]
    ask = dict(actor_kind="person", actor_ref="t")
    with db.tenant(conn, a["ws"]):
        assert policy.decide(conn, action="something.new", **ask).rule_keys == ("default.deny@1",)
        assert policy.decide(conn, action="publish.video", **ask).outcome == policy.DENY
        assert policy.decide(conn, action="youtube.connect", **ask).outcome == policy.DENY
        assert policy.decide(conn, action="read.channel", **ask).outcome == policy.ALLOW
        conn.execute("insert into stop_switch (workspace_id, channel_id, state, reason, author_kind, author_ref)"
                     " values (%s, %s, 'engaged', 'test', 'person', 't')", (a["ws"], ch))
        assert policy.decide(conn, action="read.channel", context={"channel_id": ch}, **ask).outcome == policy.DENY
        assert policy.decide(conn, action="read.channel", context={"channel_id": a["channels"][1]}, **ask).outcome == policy.ALLOW
        rel = policy.decide(conn, action="stop_switch.release", context={"channel_id": ch}, **ask)
        assert rel.outcome == policy.DENY and rel.rule_keys == ("person.decides@1",)     # only a member owner releases it
        conn.execute("insert into stop_switch (workspace_id, channel_id, state, reason, author_kind, author_ref)"
                     " values (%s, null, 'engaged', 'test', 'person', 't')", (a["ws"],))
        assert policy.decide(conn, action="read.channel", **ask).outcome == policy.DENY
        rules = {r["rule_key"] for r in conn.execute("select rule_key from policy_rule")}
        assert {r.key for r in policy.RULES} | {"default.deny"} == rules


def test_a_refusal_undoes_the_action_but_keeps_the_refusal(conn, two_workspaces):
    a = two_workspaces[0]
    with pytest.raises(policy.PolicyDenied):
        with db.tenant(conn, a["ws"]):
            made = identity.create_channel(conn, name="made inside a refused action", actor_ref="t")
            with db.tenant(conn, a["ws"]):                       # nested blocks record the refusal once
                policy.enforce(conn, action="publish.video", actor_kind="person", actor_ref="t",
                               context={"channel_id": made})
    with db.tenant(conn, a["ws"]):
        assert conn.execute("select count(*) as n from channel where name like 'made inside%'").fetchone()["n"] == 0
        rows = conn.execute("select channel_id, inputs from policy_decision where action = 'publish.video'").fetchall()
        assert len(rows) == 1 and rows[0]["channel_id"] is None and rows[0]["inputs"]["channel_id"] == str(made)
        assert audit.verify(conn) == (True, None)


def test_roles(conn, two_workspaces):
    a, b = two_workspaces
    with db.tenant(conn, a["ws"]):
        assert identity.require_role(conn, a["owner"], "editor") == "owner"
        with pytest.raises(identity.NotAllowed):            # the other workspace's owner is nobody here
            identity.require_role(conn, b["owner"], "viewer")


# -- module boundaries -------------------------------------------------------------------

def test_only_the_db_package_opens_connections():
    root = pathlib.Path(db.__file__).parent.parent
    for path in root.rglob("*.py"):
        if "db" in path.relative_to(root).parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Attribute) and node.attr == "connect"
                    and isinstance(node.value, ast.Name) and node.value.id == "psycopg"):
                pytest.fail(f"{path.name} opens its own connection")


def test_the_worker_has_no_way_to_reach_the_database():
    """Workers sit outside the trust boundary: their code imports nothing but the standard library."""
    import sys
    root = pathlib.Path(db.__file__).parent.parent / "worker"
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{path.name} imports from the control plane"
                names = [node.module or ""]
            for name in names:
                # The one exception: the production step library, which must itself stay database-free (below).
                if name.startswith("creatoros.production.execute"):
                    continue
                assert name.split(".")[0] in sys.stdlib_module_names, f"{path.name} imports {name}"


def test_the_production_step_library_loads_no_database_code():
    """Workers import the registered production steps. Loading all of them must pull in nothing that
    can reach a database: no psycopg, no creatoros.db, no engine, policy, finance or audit module."""
    import subprocess
    import sys
    code = ("import sys; from creatoros.production.execute import run_step; from creatoros.production.registry import load_all;"
            "load_all(); import creatoros.worker.runtime;"
            "bad=[m for m in sys.modules if m.split('.')[0] in ('psycopg','psycopg_pool','dbos','sqlalchemy') or m in"
            " ('creatoros.db','creatoros.production.engine','creatoros.policy','creatoros.finance','creatoros.audit',"
            "'creatoros.broker','creatoros.api')]; print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_every_policy_states_its_write_check_explicitly(conn):
    """Postgres reuses the read rule for writes when a policy has no WITH CHECK, so removing it changes
    nothing today (the one change the 17 Dec mutation round missed). It is still required: without it,
    any later loosening of the read rule would silently loosen writes too."""
    rows = conn.execute("select tablename, qual, with_check from pg_policies where schemaname = current_schema()").fetchall()
    assert len(rows) >= 30
    for r in rows:
        assert r["with_check"] is not None, f"{r['tablename']} has no explicit write check"
        assert r["with_check"] == r["qual"] == "(workspace_id = app_workspace())", r["tablename"]


def test_a_row_cannot_be_moved_into_another_workspace(conn, two_workspaces):
    a, b = two_workspaces
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant(conn, a["ws"]):
            conn.execute("update channel set workspace_id = %s where id = %s", (b["ws"], a["channels"][0]))


def test_publishing_and_youtube_writes_stay_locked():
    """Gate 15 (Phase 1), revised by Phase 6 (recorded as a deviation in phase6/REGISTER.md): publishing code now
    exists, but only inside creatoros/publishing, behind the central rule. The write scopes and the upload endpoint
    appear nowhere else; the read path (youtube.py, the fetch tool) is still GET-only with the two read scopes; a
    new workspace starts locked; the rules that guard publishing and publish connections are registered."""
    import re
    root = pathlib.Path(db.__file__).parent.parent.parent
    pub = root / "creatoros" / "publishing"
    read, write = set(policy.READ_SCOPES), set(policy.PUBLISH_SCOPES)
    for path in [*root.joinpath("creatoros").rglob("*.py"), *root.joinpath("tools").rglob("*.py")]:
        src = path.read_text()
        inside = pub in path.parents
        if "upload/youtube" in src:
            assert inside, f"{path} names the upload endpoint outside the publishing module"
        for scope in re.findall(r"https://www\.googleapis\.com/auth/[\w.-]+", src):
            assert scope in read or (scope in write and (inside or path.name == "policy.py")), f"{path.name} names {scope}"
        if not inside:
            for verb in re.findall(r"\.(post|put|patch|delete)\((?:DATA_API|ANALYTICS_API|\"https://www\.googleapis\.com/youtube)", src):
                pytest.fail(f"{path.name} writes to a YouTube data API ({verb}) outside the publishing module")
    assert write == {"https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.force-ssl"}
    from creatoros import youtube
    assert youtube.READ_SCOPES == read == {"https://www.googleapis.com/auth/youtube.readonly",
                                           "https://www.googleapis.com/auth/yt-analytics.readonly"}
    assert "def get(" in pathlib.Path(youtube.__file__).read_text() and "def post(" not in pathlib.Path(youtube.__file__).read_text()
    from tools import youtube_fetch
    assert youtube_fetch.ALLOWED == {"channels", "playlistItems", "videos"}
    assert {r.key for r in policy.RULES} >= {"publishing", "youtube.connect.publish"}
