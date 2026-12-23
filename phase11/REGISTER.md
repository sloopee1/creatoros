# Autonomous footage sourcing and recovery: register

Brief from Hamdan, 22 Dec 2026, 18:35 Sydney. Built the same evening. Spend US$0. Publishing still locked. No channel created or connected.

## How it fits together

- **Clip fetcher** (`clip-fetcher/`): the separate Windows downloader. It stays outside CreatorOS, holds no Google or YouTube credentials, and works only through the owner's own queue file. It writes `health.json`; CreatorOS reads that file (mounted read only) and sends nothing back.
- **Sourcing** (`creatoros/acquisition/`): inside CreatorOS. Takes a script, finds a permitted picture for each line, makes an original visual where there is none, and hands a production to the existing engine. It never asks YouTube: the only hosts it can reach are listed in `sources.HOSTS`.
- It uses the existing asset registry, rights checks, engine, segment cache, policy engine, stop switch, cost ledger, audit log and review pages. No second engine or registry.

## Diagnosis of the old downloader

- Bot verification is what YouTube answered on 4 of the 5 attempts on 22 Dec. The fifth, `zGfqYh_O2mw`, is private.
- The answer comes from the player request, before any format exists. A missing PO Token shows up differently: yt-dlp's PO Token guide describes HTTP 403 on the format addresses. So the log does not show a token problem. Eight earlier failures were HTTP 403 during download; the old log kept only the last two lines, so their cause is unknown.
- An address-level block is likely but not confirmed.
- The version of yt-dlp on the PC is not known yet. The old fetcher never recorded it. The new one does on its first run.
- Deno was already installed, so a missing JavaScript runtime is unlikely.

## Failure classes

`bot_verification`, `http_403`, `rate_limited` (429), `po_token_missing`, `js_runtime`, `outdated_yt_dlp`, `unsupported_extractor`, `private_video`, `deleted_video`, `age_restricted`, `region_restricted`, `unavailable`, `network`, `corrupt_download`, `disk_full`, `unknown`. The most specific statement wins. Other facts in the output are kept as `signals`, never relabelled as the cause. The full error line is stored.

## Fetcher rules

- One request at a time, 90 s apart, at most 20 a day, at most 3 tries for a technical error with doubling waits.
- Bot verification: everything pauses 24 h, then one video is asked for in the ordinary way. A refused video waits at the end of the queue and is given up after 5 refusals (changed 23 Dec; it used to be never asked again, but 44 refused attempts in the old log were for videos that downloaded at another time). Three in a row: 72 h, until one works. HTTP 429: 6 h.
- Links left in `add.txt` beside the script join the queue once.
- Maintenance once a day: finds the program really used, compares it with the official GitHub release, updates it the way it was installed (winget, pip or its own updater), checks it still starts and knows YouTube, and puts the old one back if not.
- Every call ignores config files, plug-ins, cookies and proxies, so a setting elsewhere cannot add a workaround.

## Sourcing rules

