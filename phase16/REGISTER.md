# Phase 16: the usability overhaul (28 Dec 2026)

Brief: `claude/creatoros/ux-overhaul-brief-27dec.md`, written by Hamdan on Sun 27 Dec at 21:08. Built on phase 15 (`78470f2`).
Tried on a copy of his real database (without the sign-in, session, key and token tables), the real `plan.json` and the small files of every episode.

## The two faults he reported, and their causes
1. **"0 planned" on every channel.** The old calendar read the table `calendar_slot`, which only fills when somebody gives an *approved idea* a date. Nobody ever has: it holds 0 rows.
   The real plan is `plan.json`, stored in `planned_slot`, and that calendar never looked there. Fixed at the source: `capacity.uploads()` counts the live plan, and the old page is gone.
2. **"21 December" as the current week.** Three causes. (a) The page printed a bare Monday date with no end date and no word saying which week it was. 27 December 2026 is a Sunday, so the week
   Mon 21 to Sun 27 *was* still running that evening, but nothing said so. (b) The container's clock is UTC, and 15 places asked the machine or the database for "today". Until 11:00 on every Monday in Sydney
   the machine still says Sunday, so the old week stayed "current" for eleven more hours. (c) With nothing left in a week, it still opened on that week.

## The new structure
One bar at the top (All channels, then a tab for each channel), one menu that follows it. The address holds the channel, so a page cannot show an old choice.

| Area | All channels | One channel | Replaces |
|---|---|---|---|
| Morning / Overview | `/` | `/channels/ID` | Morning, Control room, old channel page |
| Calendar | `/calendar` | `.../calendar` | Posting plan, half of Ideas & calendar |
| Videos | `/videos` | `.../videos` | the long tables on Morning |
| Ideas | `/ideas` | `.../ideas` | half of Ideas & calendar |
| Review | `/inbox` | `.../review` | Review inbox |
| Publishing | `/publishing` | `.../publishing` | Publishing |
| Analytics | `/measure` | `.../analytics` | Analytics |
| Experiments and lessons | `/experiments` | `.../lessons` | Experiments, Lessons, Comparer accuracy, Launch & stop rules |
| Channel settings | | `.../settings` | the lower half of the old channel page |

Shared by all channels: **Production engine** (Renders, Scripts, Footage finder, Pipelines), **Clips and assets**, **Shorts and languages**, **Automation** (stop switch, Needs a person), **System** (Health, Channels and
connections, Activity log, Global settings), **Research records** (Winning videos, Opportunities, Channel proposals). 26 menu items became 8 + 6 (9 + 6 inside a channel). Old addresses `/schedule`, `/plan` and `/control-room` still arrive.

**The four things that must not look alike:** an *idea* (no date), an *approved idea* (his recorded yes), a *planned video* (a slot in the plan), a *video being made*. A *render* is a run of CreatorOS's own engine and lives under Shared.

## Problem register
Ordered by how much each got in the way. All are fixed and checked unless the last column says otherwise.

