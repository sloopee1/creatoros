# Phase 4 register: planning and packaging (19 Dec 2026)

Authority: CreatorOS technical blueprint v2, the Phase 4 brief (19 Dec 2026). Statuses: PASS, CONDITIONAL PASS, FAIL,
BLOCKED, NOT STARTED. Spend in Phase 4: **US$0** (cap US$0). Nothing uploaded, scheduled on YouTube or published. No
channel connected. Phase 3 register is kept as it was (`phase3/REGISTER.md`).

## Entry gate (Phase 3)

Checked again before starting, not taken from the Phase 3 report: full suite 199 passed
(`evidence/2026-12-19_phase3_entry_gate_suite.txt`), CI green on the Phase 3 commit, every Phase 3 gate item has a test.
Phase 3's three CONDITIONAL PASS items stand unchanged: clip port tested on own-work footage only (#13), placeholder
voice (#15, #16).

## Decisions carried in, and where they conflict with this brief

| Decision (Hamdan, 19 Dec) | Phase 4 rule | What Phase 4 did |
|---|---|---|
| "Use the current ElevenLabs voice … until I sort out the open source" | "Do not select a production voice before the blind voice test"; cap US$0 | Nothing built for ElevenLabs. Placeholder voice stays. Decision recorded for the phase that lifts the rule |
| Footage: fair dealing for criticism or review, dialogue clips kept, rules per video (credit, clip limits, altered framing, analysis) | Out of Phase 4 scope; "do not bypass platform restrictions" | Not built. The rights registry from Phase 3 still blocks any asset without a verified basis |

## What was built

| Feature | Status | Files | Database | API / UI | Tests | Known limits |
|---|---|---|---|---|---|---|
| Ideas: create, edit, status flow, history | PASS | `planning/ideas.py` | `idea`, `idea_event` (append-only) | `POST/GET /api/v1/ideas…`, `/plan` | 3 | – |
| Claims and typed evidence | PASS | `planning/ideas.py` | `idea_claim`, `evidence` (checks: judgement/hypothesis/estimate never verified; verified needs a source; competitor observations hold no figures; competitor-stat evidence expires with the stat) | `/api/v1/ideas/{id}/claims`, `/evidence` | 4 | A person can still type a false source reference; only first-party analytics are checked against stored figures |
| Retention of competitor-backed evidence | PASS | `retention.py` step 2b | – | – | 1 | Same open policy question as Phase 2 (derived metrics refused, not resolved) |
| Pairwise comparison, assistant suggestions | PASS | `planning/compare.py` | `comparison` (append-only, reasoning required, evidence snapshot), `comparison_outcome` | `/api/v1/compare…` | 4 | Assistant suggestions are rule-based on recorded evidence; they cannot judge audience interest |
| Ranking with uncertainty | PASS | `planning/compare.py` | – | `/api/v1/ranking`, `/plan` | 2 | An ordering of judgements, not a measurement; few comparisons = wide ranges |
| Capacity and calendar | PASS | `planning/capacity.py` | `channel_target`, `capacity_setting`, `calendar_slot` | `/api/v1/targets`, `/schedule`, `/calendar` | 2 | Hamdan's split: Claude researches, writes and checks; his time is approvals only, about 15 min a video against 4 h a week (estimate until measured). Claude's own time is not a capacity limit in the calendar |
| Pipeline recommender | PASS | `production/recommend.py`, two new pipeline definitions | – | inside `GET /api/v1/ideas/{id}` | 2 | `still_image_story` and `generated_hybrid` compile and are compared, but have never rendered a video (no licensed images; paid images refused) |
| Per-beat treatment planner | PASS | `planning/treatments.py` | `treatment_plan`, `treatment_plan_beat` | `/api/v1/ideas/{id}/plans`, `/plans/{id}/treatment`, `/produce`, `/treatments/catalogue` | 3 | Generated video, motion graphics, coded and character animation, hybrid composition: listed as unavailable |
| Title and thumbnail lab | PASS | `planning/packaging.py` | `title_variant`, `thumbnail_variant`, `packaging_check` | `/titles`, `/thumbnails`, `/distinctness`, `/packaging/override` | 2 | Variants are written or supplied by a person; CreatorOS does not generate titles or thumbnails (no model at US$0). Audience fit needs a person |
| Context test | PASS | `planning/packaging.py` | `packaging_check` | `/packaging/context`, `/packaging/assess` | 1 | Rules, not a click-through prediction; "clear in a second" and "compelling" are a person's call |
| A/B experiments and lessons | CONDITIONAL PASS | `planning/experiments.py` | `experiment`, `experiment_result` (append-only; trigger refuses a winner without YouTube's verdict), `lesson` | `/experiments`, `/results`, `/lesson`; lessons on `/plan` | 2 | No real result exists: an experiment runs on a published video and publishing is locked. Results are entered by a person from YouTube Studio |
| Results updating comparison confidence | CONDITIONAL PASS | `experiments.published_outcome`, `compare._weighted` | `comparison_outcome` | – | 1 | Proven with stored test figures only; refuses provisional figures |
| Approvals | PASS | `ideas.approve`, `treatments.approve`, `packaging.approve_variant`, `experiments.approve` | `approval` accepts only a person (database check) | `POST /api/v1/approvals/{type}/{id}` (owner role) | across files | – |

## Defects found during Phase 4 (fixed)

1. The assistant's comparison suggestion wrote two different rules under one name, so the second overwrote the first.
   Fixed: `claim_support` and `rights_risk` are separate factors; test checks each appears once.
2. "Complete results" for confirming a comparison was a flag the caller set. Fixed: refused when any cited YouTube
   figure is still provisional. Mutant P25 pins it.
3. Phase 3 recommender test expected the old output shape; updated to check the new labels (unmeasured is labelled
   unmeasured, measured says over how many productions). Not loosened.
4. Review bar coloured dialogue clips red, the same family as failed checks. Now blue.

## Evidence

- `evidence/2026-12-19_full_suite.txt`: 222 passed (Phase 0–4).
- `evidence/2026-12-19_mutation_round.txt`: 24 safeguards deliberately broken, 24 caught; 4 more added with the
  gate-18 and approval tests, 4 caught. 28/28.
- `evidence/e2e/2026-12-19_run.md`: whole flow on a throwaway database with sample data, labelled as sample:
  per-beat plan and a changed beat; recommender over 4 pipelines before and after a measured production; production
  started from the approved plan and finished; 8 ideas, 16 comparisons with one contradiction, ranking with ranges;
  13 videos scheduled into one week at 4 channels × 3 (12 fit, the 13th refused with the first week that has room);
  title and thumbnail checks, distinctness, an override, context test passing and blocking; an experiment that cannot
  run while publishing is locked; an inconclusive result that teaches nothing.

## Acceptance gate

| # | Criterion | Status |
|---|---|---|
| 1 | Idea management works | PASS |
| 2 | Evidence records are traceable | PASS |
| 3 | Unsupported judgement is rejected or clearly labelled | PASS |
| 4 | Pairwise idea comparison works | PASS |
| 5 | Rankings reflect accumulated comparisons | PASS |
| 6 | Comparison confidence and uncertainty are visible | PASS |
| 7 | Channel capacity checks work | PASS (updated 19 Dec 17:45: Hamdan set the split — Claude researches, writes and checks; his time is approvals, estimated at 15 min a video) |
| 8 | The calendar supports the three-upload-per-week target | PASS |
| 9 | Pipeline recommender compares three pipelines for one idea | PASS (four) |
| 10 | Pipeline recommendations include transparent trade-offs | PASS |
| 11 | Per-beat treatment planning works | PASS |
| 12 | Title variants can be created and evaluated | PASS |
| 13 | Thumbnail concepts can be created and evaluated | PASS |
| 14 | Near-identical variants fail distinctness checks | PASS |
| 15 | Packaging context tests work | PASS |
| 16 | A/B experiments can be registered | PASS |
| 17 | Real experiment outcomes can be recorded | CONDITIONAL PASS: recording and its rules proven; no real outcome while publishing is locked |
| 18 | Genuine results can update comparison confidence | CONDITIONAL PASS: proven with stored test figures; no real published pair yet |
| 19 | No fabricated evidence or results can be saved as verified facts | PASS, within the limit above (a typed source is not checked against the outside world) |
| 20 | All relevant regression and integration tests pass | PASS (222; CI result in the commit log) |

Recommendation for Phase 5: **CONDITIONAL GO**. Conditions: a first real batch of comparisons by Hamdan; A/B results
wait for publishing to be unlocked.
