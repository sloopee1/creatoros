"""Notification delivery: ntfy and webhook destinations against stand-in servers."""
import json
import threading
import time

import httpx
import pytest

from creatoros import broker, db, finance, notifications, policy
from creatoros.notifications import BadDestination


class Recorder:
    """Stand-in ntfy and webhook server. `script` decides the answer to each request in turn."""

    def __init__(self, script=None, delay=0.0):
        self.script, self.delay, self.got = list(script or []), delay, []
        self.lock = threading.Lock()

    def __call__(self, req: httpx.Request):
        time.sleep(self.delay)
        with self.lock:
            self.got.append((str(req.url), dict(req.headers), json.loads(req.content)))
            step = self.script.pop(0) if self.script else 200
        if step == "timeout":
            raise httpx.ConnectTimeout("timed out")
        return httpx.Response(step, text="ok" if step < 300 else "nope")

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


@pytest.fixture()
def ws(conn, two_workspaces, monkeypatch):
    monkeypatch.setenv("TEST_NTFY_TOPIC", "creatoros-secret-topic")
    a = two_workspaces[0]
    with db.tenant(conn, a["ws"]):
        notifications.add_destination(conn, name="phone", kind="ntfy", target="https://ntfy.example.test",
                                      secret_env="TEST_NTFY_TOPIC", actor="t")
    return a


def _deliveries(conn, ws):
    with db.tenant(conn, ws):
        return conn.execute("select status, attempts, last_error from notification_delivery").fetchall()


def test_delivery_reaches_ntfy_with_the_topic_from_the_environment(conn, ws):
    with db.tenant(conn, ws["ws"]):
        notifications.emit(conn, kind="job.done", severity="info", title="Pipeline r1 finished — 3 clips")
        assert conn.execute("select count(*) n from notify_destination where target like '%secret%'"
                            ).fetchone()["n"] == 0  # the topic is not in the database
    srv = Recorder()
    out = notifications.deliver_due(conn, ws["ws"], http=srv.client())
    assert out["delivered"] == 1
    url, _, body = srv.got[0]
    assert url == "https://ntfy.example.test/" and body["topic"] == "creatoros-secret-topic"
    assert body["title"].endswith("3 clips")  # non-ASCII titles survive (JSON publishing, not headers)
    assert _deliveries(conn, ws["ws"])[0]["status"] == "delivered"
    assert notifications.deliver_due(conn, ws["ws"], http=srv.client())["delivered"] == 0  # nothing sent twice
    assert len(srv.got) == 1


def test_failures_back_off_retry_then_give_up_and_say_so_in_the_app(conn, ws):
    with db.tenant(conn, ws["ws"]):
        notifications.emit(conn, kind="system.warning", severity="problem", title="Disk nearly full")
    srv = Recorder(script=[503, "timeout", 500, 502, 503, 504])
    for i in range(notifications.MAX_ATTEMPTS):
        out = notifications.deliver_due(conn, ws["ws"], http=srv.client())
        d = _deliveries(conn, ws["ws"])[0]
        if i < notifications.MAX_ATTEMPTS - 1:
            assert out["retrying"] == 1 and d["status"] == "pending"
            # Not due yet: a second run straight away sends nothing.
            assert notifications.deliver_due(conn, ws["ws"], http=srv.client())["retrying"] == 0
            with db.tenant(conn, ws["ws"]):
                conn.execute("update notification_delivery set next_attempt_at = now()")
    assert d["status"] == "dead" and d["attempts"] == notifications.MAX_ATTEMPTS and "504" in d["last_error"]
    with db.tenant(conn, ws["ws"]):
        assert conn.execute("select count(*) n from delivery_attempt").fetchone()["n"] == notifications.MAX_ATTEMPTS
        failing = conn.execute("select kind, title from notification where kind = 'delivery.failing'").fetchall()
        assert len(failing) == 1 and "phone" in failing[0]["title"]
        # The failure notice is not sent to the destination that is failing.
        assert conn.execute("select count(*) n from notification_delivery").fetchone()["n"] == 1


def test_a_permanent_refusal_or_a_missing_secret(conn, ws, monkeypatch):
    with db.tenant(conn, ws["ws"]):
        notifications.emit(conn, kind="security", severity="action", title="Token created")
    out = notifications.deliver_due(conn, ws["ws"], http=Recorder(script=[403]).client())
    assert out["dead"] == 1  # 403 will not get better by retrying
    with db.tenant(conn, ws["ws"]):
        notifications.emit(conn, kind="security", severity="action", title="Second")
    monkeypatch.delenv("TEST_NTFY_TOPIC")
    srv = Recorder()
    out = notifications.deliver_due(conn, ws["ws"], http=srv.client())
    assert out["retrying"] == 1 and srv.got == []  # nothing is sent without its topic


