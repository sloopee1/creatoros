# Phase 9 — Derivatives, localisation and supervised autonomy: progress register

Built 21 Dec 2026. Spend: US$0. No paid service, model API, rented machine or hosting was used. Publishing stays
locked and was never unlocked. No channel was created or connected. Nothing was uploaded, scheduled or published.

Status words used: PASS, CONDITIONAL PASS, FAIL, BLOCKED, NOT STARTED.

## 1. Phase 8 entry gate

| Check | Result | Evidence |
|---|---|---|
| GitHub Actions on the Phase 8 head (4781986) | success | `gh run list` |
| Full suite on the committed Phase 8 code, re-run on 21 Dec | 321 passed, 1 failed | `phase9/evidence/entry-gate-full-suite.txt` |
| The failure | a racy test, not a product defect; fixed in the test; 3 of 3 passes after | `phase9/evidence/entry-gate-notes.txt` |
| Phase 8 acceptance tests (in that run) | 16 of 16 passed | same file |

The failing test (`test_local_burst_workers_render_a_video_recover_from_a_dead_worker_and_stop`) kills whichever burst
worker holds the first leased task. When that task is the script parse, which by design allows one attempt, the
production fails correctly. Whether the parse is still leased when the test looks depends on timing, so it passed on
20 Dec and in CI and failed twice on 21 Dec. The test now kills a worker holding a retryable task, which is what it is
about. Entry gate: **met**.

## 2. Architecture

Two new packages inside the same FastAPI modular monolith, on the same Postgres (forced row-level security per
workspace), policy engine, task broker and workers, universal production engine, review gates, cost ledger and audit log.
No new infrastructure.

| Module | What it does |
|---|---|
| `variants/common.py` | the parent-child link, rights snapshot and drift, script rebuilding with the parent's beat ids, paid-step check, starting the child production through `engine.start`, status sync, the variant's own title approval and check acceptance |
| `variants/derivatives.py` | rule-based candidate planning (`derivative-rules@1`), duplicate detection, acceptance, the derivative's own validation |
| `variants/localise.py` | voice profiles with licence provenance, glossary, localisation planning (revoice and subtitles), per-beat translation with revisions, translation checks, caption and voice checks, language review, subtitles approval |
| `autonomy/consent.py` | batch consent for supervised operations, checked centrally by the policy engine |
| `autonomy/runs.py` | the supervised run reconciler, resource limits, workload, stuck-run reporting |
| `autonomy/interventions.py` | human intervention requests and their resolution |
| `autonomy/metrics.py` | what Phase 9 work produced and cost, from the records |
| `autonomy/web.py`, `autonomy/cli.py` | pages and routes; the orchestrator command that advances a run |

Changes to earlier phases (each recorded here as a deviation):
- `production/engine.start` takes a `policy_context`, so the policy engine sees the variant, run and consent.
- `policy.py`: a fourth operating mode, `restricted` (authorised steps only, only inside a supervised run under a batch
  consent; anything else refused, not queued); a new rule `batch.consent` ahead of the operating-mode rule;
  `autonomy.run.start` joins the consequential actions; Phase 9 person-only actions; dry-run permission checks no longer
  count against a supervised authorisation's daily limit.
- `review/readiness.py`: a derivative or language variant is judged on its own title approval, its own checks and (for a
  language variant) a fluent person's language review, instead of the idea packaging.
