# Phase 17: the learning loop (29 Dec 2026)

Run 4 of 4 of "why videos win". Built from `claude/research/winning/14-BUILD-SPEC.md`, all six changes. Another run delivered phase 18 (Talk to Claude) while this one was being tested; both are in this package, and the chat is kept whole.
**CreatorOS does not predict winners.** It now writes down what was expected, compares it with what happened, and says "Not shown to beat guessing" until at least ten comparisons are settled and clearly better than a coin toss.

## What was built, and how it helps
| # | What | How it helps |
|---|---|---|
| 1 | **The click figures are read again.** The download lost the end of YouTube's address (`?alt=media`), so every file came back with 0 bytes: 48 on his PC on 29 Dec. Zero-byte files are now fetched again and named "could not be read". If they still come back empty, YouTube's status, type and size are recorded | It is the only way to tell "nobody was offered it" from "people passed" |
| 2 | **Who sends the viewers.** Views and minutes by source for each video, and for Suggested the five videos that sent most, as ID and link only | Shows whether one big video lends us its audience. Stops Home and Suggested viewers being compared |
| 3 | **Predictions are locked before the video goes out**, from `predictions.jsonl`, by the database's own clock, with the thumbnails and title in the folder at that moment (names and fingerprints). The real upload is joined by exact title only; otherwise he picks it | Nobody can explain a result afterwards as if it had been expected |
| 4 | **The checker reads the title and small thumbnail blind first**, compares thumbnails in pairs both ways round, and answers five questions about the script. No marks. His own rules (13 minutes, the week's template) are untouched | Catches "I can't tell who that is", which cost us on Thragg |
| 5 | **A look at day 7 and day 28 that names the first weak step or says it cannot tell.** Compared only with the same channel at the same age. Needs three other videos, 1,000 showings and 100 views before it calls anything a fault. Always two other explanations, one thing to change, a date to look again, what would prove it wrong, and what to read in Studio | Ends two mistakes: calling a day-old video a failure, and blaming the wrong step |
| 6 | **Tests of two groups of videos, and lessons with every field he asked for.** Claude suggests both in files; a record exists only after his button. The code works out the result and the confidence. A lesson past its check date is not used | One lucky video cannot become a rule |

Where: the video's own page, Analytics (one channel), Experiments and lessons. No new page, agent, service, cost or upload code.
Files from Claude and back: `phase17/FILES.md`. CreatorOS writes `episodes/_control/learning.json` for the next build: lessons in use, latest looks, tests, record, and lines it could not use.

## Requirements
| Brief | Result | What it rests on |
|---|---|---|
| Part 10, before production | CONDITIONAL PASS | Blind read of title and picture idea in gate 1; the prediction carries promise, before/after, what is tested. These are instructions to the checker, not checks CreatorOS makes |
| Part 10, during production | CONDITIONAL PASS | Five questions in gate 2, not yet used on a real script |
| Part 10, before publishing | CONDITIONAL PASS | Blind read and pairs tried on six packages: 2 of 3 known faults found, 0 of 3 good ones criticised |
| Part 10, after publishing | CONDITIONAL PASS | Showings, click rate, watch time, curve, sources, all against our own videos. Click rate **by source**, returning viewers and survey answers are not available to it; it says "read this in Studio" |
| No arbitrary score | PASS | A code, reasons and ranges. Tested |
| Part 11.1 predictions before publication | PASS | Database clock and trigger; tests |
| 11.2 packaging variants | PASS | Names and fingerprints locked with the prediction. Which one YouTube showed is not known to it |
| 11.3 actual outcomes | CONDITIONAL PASS | Only for a connected channel: Character Trial |
| 11.4, 11.5 compare, show where wrong | PASS | Tests, browser. A comparison about more than one video is left to a person |
| 11.6 repeatable patterns | CONDITIONAL PASS | Through tests of two groups. Nothing has been tested yet |
| 11.7 channel or general | PASS | Tests; an attempt to break it succeeded once and was closed |
| 11.8, 11.10 enough evidence, no outlier rule | PASS | Two separate tests on different videos for "confirmed", three on two channels for "every channel"; medians |
| 11.9 whether changes help | CONDITIONAL PASS | The machinery (record of a lesson when used, tests) is there; no real data |
| Every lesson's ten fields | PASS | Refused without them; tests |
| Controlled experiments | CONDITIONAL PASS | Videos and marks fixed first; refused once a video has a week of results CreatorOS can see. They are not random |
| YouTube's own thumbnail test | PASS, unchanged | Results still typed in by him; YouTube gives software no access |
| Part 14 stage 2 | PASS | This phase |
| Part 15 limits | PASS | Lock, rights, approvals and audit code untouched; US$0; no new channel |
| Item 14, evaluation set | CONDITIONAL PASS | Below. The fifteen checked facts of doc 12 were not run again |

## Evaluation set (`phase17/evaluation/`)
- **First weak step, 14 made-up cases with a known answer, 9 of which must not be criticised, four of them plainly good videos: 14 of 14 now.** On the first run 12 of 13 matched; the miss was my expected answer, not the rule. The browser walk then showed the rule blaming a video for being last by 2 percent: fixed, and added as case 14, whose first expected answer I also had wrong. No good video was criticised in any run of this set, **but the independent tester built cases outside it that were** (hits and barely seen videos). Those are now tests too.
- **Blind read, six of our packages: 2 of 3 known faults found (Thragg, the older Quinn), 0 of 3 good ones criticised.** The mark set beforehand was met, narrowly. It missed Conquest, because the title names him. The Doakes thumbnail is not on the PC; Debra stood in, chosen before the reading.
- **One pair, both ways round:** the same answers each time.
- This shows it sees faults we knew. It does not show that it picks winners.

## Tests
- Before: 569 passed, 14 skipped (13 need Windows PowerShell, 1 installs real packages).
- After, on this phase alone: **648 passed, the same 14 skipped, 0 failed**.
- **After merging phase 18 (the chat), on the exact code that was delivered: 702 passed, 34 skipped, 0 failed.** The 20 extra skips are phase 18's Windows helper tests: they need PowerShell, which this machine did not have. Its run passed them, and those files are unchanged
- New: `tests/test_learning.py`, 79 tests. Three older tests were changed because the spec changes what they check: the autopsy's fixed cut-offs are gone, a new lesson needs its extra fields, and the test server now demands the full address. None was removed.
- Delivered 29 Dec 20:20 to `creatoros-local`, hashes checked: `creatoros-src.tar.gz` 5c44a1af8a1e, plus docker-compose.yml, UPDATE.cmd and README.txt. The files they replaced are in `phase0/_to_delete/creatoros-local-before-phase17-29dec`.
- Browser (`phase17/clickthrough.py`): 20 checks, 0 problems, 10 pages at four widths, on a copy with videos titled SAMPLE.
- The migration was tried on a copy of his database without sign-ins, tokens or keys: 189 tables, 6,240 rows; the only count that changed is the list of migrations. It also runs after phase 18's, which has a higher number.
- On that copy, with his real figures: Harry and Quinn read "Not enough to tell" (no click figures yet), Doakes and Debra "Too early to say".

## The independent tester
An agent that had not seen the build found 20 faults, 7 serious. All serious ones are fixed and have tests: a badly shaped line could lock itself in and break a page for good; one line could replace another video's prediction; one test named twice made a "confirmed" lesson; a lesson could land on another channel; hits and barely seen videos were criticised; bad lines took pages down. It tried again and found variations of four, also fixed. The fixes after that second round were tested by me, not by it.

## Limits
- **Not installed.** He has to run "Update CreatorOS", then press "Fetch now" on Character Trial. YouTube deletes its oldest click files from about 17 January.
- That the empty files are caused by the lost address is shown on the test server, not yet on YouTube. After the first fetch, compare one day's showings with Studio by eye.
- Benny, Marlo and Kenji are not connected. Their predictions lock but nothing can be compared.
- A prediction counts only if CreatorOS reads it before the video's time, so CreatorOS has to be running. The first is Quinn, Wed 30 Dec 04:00: without the update before then, its prediction is listed as too late.
- Minutes by source exist only for a video's whole life, not for day 28. The page says so. Their range assumes watch times spread as widely as their average.
- 0.04 or 4 for 4 percent: YouTube does not say which its files use. CreatorOS decides from the figures: a share above 1 is impossible.
- A wrong "That is the one" match cannot be undone from the page. A comparison it cannot check has no button for his own judgement.
- Two planned videos with the same title: neither is matched.
- The older "Winning videos" page still shows another channel's figures, for at most 29 days, as before.
- Not tried: the update on his PC, a real fetch, the new checker on a real build.

## Different from the spec or the blueprint
| What | Why |
|---|---|
| `predictions.jsonl` is read where it is, through a read-only connection to `research/winning`. The copy in each episode folder also works but is not needed | Other runs were building in the episode folders, and two copies can differ |
| Tests can be suggested by file and worked out with one button | Without it a lesson could never be reached from the pages |
| "Shown less" also needs a quarter below the middle; faults need 1,000 showings and 100 views | The bare rank blamed good videos |
| View counting changed on 27 August, not 24 August | YouTube's own page |
| Day-7 views fall back to YouTube's daily figures when the PC was off in that hour | Otherwise most would never be measured |
| Suggested lessons and tests need his button instead of being proposed by the software | The policy reserves that to people; it was not changed |
| Added: "It still holds" for a lesson past its date | Otherwise the only choice was to drop it |

## For Claude's next runs
1. Write a line in `predictions.jsonl` before each slot. `against` one video, `expect` starting with higher or lower.
2. Read `episodes/_control/learning.json` before choosing a topic.
3. The first test (Benny, scene first) is in `trials.jsonl`. He has to start it before Squidward has a week of figures.
