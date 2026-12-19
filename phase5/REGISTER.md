# Phase 5 register: review, compliance and gates (19 Dec 2026)

Authority: CreatorOS technical blueprint v2 (section 12 review layers and tiers; "code outranks models"; "a check is
pass, fail, not run or waived"; modes per channel and action type; strikes entered by hand) and the Phase 5 brief.
Statuses: PASS, CONDITIONAL PASS, FAIL, BLOCKED, NOT STARTED. Spend in Phase 5: **US$0** (cap US$0). Nothing uploaded,
scheduled or published; no channel connected; no paid model called. Earlier registers are kept as they were.

## Entry gate (Phase 4)

Re-checked, not taken from the Phase 4 report: 222 tests passed on 19 Dec after the capacity change (commit 85acfc8),
CI green on the Phase 4 commit (280cc9e), every item in the brief's entry list has a test in `tests/test_planning.py`.
Phase 4's two CONDITIONAL PASS items stand (no real A/B result while publishing is locked; result-driven confidence
proven with test figures only).

## Platform facts relied on (read 19 Dec 2026)

- YouTube: disclose content that is meaningfully altered or synthetic **when it seems realistic**; clearly unrealistic
  content and minor edits need none; setting "Altered content" in Studio (support.google.com/youtube/answer/14328491).
  A synthetic voice narrating a video is one of YouTube's examples, so a realistic synthetic voice is flagged for a
  person, never decided by code.
- Community Guidelines strikes expire 90 days after issue; three in 90 days may terminate a channel
  (support.google.com/youtube/answer/2802032). Copyright strikes are a separate system; three active terminate the
  channel; Content ID claims are not strikes (support.google.com/youtube/answer/2814000).
- CreatorOS's own risk limit is internal and labelled so: by default any live platform strike, or three internal
  incidents in 90 days, restricts new productions, repair renders and approvals on that channel.

## What was built