- `review/findings.py`: the packaging analyser checks a variant's own title.
- `review/similarity.py`: a variant is not compared with its own parent (it reuses the parent's material by design), and
  a language variant not with its family; sibling derivatives are compared.
- `tests/test_burst_interchange.py`: the racy test fix above.
- `api.py`: mounts the Phase 9 routes.

## 3. Database (migration 0017)

`voice_profile` and `voice_profile_decision` (append-only), `derivative_candidate`, `variant` (with `variant_guard`),
`variant_event` and `variant_check` (append-only), `glossary_term`, `translation_beat` (append-only, one row per revision),
`batch_consent` (with `batch_consent_guard`) and `batch_consent_use` (append-only), `resource_limit` (append-only),
`autonomy_run`, `autonomy_step` (with `autonomy_step_guard`), `intervention`. Delete is revoked on candidates, variants,
glossary terms, consents, runs, steps and interventions. New approval kinds (`variant_title`, `language_review`,
`variant_check_accept`, `subtitles`) need an allowed policy decision by the same person, like every review decision.

Database rules that back the code: a voice cannot claim commercial use without a licence name and where it was read;
a variant's parent, language, channel, pipeline and rights snapshot never change, its script is fixed once planned (a
localisation's once its render starts), its production is set once, and a finished variant stays finished; one live
language variant per source and language; a batch consent always names its pipelines, can only be withdrawn (never
widened) and stays withdrawn; consent is given only by a person; a finished run step is never redone or rewritten;
an intervention records who resolved it.

## 4. Derivatives

Planning walks every run of consecutive beats in the approved parent's timeline. A run is left out if it starts or ends
on a title card, misses the format's length limits, contains a beat with an unresolved review finding, or has no
narration. Each candidate records: topic boundaries (title cards and changes in cited sources), whether the opening line
refers back to something said earlier, whether the ending finishes the thought, whether every line cites a source,
segment-level problems, the assets and their rights, first-party retention (never available before publishing; said
so, never invented), and the format's shape and limits. Candidates are ordered: no context needed first, then topic
boundaries, then closest to the target length, then earliest. There is no score and no performance prediction.
Shorts: square or vertical, up to three minutes (YouTube Help, read 21 Dec 2026); the 15-second minimum and the other
formats' limits are CreatorOS defaults.

Duplicate prevention: beat overlap with every live candidate and derivative of the same video, and wording overlap
(5-word shingles) with planned derivatives. 80% or more is near-identical: the candidate is recorded as rejected with
the reason; 50-80% is recorded as a warning. Accepting re-checks against anything planned meanwhile.

A derivative is a variant: a child production of the exact approved parent render, started by `engine.start` on the
parent's pipeline version with the parent's assets and research, keeping the parent's beat ids, the source segments,
the source assets, a rights snapshot, the modifications (shape, dropped beats, title) and its own event history.
Its own checks: coherent opening, independent context, facts against the parent's beats and sources, complete
narrative, suitable ending, shape (from the rendered file), duration, caption readability, rights unchanged since
planning, not a duplicate, parent still linked and approved. Phase 5 review (all mandatory analysers, similarity,
disclosure) runs on its render as well, and readiness requires the derivative's own title approval. The parent's
approval counts for nothing.

## 5. Localisation

Two kinds. Revoice: translated narration, captions and on-screen text, voiced again and rendered by the universal engine
on the parent's pipeline version, which must have a `voice` parameter (otherwise the plan is refused with the reason: a
pipeline version with one is saved in the pipeline editor). Subtitles: a translated caption file timed to the parent's
own narration lines, approved on its own.

Source language: a rough common-word guess, recorded with its counts and confirmed by the person who plans it.
Translations come from people, beat by beat, each correction a new revision, with notes for ambiguities, cultural
references and adaptations. A model may translate only through a `translator` prompt that passed the Phase 5 evaluation
gate; none has, so model translation is refused, not faked. Localised titles and descriptions for publishing stay in the
Phase 6 translation records (not duplicated).

Checks (before voicing, and again after the render): every beat translated; untranslated text; names and glossary terms
(glossary `keep` terms and title-case names mid-sentence); numbers (separators normalised); negations added or lost
(word lists for en, es, fr, de, pt; other languages report "not run"); on-screen text missing or identical to the source
(unless marked intentionally the same); length outside 0.5-2x (a warning); glossary consistency; and after rendering,
caption timing and captions against the spoken lines (each cue belongs to the line that started last before it).
Whether the wording keeps the meaning and reads naturally is not measured: a fluent person's language review of the exact
translation revisions is required before approval. A person cannot start a render of an incomplete or critically failing
translation.

Voices: only voice profiles with a licence name and where it was read, shown to permit commercial use, and checked by a
person; paid providers are refused (US$0 cap); for espeak-ng the language must exist on the machine. The production voice
question (ElevenLabs, OpenVoice, the blind test) is unchanged and still open.

## 6. Supervised autonomy

A run is a reconciler over planned variants of one channel. Per variant: permissions, resources, preflight, start,
render, review, validate, decide, approval request (subtitles skip start, render and review). Each step's key is unique
in its run; finished steps are never redone (the database refuses), so `advance()` can be called again by any process
after any crash. The render goes through the task broker to a worker, and the production engine is itself a
reconciler, so finished segments are kept and reused. The only outside action, the approval-request notification,
records that it started before it acts and is reconciled from its dedupe key before any repeat; in this build the
notification and its record are written in one transaction, so the reconcile path is a safeguard, not exercised by a
real ambiguity.