@pytest.mark.parametrize("target,secret_env,kind", [
    ("http://ntfy.example.test", "TEST_NTFY_TOPIC", "ntfy"),        # not https
    ("https://user:pw@ntfy.example.test", "TEST_NTFY_TOPIC", "ntfy"),  # credentials in the address
    ("https://ntfy.example.test/?topic=x", "TEST_NTFY_TOPIC", "ntfy"),  # secret in the query
    ("https://ntfy.example.test", None, "ntfy"),                     # no topic variable
    ("https://ntfy.example.test", "lower_case", "ntfy"),            # not a variable name
    ("https://hooks.example.test", None, "sms"),                    # unknown kind
    ("not a url", None, "webhook"),
])
def test_invalid_destinations_are_refused(conn, two_workspaces, target, secret_env, kind):
    with db.tenant(conn, two_workspaces[0]["ws"]):
        with pytest.raises(BadDestination):
            notifications.add_destination(conn, name="x", kind=kind, target=target, secret_env=secret_env, actor="t")


def test_repeats_are_dropped_and_two_dispatchers_never_double_send(conn, dsn, ws):
    with db.tenant(conn, ws["ws"]):
        assert notifications.emit(conn, kind="job.failed", severity="problem", title="Task x failed",
                                  dedupe_key="task.failed:x") is not None
        assert notifications.emit(conn, kind="job.failed", severity="problem", title="Task x failed",
                                  dedupe_key="task.failed:x") is None
        for i in range(20):
            notifications.emit(conn, kind="job.done", severity="info", title=f"done {i}")
    srv = Recorder(delay=0.02)

    def run():
        with db.connect(dsn) as c:
            notifications.deliver_due(c, ws["ws"], http=srv.client())
    threads = [threading.Thread(target=run) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    titles = [b["title"] for _, _, b in srv.got]
    assert len(titles) == 21 == len(set(titles))


def test_an_interrupted_dispatcher_is_picked_up_after_its_lease(conn, ws):
    with db.tenant(conn, ws["ws"]):
        notifications.emit(conn, kind="job.done", severity="info", title="Will be interrupted")
        # A dispatcher claimed it and died before sending: status 'sending', lease still running.
        conn.execute("update notification_delivery set status = 'sending', attempts = 1,"
                     " lease_until = now() + interval '60 seconds'")
    srv = Recorder()
    assert notifications.deliver_due(conn, ws["ws"], http=srv.client())["delivered"] == 0  # lease still held
    with db.tenant(conn, ws["ws"]):
        conn.execute("update notification_delivery set lease_until = now() - interval '1 second'")
    out = notifications.deliver_due(conn, ws["ws"], http=srv.client())
    assert out["revived"] == 1 and out["delivered"] == 1 and len(srv.got) == 1


def test_webhook_carries_a_delivery_id_and_severity_floor_applies(conn, two_workspaces, monkeypatch):
    a = two_workspaces[0]
    monkeypatch.setenv("TEST_HOOK_TOKEN", "hook-token")
    with db.tenant(conn, a["ws"]):
        notifications.add_destination(conn, name="hook", kind="webhook", target="https://hooks.example.test/in",
                                      secret_env="TEST_HOOK_TOKEN", min_severity="problem", actor="t")
        notifications.emit(conn, kind="job.done", severity="info", title="quiet")
        notifications.emit(conn, kind="job.failed", severity="problem", title="loud")
    srv = Recorder()
    notifications.deliver_due(conn, a["ws"], http=srv.client())
    assert [b["title"] for _, _, b in srv.got] == ["loud"]
    _, headers, _ = srv.got[0]
    assert headers["authorization"] == "Bearer hook-token" and headers["x-creatoros-delivery"]


def test_the_system_raises_job_budget_and_security_notices(conn, ws):
    with db.tenant(conn, ws["ws"]):
        tid = broker.enqueue(conn, kind="echo", payload={}, idempotency_key="n1", max_attempts=1)
        wid, tok = broker.register_worker(conn, name="w", kind="cloud", actor_ref="t")
        broker.record_probe(conn, wid, {}, ["cpu"])
        t = broker.lease(conn, worker_id=wid, lease_seconds=30)
        broker.fail(conn, task_id=t["id"], lease_token=t["lease_token"], error="boom")
        finance.set_budget(conn, cap_micros=1_000_000, currency="USD", author_kind="person", author_ref="t")
        policy.commit_spend(conn, provider="p", item="i", amount_micros=850_000, currency="USD", basis="measured",
                            actor_kind="step", actor_ref="t")
    with pytest.raises(policy.PolicyDenied):
        with db.tenant(conn, ws["ws"]):
            policy.commit_spend(conn, provider="p", item="i", amount_micros=500_000, currency="USD", basis="measured",
                                actor_kind="step", actor_ref="t")
    with db.tenant(conn, ws["ws"]):
        from creatoros import auth
        auth.create_api_token(conn, user_id=ws["owner"], name="pc", scopes=["upload"])
        kinds = sorted(r["kind"] for r in conn.execute("select kind from notification"))
    assert kinds == ["budget.warning", "budget.warning", "job.failed", "security"]
    out = notifications.deliver_due(conn, ws["ws"], http=Recorder().client())
    assert out["delivered"] == 4
