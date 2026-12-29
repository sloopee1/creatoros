# The three learning files (format 1)

Claude's runs write them in `phase0/research/winning/`. CreatorOS only reads them. One JSON object per line, UTF-8, **only ever added to**. End each line with a newline: a last line without one is taken as still being written.

## predictions.jsonl
One line per video, **before its slot**. CreatorOS locks it the next time it looks (every 5 minutes while the PC is on, or when a page is opened).
```json
{"id": "benny-ep04-krabs-likes@1", "written_at": "2026-12-29T18:30:00+11:00", "written_by": "nightly run", "channel": "Benny Rewinds", "slug": "benny-ep04-krabs-likes",
 "slot": "2027-01-03T04:40:00+11:00", "title": "...", "thumbnail": "THUMB_A...", "promise": "...", "before_after": ["they think", "then they think"], "testing": "the one thing that differs",
 "against": "the slug it is compared with", "numbers": [{"metric": "views", "day": 7, "low": 20, "likely": 150, "high": 900, "range": "80% by judgement"}],
 "comparison": {"measure": "home_minutes", "metric": "minutes per view from Home", "day": 28, "expect": "higher than Zuko", "confidence": "low"}, "wrong_if": "...", "basis": ["OV14"], "supersedes": null}
```
- Needed: `id`, `channel`, `slug`, `title`, `slot`, `numbers`. Everything else is kept and shown.
- `metric` in `numbers`: views, showings, click rate (4% is 0.04), minutes watched, seconds per view. An unknown figure is `"likely": null` with a `"why"`.
- `comparison`: `expect` starts with **higher** or **lower**, about the one video in `against`. `measure` is views, click_rate, showings, home_minutes or suggested_minutes. Anything else is shown but a person has to judge it.
- A correction is a **new line** with `"supersedes": "<old id>"` and `"reason"`. A line changed after it was read is ignored, and CreatorOS says so.
- A line first read after the video's time, or after it went out, is listed as too late and never scored.
- CreatorOS finds the upload by its **exact title**. If Hamdan changes it, the video is listed under "Needs matching" for him to pick.
- The same object may also lie in `episodes/<slug>/prediction.json`.

## trials.jsonl
A question asked of several videos. It becomes a record only when Hamdan presses "Start this test".
```json
{"id": "benny-scene-first", "channel": "Benny Rewinds", "name": "...", "hypothesis": "...", "reason": "...", "changing": "one thing", "held_constant": ["voice", "length"], "format": "...",
 "groups": {"first": ["slug", "slug"], "second": ["slug", "slug"], "first_name": "Scene first", "second_name": "Rules first", "measure": "home_minutes", "day": 28},
 "ahead_if": 7, "dropped_if": 4, "basis": "why these marks", "predicted": "success", "prediction_basis": "..."}
```
Every video of the first group is set against every video of the second. `ahead_if` is more than half of the pairs, `dropped_if` half or fewer. In between: no answer.

## lessons.jsonl
What a finished test is thought to teach. It waits for Hamdan's button, his check, his approval and "Put it to use".
```json
{"id": "L-benny-1", "channel": "Benny Rewinds", "statement": "what happened, not why", "factor": "format", "kind": "tentative", "scope": "this_channel", "trials": ["benny-scene-first"],
 "detail": {"format": "...", "sample": "6 videos, 1,400 views from Home", "alternatives": ["...", "..."], "use": "what the next build does differently", "recheck_by": "2027-03-20", "recheck_how": "what would retire it"}}
```
- `factor`: title, thumbnail, packaging, topic, format, length, performance. `kind`: tentative (one test), confirmed (two or more that agree), rejected_hypothesis, context_observation.
- Refused without at least two `alternatives`, a `use`, a `sample`, or a `recheck_by` within 90 days. Confidence is set by the code.

## What comes back
`episodes/_control/learning.json`, written only by CreatorOS: for each channel the lessons in use and not out of date, the latest look at each video, the state of each test, how the predictions have done, and any line it could not use (`prediction_problems`). **Read it before choosing a topic and before writing a lesson.** Our own figures only.
