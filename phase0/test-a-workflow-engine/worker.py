"""Phase 0 test A harness: a minimal lease-based task worker.

Simulates the blueprint's task broker pattern (timed leases, heartbeats,
fenced completion). Throwaway test code, not CreatorOS product code.
Usage: worker.py <owner> <lease_secs> [--no-heartbeat] [--idle-exit N]
"""
import os
import sys
import time

import psycopg

from app import APP_DB, effect, output

LEASE_SQL = """
with c as (
  select id from p0_tasks
  where status = 'queued' or (status = 'leased' and lease_until < now())
  order by id for update skip locked limit 1
)
update p0_tasks t
   set status = 'leased', lease_owner = %s,
       lease_until = now() + make_interval(secs => %s), attempts = attempts + 1
  from c where t.id = c.id
returning t.id, t.secs
"""


def main() -> None:
    owner, lease = sys.argv[1], float(sys.argv[2])
    heartbeat = "--no-heartbeat" not in sys.argv
    idle_exit = 6.0
    if "--idle-exit" in sys.argv:
        idle_exit = float(sys.argv[sys.argv.index("--idle-exit") + 1])
    conn = psycopg.connect(APP_DB, autocommit=True)
    last_work = time.time()
    while time.time() - last_work < idle_exit:
        row = conn.execute(LEASE_SQL, (owner, lease)).fetchone()
        if not row:
            time.sleep(0.2)
            continue
        task_id, secs = row
        effect(task_id, "work", "start")
        print(f"{owner} leased {task_id}", flush=True)
        lost = False
        t_end = time.time() + secs
        while time.time() < t_end:
            time.sleep(min(0.5, max(0.0, t_end - time.time())))
            if heartbeat:
                n = conn.execute(
                    "update p0_tasks set lease_until = now() + make_interval(secs => %s) "
                    "where id=%s and lease_owner=%s and status='leased'",
                    (lease, task_id, owner),
                ).rowcount
                if n == 0:
                    lost = True
                    break
        if lost:
            print(f"{owner} lost lease on {task_id}, abandoning", flush=True)
            effect(task_id, "work", "abandoned")
            last_work = time.time()
            continue
        effect(task_id, "work", "end")
        created = output(task_id, "result", f"rendered-by-{owner}")
        n = conn.execute(
            "update p0_tasks set status='done', result=%s where id=%s and lease_owner=%s and status='leased'",
            (f"rendered-by-{owner}", task_id, owner),
        ).rowcount
        print(f"{owner} finished {task_id}: completion_accepted={n == 1} output_created={created}", flush=True)
        effect(task_id, "complete", "accepted" if n == 1 else "rejected")
        last_work = time.time()
    print(f"{owner} idle, exiting (pid {os.getpid()})", flush=True)


if __name__ == "__main__":
    main()
