# CreatorOS UI/UX overhaul — design register

Date: 21 December 2026. Scope: every server-rendered page of CreatorOS, redesigned in the real repository. This is not a set of mockups.

## Identity

CreatorOS should feel like a **production control room**: calm, dense where it has to be, and unambiguous about what is safe.

- **Frame**: a graphite sidebar (`--frame #0d1016`) holds navigation and identity. Work happens on a light canvas (`#f4f5f7`) with white surfaces, because review, tables and evidence read best on light.
- **Ink, not gradients**: primary actions are near-black ink (`#11151c`). There are no gradients and no glows.
- **One signal colour**: lime `#c8f25a` appears only in the logo mark and the active-navigation indicator.
- **Status is a word plus an icon**: colour never carries meaning alone. Six tones are used: ok, warn, bad, info, idle and locked. The status vocabulary lives in one place (`ui/components.py STATUS`), so one word always gets one colour.
- **Safety controls look like safety controls**:
  - *Publishing lock*: a dark "LOCKED" hero on Publishing, a pill in every top bar, and a badge on Automation. There is no unlock control anywhere in the UI.
  - *Stop switch*: a red-bordered panel with a STOP ALL button. When engaged, the panel turns red and a red banner appears on every page.
- **Data honesty**:
  - Sample data carries a SAMPLE badge, and a site-wide banner shows while sample data exists.
  - A metric that cannot be computed reads "unavailable", "not measurable yet" or "waiting". It is never filled in.
  - Predictions are dashed and labelled. Missing days are hatched and labelled.

## Design system