| # | Problem | Where | Root cause | Effect on him | Correction | Verified by |
|---|---|---|---|---|---|---|
| 1 | Calendar shows 0 planned | `/plan`, API, Automation | reads `calendar_slot`, not the plan | looks as if nothing is planned | count from `planned_slot` | test on the count; real copy: 3, 2, 2, 2 |
| 2 | "Needs a script" on finished videos | `/schedule` | looked only for `script.txt` in the folder; nightly videos have a finished file and a verdict instead | contradicts Morning | one module, `board.py`, gives every page the state from `control.stage` | test: 7 pages agree |
| 3 | Old week shown as current | calendar | see above | wrong idea of the week | `clock.py`; database sessions run in Sydney time; range and "This week", "Last week" always written | tests with the clock at 27 Dec 21:08 and 28 Dec 02:08 |
| 4 | 26 menu items, channels and shared things mixed | menu | one item per build phase | cannot tell where to go | structure above | crawl of every link; separate tester |
| 5 | No way to stay in one channel | everywhere | only the channel page knew a channel | reads four mixed lists | every area takes a channel, in the address | test: nothing of another channel on any page |
| 6 | Morning was 13,483 px long | `/` | every upload pack and every slot on one page | the next step is buried | what needs you, channels, what is left; packs on each video's page | 1,740 px on the same data |
| 7 | Wall of 26 idea titles, twice | `/plan` | "not compared" list joined into one box | nothing to act on | grouped by channel, three each, filters, search | seen; tester |
| 8 | "0 unsupported claim(s)" in orange on every idea | `/plan` | no claims counted as a warning | false alarm 26 times | research shown as yes or no with the reason | seen |
| 9 | No way to compare two ideas | `/plan` | the API existed, no button did | ranking could never start | "Compare two ideas"; rankings kept per channel | test and browser |
| 10 | No way to act on an idea | `/plan` | same | dead end | idea page; "Use this one" goes through the existing request to Claude | test and browser |
| 11 | A video whose time moved stays behind as late | plan reader | past slots were never cleaned up | ghost overdue videos | a past slot goes when its video has another time | test |
| 12 | Overdue, today, upcoming and done not told apart | everywhere | no such idea in the code | must work it out | `board.timing`, with "Did it go out?" and one button | tests, seen |
| 13 | Dragging a folder to "2 Uploaded" meant nothing to CreatorOS | all | the folder was not connected | Debra would be shown as late | read-only connection; his word on the page wins | test; needs the update |
| 14 | Automation: one person's page could be drawn with another's connection | `/autonomy`, `/variants` | shared variable between requests | mixing under load | passed as arguments | code read; page tests |
| 15 | Owner told "figures are shown to the owner" | `/autonomy` | owner not recognised | his own figures hidden | role checked | test |
| 16 | Research on the main path | Posting plan | templates printed under each channel | he never wants to see it | moved to Research records | seen |
| 17 | UTC times and raw stamps | Footage, Clips, Opportunities, Automation, Publishing | formatted in place | wrong by 11 hours | `clock.at` | code scan test |
| 18 | Database words: "engineering_complete", "placeholder_content", "standin.go" | many | printed as stored | meaningless | plain words | seen |
| 19 | Test renders mixed with real decisions | Review | no channel looked like any other | "3 waiting" that are not real | folded apart | seen |
| 20 | Repairs and risk items ignored the channel | Review | not filtered | would show on the wrong channel | filtered | code; full test suite |
| 21 | Renders ignored channel access | `/productions`, `/review/ID` | no check | an editor could open another channel's render | checked | code; full test suite |
| 22 | Notifications led nowhere | bell | plain text | dead end | each opens the right page | seen |
| 23 | Search missed most pages | search | only the menu's own words | "stop switch" found nothing | every page, with the words people type | browser |
| 24 | "Allow it" could be folded away | Morning | seventh in a list of six | could not be found | always under Switches | browser |

Found by a separate tester who had not seen the build (18 points). Fixed: 16. Not fixed: a comparison cannot be undone (the record is append-only by design); titles are cut in the month view (the full title shows on hover and in the week).

## Backend and data
- `clock.py`: the only clock. `db.connect` sets the session to Sydney time, so "today" in a query is his today. Kept apart on purpose: YouTube's days and quota (Pacific), the cost ledger's month (UTC).
- The daily limits of supervised automation now turn over at midnight in Sydney instead of 11:00. The limits themselves are unchanged.
- `board.py`: state, timing and weekly counts for every page. `morning.gather` takes a range and a channel.
- Migration `0023`: one column, `planned_slot.why`. **For the Sunday research:** a slot in `plan.json` may carry `"why": "one plain line"`; CreatorOS shows it with the video. Optional.
- Tried on the copy: 188 tables, 4,572 rows. After the migrations every count is the same (only the migration list grew, and an empty table was added); ideas, publications, figures, slots and the audit log are identical, and the audit chain verifies.
- `docker-compose.yml` mounts `0 START HERE/2 Uploaded` read-only. `UPDATE.cmd` makes that folder if it is missing.