- Order: approved library assets (including the owner's own footage), then Wikimedia Commons and Openverse, then original visuals. Rights-holder footage, paid stock and AI generation are shown as not used, with the reason.
- A line is searched for only if the script says `find="..."` or the line names a plain picturable thing. A line naming a person or place without `find=` is not searched outside: a stranger who shares a character's name would be a false picture.
- Rights: accepted only with a licence address on creativecommons.org that agrees with the stated name: CC0, CC BY, Public Domain Mark. Non-commercial, no-derivatives, share-alike, unnamed, extra-restricted and unclear files are refused and not downloaded.
- Choice: pairwise, settled by the first difference in a fixed list of criteria. No score.
- Fallbacks, most specific first: chart from the script's figures, dates on a timeline, existing original drawing, the line's words in motion, key phrase. All local. Show dialogue is never recreated.
- Recovery: a failed production is traced to the beats whose picture failed; only those get a new round; the engine re-renders only their segments. At most 5 replacements a run. Failures that are not about pictures go to a person.
- A clip held for commentary is never replaced or cleared by the system. That is the owner's documented decision.

States: not started, searching, candidate found, rights verification, approved, acquiring, acquired, validating, ready, rejected, unavailable, alternative generated, blocked.

## Deviations

1. **Blueprint v2 said CreatorOS writes a fetch list for official YouTube uploads.** The brief says an official upload is not permission. CreatorOS therefore writes no YouTube links at all; the fetcher serves only lines the owner adds. **Update 23 Dec 2026:** Hamdan restored the 17 Dec rule for show clips. Official uploads may again be used as commentary, labelled "commentary use" and signed off by him for each video. The show-clip code was not changed by the 22 Dec work, so no code change was needed. CreatorOS writing the fetch list was never built and still is not. No workarounds, as before.
2. **Rights "verified by a person" can now be verified by rule** for outside files (`policy:acquisition.rights@1`), as the brief asks. Commentary clips still need the owner.
3. **New policy rule `sourcing.run`**: the system may start a production only to carry out a sourcing run a person asked for, on the same channel, while the run is open. Without a run the old rule stands. Review and approval are unchanged.
4. **The clip recorder made on 22 Dec was withdrawn.** It played YouTube in a browser to capture what the downloader had been refused, which is a workaround. It never ran.
5. The fetcher starts from the Windows Startup folder instead of a scheduled task, which can need administrator rights.

## Outside dependencies

| What | Use | Licence or terms |
|---|---|---|
| yt-dlp | existing fetcher | Unlicense |
| Deno | JavaScript runtime for yt-dlp, already on the PC | MIT |
| FFmpeg | checks and rendering, already used | LGPL/GPL |
| httpx | requests to sources, already used | BSD-3-Clause |
| Wikimedia Commons API | video and stills | free public API; each file has its own licence |
| Openverse API | stills | free public API, anonymous limits; each file has its own licence |

## Acceptance tests

Tests are in `tests/test_acquisition.py` and `tests/test_clip_fetcher.py`. "Stand-in" means the outside service was simulated.

| # | Test | Result | Proven how |
|---|---|---|---|
| 1 | Downloader identification | PASS | Real script, stand-in yt-dlp. Not yet run on the PC |
| 2 | Automatic maintenance | PASS | A real year-old yt-dlp updated to 2026.12.12; rollback with a stand-in. The winget route is not yet run |
| 3 | Error classification | PASS | 17 messages in yt-dlp's wording |
| 4 | Circuit breaker | PASS | Stand-in |
| 5 | No prohibited workaround | PASS | Arguments and code inspected |
| 6 | Autonomous sourcing | PASS | Stand-in sources, real engine |
| 7 | Rights validation | PASS | 14 cases plus end to end |
| 8 | Alternative footage | PASS | Stand-in |
| 9 | Original visual fallback | PASS | Real local rendering |
| 10 | Private video | PASS | `zGfqYh_O2mw`, asked once |
| 11 | Duplicate prevention | PASS | Real database |
| 12 | Partial recovery | PASS | Real renderer; only the bad beat's segments re-rendered |
| 13 | Worker restart | PASS | Stopped during download and during registration |
| 14 | Zero-touch run | PASS | Script to checked video, stand-in sources |
| 15 | Spending protection | PASS | Every cost row is zero |
| 16 | Publishing protection | PASS | Policy denies; no upload job exists |
| 17 | Audit trail | PASS | Hash chain verified |
| 18 | Regression | PASS | Full suite of 420 passed; one test was added afterwards and passes |

Safety and recovery rules broken on purpose: 21. The tests caught 20 first time; the missing one (never download a file twice) now has a test and is caught.

**First run on Hamdan's PC, 23 Dec 2026, 00:36 Sydney:**
- Test 1 proven for real: yt-dlp 2026.12.12, a winget install at `AppData\Local\Microsoft\WinGet\Packages\yt-dlp.yt-dlp_...\yt-dlp.exe`, the only copy, with Deno 2.9.9. The release check worked and it is already the newest version, so the winget update route itself is still untested.
- So an outdated yt-dlp was not the cause of the bot checks. History shows 58 videos refused that way, the last 15 in a row. The fetcher imported that and paused itself until 25 Dec, 00:31 Sydney. It made no request.
- Openverse: real search worked (20 found, 13 usable). The one download tried failed with HTTP 502.
- Wikimedia Commons: 0 found, which is wrong. The cause is not known, because the code ignored error messages Wikimedia sends inside a normal answer.
- Fixed the same night: Commons is asked through `imageinfo` (the documented, widely used route); such errors are now failures; the self-test tries four files and keeps Wikimedia's raw replies if it finds nothing.

**Second run, 23 Dec 2026, 00:46 Sydney:**
- Wikimedia video PROVEN against the real source: 20 found, 16 fit, 5 allowed (the others refused as share-alike), and one CC BY 4.0 file downloaded, decoded and judged (1280x720, 9 s). This was the self-test; no whole video has been made from real sources yet.
- Wikimedia stills: its search answered "too busy". That is temporary, and may also explain the empty first run (not confirmed). It was being treated as final; it is now waited out and retried.
- Openverse: search works, download still not proven. The self-test only tried one photo, whose Flickr address gives HTTP 502 each time. It now tries four.
- Both fixes are in the kit and take effect at the next UPDATE.

## Limits

- Matching is by words the source wrote about a file, not by looking at the picture.
- Commons licences are stated by uploaders. The rule checks the statement, not whether it is true.
- No permitted source holds clips of a TV drama. A Character Trial script will come out mostly as words on screen, and the run says so.
- Sourcing runs use the placeholder voice, so they stop short of ready for approval.
- No AI image generation: no local model is connected.
