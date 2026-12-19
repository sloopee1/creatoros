# Phase 6 — Publishing: progress register

Built 19 Dec 2026. Real publishing is **LOCKED** and was never unlocked. No real upload, schedule or publication was made.
Nothing was spent (cap US$0): no GPU, paid API, hosting, subscription or new external service.
Every upload test ran against `creatoros/publishing/simulator.py`, an in-process fake of Google's sign-in and the
YouTube Data API that never opens a network connection. **Simulator results show how CreatorOS behaves; they do not
prove how YouTube behaves.**

## 1. Phase 5 entry gate

| Check | Result | Evidence |
|---|---|---|
| Phase 5 gate recorded | 22 PASS, 1 CONDITIONAL PASS (criterion 3: model reviewer proven only against a recorded model) | `phase5/REGISTER.md` |
| CI green on Phase 5 head | yes, 2ce62a8 | GitHub Actions |
| Phase 5 mutation round | 35/35 caught | `phase5/evidence/` |
| Phase 5 tests with Phase 6 changes | all pass (see §5) | full suite run |

Entry gate: **met**, with Phase 5's conditional carried forward unchanged.

## 2. YouTube facts used (official sources, read 19 Dec 2026)

| Fact | Source |
|---|---|
| `videos.insert` has its own bucket: 100 calls/day, 1 unit each; other methods share 10,000 units/day; resets midnight Pacific; invalid calls still cost ≥1 | developers.google.com/youtube/v3/determine_quota_cost |
| Costs used: videos.update 50, videos.list 1, thumbnails.set 50, captions.insert 400, captions.update 450, captions.list 50, playlists.list 1, playlistItems.insert 50, playlistItems.list 1, channels.list 1 | same page |
| `status.publishAt` works only on a private, never-published video; a past time publishes at once | Videos resource reference |
| `status.containsSyntheticMedia` is echoed by insert/update but not returned by videos.list | Videos resource reference |
| Title ≤100, description ≤5,000 characters, no `<` or `>`; tags ≤500 characters | Videos resource reference |
| Resumable protocol: POST for a session URI, PUT chunks with Content-Range, `bytes */N` status check (308 partial, 200/201 done, 404 expired) | Resumable upload guide |
| thumbnails.set: JPEG/PNG, ≤50 MiB, needs a channel allowed custom thumbnails | thumbnails.set reference |
| Captions and playlist items need `youtube.force-ssl`; uploads need `youtube.upload` | method references |
| Uploads from unverified API projects created after 28 Jul 2020 are restricted to private | Videos: insert reference — **not confirmed for Hamdan's project** |