## Decisions
| What | Why |
|---|---|
| On a Sunday with nothing left, the calendar opens on next week and says so | Saying the 21st "is not this week" on the 27th would be false: it is the last day of it |
| Tabs for the channels, not a drop-down | one press, and always visible |
| Links to change a plan still wait for Claude's next run | `plan.json` has one writer; the page says when, and now refuses a time before that run |
| "Researched" for the ideas rests on their recorded place in Claude's research | nothing else is on record; no score is shown |
| A likeness between an idea and a planned video is worded "Looks like" | it compares titles, nothing more |

## Tests
- Whole suite on the finished code: **569 passed, 14 skipped** (549 passed and the same 14 skipped before the work; 13 need Windows PowerShell, 1 installs real packages). New: `tests/test_one_plan.py`.
  Tests that checked old wording or old addresses were changed to the new ones; no check of behaviour was removed.
- `phase16/clickthrough.py`, a real browser on the copy: **30 checks, 0 problems**. Every control pressed and undone; 64 pages opened at 1920, 1440, 1180 and 390 px wide, none too wide, no error on a page.
- A crawl in the test suite follows every link from the first page and checks that every button has a working address.
- The engine's own pages (render review, supervised run, variants, experiments) were looked at with real test renders in the demonstration workspace.
- Dates: the clock was put at Sun 27 Dec 21:08, Mon 28 Dec 02:08, and both daylight-saving Sundays (23 and 25 hours).

## Each requirement
| Brief | Result | What it rests on |
|---|---|---|
| 1A Navigation and channels | PASS | crawl, browser, tester |
| 1B Ideas and calendar | PASS | tests, browser, tester |
| 1C Dates | PASS | clock tests, code scan, database session test |
| 2 Audit and problem register | PASS | this file |
| 3 Structure | PASS | every old function still reachable: crawl |
| 4 What needs attention | PASS | each line comes from a record or a file; tests for late, overdue, stuck |
| 5 Density | PASS | Morning 13,483 px to 1,740; Posting plan 7,850 px to a one-screen calendar |
| 6 Scheduling | PASS | week, month, list, range, targets, readiness, channel filter |
| 7 Channel overview | CONDITIONAL PASS | works for all four; only Character Trial has YouTube figures to show |
| 8 Consistency | CONDITIONAL PASS | the owner's screens share one wording and one set of parts; the pipeline editor and the render review keep technical words |
| 9 Data and logic | PASS | causes fixed in the queries; migration tried on the copy, counts equal |
| 10 Improvements | PASS | "2 Uploaded", comparing, using an idea, moved videos, search |
| 11 Constraints | PASS | lock tested; no upload, no spending, no new channel; approvals, rights and audit code untouched |
| 13 Channel isolation | PASS | tests, tester; analytics filtered by channel, seen with one real channel |
| 13 Regression | PASS | whole suite |
| On his PC | CONDITIONAL PASS | the update has not been run; Docker's own mount of "2 Uploaded" was not tried |

## Not done, and limits
- **Not installed.** He has to run "Update CreatorOS".
- Video files were not copied: stand-in files carried the fingerprints that the verdicts name. On the PC the real files are read, as before.
- YouTube connections were left out of the copy, so a connected channel's screens were seen only in tests and in the demonstration workspace.
- Moves, swaps, topics and skipped slots still wait for Claude's next run. That is the design of phase 14.
- A comparison of two ideas cannot be taken back.
- The video lists show 14 days back on the overviews and 60 days on Videos; the calendar goes back as far as there are records.
- `phase14/clickthrough.py` drives the old Morning page and is replaced by `phase16/clickthrough.py`.
- The tester's copy of the plan had no video being made at that moment, so that state was tried in tests only.

## Next steps for Claude
1. After he has updated: open `/system` and check that the video maker and the engine say Running.
2. The Sunday research may add `"why"` to a slot.
