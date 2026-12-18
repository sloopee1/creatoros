# CreatorOS Phase 1: foundation

Authority: technical blueprint v2 (https://claude.ai/artifact/SnBxUWjMmnUyBDwKkWYd4e), sections 9, 10, 14, 15, 17 and 19. Approved to start by Hamdan on 17 Dec 2026, 22:14 Sydney: foundation build only, no channel connections. No spend is authorised for Phase 1 yet.

Goal (blueprint, section 17): one place that holds the truth.

## What "done" means

Three exit tests, from the blueprint. Phase 1 is not done until all three are shown with evidence.

| Exit test | State | Evidence |
|---|---|---|
| Cross-workspace and cross-channel reads are refused | Passing on the local database | `tests/test_foundation.py`, 16 tests |
| A trivial pipeline runs on all three worker types (cloud, home PC, rented) and survives a kill | Not started | Needs slice 2, a host and approvals |
| A restore from backup works | Not started | Needs the managed database |

## Work packages

| # | Package | State | Needs from Hamdan |
|---|---|---|---|
| 1 | Repository, tests on every change | Built. Tests run on every push through GitHub's test runner (free allowance for private repositories) | Nothing |
| 2 | Database core: migrations in code, shared columns, isolation by workspace in the database, channel scope in one query layer | Built for 14 tables | Nothing |
| 3 | Policy engine skeleton: allow, deny or needs approval; denied by default; every decision stored | Built | Nothing |
| 4 | Cost ledger and budget: whole micro-dollars, measured or estimated, monthly cap | Built. No budget on record means no paid action is allowed | A monthly budget, before anything paid runs |
| 5 | Audit log, hash-chained | Built | Nothing |
| 6 | Task broker and worker runtime: lease protocol over HTTPS, workers hold no database access, worker start-up probe, the three safeguards from test A | Next (slice 2) | Nothing to build and test locally |
| 7 | Notifications, events | Slice 2 | Nothing |
| 8 | Object storage adapter (content-addressed files) | Slice 3: local stand-in first | A Cloudflare account and an R2 bucket, before staging |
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

## Order of the next slices

2. Task broker, worker runtime and workflow engine: tables `task`, `worker`, `event`, `notification`; the lease protocol; DBOS wired in with the three safeguards; a trivial pipeline that survives a kill on a local worker. Adds FastAPI.
3. Object storage adapter with a local stand-in; content-hash addressing.
4. Import from the control room and the vault (read-only), flagged with their source.
5. Priced provider comparison for database, host, sign-in and storage, for Hamdan's decision. Then staging, backup and the restore rehearsal.