Every consequential step is decided by the central policy engine. Inside a run, a step needs: the channel's mode
(supervised or restricted), an owner's authorisation for the action within its daily limit, and a live batch consent for
that channel, action, pipeline version and unchanged subject, with uses left. The stop switch, risk limits and channel
access apply exactly as everywhere else. Operating modes never override rights, review or publishing controls, and no
run step publishes.

Failure handling: transient errors are retried up to three attempts (each counted), then escalated; policy refusals,
validation failures, rights problems and paid steps are not retried and become interventions; a person resolves an
intervention with retry, accept (where offered), skip or cancel. Partial completion, cancellation (in-progress renders are
held, finished work kept), recovery after a killed process and after restart are tested. Stuck runs are reported once.

Interventions say what happened, why a person is needed, the evidence, the decision needed and what happens if nobody
acts. Kinds that touch money, consent, channels, configuration, publishing or the stop switch need the owner.

The global stop switch: new consequential actions are refused centrally, the in-progress render is held, finished work is
kept, the run records why it stopped, a person cannot resume while it is engaged, only the owner releases it, and an
editor cannot close the stop-switch intervention.

## 7. Batch consent and the publishing lock

Batch consent (operations): explicit statement, one channel, named actions (only `production.start` and
`autonomy.run.start`; publishing is refused), named pipeline versions, named subjects with their fingerprints, a use limit,
1 hour to 14 days, revocable, audited, given only by the owner, never widened. A changed subject (title, script, voice,
parameters, pipeline or parent) is no longer covered. Publishing consent remains Phase 6's per-package consent, whose
fingerprint covers channel, render, title, description, thumbnail, visibility, schedule, disclosure and localisations;
any change, a newer version or a new render voids it. The publishing lock stayed on throughout.

## 8. Resource controls

Per channel, owner-set (CreatorOS defaults until then): active runs, productions started per day, failures per day,
render minutes per job. Workload per variant: render time from measured runs of its pipeline (or a labelled estimate),
review time (estimates: 0.1 h a derivative, 0.5 h a localisation), cost (zero; paid steps refused). Portfolio: variants in
progress against weekly review hours, workers and the channel's weekly upload target (3 unless set; a planning target,
never permission to publish). Over a limit, a variant is queued with an intervention; with no worker it waits (never sent
to a paid or rented machine); paid steps are refused before dispatch and any spend is refused by the ledger (cap US$0).

## 9. Evaluation and learning

