# CreatorOS Phase 1: foundation

Authority: technical blueprint v2 (https://claude.ai/artifact/SnBxUWjMmnUyBDwKkWYd4e), sections 9, 10, 14, 15, 17 and 19. Approved to start by Hamdan on 17 Dec 2026, 22:14 Sydney: foundation build only, no channel connections. No spend is authorised for Phase 1 yet.

Goal (blueprint, section 17): one place that holds the truth.

## Phase 1 register (updated 18 Dec 2026, about 15:55 Sydney)

Statuses: PASS, CONDITIONAL PASS, FAIL, BLOCKED, NOT STARTED. Every PASS below is backed by a test that
runs on every push (97 tests, all passing locally and on GitHub) or by a file in
`phase1/evidence/`. Hosting is parked by Hamdan's decision (18 Dec, 15:05): everything runs locally.

### Acceptance gate (the 15 criteria in the Phase 1 execution brief)

| # | Criterion | Status | Evidence | What it still depends on |
|---|---|---|---|---|
| 1 | Database backup and restore works | PASS | A real restore into a separate Postgres 16 server that had never seen CreatorOS (port 5434, fresh initdb): 32 tables (before the upload tables were added), 124 rows, 8 of 8 checks passed (`evidence/2026-12-18_restore_report.json`). `tests/test_backup.py` repeats it on every push, then runs normal work on the copy | Logical backups only: data since the last backup is lost. Point-in-time recovery (pgBackRest) and a rehearsal on the hosted database come with hosting |
| 2 | Cross-workspace and cross-channel access refused | PASS | Database level (`test_foundation.py`: reads, writes, row moves, explicit write checks), API level (`test_signin.py`, `test_uploads.py`, `test_import.py`: other workspace's channels, ungranted channels, swapped tokens) | Nothing |
| 3 | Authentication and authorisation work | CONDITIONAL PASS | 18 sign-in tests against a stand-in OpenID Connect provider that signs real RS256 tokens: success, 11 kinds of failed sign-in, idle and absolute expiry, sign-out, sign-out header, revoked membership, cookie flags, channel grants, tool-token scopes | The real provider (Pocket ID, passkeys) has not been run: it needs a reachable host. The passkey ceremony happens inside the provider and is not CreatorOS code |
| 4 | Trivial pipeline runs on each worker type (cloud, home PC, rented) | BLOCKED on real machines (software CONDITIONAL PASS) | `test_workflows.py::test_the_trivial_pipeline_runs_on_each_worker_type...`: three pipelines, each step pinned to one type, run by real worker processes; the type is set by the server, a worker cannot claim another | All three "types" ran in this sandbox. Running the worker on the real PC and on a real rented machine needs the control plane reachable from outside (hosting, parked) and, for the rented machine, a spend approval (about US$0.10 to 0.30) |
| 5 | The pipeline survives worker termination | PASS | Same test: each type's worker killed mid-step with SIGKILL, a spare of the same type finishes. `test_pipeline_survives_killing_the_worker_and_the_orchestrator` also kills the orchestrator | Real machines as in 4 |
| 6 | No duplicated work after recovery | PASS | Each run: one task, attempts = 2, one `pipeline.done` event, one completion notice. `test_a_response_is_only_sent_after_its_writes_are_committed` (150 rounds) | Nothing |
| 7 | Object storage works | CONDITIONAL PASS | Local store and S3-compatible store (tested against an S3 emulator): content-hash names, signed links, bad bytes refused and deleted | Not yet run against a real bucket (R2 or Garage), which comes with hosting |
| 8 | Notifications work or have a documented dependency | CONDITIONAL PASS | 14 tests against stand-in ntfy and webhook servers: delivery, retries with back-off, permanent refusals, missing secrets, invalid destinations, dedupe, three dispatchers at once, recovery after a dispatcher dies | Reaching Hamdan's phone needs: the free ntfy app subscribed to a private topic, and a running CreatorOS that can reach ntfy.sh (blocked from this sandbox by the network allowlist; tried once, 18 Dec) |
| 9 | Read-only channel data import works or has a documented dependency | CONDITIONAL PASS | The real control room imported: 4 channels, 38 video cards, 2 runs, 3 settings, 0 failures; a second import changes nothing (`test_import.py`). Vault importer and YouTube importer tested on fixtures | YouTube: one run of `tools/youtube_fetch.py` on Hamdan's PC with the existing API key (read-only, public data, no OAuth). Vault: the vault notes live in the Claude Project, not in a folder; they need exporting to a folder once |
| 10 | PC footage transfer works | CONDITIONAL PASS | `test_uploads.py`: a real server process and real video files made with ffmpeg: small and 12-part files, a killed upload resumed sending only missing parts, dropped connections ridden out, damaged parts, wrong declared hash, fake and truncated videos, unsupported formats, duplicates, roles, channel and workspace boundaries | Not yet run from Hamdan's PC across the internet: needs a reachable host |
| 11 | Cost tracking and budget restrictions work | PASS | `test_foundation.py` (no budget means no spend, cap holds under concurrency); budget warnings at 80% and 100% and on a refused spend (`test_notifications.py`) | A monthly budget from Hamdan before anything paid runs |
| 12 | Audit logging works | PASS | Hash-chained per workspace; tampering found (`test_foundation.py`); chains verified after restore and after tampering with the copy (`test_backup.py`). Sign-in, sign-out, identity links, tokens, grants, imports and footage are logged | Nothing |
| 13 | All existing and new regression tests pass | PASS | 97 passed locally and on GitHub (inside the Postgres 16 image so backup tools match the server) | Nothing |
| 14 | The previously missed test case is addressed | PASS | See "The case the 17 Dec mutation round missed" below; caught in the 18 Dec round (`evidence/2026-12-18_mutation_round.txt`, 20 of 20 caught) | Nothing |
| 15 | Publishing and YouTube write permissions stay locked | PASS | Policy rules `publish.closed` and `youtube.connect.closed` deny by default (tested); `test_publishing_and_youtube_writes_stay_locked` checks no code path can publish, ask for a YouTube OAuth scope, or call YouTube except the read-only fetch tool | Nothing |

Summary: 9 PASS, 5 CONDITIONAL PASS, 1 BLOCKED (real machines for criterion 4), 0 FAIL.

### Feature register

| Feature | Status | Where | Tests | Known limits |
|---|---|---|---|---|
| Database core, isolation, roles | PASS | `db/`, migrations 0001 to 0008 (35 tables; all 34 that hold workspace data have forced row-level security and an explicit write check; the 35th records applied migrations) | `test_foundation.py` | The sign-in lookup function needs its owner to bypass row-level security; on a managed database that means an owner role with BYPASSRLS, checked at hosting time |
| Policy engine, stop switch, budget | PASS | `policy.py`, `finance.py` | `test_foundation.py`, `test_notifications.py` | No budget is set, so nothing paid can run |
| Audit log | PASS | `audit.py` | `test_foundation.py`, `test_backup.py` | One chain per workspace; appends take a lock |
| Task broker, worker runtime, workflows | PASS (software); real machines BLOCKED | `broker.py`, `worker/runtime.py`, `workflows.py` | `test_broker.py`, `test_workflows.py` | Kill kit not re-run on a managed database (requirement 4) |
| Sign-in and sessions | CONDITIONAL PASS | `auth.py`, `api.py`, migration 0005 | `test_signin.py` | Real provider untested; no rate limit on failed sign-ins yet (the provider rate-limits passkey attempts); failed sign-ins before a workspace is known go to the server log, not a workspace audit log |
| Channel access | PASS | `auth.py` (`channel_access`) | `test_signin.py`, `test_uploads.py`, `test_import.py` | Owners reach every channel by design |
| Read-only import | CONDITIONAL PASS | `importer.py`, `tools/youtube_fetch.py`, migration 0006, snapshot `phase1/import/` | `test_import.py` | Control room read from a dated snapshot, not live; YouTube and vault need the steps in criterion 9; YouTube data older than 30 days is deleted by `purge_stale_youtube()`, which needs a schedule once hosted |
| Notifications | CONDITIONAL PASS | `notifications.py`, migration 0007 | `test_notifications.py` | At-least-once: if the process dies between sending and recording, a notice can arrive twice. Delivery needs a scheduled `deliver_due()` once hosted |
| Backup and restore | PASS | `backup.py` | `test_backup.py`, `evidence/2026-12-18_restore_report.json` | Logical backup only; backups are not encrypted (they hold no secrets, but they are private data); no schedule until hosted |
| File storage | CONDITIONAL PASS | `storage.py` | `test_storage.py` | Real bucket untested |
| PC footage upload | CONDITIONAL PASS | `uploads.py`, `tools/pc_upload.py`, migration 0008 | `test_uploads.py` | Parts are staged on the control plane's disk before storing (fine for a single host; with object storage, direct multipart upload to the bucket would save a copy). Truncation check reads packet times; silent corruption inside an otherwise whole file is the source file's problem, not caught |
| Environments (local, staging, production) | Local only, by decision | | | Hosting parked |

### The case the 17 Dec mutation round missed

- **What was changed:** the `with check` clause was removed from the row-level security policy that every table gets.
- **Why no test failed:** it was an equivalent change. When a Postgres policy has no `WITH CHECK`, Postgres applies its `USING` rule to writes as well, so cross-workspace inserts and row moves were still refused. Confirmed by hand on 18 Dec: with the clause removed, both kinds of write are still refused, and `pg_policies.with_check` reads empty.
- **Could it affect production:** not today. It would if anyone later loosened the read rule (for example to share some rows between workspaces): writes would quietly loosen with it.
- **Fix:** `test_every_policy_states_its_write_check_explicitly` requires every policy to carry an explicit write check equal to its read rule, and `test_a_row_cannot_be_moved_into_another_workspace` covers row moves. The same change is now caught (mutant R1 in the 18 Dec round).

### Mutation round, 18 Dec 2026 (`phase1/mutate.py`)

20 deliberate breakages across the new safeguards, 20 caught: the 17 Dec miss; five in sign-in (nonce, idle expiry, channel reach, revoked members, state signature); three in import (duplicates, retention, failure logging); three in notifications (double send, endless retries, dedupe); three in backup (audit verification, integrity check, overwrite); four in uploads (part hashes, truncated video, channel access, role); and one in the API (answering before the data is saved).

That last one was a real bug, found while building uploads: FastAPI by default finishes request dependencies after sending the response, so a worker or the PC tool could be told "done" a moment before the database committed. Under the real server the new stress test failed 3 times out of 3 without the fix. Every database-holding dependency now commits before the response leaves.

### Phase 0 conditions carried forward (unchanged, still open)

- **Test A, workflow engine, CONDITIONAL PASS:** the three safeguards are built and tested (effects claimed once, one orchestrator per executor, stuck-workflow alert). Still owed: re-run the kill kit on the managed database once chosen; a release procedure for workflows in flight.
- **Test C, rented worker, CONDITIONAL PASS:** tested on open-licence footage only; real footage to a rented machine, a voice model on a rented card, processor-only machines and more than one data centre not tested. Rented machines get an automatic stop and never hold an account permission.
- **Test F, indexing and rendering, CONDITIONAL PASS:** the whole pipeline has not run on channel footage on a rented machine; one full run on EP02 footage before Phase 3.
- **Test E, footage description, FAIL:** the description model is not a trusted source. It invents details in about 1 in 5 frames. Nothing in Phase 1 uses it. It must pass before the indexing step is built (Phase 3). Speech-to-text on narration passes (under 2% word errors).
- **Tests D, G, H BLOCKED** on Hamdan (voice scores, Google Cloud project, security actions). Not marked done.
- **Locks:** publishing closed, YouTube connection closed, budget enforced, no budget set.

### Outstanding actions that only Hamdan can take

1. Listen to the blind voice pack and send scores (test D).
2. Create the Google Cloud project, then say go for the private test upload (test G).
3. The five account security actions and the Windows 10 decision (test H, `phase0/test-h-security/CHECKLIST.md`).
4. Set a monthly budget.
5. Confirm a sample of the frame labels.
6. When production is near: approve hosting (about AU$7.50 a month, BinaryLane Sydney, open-source stack), which unblocks criteria 3, 4, 7, 8, 9 and 10 for real.
7. For a real YouTube import before then: run `tools/youtube_fetch.py` once on the PC (read-only, existing key).
8. For phone notifications: install the free ntfy app and subscribe to a private topic (the topic name goes into CreatorOS's settings, never into chat).

## Two blueprint items that Phase 0 did not do

Blueprint section 9 says the managed database provider would be priced in Phase 0 and the sign-in provider confirmed in Phase 0. Neither was among the nine Phase 0 tests and neither has been done. Both are choices with a monthly cost, so they come to Hamdan as a short priced comparison before any account is opened. They do not block slices 2 to 4, which run on the local database.

## Requirements carried in from Phase 0

1. Every step with an outside effect checks before it acts and carries an idempotency key; a test proves it is safe to run twice.
2. Exactly one orchestrator per executor ID, enforced by a database lock at start-up.
3. A release procedure for workflows in flight, and an alert on any workflow pending too long.
4. Re-run the workflow kill kit against the managed database once chosen.
5. Graphics-card encoding is an optional, probed worker capability; the processor is the default encoder.
6. One render job per machine. Rendering on processor-only machines.
7. The worker image pins its own tool versions.
8. Rented machines are created with an automatic stop and never receive an account permission.
9. Retention: other channels' API statistics expire within 30 days; no stored scores built on them; written observations hold no API figures; current figures fetched on demand. (Tables arrive in Phase 2; the deletion job is a Phase 2 exit test.)
10. Budget ledger with a hard monthly cap. Built in slice 1.
11. Footage goes from the PC to object storage once, in the background, before any machine is rented; machines fetch from storage. Measured 17 Dec: the home connection uploads at about 6 megabits a second, 23 minutes per GB, so sending footage to a machine per job wastes rented time. This makes object storage (package 8) a prerequisite for rented-first production.

## Slice 1, built 17 Dec 2026

Code: `creatoros/` (Python 3.12 or later, psycopg 3, Postgres 16). Tests: `tests/`.

| Piece | What it does |
|---|---|
| `db/migrations/0001_foundation.sql` | 14 tables: workspace, user_account, membership, api_token, channel, channel_mode, consent_record, policy_rule, policy_decision, stop_switch, cost_entry, provider_price, budget, audit_log. Every table has the shared columns and forced row-level security. Nine are append-only, enforced by a guard in the database and by withholding update and delete rights |
| `db/__init__.py` | The only place connections open. `tenant()` runs one transaction as the restricted role inside one workspace |
| `db/migrate.py` | Applies numbered SQL files once, in order, and refuses to continue if an applied file was edited |
| `db/scope.py` | The single query layer for channel scope: channel records cannot be read without naming a channel |
| `audit.py` | Appends hash-chained entries; `verify` names the first entry that no longer matches |
| `finance.py` | Money as whole micro-dollars; monthly cap; headroom is zero with no budget |
| `policy.py` | Rules in code, versions recorded per workspace; stop switch first; default deny; a refused action is undone but the refusal is kept |
| `identity.py` | Workspace, first owner, roles, channels |

Test results: 16 passed in under a second on Postgres 16.15. Checked that the tests can fail: seven deliberate faults were introduced one at a time (role not switched, isolation left off a table, channel filter dropped, audit hash not compared, missing budget treated as unlimited, append-only guard removed, refusal not re-recorded) and each was caught.

Limits of slice 1, stated plainly:

- A cross-workspace read returns no rows; it does not raise an error. Cross-workspace writes do raise.
- Tested on a local database only. The managed database may differ (roles, extensions) and must rerun the same tests.
- No HTTP interface yet, so no sign-in, no tokens in use, no rate limits.
- `channel_mode.mode` has no fixed list of values yet; the operating modes are defined in blueprint section 15 and get their check when the policy rules for them are written.
- Nothing can release an engaged stop switch through the policy engine yet (it needs the owner-role rule in slice 2).
- Estimated costs are not yet reconciled against measured ones.
- The audit chain proves order and content inside the database. It does not yet publish its latest hash anywhere outside, so a party able to rewrite the whole table could rebuild the chain. An outside anchor is a later item.

Naming differences from the blueprint, with reasons: `user_account` for `user` (reserved word in SQL). `user_account` and `provider_price` carry a workspace key like every other table, so the isolation rule has no exceptions.

## Slice 2a, built 18 Dec 2026

| Piece | What it does |
|---|---|
| `db/migrations/0002_tasks.sql` | Four more tables: worker, task, notification, event. `event` is append-only and split by month (24 months created) |
| `broker.py` | Queue a task once per idempotency key; lease it to one able worker; heartbeat; fenced completion (only the current lease holder can finish); retries up to a limit, then failed with a notification |
| `api.py` | The worker protocol over HTTP (FastAPI): hello, lease, heartbeat, complete, fail. A worker token names its workspace and is checked inside it; only its hash is stored |
| `worker/runtime.py` | The worker: standard library only, no database access. Start-up probe that tags card encoding only if a real test encode works. Two stand-in steps |

Test results: 26 passed in 12 seconds locally. The process test starts the control plane and a worker as real programs, kills the worker with no warning while it holds a task, starts a second worker, and checks that all three tasks finish, each exactly once, with only the interrupted one run twice. Five deliberate faults in the broker (any token may finish, expired leases never retaken, capability filter dropped, revoked token accepted, duplicate queueing) were each caught.

Limits of slice 2a:

- The protocol runs over plain HTTP on one machine. HTTPS comes with the host.
- One database connection per request; no pool, no rate limit yet.
- A step that was interrupted runs again from the start. Steps with outside effects need the idempotency rule (requirement 1) before any exist.
- The workflow engine (DBOS) is not wired in yet, so there is no multi-step pipeline, and the three test A safeguards are not built.
- Notifications are rows in a table; nothing sends them anywhere.
- Tested with two workers and three tasks. No load test.

## Slice 2b, built 18 Dec 2026

| Piece | What it does |
|---|---|
| `workflows.py` | DBOS started per executor, with its own tables in a sibling database. A demonstration pipeline: queue a task, wait for it durably, record the result once |
| Safeguard 1 | `once()`: a step with an outside effect records its key in the same transaction as the effect, so running the step twice acts once. New append-only table `effect_record` (`0003_effects.sql`) |
| Safeguard 2 | A database lock named after the executor. A second orchestrator with the same executor ID refuses to start; a killed one releases the lock |
| Safeguard 3 | `stuck_workflows()` finds workflows pending past a limit or started under another application version; `report_stuck()` raises one notification per workflow |

Test results: 30 passed in 27 seconds. The kill test runs the control plane, a worker and the orchestrator as separate programs, kills the worker and the orchestrator while the task is in progress, then starts a new worker and restarts the orchestrator under the same executor ID: one task (run twice because its worker died), one completion event, one effect record. Five deliberate faults (effect claimed every time, executor lock skipped, stuck alert repeated, version not checked, recovery under a new identity) were each caught.

Limits of slice 2b:

- Only one pipeline, and it is a stand-in. Real pipelines come with the step registry in Phase 3.
- The release procedure is an alert, not an automatic drain: a person still decides whether to keep the old version running.
- Kill tests ran on a local database. Requirement 4 (rerun against the managed database) still stands.
- Nothing runs `report_stuck()` on a schedule yet.

## Slice 3, built 18 Dec 2026

| Piece | What it does |
|---|---|
| `db/migrations/0004_files.sql` | `stored_file`: hash, size, type and backend per workspace. Append-only |
| `storage.py` | A file's name is the SHA-256 of its bytes inside its workspace's prefix. `LocalStore` (a folder) and `S3Store` (any S3-compatible service; R2 is the blueprint's choice). Signed, expiring links for download and upload; an upload link is bound to one hash and size. `register()` reads the stored bytes back and refuses, and deletes, anything that does not match its name |
| `api.py` | Serves the local store's signed links. With S3 the links point at the storage service, so workers never hold storage keys |
| `worker/runtime.py` | `download()` refuses bytes that do not match the expected hash; `upload()` sends a file through a signed link |

Test results: 38 passed in 29 seconds. Storage tests run against both backends; the S3 backend runs against moto, a local S3 emulator. Five deliberate faults (upload hash not checked, any link accepted, bad bytes kept, no workspace prefix, worker skips its hash check) were each caught.

Found while testing: Python's built-in web client labels an upload as a web form unless told otherwise, and the S3 emulator then hung. The worker now sends an explicit binary type. Whether R2 would have rejected it is not known.

Limits of slice 3:

- Not tested against Cloudflare R2 itself. R2 is S3-compatible but differs in places (for example, which checksum headers it accepts). One test run against a real bucket is needed before staging.
- Local uploads are read into memory before checking; fine for tests, not for 400 MB clips. The S3 path streams.
- `register()` reads the whole file back from S3 to check it. For large footage that is one extra download per upload: free on R2 (no download fee) but it takes time.
- No upload tool for the PC yet (requirement 11).

## Order of the next slices

4. Import from the control room and the vault (read-only), flagged with their source.
5. Hosting: managed option (about US$33 to $35 a month) declined by Hamdan on 18 Dec 2026. Open-source option written up in `phase1/hosting-options.md`: PostgreSQL, pgBackRest, Garage, Pocket ID and Caddy on one small rented server, about US$6 to $12 a month. Decision 18 Dec 2026 15:05: no hosting until production is proven and running; revisit then (BinaryLane Sydney 2 GB, about AU$7.50 a month, was the cheapest fit). Until then CreatorOS runs locally and the exit tests that need a hosted copy (restore rehearsal on the real setup, storage on a real bucket) wait. Then staging, backup and the restore rehearsal.