| Feature | Status | Files | Database (migration 0013) | API / UI | Policy rules | Tests |
|---|---|---|---|---|---|---|
| Review player | PASS | `review/web.py` sections added to `/review/{id}` | `review_comment`, `review_status` (append-only) | comments with time, beat, segment, severity; review status | `review.comment`, `review.status`: a person, reviewer role or above | routes test |
| Targeted review, 11 categories | CONDITIONAL PASS | `review/findings.py` | `review_run` (what each pass received), `review_finding` (checks: evidence required; model findings always uncertain) | `POST /api/v1/review/{id}/run` | `review.run` by mode | 6 |
| Model reviewer | CONDITIONAL PASS | `findings.model_review` | as above | — | `provider.call` (local, US$0) and a promoted prompt | 1 |
| Frame confirmation | PASS | `review/frames.py` | `frame_evidence` (render artefact and its hash) ; trigger: a model's visual claim cannot be confirmed without frames from the same render | `POST /frames`, `GET /frames/{id}` | `frames.extract` | 2 |
| Repairs | PASS | `review/repairs.py` | `repair_request` (only status/assignee/fixed render change, each with an event), `repair_event` | `/repairs`, `/repairs/{id}/status`, `/repairs/apply` | `repair.request`, `repair.apply` (mode), `repair.update` (person) | 1 |
| Readiness engine | PASS | `review/readiness.py` | `readiness_record` | `GET /readiness`; shown on the player | used by `video.approve` | 6 |
| Approval inbox | PASS | `review/inbox.py` | computed from records; decisions in `approval` (new types; must point at an allowed policy decision) | `/inbox`, `/api/v1/inbox`, `/api/v1/inbox/decide` | per item type | 1 |
| Operating modes | PASS | `policy.py` rule `operating.mode`, `review/risk.py` | `channel_mode` (existing), `mode_authorisation` | `/channels/{id}/mode`, `/authorise` | manual / assisted / supervised | 1 |
| Similarity | PASS | `review/similarity.py` | `similarity_finding` | part of `/run` | `similarity.run` | 2 |
| Rights compliance | PASS | `review/rights.py` | `approval` type `rights_exception` | `GET /rights` | `rights.exception`: owner, commentary basis only | 2 |
| Strike budget and risk | PASS | `review/risk.py` | `compliance_incident`, `incident_update`, `risk_limit`, `risk_event` | `/incidents`, `/risk/limits`, `/risk` | rule `risk.limits` | 1 |
| Stop switch | PASS | `policy.py`, `broker.py`, `engine.start`, `review/risk.py` | function `stop_engaged()` used by broker and policy | `/api/v1/stop-switch` | rule `stop_switch` v2; release: owner | 1 (+ Phase 1 and 3 tests) |
| Disclosure | PASS | `review/disclosure.py` | `disclosure_assessment`, `disclosure_decision` (trigger: a "required" assessment cannot be decided away) | in inbox | `disclosure.assess`, `disclosure.decide` | 2 |
| Evaluation gates | PASS | `review/evals.py` | `eval_set`, `prompt_version` (text never edited; one in production; trigger refuses promotion without a passing run on the newest set and a person's approval), `eval_run` | `/evals/sets`, `/prompts`, `/evaluate`, `/promote` | `prompt.promote`: owner and a passing run | 2 |
| Central policy engine | PASS | `policy.py` | `policy_decision.id` returned; refusals also written to the audit log | every route above | 6 new rules | all |

## Test record (brief section 20)

| Test | Setup | Expected | Actual | Evidence | Result |
|---|---|---|---|---|---|
| 1 Black frame | Clip render from a copy of the test film whose first 6 s are black | Critical finding with time, segment and frames from that render | Found: critical `editing_quality`, time and segment, a 3-frame strip tied to the render's file hash, measured near-black | `test_planted_1_…` | PASS |
| 2 Repeated shot | Same source range twice in one script; then the same shot in two videos on different channels | Refused inside a video; flagged across videos with the range | Refused at planning ("already used"); `repeated_sequence`, other channel, overlapping seconds and range | `test_planted_2_…` | PASS |
| 3 Incorrect fact | Documentary says 1832 where the cited source says 1822 | Critical finding at that beat citing the source | "'1832' is not supported by the cited sources; they say 1822", beat b03, source r2 | `test_planted_3_…` | PASS |
| 4 Near-duplicate script | Second video with one line reworded | Flagged with overlap and the other video; title cards ignored | `near_duplicate_script` (or reused) at ≥0.5 overlap, same channel | `test_planted_4_…` | PASS |
| 5 No rights basis | Asset registered with basis "unknown" | Blocked; no exception route | Blocked; `basis_insufficient` and `conflicting_records`; exception refused by policy | `test_planted_5_…` | PASS |
| Missing mandatory validation | A mandatory check that never ran; review and similarity not run | Blocked, named | "mandatory check 'speech_check' has not run"; "targeted review has not run" | `test_missing_mandatory…`, `test_a_clean_video…` | PASS |
| Unresolved repair | Open repair on a ready video | Changes required | Changes required; after the repair render, old render shows "superseded" | `test_an_unresolved_repair…` | PASS |
| Failed audio check | Critical clipping result on a ready video | Blocked; no waiver; no model overrule | Blocked; waiver refused; a model finding cannot even be stored as measured | `test_a_failed_audio_check…` | PASS |
| Missing captions | Narrated render with captions off | Blocked by the captions rule | Blocked: "captions missing … CreatorOS rule" | `test_missing_captions…` | PASS |
| Unverified visual claim | Model finding with no frames | Cannot be confirmed; holds the video in review | Confirmation refused by the database; video "in review" until decided | `test_model_findings…` | PASS |
| Incorrect disclosure decision | "Do not disclose" on a required credit | Refused | Refused by the database trigger | `test_a_commentary_clip…` | PASS |
| Stop switch | Engaged by an editor while work is queued and running | New production, provider call, automated review, repair, approval, spend refused; queue frozen; running job held; release by owner only; both audited | As expected | `test_the_stop_switch…` | PASS |
| Unauthorised approval | AI actor, editor, direct table insert | All refused and recorded | Refused by policy (twice, both audited) and by the database | `test_unauthorised_approvals…` | PASS |
| Publishing while locked | publish.video, publish.schedule by person and system | Denied; no publish route exists | Denied; no route | `test_publishing_stays_locked`, routes test | PASS |
| Prompt promotion after failed evaluation | A prompt that fails the known-good case | Promotion refused by policy and by the database | Refused both ways; earlier version kept as retired | `test_failed_evaluations…` | PASS |
| Cross-channel access | Editor with one channel acts on the other | Refused; other workspace sees nothing | Refused ("no access to that channel"); zero rows across workspaces | `test_cross_channel…` | PASS |
| Bypass of the policy engine | Direct API calls with and without the header; direct SQL inserts and updates | Same refusals as the page; records unchangeable | 403 with rule name; triggers and append-only guards refuse | routes and records tests | PASS |

## Known limitations

1. No speech-to-text runs at US$0, so the voice track is not transcribed; script accuracy compares the script, the
   render plan and the captions. Narration is synthesised from the script text, so the gap is small but real.
2. The model reviewer and the evaluation gate are proven against a recorded model, not a real one. A local model on
   the PC (LM Studio, OpenAI-compatible) can be pointed at with `CREATOROS_LOCAL_MODEL_URL`; it has not been
   evaluated. Until a model passes, visual relevance is "not run" and is advisory (blueprint: never a gate by itself).
3. Platform strikes and claims are entered by a person; YouTube's public API does not expose them.
4. Paid promotion is never assumed absent: a person confirms it on every video until a sponsorship record exists.
5. The kit on Hamdan's PC still runs Phase 3 code.

## Defects found during Phase 5 (fixed)

1. A failed check that a person had waived was still counted through the findings made from it, so a clean video
   could never become ready. Findings made from a check now follow that check, waiver included.
2. The notifications table did not accept the new kinds (risk limit, stop switch); raising one failed. Added.
3. Mutation round: 34 of 35 caught on the first pass. Missed: a pending disclosure decision not holding the video.
   No test asserted that reason. Assertion added; re-run caught it (35/35).
4. CI failed on the first push: the new test made its test film with the system `python3`, which on GitHub has no
   picture libraries. Now uses the running interpreter, as the other tests do. CI green on 2ce62a8.
5. Earlier assertion updated, not loosened: releasing the stop switch is now judged by the "person decides" rule
   (owner only) instead of "no rule allows it"; a non-member is still refused.

## Acceptance gate

| # | Criterion | Status |
|---|---|---|
| 1 | Review player supports complete video inspection | PASS (video, timeline file, beats, segments, audio items, treatments, assets, rights, captions, checks, findings with frames, comments, repairs, render versions) |
| 2 | Timestamped and beat-level review comments work | PASS |
| 3 | AI review produces evidence-linked findings | CONDITIONAL PASS: deterministic analysers run for real; the model reviewer is proven only against a recorded model, no local model evaluated yet |
| 4 | Visual findings support frame confirmation | PASS |
| 5 | Targeted repair requests work | PASS |
| 6 | Repairs integrate with segment-level rendering | PASS (one changed beat re-rendered; the rest reused; both versions kept) |
| 7 | Readiness engine blocks mandatory failures | PASS |
| 8 | Missing mandatory checks block readiness | PASS |
| 9 | Approval inbox works | PASS |
| 10 | Approval decisions are recorded | PASS |
| 11 | Operating modes are enforced centrally | PASS |
| 12 | Similarity checks identify near-duplicate scripts | PASS |
| 13 | Repeated-shot checks work | PASS |
| 14 | Rights failures block readiness | PASS |
| 15 | Strike-budget and risk controls work | PASS (platform incidents entered by hand) |
| 16 | Global stop switch works | PASS |
| 17 | Disclosure decisions are recorded | PASS |
| 18 | Prompt and model evaluation gates work | PASS (gate proven; only recorded model outputs so far) |
| 19 | Failed evaluations prevent promotion | PASS |
| 20 | Central policy engine cannot be bypassed through direct API calls | PASS |
| 21 | Audit records preserve consequential actions | PASS |
| 22 | All five planted defects are detected | PASS |
| 23 | All relevant regression and integration tests pass | PASS (244 locally; CI green on 2ce62a8) |

Recommendation for Phase 6: **CONDITIONAL GO**. Conditions: Phase 0 test H (account security checklist) and test G
(one private API upload) before any upload code is trusted; the blind voice test (Phase 0 test D) before a video is
worth publishing; a local model evaluated through the new gate before model review counts for anything.
