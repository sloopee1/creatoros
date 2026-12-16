Phase 0, Test A: workflow engine crash and recovery. Run 17 Dec 2026 (AEDT) in an isolated cloud workspace.
Library: dbos 3.8.0 (MIT). Python 3.13.18. PostgreSQL 16.15 (local, port 5433). psycopg 3.3.10. 2 CPU cores, 7 GB RAM.
Files: app.py (workflows under test), worker.py (lease worker), driver.py (scenarios and checks), pg.sh (database control).
evidence/results.json: every check with expected and actual values (run 2: 66 checks, 0 failed, 138.6 s).
evidence/driver_run1.txt: first run, 54 checks, 3 failures caused by two bugs in the test driver (not the library).
evidence/driver_run2.txt: second run from a clean state after the driver fix.
evidence/effects.jsonl: every side effect each step produced, with process ID and time.
logs/: stdout and stderr of every process started by the driver.
Extra test after run 2 (T8, code version change): a workflow interrupted under version p0-test stayed PENDING when
restarted under version p0-test-v2, and completed when restarted under the original version.
Not tested here: a managed Postgres service, outages longer than 10 s, long media jobs, the HTTPS task protocol.