No cost, limit or disclosure value was invented. The daily limits are stored with their source and can be changed
only by the owner, who must name the source (e.g. the Google Cloud console's quota page).

## 3. Features

| # | Feature | Status | Files | Tests |
|---|---|---|---|---|
| 1 | Upload queue (create, idempotent, queue, cancel, history) | PASS | `publishing/jobs.py`, migration 0014 `upload_job`, `upload_event` | duplicate jobs; queue/cancel; tamper guards |
| 2 | Persistence across app and worker restarts | PASS | `jobs.requeue_due`, broker leases | dropped connection resumed on a new DB connection and a new gateway worker |
| 3 | Gateway worker | CONDITIONAL PASS | `publishing/worker.py`, `jobs.run_once` | runs simulated jobs end to end; **not deployed to a cloud host** (US$0 cap) |
| 4 | Resumable upload | PASS (simulated) | `jobs._upload`, `gateway.start_upload/session_status/send_chunk` | resumes from the confirmed byte; whole file arrives |
| 5 | Duplicate protection | PASS (simulated) | one live job per package+target; marker tag; reconcile before any new session; caption adoption; playlist membership check | lost final answer + expired session → adopted, not re-uploaded |
| 6 | Independent channel identity check | PASS (simulated) | `connect.finish`, `jobs.run_job` step 2, `gates.check` | channels.list at sign-in and before every upload |
| 7 | Wrong-channel refusal | PASS (simulated) | same | wrong Brand Account sign-in revoked; token reaching another channel cancels the job, grant set to error, owner notified |
| 8 | Separate read and publish permissions | PASS | `youtube_grant` scope check; `youtube.connect.publish` rule (exact scopes, owner only, consent record) | broader scopes refused by the database and by policy |
| 9 | Thumbnails | PASS (simulated) | `jobs._thumbnail`, `packages.check_thumbnail_file` | approved bytes uploaded and verified; refusal → manual step, never a substitute |
| 10 | Captions | PASS (simulated) | `jobs._captions`, `packages.parse_srt` | inserted once, rerun updates (no duplicate track); captions from another render refused |
| 11 | Playlists | PASS (simulated) | `jobs._playlist` | never created; missing → manual step; another channel's playlist refused |
| 12 | Scheduling and visibility | PASS (simulated) | `packages._when`, `youtube_body`, `jobs._compare` | timezone-aware only, ≥15 min ahead; scheduled = private+publishAt; shifted time → needs attention, never public |
| 13 | Localised metadata | PASS (simulated) | `translation` table + approval; `localizations` | unreviewed or foreign translation refused; fr localization verified |
| 14 | Disclosure fields | PASS | `packages.disclosure_values` (from Phase 5 decisions only) | missing decision blocks the package; paid placement and synthetic media mapped; credits required in the description |
| 15 | Quota ledger | PASS | `quota_call`, `quota_config`, `gateway.report/set_limit` | documented units per call; local refusal before exceeding; YouTube quota errors wait for the Pacific reset |
| 16 | Manual-step tracker | PASS | `manual_step`, `manual_step_event`, `controls.manual/manual_update` | deduplicated; only a person closes; "done" needs evidence |
| 17 | Pace guard | PASS | `pace_limit`, `controls.pace_check/set_pace/pace_exception` | 3/week default from Phase 4 target (labelled a CreatorOS limit, not a YouTube rule); exception owner-only, audited |
| 18 | Explicit batch consent | PASS | `publish_consent`, `publish_consent_item` | owner only; names each video with channel, visibility, time, thumbnail |
| 19 | Changes void consent | PASS | `packages.live_fingerprint`, `controls.consent_for` | thumbnail, disclosure, translation or new version → refused |
| 20 | Publishing lock | PASS | `publishing_lock`, `publishing_locked()`, `controls`, policy `publishing` v2 | locked by default; unlock needs the owner, the exact phrase and a real publish grant (none exists) |
| 21 | Direct API calls refused | PASS | `publishing/web.py` calls the same functions; `Gateway` refuses to build for YouTube while locked | queue, publish-now and unlock routes return 403 |
| 22 | Failure recovery | PASS (simulated) | `_soft_fail`, `_handle`, `requeue_due` | 5xx, dropped connection, worker crash, expired token |
| 23 | Reconcile uncertain uploads | PASS (simulated) | `jobs._upload` | marker search before any new session |
| 24 | Audit | PASS | `audit.append` throughout; refusals audited by policy | hash chain verifies; isolation between workspaces |

## 4. Deviations (recorded)

1. **Phase 1 gate 15 test revised.** `test_publishing_and_youtube_writes_stay_locked` used to forbid any write scope
   or upload code anywhere. Phase 6 requires publishing code, so the test now requires write scopes and the upload
   endpoint to appear only in `creatoros/publishing/` (and the scope list in `policy.py`), the read path to stay
   GET-only with the two read scopes, and the guarding rules to be registered. Intent kept: publishing exists only
   behind the gated module.
2. **Phase 2–5 "no publish route" assertions** now allow only `/api/v1/publishing/*`, `/publishing` and the
   publishing sign-in route.
3. **Policy rules renamed**: `publish.closed` → `publishing` v2; `youtube.connect.closed` → `youtube.connect.publish` v1.
4. **Simulator target.** Jobs carry `target` = `youtube` or `simulator`; same code and gates, different transport.
   Simulated grants work only with the simulator; a simulated job never creates a publication record.
5. **Gateway worker not deployed.** It is a separate process (`python -m creatoros.publishing.worker`) holding no
   files; deploying it to a cloud host would cost money or need an approved free host. Not done.

## 5. Tests

| Suite | Result |
|---|---|
| `tests/test_publishing.py` | 24 passed |
| Full regression suite (all phases) | 268 passed, 0 failed (`phase6/evidence/full-suite.txt`) |
| Mutation round 1 | 27/32 caught (`phase6/evidence/mutation-round.txt`) — missed G2, G7, K3, Q2, P2 |
| Fix | added `test_each_gate_refuses_on_its_own` and `test_youtube_quota_errors_wait_for_the_reset_and_are_never_final` |
| Mutation round 2 (the five) | 5/5 caught (`phase6/evidence/mutation-round-2.txt`); overall 32/32 |

Defects found and fixed during Phase 6: thumbnails/captions/playlists treated YouTube 5xx as permanent (now retried);
a waiting job burned broker attempts and looped the worker (now the task completes and `requeue_due` hands it back
when its time comes); `uploaded` was treated as final mid-pipeline (now final only once verified); finished steps were
repeated on rerun (now skipped); simulator tokens did not survive a process boundary (now self-describing).

## 6. Known limitations and dependencies

- No real upload has ever been made. Phase 0 test H (account security) and test G (one private test upload) are still
  BLOCKED and must come before any unlock.
- Whether Hamdan's Google Cloud project is unverified (private-only uploads) is not confirmed.
- Custom thumbnails need a verified channel; this is surfaced as a manual step, not assumed.
- The gateway worker is not deployed anywhere.
- Simulator behaviour is modelled on Google's documentation; real responses may differ in detail.
- `containsSyntheticMedia` cannot be read back via videos.list; CreatorOS keeps the insert response's echo as evidence.
