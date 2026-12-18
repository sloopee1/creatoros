# CreatorOS Phase 2 register: the measurement loop

Updated 18 Dec 2026, about 17:10 Sydney. Statuses: PASS, CONDITIONAL PASS, FAIL, BLOCKED, NOT STARTED.

**Mocked versus real.** Nothing in Phase 2 has touched the real YouTube APIs. The Google Cloud project does not exist yet (Phase 0 test G), the account security checklist is not done (test H, a precondition for storing any channel permission), and no running CreatorOS is reachable from Hamdan's browser (hosting parked). Every YouTube-facing result below was obtained against `tests/fake_google.py`, a stand-in that answers in Google's documented response shapes and can be made to misbehave. A mocked pass shows the logic is right if Google behaves as documented; it is not proof that it does.

127 tests pass locally and on GitHub (run 50236191361). 23 deliberate breakages of Phase 2 safeguards: 22 caught, 1 equivalent (`evidence/2026-12-18_phase2_mutation_round.txt`).

## Acceptance gate

| # | Criterion | Against the stand-in | Against real YouTube | Evidence | What it still needs |
|---|---|---|---|---|---|
| 1 | YouTube read connections work with appropriate permissions | PASS | BLOCKED | `test_the_token_lifecycle`, `test_bad_connections_are_refused...`, `test_the_owner_records_and_withdraws_consent...` | Google Cloud project, security checklist, a reachable CreatorOS, then one real connection per channel |
| 2 | Read and publish grants stay separate | PASS | n/a (structural) | One grant row per channel and access; the policy refuses publish connections by its own rule; the database refuses a read grant carrying any write scope; no code names a write scope or sends a write to a YouTube API (`test_publishing_and_youtube_writes_stay_locked`) | Nothing |
| 3 | Own-channel analytics can be ingested | PASS | BLOCKED | `test_ingestion_stores_reach_ctr_retention_and_breakdowns` | As 1 |
| 4 | Existing videos show reach, CTR and retention | PASS | BLOCKED | Same test: impressions, click-through rate, average view duration and percentage, retention curve, traffic sources, countries | As 1. Google's current metric list names `videoThumbnailImpressions` and `videoThumbnailImpressionsClickRate`; which reports accept them is unconfirmed. If YouTube refuses them, the run records "unavailable" and keeps everything else (tested) |
| 5 | Analytics records stored correctly | PASS | | Long form (absent stays absent, never zero), Pacific-time days, provisional flag for the last 3 days, source and retrieval time on every figure | |
| 6 | Repeated ingestion creates no duplicates | PASS | | `test_repeat_ingestion_creates_no_duplicates_and_keeps_corrections`: second run 0 inserted, 0 updated; a later YouTube correction updates in place and keeps the old value | |
| 7 | Hourly launch curves can be generated | PASS | BLOCKED | `test_hourly_launch_curves_align...`: aligned on publish time, missed hours left missing, comparisons only over hours every video reached | As 1. Hourly figures are public counters (views, likes, comments); impressions, CTR and watch time exist only by day at YouTube |
| 8 | Manual publication records work | PASS | | `register_manual`, the publications endpoint, uploads found on the channel recorded as publications | |
| 9 | Character Trial EP02 shown as manually published | PASS | | From the real control room: method manual, linked to its card, publish time 16 Dec 02:00 Sydney marked "from the control room schedule" until YouTube's own time replaces it (logged when it does) | First real ingestion confirms the time |
| 10 | Predictions recorded before publication | PASS | | The database stamps its own clock, refuses new predictions once published, refuses edits and deletes; corrections name what they replace and why (`test_predictions_come_before_publication...`, `test_the_ledger_uses_the_database_clock`) | |
| 11 | Actual outcomes compared with predictions | PASS | | `test_baseline_predictions_compare_and_autopsy_with_evidence`; an outcome counts only once every day in its window has settled | Real data |
| 12 | First autopsies generated with evidence | PASS | | Every finding carries its figures; correlation is labelled as such; uncertainties listed; worked example in `evidence/2026-12-18_mocked_measurement_example.json` | With 2 real videos so far, real autopsies will mostly say "not enough history" (by design: no comparison below 3 earlier videos) |
| 13 | Competitor statistics retrieved on demand | PASS | BLOCKED | `test_competitor_figures_on_demand...` | The existing API key placed in the running CreatorOS's settings |
| 14 | Competitor API statistics kept 30 days at most | PASS | | Unreadable after 29 days, refused by the database beyond 29, deleted daily | |
| 15 | Prohibited derived scores not kept beyond the period | PASS | | Derived figures take their source's expiry and are deleted with it, by the job and by cascade | |
| 16 | Written competitor observations kept | PASS | | Kept indefinitely; text that carries counts, percentages or scores is refused by the app and the database | |
| 17 | The automated deletion job works | PASS | | Daily schedule installed in the real workflow engine (checked: 4 schedules listed); crash mid-run then rerun finishes; second run harmless | Runs once CreatorOS runs |
| 18 | A planted 31-day-old competitor record is deleted | PASS | | `test_a_planted_31_day_old_competitor_record_is_deleted...` and the recorded example: planted record gone, fresh ones kept, notes kept, audit entries written, check passed | |
| 19 | Own-channel analytics not wrongly deleted | PASS | | 400-day-old own figures under a live grant kept; a paused grant keeps its data; only a revocation deletes, at the next run (Google's deadline: 7 days) | |
| 20 | All security and regression tests pass | PASS | | 127 passed locally and on GitHub | |

Summary: 15 PASS. 5 pass against the stand-in only (1, 3, 4, 7, 13); against real YouTube they are BLOCKED on Hamdan's setup. 0 FAIL.

## Feature register

| Feature | Status | Files | Database | Limits |
|---|---|---|---|---|
| Read connections (OAuth, PKCE, offline access) | PASS mocked, real BLOCKED | `youtube.py`, `api.py` | `youtube_grant` (0009) | Tokens sealed with AES-GCM, key in the environment; lose the key and connections must be made again |
| Consent gate | PASS | `policy.py` (`youtube.connect.read@1`), `api.py` | `consent_record` | Hamdan records it after the security checklist |
| Quota | PASS mocked | `youtube.py` | `quota_use` | Stops at 9,000 of 10,000 Data API units; Analytics calls capped at 2,000 a day (YouTube publishes no unit cost for them) |
| Analytics ingestion | PASS mocked, real BLOCKED | `analytics.py` | `ingest_run`, `ingest_error`, `metric_value`, `metric_revision` | Daily granularity only (YouTube's); traffic-source, retention and country breakdowns are whole-life windows, replaced as they grow |
| Launch curves | PASS mocked, real BLOCKED | `launch.py` | `stat_snapshot` | Hourly needs the hourly job running from the moment of publication; a video published while CreatorOS was down has a gap at its start |
| Publications | PASS | `ledger.py` | `publication` | Uploads found on the channel are recorded with method "unknown" until Hamdan says how they were made |
| Prediction ledger | PASS | `ledger.py` | `prediction` (append-only, trigger) | Baseline rule: median of 3 or more earlier videos, range = lowest to highest of them, stated as not a probability interval; with fewer, recorded as unknown |
| Autopsies | PASS | `ledger.py` | `autopsy` | Transparent thresholds (CTR under 75% of usual, views under 67%, average view duration under 80%); first version, untested on real data |
| Competitors | PASS mocked, real BLOCKED | `competitors.py` | `competitor`, `competitor_stat`, `competitor_derived`, `competitor_observation` | The figure guard on observations is a pattern check: it blocks the common ways of writing a count, not every conceivable one |
| Retention job | PASS | `retention.py`, `jobs.py` | `retention_run` | Also enforces: authorization re-confirmed every 30 days, revoked channels' data deleted |
| Scheduled jobs | PASS | `jobs.py`, `workflows.py` | DBOS schedules | Only while an orchestrator runs with `CREATOROS_SCHEDULES=1` |
| Dashboard | PASS (minimal) | `api.py` (`/measure` and `/api/v1/measure/...`) | | Plain tables, no charts; stale and incomplete data flagged |

## Open question for Hamdan: YouTube's rule on derived metrics

YouTube's developer policies (III.E.4.h) say an API client must not use API data "to create new or derived data or metrics", and must label any non-YouTube metric shown next to YouTube data. Predictions and autopsies compare your own figures with your own earlier videos (medians, ratios, weighted averages). As built:

- these comparisons are made when asked, shown with the disclosure "CreatorOS calculations, not YouTube metrics", and never stored as metrics;
- autopsy records keep YouTube's own figures as evidence, plus the comparison used;
- nothing of the kind is kept for competitors.

Whether that is within the policy for a personal tool is a judgement for you (it sits next to your earlier decision not to apply for the analytics amendment). It is flagged, not decided.

## Phase 0 conditions that still apply

- Test A (workflow engine, CONDITIONAL PASS): the scheduled jobs run in that engine; the kill kit still has to be re-run on a managed database.
- Test E (footage description, FAIL): not used anywhere in measurement (`test_nothing_in_measurement_uses_the_failed_description_model`).
- Tests G and H (BLOCKED): now also block real Phase 2 integration. H must be done before any channel permission is stored, enforced by the consent gate.
- Publishing locked, YouTube write access locked, budget enforced with no budget set. Phase 2 spent nothing.

## Deviation D-P2-R1 — impressions and CTR via the Reporting API (18–19 Dec 2026)

- Finding: on the first real fetch (Character Trial, 18 Dec 2026) the Analytics API refused
  `videoThumbnailImpressions` and `videoThumbnailImpressionsClickRate`. YouTube serves them only in the
  Reporting API's `channel_reach_basic_a1` daily files.
- Change: CreatorOS no longer asks the Analytics API for them. An owner can switch on a reach reporting job
  per channel (button on the Measurement page). Each fetch imports new files once; rows for any other channel
  are skipped. Switching off, or disconnecting the channel, deletes the job at Google.
- This is the first non-GET call to Google. It is limited in code to creating or deleting that one report
  type's job. No new OAuth scope: `yt-analytics.readonly` covers it. Approved by Hamdan, 18 Dec 2026 23:58.
- Job creation verified against the real Reporting API, 19 Dec 2026 00:06 Sydney (after enabling the API in the Cloud project). File import NOT yet verified: first files due about 21 Dec.
- Also: a settled-days check now asks YouTube for each video's views total, so days missing from the daily
  report are confirmed as no-view days or flagged as missing. Verified live 18 Dec: EP01 5 of 5, 4 no-view days.
