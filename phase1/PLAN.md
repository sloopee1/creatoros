# CreatorOS Phase 1: foundation

Authority: technical blueprint v2 (https://claude.ai/artifact/SnBxUWjMmnUyBDwKkWYd4e), sections 9, 10, 14, 15, 17 and 19. Approved to start by Hamdan on 17 Dec 2026, 22:14 Sydney: foundation build only, no channel connections. No spend is authorised for Phase 1 yet.

Goal (blueprint, section 17): one place that holds the truth.

## What "done" means

Three exit tests, from the blueprint. Phase 1 is not done until all three are shown with evidence.

| Exit test | State | Evidence |
|---|---|---|
| Cross-workspace and cross-channel reads are refused | Passing on the local database | `tests/test_foundation.py` |
| A trivial pipeline runs on all three worker types (cloud, home PC, rented) and survives a kill | Done on one machine: a three-step pipeline survives its worker and its orchestrator both being killed mid-run and finishes exactly once. Not done: the three real worker types | Needs a host and approvals for the real worker types |
| A restore from backup works | Not started | Needs the managed database |

## Work packages

| # | Package | State | Needs from Hamdan |
|---|---|---|---|
| 1 | Repository, tests on every change | Built. Tests run on every push through GitHub's test runner (free allowance for private repositories) | Nothing |
| 2 | Database core: migrations in code, shared columns, isolation by workspace in the database, channel scope in one query layer | Built for 14 tables | Nothing |
| 3 | Policy engine skeleton: allow, deny or needs approval; denied by default; every decision stored | Built | Nothing |
| 4 | Cost ledger and budget: whole micro-dollars, measured or estimated, monthly cap | Built. No budget on record means no paid action is allowed | A monthly budget, before anything paid runs |
| 5 | Audit log, hash-chained | Built | Nothing |
| 6 | Task broker and worker runtime: lease protocol over HTTP, workers hold no database access, worker start-up probe; workflow engine with the three safeguards from test A | Built (slices 2a and 2b) | Nothing |
| 7 | Notifications, events | Tables and writes built (slice 2a). Delivery to a phone or inbox not built | Nothing |
| 8 | Object storage adapter (content-addressed files) | Built (slice 3): local store and S3-compatible store, signed links, hash checks. Tested against an S3 emulator, not yet against R2 | A Cloudflare account and an R2 bucket, after the priced comparison |
| 9 | Sign-in through a managed service with passkeys | Not started | Choice of provider; an account |
| 10 | Three environments: local, staging, production | Local exists | A host and a managed database, both priced and approved first |
| 11 | Import of the control room's channels, video cards, runs and lessons, and the vault's findings | Slice 4 | Nothing (read-only) |
| 12 | Backup and a rehearsed restore | After package 10 | Nothing beyond package 10 |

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
