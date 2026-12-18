"""Each test session gets its own throwaway database, built from the migrations."""
import os
import uuid

import psycopg
import pytest

from creatoros import db, identity
from creatoros.db.migrate import migrate

ADMIN_DSN = os.environ.get("CREATOROS_TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:5433/postgres")


@pytest.fixture(scope="session")
def dsn():
    name = f"creatoros_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute(f'create database "{name}"')
    base, _, _ = ADMIN_DSN.rpartition("/")
    test_dsn = f"{base}/{name}"
    migrate(test_dsn)
    yield test_dsn
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute(f'drop database "{name}" with (force)')
        admin.execute(f'drop database if exists "{name}_dbos" with (force)')


@pytest.fixture()
def conn(dsn):
    with db.connect(dsn) as connection:
        yield connection


@pytest.fixture()
def two_workspaces(conn):
    """Two sample workspaces, each with an owner and two channels."""
    out = []
    run = uuid.uuid4().hex[:8]  # emails are unique per test, so sign-in finds exactly one workspace
    for label in ("a", "b"):
        ws, owner = identity.create_workspace(conn, name=f"sample {label}", owner_email=f"owner-{label}-{run}@example.test",
                                              owner_name=f"Owner {label}", is_sample=True)
        with db.tenant(conn, ws):
            ch1 = identity.create_channel(conn, name="first", actor_ref=str(owner), is_sample=True)
            ch2 = identity.create_channel(conn, name="second", actor_ref=str(owner), is_sample=True)
        out.append({"ws": ws, "owner": owner, "channels": (ch1, ch2), "email": f"owner-{label}-{run}@example.test"})
    return out