`autonomy/metrics.py` reports derivative and localisation counts, approval rates with intervals (and "insufficient
evidence" under 10 decisions), status reasons, failed checks, render outcomes, resource use, cost per completed variant,
translation corrections, language reviews, revoicing failures, run completion rates, interventions per run and step
outcomes. Performance is reported only for published variants with first-party data (none exist). Nothing here changes a
rule: a pattern becomes a Phase 8 trial and, if it holds, a lesson a person approves.

## 10. Pages and routes

`/variants`, `/variants/parent/{id}`, `/variants/{id}`, `/localisation`, `/autonomy`, `/autonomy/runs/{id}`,
`/interventions`; `POST /api/v1/phase9/{action}` for every action; `GET /api/v1/variants/{id}`,
`/api/v1/autonomy/runs/{id}`, `/api/v1/autonomy/metrics`, `/api/v1/interventions`. Same page style; filtered by the
person's channels; same-site header required. Runs are advanced by the orchestrator, not a page request.

## 11. Tests

`tests/test_variants.py`: the 19 required tests (18 in the file; test 19 is the full suite) and 7 supporting ones.
All run against the real database, the real universal engine and real renders on a local worker; publishing uses the
Phase 6 simulator; nothing touches YouTube.

| Test | Result | What it proves |
|---|---|---|
| 1 Parent and derivative relationship | PASS | parent id and root, source beats and segments, assets, rights snapshot, the parent's pipeline version, vertical size, parent beat ids kept; approved only after its own review; script fixed after start |
| 2 Derivative quality | PASS | "It was installed the next year" alone: context flagged at planning, acceptance refused unless knowingly kept, its own check fails (critical), readiness blocks, approval refused; unanswered-question and mid-thought endings found |
| 3 Duplicate prevention | PASS | identical beats rejected with the reason and the other candidate named; 67% overlap kept as a warning; same beats in another format rejected; planner leaves out duplicates |
| 4 Independent review | PASS | a rights rejection after planning stops the parent and so the derivative; planted defects in the derivative only (no captions, landscape shape) fail its own checks and Phase 5 review; the parent stays approved; the derivative is rejected on its own |
| 5 Localisation traceability | PASS | every translated beat and every rendered beat maps to its source beat id; on-screen chart text localised; Spanish captions and voice parameter |
| 6 Translation defects | PASS | planted: a missing beat, an untranslated line, a wrong name, a changed number, an added negation, untranslated on-screen text, a glossary term translated another way; a complete but wrong translation cannot be rendered; corrections are revisions; model translation blocked |
| 7 Language variant approval | PASS | an approved source leaves its variant unapproved; its own title, video review and a fluent person's language review are each required; then a person approves it |
| 8 Voice and licensing | PASS | no licence, unchecked, rejected, paid, non-commercial: each refused before anything renders; the database refuses a licence claim with no source; a pipeline version without a voice parameter is refused |
| 9 Supervised workflow | PASS | the system starts a run under consent; nine steps, each with permissions, consent, inputs, outputs, validation, resources; one notification; never approved by the run; nothing repeated on a second pass; finished steps cannot be rewritten |
| 10 Human intervention | PASS | low-confidence candidate and failed validation pause the run with all five explanations; nothing moves while open; invalid options refused; skip keeps finished work; a wrong number in a translation stops before voicing |
| 11 Batch consent | PASS | missing, valid, other subject, other channel, other action, expired, spent, withdrawn (and stays so), widened (refused), publishing (refused), non-owner (refused), forged by a step (refused), another workspace's id (not found) |
| 12 Consent invalidation | PASS | title, description, visibility, schedule: a newer version voids the consent; a withdrawn translation approval voids it; a new render has no consent; a batch-consented variant whose title changes is no longer covered |
| 13 Global stop switch | PASS | engaged mid-render by a person in another session: render held, finished segments kept, run stopped with the reason, restricted actions refused, no resume while engaged, only the owner releases, editor cannot close the stop request; after release the run completes without redoing work |
| 14 Worker failure recovery | PASS | the orchestrator process killed (exit 137) mid-render and again right after the outside step began, restarted twice: one production, one start decision, no duplicate step runs, one notification, all steps done |
| 15 Resource controls | PASS | a zero daily limit queues the variant (nothing started); paid steps and no worker raise an owner-only cost intervention without an accept option; the ledger refuses any spend; review capacity reported |
| 16 Publishing lock | PASS | every publishing action refused for people and steps in every mode; publishing cannot be authorised or batch-consented; unlock refused; a consented YouTube job is refused by the lock; no quota call, no YouTube video id |
| 17 Permissions | PASS | another workspace sees none of the Phase 9 tables; channel access, role minimums and person-only decisions enforced; a former owner's consent stops working; workers have no database access |
| 18 Audit trail | PASS | a derivative and a localisation through supervised runs: every key action in the hash-chained audit log (chain verified); every production start traceable to its run, consent and parent |
| 19 Regression | PASS | the whole suite: 347 passed |
| s1 Subtitles localisation | PASS | timed to the parent's lines; language review and owner approval required; finished variant cannot reopen |
| s2 Restricted mode | PASS | refuses outside runs and without authorisation (not queued); preparing allowed; assisted asks a person |
| s3 Retries and partial runs | PASS | three counted attempts, then an intervention; the other variant carries on; run ends partially completed; metrics |
| s4 Pages | PASS | every Phase 9 page for owner and editor; same-site header; consent through the API by owner only; publishing consent refused |
| s5 Stuck runs | PASS | reported once |
| s6 Scheduled orchestration | PASS | the 10-minute tick orchestrates without rendering; a worker renders through the broker; the run completes with one render attempt |
| s7 Clip derivative | PASS | a clip-commentary parent's footage is centre-cropped to vertical and passes the shape check |

Mutation round (`phase9/mutate.py`, 48 deliberate breakages, each aimed at named tests): 45 of 48 caught first time
(`phase9/evidence/mutation-round.txt`). The 3 misses were layered safeguards or loose assertions: an incomplete
translation was also caught by the critical-check refusal; the question-ending test accepted any ending problem; the
open-intervention test never advanced again before resolving. Tests tightened; 3 of 3 caught
(`mutation-round-2.txt`): 48 of 48. Not mutated, and said so: the rights-drift refusal at start (the parent check
refuses first, and a used asset's basis cannot change), the derivative fact check (a derivative's lines are copied from
the parent and its script is fixed), caption/voice mismatch after a revoiced render (translations cannot change after
the render starts), and the outside-action reconcile path (atomic in this build).

Full suite (test 19): 347 passed, 0 failed, in 16 min 36 s (322 from Phases 0-8, 25 from Phase 9) (`phase9/evidence/full-suite.txt`).

## 12. Acceptance gate

| # | Criterion | Result |
|---|---|---|
| 1 | Approved long-form content produces linked derivatives | PASS |
| 2 | Derivatives use the universal production engine | PASS |
| 3 | Derivatives undergo independent validation and review | PASS |
| 4 | Duplicate and near-duplicate derivatives are detected | PASS |
| 5 | Localisation produces traceable language variants | PASS |
| 6 | Translation defects are detected | CONDITIONAL PASS — names, numbers, negations, missing and untranslated text, on-screen text, terminology and caption timing are detected; a change of meaning without those markers is not measurable and is left to the required fluent-person review |
| 7 | Language variants require their own approval | PASS |
| 8 | Voice and asset licensing requirements are enforced | PASS |
| 9 | Supervised workflows execute within their permissions | PASS |
| 10 | Human intervention works for uncertain or failed operations | PASS |
| 11 | Batch consent is scoped, revocable and auditable | PASS |
| 12 | Material changes invalidate relevant consent | PASS |
| 13 | The global stop switch works | PASS |
| 14 | Worker failure recovery is safe and idempotent | PASS |
| 15 | Resource and cost controls are enforced | PASS |
| 16 | All required acceptance tests pass | PASS |
| 17 | Phase 0-8 regression tests pass | PASS (322 of 322, one racy Phase 7 test fixed at entry) |
| 18 | Publishing remains locked | PASS |
| 19 | No unauthorised spending | PASS |
| 20 | All important autonomous actions are auditable | PASS |

Everything above is tested locally and against the simulator, on test fixtures. None of it is operationally proven:
no real derivative, translation or supervised run has been made for a real channel, no real voice is licensed for
production, and publishing has never been unlocked.

## 13. Limitations and risks

- Translation needs a person (no evaluated model) and a fluent reviewer; the deterministic checks cannot see a meaning
  change that keeps names, numbers and negations.
- The only working voice is the espeak-ng placeholder; videos made with it are never production-ready. In the tests the
  owner's licence decision for it is a labelled fixture. The production voice (ElevenLabs or a local model) and the
  blind test (Phase 0 test D) are still open; ElevenLabs is refused under the US$0 cap.
- Derivative planning is rules on the parent's script and records. It knows nothing about audiences until first-party
  retention exists, and it does not write new lines (no bridging context): a run of beats that needs context is
  flagged, not fixed.
- Derivatives and localisations were tested on the narrated documentary and clip commentary pipelines only.
- Publishing packages for variants were not exercised end to end (publishing is locked); a revoiced variant's package
  would carry its own language and title through Phase 6.
- Runs are advanced by the orchestrator command or the 10-minute schedule; no host runs the schedule yet (US$0).
- Buttons on the new pages were exercised through the API and served HTML, not clicked in a browser.
- Review-time and render-time figures are estimates until measured; the 15-second Shorts minimum and other format limits
  are CreatorOS defaults.

## 14. Final audit of CreatorOS, Phase 0 to Phase 9 (21 Dec 2026)

Scope: about 22,000 lines of Python in one FastAPI modular monolith, 18 migrations, 150 tables, 347 tests. Method:
reading the code and migrations, a fresh database built from the migrations and inspected, the full suite, and the
mutation rounds of each phase. Status words below describe evidence, not intentions.

| Area | Finding | State |
|---|---|---|
| Authentication | passkey sign-in through an OpenID Connect provider, sessions and channel access; tested against a fake identity provider. The intended provider (Pocket ID) was never run (its downloaded binary was not executed, by rule) | tested with mocks; BLOCKED for real use until a provider is chosen and hosted |
| Workspace isolation | every one of 149 application tables has forced row-level security (the 150th is the migration ledger, not reachable by the app role); cross-workspace reads return nothing in tests of every phase | tested locally |
| Channel isolation | channel access is one policy rule for every action; Phase 8 and 9 pages filter by the person's channels | tested locally |
| Least privilege | **defect found and fixed**: the application role could delete rows from 42 tables (productions, assets, artefacts, channels, workspaces, memberships, tasks, grants...) although no code deletes from them. Migration 0018 revokes it; delete stays only where CreatorOS deletes (retention, removed evidence, import re-runs, drafts) | fixed; tested locally |
| Database integrity | append-only tables refuse update and delete; guards fix decisions, results, consents, variants and run steps; hash-chained audit log verified in tests | tested locally |
| Durable workflows | DBOS runs the schedules (measurement, retention, health, and now the supervised-run tick) and the demo workflow; the production engine and supervised runs are reconcilers whose every fact is in Postgres, which is the durability mechanism for them (recorded as a design choice in Phase 3 and here). Killed-process recovery tested in Phases 0, 3, 6, 7 and 9 | tested locally |
| Worker execution | workers lease tasks through the broker and never receive a database address; burst workers' environments checked | tested locally (local and simulated burst workers only) |
| Universal engine, pipelines, artefacts, segment cache | one engine runs every pipeline; versions immutable; a changed beat re-renders only its segments; derivatives and localisations run through it unchanged | tested locally |
| Rights and asset registry | rights bases, verification, expiry; a used asset's basis cannot change; variants snapshot rights and re-check them | tested locally |
| Review and compliance | deterministic analysers, readiness engine, person-only approvals, waivers that cannot cover critical failures; variants judged on their own | tested locally; model reviewer never evaluated against a real local model |
| Publishing and the lock | locked since Phase 6; every route refused; simulated uploads pass the same gates | tested with the simulator; real publishing BLOCKED on Phase 0 tests H and G and the owner's unlock |
| Opportunity intelligence, experiments, lessons | evidence with provenance, no scores, trials and lessons with people's approval; Phase 9 metrics and planner notes feed them without changing rules | tested on fixtures; no real data |
| Derivatives, localisation, supervised autonomy | this phase | tested locally on fixtures |
| Cost ledger | US$0 cap; every paid step refused before dispatch; spend refused centrally; no cost recorded in any phase | tested locally |
| Audit log | hash chain verified after every phase's tests | tested locally |
| Backup and recovery | backup and a real restore into a separate Postgres server, with row counts and audit heads compared (Phase 1); the dump covers every table, Phase 9's included (the test enumerates tables) | tested locally |
| Monitoring and error handling | notifications with retries and dedupe; stuck DBOS workflows and (new) stuck supervised runs reported; delivery to ntfy and webhooks tested against local servers | tested locally; no real destination configured |
| Documentation | a register per phase with every deviation; this register; the project doc | current |

Broken integrations found: none failing. One weak link fixed in this phase: the derivative planner looked for
first-party retention through a field CreatorOS never fills; it now follows the upload job that published the parent.

Duplicate systems checked: Phase 6 `translation` (localised titles and descriptions for publishing) and Phase 9
`translation_beat` (narration and on-screen text) do different jobs and do not overlap; Phase 4 experiments and Phase 8
trials are linked, not copied; Phase 6 publishing consent and Phase 9 batch consent cover different actions and the
batch consent refuses publishing; operating modes and authorisations are Phase 5's, extended, not replaced.

Unused or unfinished code: the outside-action reconcile path in supervised runs is a safeguard that this build never
needs (its outside action is atomic); the Blender adapter (Phase 7) and the ElevenLabs and OpenVoice voice handlers are
defined and refuse to run; the burst provider adapters other than local and simulated have no prices and refuse.

Performance: the full suite takes about 16 minutes, dominated by real renders. Two things will slow as the library
grows: the review inbox computes readiness for every finished video on each view, and the similarity check reads the
plan of every other video for each new render. Neither matters at tens of videos; both want an index or a cache before
hundreds.

Operational risks: nothing is deployed (US$0), so none of this runs unless the owner starts it on a machine; the only
voice is a placeholder; real YouTube access exists for reading one channel only; the fair-dealing footage decision and the
clip-fetching risk sit outside CreatorOS and remain the owner's.

## 15. Readiness

Implemented, tested locally and with mocks or the simulator: everything in sections 4-10. Tested against real connected
services: reading one real channel's analytics and publish times (Phase 2). Operationally proven: nothing in Phase 9.
Blocked pending authorisation or setup: real publishing (Phase 0 tests H and G, then the owner's unlock), a production
voice (blind test, and a licence), model translation and model review (an evaluated local model), hosting (spending cap).

Recommendation for Phase 9: CONDITIONAL PASS. CreatorOS is complete as planned and safe to run locally for planning,
production, review and supervised preparation; it is not production-ready for publishing.
