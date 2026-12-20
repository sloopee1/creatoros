# Phase 8 — Opportunity intelligence and experiments: progress register

Built 20 Dec 2026. Spend: US$0. No paid service, model API, rented machine or hosting was used. Publishing stays
locked. Nothing in Phase 8 creates or connects a channel, queues production work, or touches a live video.

## 1. Phase 7 entry gate

| Check | Result | Evidence |
|---|---|---|
| Phase 7 register | 21 PASS, 3 CONDITIONAL PASS | `phase7/REGISTER.md` |
| CI on the Phase 7 head (ce784a1) | green | GitHub Actions |
| Phase 7 + Phase 6 suites re-run on 20 Dec (editor, methods, burst/interchange, publishing) | 62 passed | `phase8/evidence/entry-gate-tests.txt` |
| Publishing lock | locked | publishing tests; `publishing_locked()` in Test 14 |

Entry gate: **met**, with Phase 7's three conditions carried forward. (The test database had stopped again during the
pause; it was restarted and the run repeated.)

## 2. Architecture

New package `creatoros/opportunity/` inside the same FastAPI modular monolith, same Postgres (forced row-level security
per workspace), same policy engine, audit log and cost ledger. No new infrastructure, no workflows needed (everything is
request/response or the existing retention job).

| Module | What it does |
|---|---|
| `intel.py` | opportunities, typed evidence with provenance, revenue figures, component evaluations, pairwise comparisons and ranking (Phase 4's Bradley-Terry fit), rule-based hypothesis suggestions |
| `proposals.py` | channel proposals (planning artefacts) |
| `rules.py` | versioned launch and stop rules, explained recommendations, a person's accept/reject |
| `trials.py` | the experiment registry, outcome computed from cited records, rule confidence |
| `lessons.py` | lesson proposals, review, approval, adoption, use tracking, contradiction flags, revision and retirement |
| `comparer.py` | comparer accuracy and calibration against real outcomes; owner-only weight changes |
| `web.py` | pages and the action route |

Changes to earlier phases (recorded): Phase 4 `compare.record` accepts a stated confidence; `compare.suggest` reads factor
weights from `comparer_rule_change` (default 1.0, so behaviour is unchanged until the owner changes one with evidence);
`comparison_outcome` may now be `inconclusive`; `retention.run` also deletes expired competitor figures from opportunity
evidence and relabels any opportunity that loses its support; new person-only and prepare-only policy actions.

## 3. Database (migration 0016)

`opportunity`, `opportunity_event` (append-only), `opportunity_evidence`, `revenue_figure` (append-only), `opportunity_evaluation`
(append-only), `opportunity_comparison` (append-only, person only), `channel_proposal` (no channel column), `proposal_event`,
`rule_set` (append-only versions, person only), `rule_decision` (findings immutable; a person's verdict added once),
`trial` (status changes need their event; results never rewritten; finished trials stay finished), `trial_event`,
`rule_confidence_event`, `lesson_card`, `lesson_event`, `lesson_use`, `comparer_calibration`, `comparer_rule_change`
(person only). Delete is revoked on opportunities, proposals, decisions, trials and lessons: stopping never deletes.

Database checks back the code: hypotheses and predictions can never be `verified`; `verified` needs a source reference;
competitor observations hold no figures; current competitor figures expire within 29 days of their fetch; a calculated
value records its calculation; revenue needs a source, a reference for actual or reported figures and a basis for estimates,
can never be `actual` for a competitor, and never cites competitor statistics; a confirmed lesson needs two results and a
workspace-wide one three trials.

## 4. API and pages

- `POST /api/v1/opportunity/{action}` for every action (create, evidence, evaluate, compare, revenue, proposals, rules, trials,
  lessons, comparer). Same-site header required; the policy engine and database checks decide.
- `GET /api/v1/opportunities`, `/api/v1/opportunities/{id}`, `/api/v1/comparer/accuracy`.
- Pages: `/opportunities` (dashboard and ranking with rank ranges), `/opportunities/{id}` (evidence with class, source,
  timestamp, verification, retention and provenance; component evaluation; rule recommendations; experiments; revenue),
  `/opportunities/compare`, `/proposals`, `/proposals/{id}`, `/rules`, `/experiments`, `/experiments/{id}`, `/lessons`,
  `/comparer`. Same page style as the rest of CreatorOS. Screenshot: `phase8/evidence/opportunity-page.png`.

## 5. Methods

**Evidence.** Classes: observed, calculated (from first-party data only, with its formula and records), qualitative,
hypothesis, prediction, confirmed result (a finished conclusive trial or an approved lesson). An opportunity is a
hypothesis until it has two verified supporting items from two sources (the smallest check against one wrong source or
one spike).

**Evaluation.** Eleven components (audience interest, durability, needs, competition, own-channel performance,
feasibility, cost and time, repeatability, rights, policy risk, cheap test). Each shows the evidence, its source and
class, whether it is observed, calculated, inferred or predicted, an assessment (supported, contested, against,
unproven, unknown), confidence and what is missing. Feasibility, cost and rights are also calculated from CreatorOS's
own pipeline registry. Adopted lessons are drawn in and their use logged. The summary is qualitative (promising, mixed,
insufficient evidence) — there is no score. Choosing between opportunities uses people's pairwise comparisons, as in
Phase 4, with rank ranges; `explain` shows direct comparisons and component differences.

**Competitor data.** Current figures can be shown as `competitor_current` evidence that carries the expiry of the
`competitor_stat` it came from (29 days at most — stricter than 30). Nothing calculated from competitor statistics is
stored (evidence, calculations or revenue are refused). Evaluations keep a reference, never the figure. Retention deletes
expired items and re-checks the opportunity's label.

**Launch and stop rules.** Default rule set (each with its written reason): two verified items from two sources; one
successful trial; pipelines saved and free under the budget; rights not against; uploads fit Phase 4 review capacity;
at most five of eleven components unknown; stop after two failed trials and no success. Recommendations: launch
candidate, continue, pause, stop, insufficient evidence. Accepting changes only the opportunity's planning status.

**Experiments.** Outcome computed from cited first-party figures (same channel, reachable by the person) or a linked
Phase 4 A/B result. Too few observations, too short a period, or provisional figures make it inconclusive. A finished
trial supports the rule it tests if its prediction came true, contradicts it if not, and changes nothing if inconclusive.
Confidence labels need at least three resolved cases (Wilson interval).

**Comparer accuracy.** Each Phase 4 comparison whose pair has a recorded real outcome is scored right, wrong or not
scored (tie or inconclusive). Below ten scored comparisons the verdict is "insufficient evidence" (a 95% interval wider
than about ±0.3). Calibration by stated confidence, per-factor hit rates for the assistant's rules, and recommended weight
changes; the owner applies a change only by citing a calibration run that recommended it.

**Revenue.** Classes: actual, externally reported, estimate, hypothetical. Every figure needs a source, a scope, a
period and an evidence date; actual and reported figures need a reference; estimates and scenarios a basis.

## 6. Tests

| Test | Result | File |
|---|---|---|
| 1 Evidence provenance | PASS | `test_01_...` |
| 2 Unsupported claim | PASS | `test_02_...` |
| 3 Competitor retention | PASS (ages 2, 20, 31, 45 days) | `test_03_...` |
| 4 Revenue validation | PASS (code and database) | `test_04_...` |
| 5 Channel proposal | PASS | `test_05_...` |
| 6 Launch rules | PASS | `test_06_...` |
| 7 Experiment lifecycle | PASS (+ 7b linking a Phase 4 A/B record) | `test_07_...` |
| 8 Experiment changes confidence | PASS | `test_08_...` |
| 9 Lesson adoption | PASS | `test_09_...` |
| 10 Comparer accuracy | PASS (+ 10b weight change on record) | `test_10_...` |
| 11 Insufficient evidence | PASS | `test_11_...` |
| 12 Permissions | PASS (+ 12b pages and API) | `test_12_...` |
| 13 Spending protection | PASS | `test_13_and_14_...` |
| 14 Publishing protection | PASS | `test_13_and_14_...` |
| 15 Regression | PASS — full suite 322 passed (7 min 14 s) on the final code | `phase8/evidence/full-suite.txt` |

Mutation round: 44 of 45 deliberate breakages caught (`phase8/evidence/mutation-round.txt`); the miss (C01, inconclusive
cases scored) was masked by a second safeguard; an assertion was added and it is caught (`mutation-round-2.txt`): 45/45.

Defects found and fixed while testing: a component was marked "against" because its text said "paid steps: none";
competitor checks ran after the number rule; events and evaluations written in one transaction had no reliable order
(now wall-clock timestamps); the rule engine read a stale evaluation for the same reason; a tie resolved by results was
counted as inconclusive.

## 7. Acceptance gate

| # | Criterion | Result |
|---|---|---|
| 1 | Opportunity intelligence with traceable provenance | PASS |
| 2 | Evaluations explain components and uncertainty | PASS |
| 3 | Channel proposals without creating channels | PASS |
| 4 | Launch and stop rules work and are auditable | PASS |
| 5 | Complete experiment lifecycle | PASS |
| 6 | Experiments change rule confidence traceably | PASS |
| 7 | Lessons reviewed and adopted | PASS |
| 8 | Comparer accuracy against actual results | CONDITIONAL PASS — proven on controlled fixtures; no real resolved comparisons exist yet (publishing is locked) |
| 9 | Unsourced revenue cannot be saved | PASS |
| 10 | Competitor retention and derived-data restrictions | PASS |
| 11 | All required acceptance tests pass | PASS |
| 12 | Phase 0–7 regression tests pass | PASS (322 passed) |
| 13 | Publishing remains locked | PASS |
| 14 | No unauthorised spending | PASS |

## 8. Limitations and risks

- No real data yet: no resolved comparisons, no real trials (publishing is locked), so every number in this phase's tests
  comes from fixtures. The system reports "insufficient evidence" on real data today, as designed.
- Hypothesis suggestions are rule-based only (from adopted lessons). No language model is connected (US$0).
- Whether a stored hypothesis that mentions a competitor by name, without figures, is fine under YouTube's policy is the
  same open question flagged in Phase 2 (derived metrics); Phase 8 stores no competitor numbers beyond 29 days.
- The comparer's "stated confidence" bands (high about 80%, medium 65%, low 55%) are CreatorOS's reading of the words, not
  measured; calibration will test them once real outcomes exist.
- Launch-rule defaults are reasoned, not measured; each says why, and the owner can version them.
- Pages were checked as served HTML and one screenshot; buttons were exercised through the API, not clicked in a browser.