| Part | Where | Notes |
|---|---|---|
| Tokens: colour, type, spacing, radii, shadows, motion | `creatoros/ui/static/creatoros.css` (`:root`) | Spacing on a 4 px scale; radii 6/8/12; sidebar 248 px (64 px collapsed); top bar 56 px |
| Type | Inter (variable) and JetBrains Mono, served locally | SIL OFL; licences are in `ui/static/fonts/` |
| Icons | 78 Lucide icons copied into `ui/icons.py` | ISC licence, in `ui/static/THIRD_PARTY.txt`; inline SVG, stroke width 1.75 |
| Components | `creatoros/ui/components.py` | `header`, `section`, `card` (with a heading level), `grid`, `stat` (also unavailable and sample states), `badge`/`status`, `button` (primary, danger, danger-ghost, ghost, sizes, busy, disabled), `menu`, `table` (filter, numeric columns, row accents, empty state), `tabs`, `kv`, `callout`, `empty`, `progress`, `meter`, `steps`, `feed`, `sev` |
| Charts | `creatoros/ui/charts.py` | `line`, `bars`, `spark`, `stacked` and `predicted_vs_actual`. Series colours come from the validated palette in a fixed order (#257de0, #f47230, #00b894, #f2a600, #6a4ce2). Every mark has a tooltip that hover or keyboard focus opens. Each chart has a text alternative and an empty state |
| Behaviour | `creatoros/ui/static/creatoros.js` | Declarative `data-act` buttons; accessible `<dialog>` confirmations and forms with inline validation; toasts that say what failed, whether anything changed and whether retrying is safe; menus; tabs (arrow keys); command palette (⌘K or /); table filter; chart tooltips; relative times; drawers |
| Shell | `creatoros/ui/shell.py` | Grouped sidebar (Plan / Make / Ship / Learn / Operate) with counts, collapse, and a drawer on phones. Top bar: breadcrumbs, search, live system status (lock, stop switch, workers), notifications, user menu. Skip link, and banners for the stop switch and sample data |

## What changed per area

| Area | Before | After |
|---|---|---|
| Home `/` | Redirected to /measure | A control-room dashboard built only from records: what needs attention; rendering, waiting, supervised runs and spend against the cap; the idea→published flow; channels with 28-day views (sample-labelled); what is rendering; recent actions (owner only); system health |
| Channels | No page | List and detail: views chart, control state, recent videos, connections, people |
| Opportunities, proposals, rules, experiments, lessons, comparer | Plain tables, alert/prompt | Shell plus components. Evidence class badges; evaluation components (never one score); predicted against actual on experiments; real, policy-checked actions (submit, approve, start, cancel); "New opportunity" form using the schema's real kinds |
| Ideas & calendar `/plan` | Plain tables | Ranking with plausible positions and "needs more comparisons"; next comparisons; the capacity calendar with progress against target and render hours; ideas with their evidence state; a "New idea" form |
| Productions and review | Plain tables, prompt() | Productions list with step progress, readiness, work time and cost. Review page: header actions (run checks, timeline, approve only when ready, plus request changes, defer and reject with a note), readiness card, player, coloured segment timeline that flags failed checks, note and repair form, and tabs for findings, comments, audio, repairs, versions, rights, disclosure and captions — each with forms in place of prompt() |
| Pipelines and editor | SVG on beige, prompt() for every edit | Template cards; graph on a dotted canvas with tokenised colours and keyboard-focusable steps; a step inspector; validation and dry run side by side; a versions table with an actions menu. Every edit now uses a validated dialog and shows the server's validation errors |
| Review inbox | prompt() notes | Rows tinted by urgency, evidence folded away, decisions through note dialogs (a note is required to reject or request changes) |
| Publishing | Plain text "LOCKED" | A lock hero; upload queue with cancel; manual steps with "Mark done" (evidence required); packages with active-consent counts; quota bars. There is deliberately no unlock control |
| Analytics `/measure` | Unstyled page with its own CSS and alert() | In the shell. Connection controls through confirmation dialogs; 28-day daily views chart; published-video completeness; **predicted against actual** chart per channel; competitors |
| Derivatives & languages | Plain tables | Parent→children family trees; tabs for all variants and candidates; parent page with accept/reject dialogs; variant page with tabs (source beats, its own checks, rights snapshot, modifications, history) and its own review |
| Voices & glossary | Plain tables | Cards with licence state |
| Automation `/autonomy` | Tables, prompt() | The stop-switch panel first (workspace-wide STOP ALL, release with a reason). Channels with mode, authorised steps, a per-channel stop and limits; workload stats; batch consents (withdraw); runs; what it has produced, with honest "insufficient evidence" notes |
| Supervised run, Needs a person | Tables, prompt() | Progress, steps with permissions/consent/resources folded away; Resume and Cancel shown only when the run's state allows them; intervention choices through note dialogs |
| Activity, Assets, Settings | No pages | Audit log with an integrity check (owner only); asset rights register; settings tabs for workspace, people, budget, capacity and notifications |

## Testing

| Check | Tool | Result |
|---|---|---|
| Every page, 4 widths (1440, 1024, 768, 390): HTTP status, console errors, failed requests, horizontal overflow, dead internal links | `design/shoot.py` (Playwright + Chrome) | 120 screenshots: all 200, 0 console errors, 0 failed requests, 0 overflow; 47 internal links, 0 dead |
| Dead-control scan: every visible button wired to an action, script, form or shell control; every link has a real target; disabled buttons say why | `design/clicktest.py` | 30 pages, 432 buttons, 955 links: 0 dead, 0 bad links, 0 unlabelled |
| Flows: palette search, dialog validation and cancel, create an idea, a refused unlock that leaves the lock on, stop switch engage and release, notifications, tabs by keyboard, sidebar collapse that persists, phone drawer, reduced motion | `design/clicktest.py` | All pass; no page errors |
| Accessibility: WCAG 2.1 A/AA rules on every page; skip link and focus ring | `design/a11y.py` (axe-core 4.14, QA only, not shipped) | 0 violations on 30 pages; first Tab reaches "Skip to content"; focus ring visible |
| Regression | `pytest` (full suite) | 347 passed, 0 failed |

The harness (`design/devserver.py`) runs the real app against a throwaway database. The database is seeded by calling the real module functions (approve, derive, localise, supervised run, intervention). The only data inserted directly is the sample channel views, and those are flagged `is_sample`.

## Defects found and fixed during the overhaul

- **Stop switch shown as engaged after release.** The shell and the dashboard looked only for the latest *engaged* record and ignored a later release. They now use the latest record per scope, matching the database's `stop_engaged()`.
- **Notifications for hidden channels.** The bell, its unread count and "mark all read" covered every channel. They are now limited to the channels the person may see.
- **Audit log to non-owners.** The new Activity page and the home feed would have shown every channel's audit entries to any member. They are now shown only to the owner.
- **Decimal arithmetic** crashed the productions page on real cost and work-time values; fixed.
- **Contrast.** Sidebar group labels, faint text, axis ticks, the red solid and the chart segment colours were raised to meet WCAG AA.

## Deviations (recorded)

1. `/` now serves the control-room dashboard instead of redirecting to `/measure`. One test changed from expecting a redirect to expecting the dashboard.
2. A new route, `POST /api/v1/notifications/read` (same-site header required), marks the person's visible notifications read. It changes only `read_at`.
3. New read-only routes: `/channels`, `/channels/{id}`, `/activity`, `/assets`, `/settings`, and `GET /api/v1/search` (results filtered by channel visibility).
4. Static assets are served from `/static` (fonts, CSS, JS, icons). They are added to package data. There are no new Python or JavaScript dependencies.
5. Badge wording: a single status token (`ready_for_approval`) reads as words, while free text keeps its underscores (`own_work, verified`), so evidence wording is unchanged.

## Known limitations

- There is no dark theme for the content area; only the sidebar is dark.
- Browser tests run against the harness's sample workspace, not real channel data. No real YouTube data exists yet, so the analytics charts show labelled sample figures.
- Wide evidence tables (11 columns) scroll sideways on phones by design rather than reflowing into cards.
- The pipeline graph scrolls rather than zooming, and steps cannot be dragged. Edits go through validated dialogs.
