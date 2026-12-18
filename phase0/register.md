# CreatorOS Phase 0 execution register

Authority: CreatorOS technical blueprint v2 (https://claude.ai/artifact/SnBxUWjMmnUyBDwKkWYd4e). The v1 blueprint is superseded.
Opened: 17 Dec 2026. Last updated: 18 Dec 2026, 14:50 Sydney.
Location: this file, `phase0/register.md`, in the private repository `sloopee1/creatoros`. The Claude Project holds a mirror at `claude/creatoros/phase0-register.md`.
Rule: a test passes only on measured evidence. Estimates, demonstrations and unverified logs do not count.
Statuses: NOT STARTED, BLOCKED, READY, IN PROGRESS, PASS, CONDITIONAL PASS, FAIL.

## Status board

| ID | Test | Blueprint ref | Status | Blocked on |
|---|---|---|---|---|
| A | Workflow engine crash and recovery | s9 Workflows, s17 phase 0, s19 | CONDITIONAL PASS | Nothing. 66 checks, 0 failed, reproduced on a second clean run. Three conditions carried into Phase 1 |
| B | Home PC worker benchmark | s14 capacity, s17 phase 0 | NOT STARTED (full benchmark) | Decision recorded: the PC is not needed as a production worker. Not a prerequisite for Phase 1 |
| C | Rented GPU worker | s13 RunPod, s17 phase 0 | CONDITIONAL PASS | Real-footage transfer, a voice model on a rented card, a processor-only machine |
| D | Blind voice comparison, three options | s9 Voice, s18, s21 | BLOCKED | Hamdan's scores on the blind pack (in `phase0\voice_test`). OpenVoice needs a consenting male reference voice |
| E | Description and speech models on a labelled set | s9 indexing, s19 agents | FAIL (description accuracy). Speech on narration passes | Description: actions and invented detail well short of the bar. Speech: no verbatim dialogue reference yet. See "Session 3b" |
| F | Real-footage indexing and rendering | s14 capacity, s17 phase 0 | CONDITIONAL PASS | One full run on channel footage on a rented machine, before Phase 3 |
| G | One private YouTube API upload | s13 platform, s20 | BLOCKED | Google Cloud project, then Hamdan's go. Script and steps are ready |
| H | Google account security hardening | s15 | BLOCKED | Hamdan's five account actions and the Windows 10 decision. Checklist is written |
| I | Analytics amendment decision | s13, s21 | PASS | Nothing. Decision recorded |

Go/no-go for Phase 1: see the close-out review below. Recommendation is CONDITIONAL GO; the decision is Hamdan's.

## Close-out review (17 Dec 2026, about 22:05 Sydney)

Phase 0 is not fully closed. Two tests are settled, three have measured results with conditions, one is failed at its current settings, and three wait on Hamdan. Recommendation: CONDITIONAL GO for Phase 1, which waits for his approval. Statuses from here on use five words only: PASS, CONDITIONAL PASS, FAIL, BLOCKED, NOT STARTED.

### Final test register

| Test | Was | Now | What was actually tested, and how | Result | Evidence | Limits and what it still depends on | Safe to proceed? |
|---|---|---|---|---|---|---|---|
| A. Workflow engine | Conditional pass | CONDITIONAL PASS | DBOS 3.8.0 on Postgres 16: process kill, worker kill, orchestrator kill, database outage, duplicate delivery, zombie worker, retries, idempotency, durable sleep, approval gate, version change. A scripted driver kills real processes and checks side effects | 66 checks, 0 failed, on two independent clean runs (17 Dec morning and 21:43). Recovery 9.6 and 9.7 s; worker-kill recovery 13.1 and 13.2 s | `test-a-workflow-engine/evidence/` and `evidence/run3/` | Three conditions stand (below). Not tested: managed Postgres, outages over 10 s, hours-long jobs, the HTTPS task protocol, load | Yes, with the three safeguards built in Phase 1 |
| B. Home PC | Ready, parked | NOT STARTED (full benchmark). Decision recorded | Preflight only: card encode and decode from a container, processor encode, three runs. Tonight: decode speed of the real EP02 files in the PC's small Linux sandbox | The PC is not needed as a production worker: a rented machine does a video in about 10 minutes for about US$0.15. As a fallback it can render (processor 5.5 to 7.3 times real time, no effects) but its 8 GB card cannot hold the description model that was tested (12.9 GB) | `test-b-home-worker/evidence/` | The full benchmark kit exists and was never run on the PC. Run it only if the PC is to be relied on | Yes. Not a prerequisite |
| C. Rented worker | In progress | CONDITIONAL PASS | Two RunPod RTX 4090 machines. The unchanged benchmark kit (render, index, join, change-one, kill and resume), then the description and speech models | 12 of 12 output checks passed. Render 15 minutes in 116 s; index 25 times real time; card idle during rendering; card encoding unusable; both models fit one 24 GB card | `test-c-rented-gpu/evidence/`, `test-e-description-model/evidence/` | Open-licence footage only. Not tested: moving real footage to a machine, a voice model on a rented card, a processor-only machine type, more than one data centre per test | Yes. Conditions listed under Phase 1 requirements |
| D. Blind voice test | Blocked | BLOCKED on Hamdan's scores | Pack built: 22 narration lines (201 s, 492 words) from EP02 in three voices, six clips each, loudness matched, names removed, play order randomised. Measured pitch and speed of every candidate | No verdict until he listens. Finding: OpenVoice V2's five built-in English voices are female (measured pitch 172 to 290 Hz; the current voice is 99 Hz), so it cannot give a male narrator without a recording of a consenting man. The pack therefore holds the current voice and two male voices of Kokoro, an Apache-licensed model | `test-d-voice/`, pack in `phase0\\voice_test` on the PC | Voices were chosen without listening. OpenVoice's converter itself was not run. ElevenLabs stays until he approves a change | Yes for Phase 1. Needed before the voice step is built |
| E. Description and speech models | In progress | FAIL at current settings | Rented-card run on open-licence films (speed, memory, repeatability, flags, word error rate against official subtitles). Tonight: a labelled set of 120 frames from EP02 footage, a 2,428-word narration set with exact text, and a scoring script, all self-tested | Speed and memory pass. Quality does not: free-text answers repeat exactly only 67% (action) and 84% (setting) of the time against a 90% bar; the model's black-frame and credits flags are unreliable; speech either drops lines under music or invents text. Accuracy against labels is not yet measured because scoring needs a card | `test-e-description-model/evidence/`, `eval/` | The labelled sets are ready but no model has been scored on them. No verbatim transcript of show dialogue exists | Yes for Phase 1. Must pass before the indexing step is built (Phase 3) |
| F. Indexing and rendering | In progress | CONDITIONAL PASS | Full pipeline three times on a rented machine with open-licence H.264 films. Tonight, on the real EP02 files in the PC sandbox: decode speed, shot detection and frame extraction | Every pass criterion met on the open-licence set with wide margins (index 25 times faster than needed, render 17 times, change-one 15 times). On real footage, decoding VP9 took 1.1 to 1.2 times as long as H.264 and AV1 1.75 times; 120 frames extracted in 21 s | `test-c-rented-gpu/evidence/`, register section F | The whole pipeline has not been run on channel footage on a rented machine. The codec figures are from a 4-thread sandbox on the PC. The conclusion that margins hold is an inference from those two facts | Yes. Confirm with one full run on EP02 footage before Phase 3 |
| G. Private YouTube upload | Blocked | BLOCKED on a Google Cloud project | Nothing run. Prepared: steps, upload script, starter, evidence format, quota and failure handling | None | `test-g-youtube-upload/` | Needs the project (ten minutes of Hamdan's time) and then his go | Yes for Phase 1. Do it in Phase 1's first week: it decides the publishing design |
| H. Account security | Ready | BLOCKED on Hamdan's actions | Checklist written in three parts | None until he confirms items | `test-h-security/CHECKLIST.md` | Five account actions and the Windows 10 decision are his | Yes to start building. Must be done before CreatorOS stores any channel permission |
| I. Analytics amendment | Pass | PASS | Blueprint v2 searched tonight for the retention rules | The 30-day limit and the no-stored-score rule appear in v2's policy table, schema, retention table and decisions table. The rules that written observations may be kept and that current figures are fetched on demand were in the Phase 0 authorisation but not in v2; one sentence was added to v2's decisions table tonight | Blueprint v2 (revision 35) | None | Yes |

### Test A: the three conditions and their treatment

| Condition, as measured | Risk if ignored | Phase 1 safeguard |
|---|---|---|
| A step interrupted mid-way runs again (2 starts measured) | A repeated upload, payment or delete | Every step with an outside effect checks before it acts and carries an idempotency key. The YouTube upload step looks for its own marker on the channel before uploading again. A test proves each such step is safe to run twice |
| A second process sharing an executor ID re-ran a running step (2 starts; 1 with its own ID) | Duplicate work and duplicate effects after a bad deploy | Exactly one orchestrator per executor ID, enforced by a database lock taken at start-up. A second instance refuses to start |
| A workflow interrupted under one code version stayed pending under the next | Videos stuck silently after a release | Release procedure: drain or keep the old version running until its workflows finish. An alert fires on any workflow pending longer than a set time |

None changes the choice of DBOS. All three are properties of durable execution in general. Re-run the kit against the managed Postgres service chosen in Phase 1. The kit now includes `reset.sh`: tonight's first three repeat attempts failed because set-up steps had been done by hand and not recorded (database not started, old state left in place, a table missing). Those were faults in my procedure, not in the engine.

### Worker capacity model

Target: 12 videos a week (4 channels, 3 each), about 52 a month. Measured on a rented 16-thread machine with an RTX 4090, open-licence footage.

| Stage, per 15-minute video drawing on 2 hours of source | Machine time | Basis |
|---|---|---|
| Index 2 hours of footage (shots, thumbnails, proxy, audio) | 4.8 min | Measured |
| Narration loudness and encode | 0.6 min | Measured |
| Render 90 segments and join | 2.0 min | Measured |
| Speech-to-text on 2 hours | 0.3 min | Measured speed; quality not accepted |
| Footage description, about 1,160 shots | 2.6 min | Measured speed; quality not accepted |
| Machine start, model download and load | about 5 min a session | Measured piecemeal: start 40 to 110 s, 17 GB model download about 70 s, model load about 100 s, tool install about 150 s |
| Total | about 15 min | |

At US$0.89 an hour that is about US$0.23 a video with start-up counted once per video, or about US$12 a month. Batching several videos into one session, or rendering on a processor-only machine, lowers it. One machine has room for hundreds of videos a week, so compute is not the limit; review time is. Real footage in VP9 or AV1 will lengthen the decode part by up to 1.75 times; with margins of 15 times or more this does not change the conclusion.

### Costs: measured against estimated

| Item | Figure | Kind |
|---|---|---|
| Rented machine 1 (38 min) | US$0.569 | Billed |
| Rented machine 2 (27 min) | US$0.392 | Billed (1,567 of about 1,605 seconds posted at about 22:10) |
| Phase 0 spend in total | US$0.96 | Billed |
| Rented compute per video | about US$0.15 without start-up, about US$0.23 with | Measured speeds times list price |
| Rented compute per month, 52 videos | about US$8 to US$12 | Same |
| Storage | about US$0.015 per GB a month on Cloudflare R2; roughly 2 to 4 GB kept per video | List price, not measured |
| Moving footage from the PC to a machine | Not measured | Unknown |
| Voice | US$0 on an open local voice if one passes test D; the blueprint's estimate with ElevenLabs is about US$2 a video | Estimate |
| Writing and judging models | The largest cost. Blueprint v2 estimates US$3.50 to US$5.70 a video in total, about US$220 to US$520 a month at 52 videos | Estimate, unmetered |

The complete operating cost is therefore still an estimate of a few hundred US dollars a month at full pace. The US$8 to US$12 is the rented-compute part only. The earlier statement that US$1.32 was spent on rented sessions was wrong: the account balance fell by that much, but US$0.73 of serverless card use by another workflow ran on the account during the same two hours (and US$1.37 that morning). Nothing in Phase 0 created it.

### What the measurements mean for the architecture

Confirmed: durable workflows on Postgres; interchangeable workers from one image; cached segment renders with join-by-copy (a changed segment costs about 4 s); object storage as the way files move; rented workers as first choice.

Must change or be added, none of it structural:

1. Card video encoding is an optional capability a worker reports. The default encoder is the processor.
2. Rendering and non-model indexing run on processor-only machines. A card is rented only for model steps.
3. One render job per machine at a time: two at once took 22% longer than one after the other.
4. The worker image pins its own tool versions. Third-party "latest" images broke twice in one day (encoder interface, audio library).
5. Black frames, logos and credits are detected by measurement, not asked of the description model.
6. Speech-to-text needs a hallucination filter and a tuned speech detector before its output feeds scripts.
7. OpenVoice is not the default voice candidate unless a consenting male reference voice is supplied.
8. Every rented machine is created with an automatic stop and never receives an account permission.

Unchanged: everything else in blueprint v2.

### Phase 1 requirements gathered in Phase 0

1. The three Test A safeguards above, each with a test.
2. Workflow kit re-run against the managed Postgres service.
3. Section 3 of the security checklist.
4. Retention job: other channels' statistics expire within 30 days; no stored scores; written observations hold no API figures; current figures fetched on demand.
5. Budget ledger with a hard monthly cap, set by Hamdan before any recurring spend.
6. Object storage set up early, because rented-first makes it the only route for files.
7. Worker start-up probe that reports encoder, card memory and tool versions.

### Proposal for a third rented session (not approved, nothing spent)

Needed before Phase 3, not before Phase 1.

| Field | Entry |
|---|---|
| Machine | One RunPod RTX 4090, secure tier, US$0.89 an hour |
| Duration and cap | Up to 2 hours, hard cap US$3, expected about US$1.20. Automatic stop set at creation |
| What it needs from Hamdan | Approval, and one double-click during the session to send files from the PC: 120 still frames (3 MB), the narration lines, and optionally the six EP02 source files (1.5 GB). That puts show footage on a rented machine for the length of the session; it is deleted with the machine |
| What it measures | Description accuracy against the 120 labels, full and 8-bit model. Word error rate on the 2,428-word narration set, including names. Speech-detector settings on dialogue under music. The full index and render on real VP9 and AV1 footage. Upload speed from the home connection. Start-up time end to end |
| Result expected | A pass or fail for test E against stated thresholds, and the confirmation test F still lacks |

Acceptance thresholds proposed for test E: narration word error rate 5% or lower; dialogue 15% or lower against a verbatim reference; no more than one invented word a minute on audio with no speech; 95% of names right after a per-channel glossary; description setting and action judged right on 85% of frames; invented detail on 5% of frames or fewer; flags from measurement 95% or better. Missing material: a verbatim transcript of about 10 minutes of show dialogue, and of the five show clips used in EP02 (34 s).

### Risks that could materially affect the project

1. Footage. The working pipeline depends on clips fetched against YouTube's terms. Rented-first means those clips will also sit in storage and on rented machines. Unresolved, owned by Hamdan.
2. The upload lock is still unknown until test G runs.
3. One Google sign-in owns four channels, from a PC that has had no security updates since November 2025.
4. The main cost, the writing and judging models, is still an estimate.
5. Model quality: neither speech-to-text nor description is yet good enough to trust unattended.
6. Third-party images and model libraries change under us; two broke in one day.
7. Other workflows spend on the same RunPod account, so the balance alone cannot show what CreatorOS spent.

### What only Hamdan can do

1. Listen to the blind voice pack and send scores (10 minutes).
2. Create the Google Cloud project (10 minutes), then say go for the private upload.
3. The five account actions and the Windows 10 decision in the security checklist (30 minutes).
4. Set a monthly budget.
5. Approve or decline the third rented session.
6. Confirm a random 30 of the 120 frame labels when asked.
7. Approve the start of Phase 1.

### Phase 1 readiness: CONDITIONAL GO

Phase 1 is the foundation: control plane, database, sign-in, policy engine, workflow engine and gateway shells. Nothing blocked or failed in Phase 0 changes that work. Conditions: test G and the security actions are done before any channel permission is stored; a monthly budget is set before recurring spend; tests D and E are settled before the voice and indexing steps are built in Phase 3. Phase 1 has not started and will not start without Hamdan's approval.

## Third rented session, 17 Dec 2026: it ran, and its results were lost

Written 18 Dec 2026, 13:30 Sydney, from the bill, the sender log on the PC and the files left in the workspace. The part of the chat in which the session was run is missing from the saved record, so nothing below comes from memory of it.

| Item | Fact | Source |
|---|---|---|
| Machine | RunPod `vw9v3bxsnyre7u`, name `creatoros-p0-session3`, RTX 4090, secure tier, EU-RO-1, US$0.89 an hour, 80 GB disk | RunPod record |
| Ran | Created 17 Dec 22:32:34 Sydney. Ran until its own 2-hour limit, about 00:33 on 18 Dec. 7,226 seconds billed | RunPod bill, hourly |
| Cost | US$1.81, inside the approved US$3 cap. No charge after 00:33 | RunPod bill |
| Files sent from the PC | All eight arrived (each answered 200): 120 frames, the narration lines, six EP02 source clips. 1.64 GB in 36 minutes 56 seconds, 22:36:22 to 23:13:18 | `send_log.txt` in the phase 0 folder |
| Test results | None kept. Nothing was copied to the workspace or the PC, and the machine's disk is cleared when it stops | Workspace and PC folders checked; RunPod storage documentation |
| What the machine actually computed | Unknown | No record |
| Machine now | Found stopped on 18 Dec at 13:18. Deleted at 13:24. No machines exist | RunPod record |

What went wrong: the assistant's working session ended partway through the run. No step had copied results off the machine, the machine was set to stop only at the 2-hour approval limit, and nothing came back to delete it. The scheduled check queued for 23:18 was delivered 14 hours late, so a scheduled check inside the same chat is not a safeguard. US$1.81 bought one measurement.

The one measurement: the home connection uploads at 0.72 to 0.82 MB a second (about 6 megabits a second). The six source clips for one video (1.54 GB) took 34 minutes 50 seconds. That is about 23 minutes per GB.

What that changes:

1. Sending footage from the PC to a rented machine for each job wastes rented time: 37 minutes of last night's bill, about US$0.55, was the machine waiting for the upload.
2. Footage must go from the PC to object storage once, in the background, before any machine is rented. Machines then fetch it from storage at data-centre speed. This makes object storage a prerequisite for rented-first production, not a convenience.
3. Capacity model addition: at 12 videos a week and about 1.5 GB of source each, the PC uploads about 18 GB a week, about 7 hours of upload time. It can run in the background but it is not free time on the home connection.

Rules for any further rented session, added because of this:

1. Automatic stop at the expected length plus 10 minutes, not at the approval ceiling.
2. After every test step, the results are read back through the command tool and committed to the repository before the next step starts.
3. A run journal is committed as the session goes.
4. Small files first; the large clips only if the session needs them.

Proposal for a re-run (not approved, nothing spent): one RunPod RTX 4090 at US$0.89 an hour, or an RTX 3090 at US$0.50 an hour if the 4090 is out of stock; automatic stop after 60 minutes; hard cap US$1. Same tests as the third session was meant to run. It needs the same double-click on `send_to_rented.cmd`.

## Session 3b, 18 Dec 2026: re-run of the third session, results kept

Approved by Hamdan at 14:24 ("yes and i did click it"): one RunPod RTX 4090, US$0.89 an hour, automatic stop after 60 minutes, cap US$1. The RTX 3090 alternative was out of stock. Machine `4eqm5toop9dlja` ran 14:25:51 to about 14:42:30 (about 17 minutes) and was deleted. Small files only (frames and narration); no source clips left the PC. Every result was copied into the repository as it finished, and the full bundle (39 files) reached the PC with a matching checksum. Journal and evidence: `phase0/session3/evidence/`.

### Footage description (Qwen3-VL-8B, 8-bit, on 120 labelled EP02 frames)

| Measure | Result | Bar | Verdict |
|---|---|---|---|
| Speed, 32 at a time | 27,300 to 29,400 frames an hour | 1,200 | Pass |
| Valid output | 120 of 120, all repeats | | Pass |
| Same answer on repeat, 32 at a time | setting 84%, action 75%, flags 100% | 90% | Fail |
| Same answer on repeat, one at a time | 100% on every field, 3,970 frames an hour | 90% and 1,200 an hour | Pass. The variation came from batching, not the model |
| Setting right, judged by the same model | 72% | 85% | Fail |
| Action right, judged by the same model | 47.5% (about 67% on the assistant's own check of 24) | 85% | Fail |
| Invented or wrong detail | judge 20%; own check about 21% | 5% or less | Fail |
| Logo flag | 5 of 5 found, 2 false alarms | 95% agreement | Pass at 98.3%, but false alarms |
| Black-frame flag | 1 of 1 found, 3 false alarms | 95% agreement | Pass at 97.5%, but false alarms. Measure from pixels instead |
| On-screen text | read on 8 of 8 frames that have it, two thirds of the words; text reported on 10 frames that have none | | Weak |

Limits: labels were drafted by the assistant and are not yet confirmed by Hamdan; two use a shot type ("close-up") as the setting. The judge is the model marking its own work and was too harsh on actions on the hand-checked sample. Neither changes the verdict: even on the kindest reading, actions are about 67% right and about one frame in five has an invented detail.

### Speech-to-text

| Test | Best setting | Result | Bar | Verdict |
|---|---|---|---|---|
| EP02 narration, 111 lines, 2,429 words | large-v3 with a glossary of the episode's names | 1.48% word errors, no name errors | 5% or less; names 95% right | Pass |
| Same, faster model | large-v3-turbo with glossary | 1.69% word errors, 1 name error, 36 times real time | | Pass |
| Invented text on a film with no speech (Big Buck Bunny, 10 minutes) | speech detector on (default or loose) | 0 words | 1 word a minute or less | Pass |
| Dialogue under music (Tears of Steel, against its subtitles) | speech detector, very loose | 25.7% word errors, 3 invented words on the no-speech film | 15% or less against a verbatim reference | Not measurable: the subtitles are not verbatim, so these figures overstate the error. Needs a verbatim reference |

Settings with the speech detector off invented 40 to 46 words on the no-speech film ("Thank you for watching", "This is a work of fiction…"), so the detector must stay on.

### What this changes

1. Description: run one request at a time (or in fixed small batches) so answers repeat; at 3,970 frames an hour it is still three times faster than needed.
2. Description accuracy is the blocker. The next step is to try the larger sibling model (Qwen3-VL at about 30 billion parameters) or a hosted model on the same 120 frames, after Hamdan confirms a sample of the labels. That is a Phase 3 prerequisite, not a Phase 1 one.
3. Speech: keep the speech detector on, at the loose setting; pass a glossary of the episode's names, which the system already has because it writes the script.
4. Flags: logos from the model are usable as a hint; black frames from pixel brightness.

Cost: about 17 minutes at US$0.89 an hour, about US$0.25 by rate; the itemised bill was not yet posted at 14:50.

## Approvals log

| Date | Approved by Hamdan | Limits |
|---|---|---|
| 17 Dec 2026 | Install WSL2, Docker Desktop and NVIDIA container support on the PC | Installed by Hamdan from official installers. Per Docker's documentation, Docker Desktop's WSL2 backend with a current NVIDIA driver provides the card access, so no separate NVIDIA package is expected |
| 17 Dec 2026 | Use about 9,000 ElevenLabs characters from the existing plan for test D | Not needed after all: the existing EP02 narration on the PC (16.3 minutes, 48 kHz mono, 111 lines with their text) serves as the ElevenLabs sample. No characters will be spent unless that file proves unusable |
| 17 Dec 2026 | Rent one RunPod RTX 4090 for test C | Up to 3 hours, hard cap US$5. RunPod prepaid balance was US$11.98 on the morning of 17 Dec 2026. Rented once, 17 Dec 19:45 to 20:23 Sydney (38 minutes), then deleted |
| 17 Dec 2026, 20:34 | Rent a second RunPod RTX 4090 to test the speech and footage-description models ("Go") | US$0.89 an hour, up to 3 hours, hard cap US$5. Used 27 minutes, 20:37 to 21:04 Sydney, then deleted |
| 17 Dec 2026, 19:42 | Decision, not a spend: "First go the renting route". Rented machines become the first choice for production work; the home PC is parked as a fallback | Read as: so the PC is not constantly loaded. Confirmation of that reading requested. Production renting still needs a monthly budget, which is undecided |
| 17 Dec 2026, 22:14 | Start Phase 1 ("yes"): foundation build only, no channel connections | No spend comes with this approval. Hosted services (database, host, sign-in, storage) each need a priced proposal and their own approval. Plan and progress: `phase1/PLAN.md` |
| 17 Dec 2026, 22:14 | Rent a third machine ("yes"): one RunPod RTX 4090 | US$0.89 an hour, up to 2 hours, hard cap US$3. Used in full: 17 Dec 22:32 to about 00:33, US$1.81. Results lost; see "Third rented session" above |
| 18 Dec 2026, 13:18 | "Yeah" to an RTX 3090 at US$0.50 an hour if the RTX 4090 is out of stock | Given before Hamdan was told the third session had already run and been lost. Not treated as approval for a re-run; the re-run is put to him again with the facts |
| 18 Dec 2026, 14:24 | Re-run approved ("yes and i did click it"): one RTX 4090 at US$0.89 an hour (or RTX 3090 at US$0.50), automatic stop after 60 minutes, cap US$1 | Used about 17 minutes on an RTX 4090, 14:25 to 14:42; deleted. See "Session 3b" |

No other spend is authorised. The monthly cap is still undecided.

## What could start without your input, and did

- Test A was run in full on 17 Dec 2026.
- Test I was recorded.
- Test H checklist was written. No account setting was touched.
- Test D: the OpenVoice licence was checked at its repository. No audio was generated.
- Test B: a partial hardware inventory was read from the sandboxed shell on the PC. Nothing was installed by Claude.

Everything else waits on the prerequisites in the last section.

---

## A. Workflow engine crash and recovery

| Field | Entry |
|---|---|
| Intended to prove | That the chosen workflow library (DBOS) resumes interrupted work correctly and does not repeat finished work |
| Prerequisites | None from you |
| Procedure | A test harness runs small workflows against a local Postgres, then kills processes, crashes the database, races workers and replays duplicates. A driver script checks every outcome against an expected value |
| Equipment, software | Isolated cloud workspace, 2 CPU cores, 7 GB RAM. dbos 3.8.0, Python 3.13.18, PostgreSQL 16.15, psycopg 3.3.10 |
| Time | About 2.5 minutes per full run |
| Cost | US$0 |
| Risks, safeguards | None to live systems. No account, channel or PC involved |
| Pass criteria | Every scenario below behaves as the blueprint requires, with logs |
| Fail criteria | Lost work, a finished step repeated, a workflow stuck after restart with no way to resume, or state lost after a database restart |
| Evidence | `phase0/test-a-workflow-engine/` in this repository: harness code, `evidence/results.json`, both driver runs, every process log, the side-effect log. Also delivered in chat as `CreatorOS_Phase0_TestA_evidence.zip` on 17 Dec 2026 |
| Status | CONDITIONAL PASS |

### Measured results (run 2, clean state: 66 checks, 0 failed, 138.6 s)

Run 1 had 54 checks and 3 failures. All three were bugs in the test driver (a wrong table column and a query-placeholder error), not library behaviour. They were fixed and the whole suite re-run from a clean database.

| Requirement | Scenario | Measured result |
|---|---|---|
| Process termination | Orchestrating process killed (kill -9) one second into an 8-second step | Status PENDING after the kill. A new process finished it in 9.6 s. Completed step ran once in total; the interrupted step started twice; later step ran once |
| Worker termination | Remote worker killed mid-task; lease 3 s | Second worker took the task after the lease expired and finished it. Workflow completed 13.1 s after the second worker started. Task attempts = 2 |
| Database disconnection | Database crashed for 5 s while a step was running | Process stayed up and finished. No step repeated |
| Database disconnection | Database down at the moment a step finished and had to be saved, back after about 10 s | Process stayed up and finished. No step repeated |
| Duplicate task delivery | 5 tasks each submitted twice; 3 workers racing | 5 rows stored. Each task started once and finished once |
| Duplicate task delivery | Late completion from the dead worker | Rejected: 0 rows changed |
| Retry behaviour | Step fails twice, then succeeds (limit 5) | 3 attempts, SUCCESS |
| Retry behaviour | Step always fails (limit 5) | 5 attempts, status ERROR stored, error type surfaced |
| Idempotency | Same workflow ID started twice in sequence | Second call returned the stored result in 0.01 s. No step re-ran |
| Idempotency | Same workflow ID started by two live processes at once | Steps ran once. Both callers got the result |
| Recovery of interrupted jobs | Orchestrator killed while a remote worker was mid-task | Worker finished. Restarted orchestrator picked up the result without re-queuing. Task attempts = 1 |
| Recovery of interrupted jobs | Process killed 3 s into a 12-second durable wait | Woke 12.0 s after the original start, not 12 s after the restart |
| Recovery of interrupted jobs | Process killed while waiting for an approval message | Still waiting after restart. Finished once the approval was sent. Steps either side ran once each |
| Duplicate side effects | "Zombie" worker that stops reporting but keeps working past its lease | Its completion was rejected, but its work ran to the end: the non-idempotent effect happened twice. The keyed output was written once |
| Persistence | Full database stop and start, then a new process | Status, result and 3 step records all read back |

### Conditions attached to the pass

| # | Finding (measured) | Requirement it creates |
|---|---|---|
| 1 | An interrupted step runs again from its start (2 starts measured) | Every step with an effect outside the database must be idempotent or must check before acting. The YouTube upload step is the critical case: it must look for its own earlier upload before uploading again. Design item for the publishing phase |
| 2 | A second process that shares the first one's executor ID re-ran a step that was still running (2 starts measured). With its own ID it did not (1 start) | Exactly one orchestrating process per executor ID. Workers must never start as orchestrators |
| 3 | A workflow interrupted under one code version stayed PENDING when restarted under a new version; it finished only under the original version | A release procedure: let in-flight workflows finish, or keep the old version running until they do. Re-test in Phase 1 |

### Not tested here

A managed Postgres service; outages longer than 10 s; long media jobs; the real HTTPS task protocol (the harness uses SQL directly); more than three workers.

### Decision

Keep DBOS. No material requirement failed, so no alternative engine was compared. The three conditions become Phase 1 requirements, and the suite is re-run on the real managed database in Phase 1.

---

## B. Home PC worker benchmark

| Field | Entry |
|---|---|
| Intended to prove | Whether the PC can produce three uploads a week per channel, measured, not assumed |
| Prerequisites | A working Docker Desktop install. PC on overnight. A new folder this chat may write to, for example `C:\Users\hamda\CreatorOS\phase0` |
| Procedure | 1. Record hardware: CPU, RAM, card model, card memory, driver, disks. 2. Start one worker container with the card passed through. 3. Run the representative workload three times: index one hour of existing footage, render a 15-minute 1080p timeline in segments, final encode, run the local models. 4. Run two jobs at once. 5. Log card load, card memory, temperature, CPU and RAM every 5 s. 6. Compute hours of card time per finished video and videos per week |
| Equipment, software | The PC. Docker Desktop with its WSL2 backend and a current NVIDIA driver. Benchmark scripts written by Claude into the new folder |
| Time | About 1 hour to install with you present. One overnight window (2 am to 8 am) for the runs |
| Cost | US$0 |
| Risks, safeguards | Install changes the PC: listed and approved first, each item removable. Heat: the run stops if the card passes its rated limit. Disk: outputs capped at 20 GB and deleted after results are copied. HQ stays read-only |
| Pass criteria | Card time per 15-minute video at or under 2.4 hours (12 videos a week inside 42 overnight hours with 30% headroom). Three runs, zero failures. No thermal throttling. Peak card memory below the card's capacity |
| Fail criteria | Fewer than 3 videos a week, any thermal throttling, or a failed run that does not recover |
| Conditional pass | Between 3 and 11 videos a week: the schedule needs burst capacity or a slower pace |
| Evidence to retain | Hardware inventory, raw monitor logs, timing table, output checksums |
| Status | NOT STARTED as a full benchmark. Preflight passed. Decision 17 Dec: the PC is not required as a production worker (see close-out review) |

Measured so far (17 Dec 2026, read-only, from the sandboxed shell on the PC): CPU is an AMD Ryzen 5 5600 6-core. The drive is 931 GB with 170 GB free (82% used). Graphics card, verified by `nvidia-smi` on the PC at 09:37: NVIDIA GeForce RTX 4060 Ti, 8,188 MiB of memory, driver 581.42, 160 W power cap, 50 C at idle. About 1,060 MiB was already in use by desktop programs (wallpaper, lighting, chat and overlay apps), leaving about 7 GB for work. Docker's test container ran on the card (`cuda-sample:nbody`, compute capability 8.9). Raw output: `phase0/test-b-home-worker/evidence/2026-12-17_0937_gpu_check_powershell.txt`. Installed RAM: 15.9 GB (measured by the preflight). Docker is given 8.28 GB of it and 12 processor threads. Windows is version 10, build 19045.6466.

The sandbox cannot reach the card, so the overnight run must be started on the PC itself with one command. Nothing is scheduled without approval.

### Install log

| When | Event |
|---|---|
| 17 Dec 2026, 09:18 | Install approved |
| 17 Dec 2026, 09:31 | Docker Desktop 4.103.0 installed. On first start it reported "There was a problem with WSL": `Wsl/Service/RegisterDistro/CreateVm/HCS/ERROR_NO_SYSTEM_RESOURCES` while importing its `docker-desktop` distribution. Windows could not give the WSL virtual machine the resources it asked for. Cause not yet confirmed. First actions: restart the PC, start Docker before other heavy programs, then `wsl --update` and `wsl --shutdown` if it repeats |
| 17 Dec 2026, 09:39 | Docker Desktop started normally (status bar: 3.90 GB RAM in use, disk limit 1006.85 GB). Which step cleared the error was not reported. Card access from a container is not yet tested |

### Preflight run 1 (17 Dec 2026, 09:54 to 09:56)

Raw output: `phase0/test-b-home-worker/evidence/2026-12-17_0954_preflight_run1.txt`. Tool image: `lscr.io/linuxserver/ffmpeg:latest`. Source: one existing 1080p VP9 file, read-only.

| Test | Result | Measured |
|---|---|---|
| T1 Card encode, synthetic 1080p, 60 s | FAIL | Encoder refused to open: the tool needs encoder interface 13.1, driver 581.42 provides 13.0. The tool reports driver 610.00 or newer is required |
| T2 Processor encode, same input | PASS | 60 s of video in 6.7 s: 8.9 times real time (libx264, veryfast) |
| T3 Real footage, card decode and card encode, 120 s | FAIL | Same encoder error. Card decode not reached |
| T4 Real footage, processor decode and card encode, 120 s | FAIL | Same encoder error |
| T5 Real footage, processor decode and processor encode, 120 s | PASS | 120 s of video in 16.4 s: 7.3 times real time |

Findings:

1. The encoder library is present inside the container; the failure is a version mismatch, not a missing feature. NVIDIA driver 610.88 exists for Windows 10 and this card. Action: Hamdan updates the driver, then the preflight is run again.
2. The worker image must be built against an older encoder interface, so it also runs on machines whose drivers are older than 610. A prebuilt "latest" video tool is not acceptable for the worker. This is a requirement on the image, not a change to the blueprint.
3. Processor-only encoding is fast on this PC. At 7.3 times real time a 15-minute video would decode and encode in about 2 minutes at this fast setting with no effects. Real renders with compositing will be slower; the overnight run measures that.
4. Installed RAM is 15.9 GB and Docker receives about half. That limits local models and probably explains the first Docker start-up error. Memory pressure is now a tracked risk for tests B, D and E.
5. Windows 10 build 19045.6466 is the 11 November 2025 update. Support for Windows 10 ended on 14 October 2025, so this PC appears to have had no security updates for about 13 months. Added to test H as item 14.

### Preflight run 2 (17 Dec 2026, 19:21)

Raw output: `phase0/test-b-home-worker/evidence/2026-12-17_1921_preflight_run2.txt`. NVIDIA driver is now 621.47 (was 581.42). Same script and image as run 1.

| Test | Result | Measured |
|---|---|---|
| T1, T3, T4 Card tests | FAIL | The container did not start (exit 127). Docker reported it could not find `NvFBC.dll` in the driver folder `nv_dispi.inf_amd64_901d8cfde13e2b8b` under `/usr/lib/wsl/drivers`. The encoder was never reached, so the driver update is neither confirmed nor ruled out as the fix for run 1 |
| T2 Processor encode, synthetic | PASS | 60 s of video in 7.7 s: 7.7 times real time (run 1: 8.9) |
| T5 Real footage, processor only | PASS | 120 s of video in 21.7 s: 5.5 times real time (run 1: 7.3) |

Findings:

1. Cause of the start failure is not established. Two candidates: (a) Docker's Linux side was not restarted after the driver update and still points at the old driver's folder; (b) the new driver no longer ships a file this Docker version expects. The run did not record when Windows last restarted, so the evidence cannot separate them.
2. Smallest correction: restart the PC, then run preflight version 2. Version 2 records the last restart time, lists the driver folders Docker can see, checks whether any card container starts, and tries the encode under three container settings. It downloads nothing new and reads the same one source file.
3. Processor speeds were 13% and 24% lower than in run 1 with the same inputs. Card memory in use by desktop programs was 1,963 MiB against about 1,060 MiB in the morning, so the PC was busier. Daytime numbers on this PC are not repeatable to better than about a quarter; benchmark figures for tests B and F must come from the idle overnight window.
4. From version 2, each preflight run writes its own timestamped results file, so earlier runs are no longer overwritten.

### Preflight run 3 (17 Dec 2026, 19:27, preflight version 2)

Raw output: `phase0/test-b-home-worker/evidence/2026-12-17_1927_preflight_run3.txt`. Windows had been restarted at 19:25:53. Driver 621.47, WSL 3.0.5.0, Docker engine 29.10.2, same video tool image as runs 1 and 2.

| Test | Result | Measured |
|---|---|---|
| G1 Card visible in a container | PASS | `nvidia-smi` ran inside the container and reported the RTX 4060 Ti |
| T1a, T1b, T1c Card encode, synthetic 1080p, 60 s, three container settings | PASS | 6.7 s, 6.4 s, 6.4 s: 9.0, 9.3 and 9.4 times real time. All three settings work |
| T2 Processor encode, same input | PASS | 8.2 s: 7.3 times real time |
| T3 Real footage, card decode and card encode, 120 s | PASS | 10.1 s: 11.9 times real time. Processor time used: 4.0 s |
| T4 Real footage, processor decode and card encode, 120 s | PASS | 10.2 s: 11.8 times real time. Processor time used: 18.1 s |
| T5 Real footage, processor only, 120 s | PASS | 20.5 s: 5.9 times real time |

Findings:

1. Run 2's start failure was cause (a): Docker's Linux side had not been restarted after the driver update. After the restart Docker sees three NVIDIA display driver folders; the one run 2 pointed at (`...901d8cfde13e2b8b`) holds 1 file, and the live one (`...da51e5796702c926`) holds 171 including `NvFBC.dll`. Rule for the worker runbook: restart the PC after every NVIDIA driver update before running card containers.
2. Run 1's encoder version failure is fixed by driver 621.47. The requirement stands that the worker image be built against an older encoder interface.
3. Card encoding is about twice as fast as the processor on real footage (11.9 against 5.9 times real time) and leaves the processor nearly free. Card decode cuts processor time from 18.1 s to 4.0 s for the same clip but does not make the job faster, because the encoder is the limit at about 285 frames a second.
4. Preflight is complete. These are 60 to 120 second spot checks on a PC in use, not benchmark figures.

### Benchmark kit (written 17 Dec 2026, 19:50)

Files in `phase0/test-b-home-worker/` and copied to `C:\Users\hamda\CreatorOS\phase0`: `overnight.cmd` (waits until 2:00 am, then runs), `dryrun.cmd` (two-minute rehearsal, starts at once), `stop_benchmark.cmd`, `kit/run.sh`, `kit/seg.sh`. Test code, not product code.

What a run does, inside one container from the image already on the PC, with nothing downloaded:

| Stage | What is measured |
|---|---|
| ingest | Copy the six EP02 source files (1.5 GB, 1.95 hours, VP9, AV1 and H.264) into the container, and checksum them |
| index | One hour of footage: shot detection, one thumbnail per shot, a 540p proxy, 16 kHz audio. Three repeats with processor decode and card proxy encode, one with card decode, one processor-only. Index size recorded |
| audio_master | Narration loudness-normalised and encoded once |
| segments | A 15-minute 1080p timeline as 90 segments of 10 s, each with a moving crop, colour change, lower bar and an overlay graphic, three segments at a time. Three repeats on the card and three on the processor |
| final_copy, final_reenc | Join by copying, and join with a full re-encode. Duration, checksum and (first repeat) a full decode check |
| single, two_jobs | One segment at a time; two timelines at once |
| change_one | Re-render one changed segment and re-join, three times |
| resume | Kill a render at 40%, resume, and prove finished segments were skipped and unchanged |

Logged every 5 s: card load, card memory, card temperature, card power, load average, free memory. The run stops itself if the card reaches 86 C or the work area has under 8 GB free. Work files stay inside the container and go when it exits; Docker's own disk file on Windows can stay up to about 10 GB larger afterwards. HQ is mounted read-only.

Limits of this run, stated before it happens:

1. No AI models run. Transcription, footage description and voice are tests D and E. So test B's pass criterion (card time per finished video) and test F's indexing criterion cannot be decided by this run alone; it supplies the render and non-model index figures.
2. The timeline is synthetic: real sources and real filters, but placement is generated, not an edit. It represents the clip commentary pipeline only. Coded scenes and generated video are not measured.
3. No text is drawn, because the image may hold no fonts. The overlay graphic stands in for a pre-rendered caption.
4. The card paths of the script were not testable off the PC. The script was tested end to end on the processor path with small synthetic sources (all 8 checks passed, including kill and resume). The dry run on the PC is the first test of the card paths and of the Windows starter.
5. The nightly video pipeline task starts at 02:17 and uses this PC for file transfer and voice calls. If it has work queued it can disturb the figures. Three repeats within 15% of each other is the check.

## C. Rented GPU worker

| Field | Entry |
|---|---|
| Intended to prove | That the same worker container runs unchanged on a rented card, and what it really costs |
| Prerequisites | Test B's container. Approval of provider, machine, duration and cost (given 17 Dec 2026) |
| Procedure | Start one RunPod machine, run the same workload as test B, copy results back, stop and delete the machine. Compare timings, outputs and cost with the PC |
| Equipment, accounts | RunPod account (already connected). RTX 4090, 24 GB |
| Time | Under 3 hours including setup |
| Cost | RTX 4090 was US$0.89 an hour on the secure tier and US$0.34 on the community tier on 17 Dec 2026 (live price list). Approved: secure tier, 3-hour limit, expected US$2.67, hard cap US$5. The secure tier is used because footage would sit on the machine |
| Risks, safeguards | Runaway cost: auto-stop at the time limit and a hard cap. Footage leaving the PC: use the smallest sample that is representative, deleted with the machine |
| Pass criteria | Container starts with no code change. Outputs pass the same checks as on the PC. Actual cost and cost per finished video recorded |
| Fail criteria | The container needs changes to run, or outputs differ |
| Evidence to retain | Start and stop times, invoice line, timing table, output checksums |
| Status | CONDITIONAL PASS (see close-out review for what is untested) |

### Run of 17 Dec 2026 (19:45 to 20:23 Sydney)

Evidence: `phase0/test-c-rented-gpu/evidence/` (run record, timings, checks). One RunPod RTX 4090 machine, secure tier, 16 processor threads, same image as the home PC, the same benchmark kit with identical checksums, open-licence footage. The machine is deleted.

| Measure | Result | Repeats |
|---|---|---|
| Index (shots, thumbnails, 540p proxy, audio; no models) | 88.6 to 88.9 s for 2,218 s of footage: 25 times real time, about 2.4 minutes per hour of footage, about 414 MB of index per hour | 3, within 0.3% |
| Narration loudness and encode | 34 to 35 s for 15 minutes | 3 |
| Render 15 minutes as 90 segments | 116.2 to 116.8 s: 7.7 times real time | 3, within 0.5% |
| Join by copying | 2.3 to 2.8 s | 3 |
| Join with a full re-encode | 187.8 to 188.6 s | 3 |
| One segment at a time | 118.3 s (no slower than three at a time) | 1 |
| Two videos at once | 285.1 s for both, against 232.8 s one after the other | 1 |
| Change one 10 s segment, then re-join | 1.3 to 1.5 s, then 2.5 to 2.8 s | 3 |
| Kill at 36 of 90 segments, resume | 72 s; 36 skipped, 54 rendered, finished files unchanged | 1 |
| Output checks | 12 of 12 passed: durations, full decode of four finals with zero errors, identical checksums across the three repeats | |
| Card | 0% load in every stage, 35 C at most | |

A finished 15-minute video on this machine, without AI models: about 2.6 minutes to render and join, plus about 2.4 minutes of indexing per hour of source footage. With two hours of source that is about 7.4 minutes, or US$0.11 at US$0.89 an hour. At 52 videos a month: about 6.4 machine hours, about US$5.70. These are measured times multiplied by a list price, for rendering and non-model indexing only.

Findings:

1. The stock image's card encoder does not work on the rented machine: its driver (595.112.13) is older than the image's video tool needs. This confirms the requirement from preflight run 1 on real rented hardware.
2. A build that matches the driver also failed to open the encoder, for H.264, HEVC and AV1. The host has three cards and the pod has one; this matches a reported NVIDIA fault in containers on multi-card hosts. So card encoding cannot be relied on with rented machines at all.
3. The kit detected the failure and ran on the processor without any change. Outputs passed every check.
4. The card did nothing. Rendering here is limited by the 16 processor threads. A processor-only machine would do this work; the card matters only for the AI models.
5. Two videos at once took 22% longer than one after the other. One render job per machine.
6. Getting the kit onto the machine through the command tool was slow and awkward. Production needs the blueprint's object storage for moving files.

Against the pass criteria: the container started and the kit ran with no code change (met). Outputs pass the same checks (met on this machine; there is no home PC run to compare with, and the home run is parked). Actual cost recorded (rate and uptime recorded; billing record pending). Not a pass yet, because the test's purpose has widened with the rented-first decision: the AI models and real footage transfer must be measured on a rented card before the capacity and cost question is answered.

Limits: one machine, one data centre, one evening. Sources were H.264, which decodes more easily than the VP9 and AV1 files the channels use. The timeline is synthetic. Sample frames were checked for brightness only, not viewed. Four small defects in the kit's reporting are listed in the run record.

## D. Blind voice comparison

| Field | Entry |
|---|---|
| Intended to prove | Whether OpenVoice is good enough to replace ElevenLabs |
| Options | 1. The current ElevenLabs voice. 2. OpenVoice V2 running locally. 3. A second open local model small enough for an 8 GB card (the larger candidate named in the blueprint needs about 8 GB by itself and is ruled out). Fish Audio's API is the blueprint's other alternative; it would cost about US$0.14 and is used only if you approve that |
| Prerequisites | A voice sample you have the right to use. A working Docker install, to run the local models. The ElevenLabs sample is the first ten minutes of the existing EP02 narration on the PC, so no new characters are spent |
| Procedure | One narration of about ten minutes: the opening lines of the Character Trial EP02 script, including names. The ElevenLabs version already exists; the two local options generate the same lines. Files labelled X, Y, Z by a random mapping kept sealed. You score each 1 to 5 on naturalness, pronunciation, pacing, emotional delivery, consistency and audio quality. Measured separately: word errors by transcribing each file back, generation speed, loudness, cost per video and licence |
| Time | Setup 1 to 2 hours. Your listening: 30 minutes |
| Cost | US$0 new spend |
| Risks, safeguards | Voice rights: only a voice you own or hold written permission for. ElevenLabs is not cancelled and the production voice is not changed until you approve |
| Pass criteria (OpenVoice) | Mean listening score 4.0 or higher and no more than 0.5 below ElevenLabs. Word errors 2% or lower. Generates at least as fast as real time on the PC |
| Conditional pass | Mean 3.5 to 3.9 |
| Fail criteria | Mean below 3.5, or word errors above 5% |
| Evidence to retain | The three audio files, the sealed mapping, your score sheet, the measurements |
| Status | BLOCKED on Hamdan's listening scores |

Licence check done 17 Dec 2026: the OpenVoice repository's LICENSE file is the MIT licence, and its README states V1 and V2 are MIT licensed and free for commercial use. MeloTTS, which OpenVoice V2 uses for its base speech, carries the same permission text in its LICENSE file.

Voice sample requirements: your own voice or one you hold written permission for; no celebrities, characters, show voices or another provider's stock voices. At least 30 seconds, ideally 1 to 2 minutes, of continuous speech in one take. WAV or FLAC, mono, 44.1 or 48 kHz. Quiet room, no music, no echo, no noise-removal filter.

### Blind pack built 17 Dec 2026 (close-out)

Files: `phase0/test-d-voice/` in the repository (scripts, sheet, sealed key) and `phase0\voice_test` on the PC (18 clips, sheet, instructions, script).

| Item | Entry |
|---|---|
| Material | 22 narration lines from Character Trial EP02, 492 words, about 3.3 minutes per voice, cut into six clips. Three voices, so about 10 minutes of listening |
| Voices | X, Y and Z are the current ElevenLabs voice and two male voices of Kokoro-82M, in a random order held in the sealed key. Play order of the three is shuffled per clip |
| Made equal | Same lines, loudness matched to between -17.1 and -17.6 LUFS, same file format, provider names removed |
| Scoring | 1 to 5 on naturalness, pronunciation, pacing, emotional delivery, consistency and audio quality, per voice, plus a would-you-publish yes or no |
| Measured, not judged | Pitch: ElevenLabs 99 Hz; the two Kokoro voices 116 and 146 Hz. Pace over the 22 lines: 150, 163 and 177 words a minute. Kokoro generated at about 0.55 times real time on 2 processor threads in the sandbox (slower than real time there; not measured on the PC or a rented machine) |

Deviation from the test as defined, and why: OpenVoice V2 is not in the blind set. It has two parts: a base voice (MeloTTS) and a converter that reshapes that voice towards a reference recording. The five English base voices are female by the model's own description, and measured 172 to 290 Hz. Without a recording of a consenting man there is nothing to convert towards, so a fair male-narrator sample cannot be made. A labelled, non-blind base-voice sample is in `extra` for reference only. The converter itself was not run.

Limits Hamdan should know before scoring:

1. He has heard the ElevenLabs voice on every video, so he will probably recognise it. The test is blind to names, not to his ear. A second listener who does not know the channel would give a cleaner result.
2. The two Kokoro voices were chosen by measured pitch, because the assistant cannot listen. Better-sounding voices may exist in the same model.
3. Licences read at source on 17 Dec: OpenVoice and MeloTTS, MIT; Kokoro's code, Apache 2.0; sherpa-onnx, Apache 2.0. The licence page for Kokoro's model weights could not be opened from the sandbox tonight and must be re-read before any production use.
4. Word error rate and generation speed on real hardware are not yet measured for either local voice.

Needed from Hamdan: the filled listening sheet. Optional: a 1 to 2 minute recording of a man who consents in writing, if OpenVoice is still to be tested. No change to the production voice and no ElevenLabs cancellation follows from this pack by itself.

## E. Local description model

| Field | Entry |
|---|---|
| Intended to prove | Whether a model on the PC describes footage well enough, so descriptions need no paid service |
| Prerequisites | A working Docker install. Card memory known, which decides the candidate model |
| Procedure | Build a labelled set of 200 shots from footage already on the PC, spread across dialogue, action, establishing shots, title cards and dark scenes. Labels: setting, action, on-screen text, and flags for logo, black frame and credits. Labels are drafted from frames; you confirm a random 30. The model describes each shot three times |
| Time | Labelling 2 hours. Run under 1 hour |
| Cost | US$0 |
| Risks, safeguards | Footage stays on the PC. Labels and method are stored so the test can be repeated |
| Pass criteria | Field accuracy 85% or higher. Flags 95% or higher. Same answer across three runs 90% or higher. At least 1,200 shots an hour. Fits in card memory beside nothing else |
| Fail criteria | Flags below 90%, or accuracy below 75%. Fallback is the hosted small model |
| Evidence to retain | The labelled set, model name and version, per-shot outputs, the failure list |
| Status | FAIL at current settings |

### Rented-card run of 17 Dec 2026 (20:37 to 21:04 Sydney)

Evidence and scripts: `phase0/test-e-description-model/`. One RunPod RTX 4090, open-licence films, 358 shot frames, 37 minutes of audio. The machine is deleted. With the rented-first decision the 8 GB limit no longer applies, so a larger model was tested: Qwen3-VL-8B-Instruct (Apache 2.0 licence), with faster-whisper large-v3 and large-v3-turbo for speech.

| Criterion | Result | Verdict |
|---|---|---|
| At least 1,200 shots an hour | 26,600 to 27,200 | Met, about 22 times over |
| Fits in card memory | Full precision peaks at 19.7 GB and would not start at two lower memory settings; the 8-bit version peaks at 12.9 GB at the same speed | Met on a 24 GB card. The 8-bit version is the practical one |
| Same answer across three runs, 90% or higher | Flags 100%, on-screen text 99%, setting 84%, action 67% (exact wording) | Not met for the two free-text fields. Whether the meaning changes was not assessed |
| Flags 95% or higher | Black frames: 9 of 10 truly dark frames found, 4 false alarms including one nearly white frame. Credits: 0 of 358 flagged in three films that have credits. Logo: 0 flagged | Not demonstrated. Black frames should be measured from brightness, not asked of the model |
| Field accuracy 85% or higher | No labelled set exists | Not measured |
| Valid structured output | 358 of 358 on every run, no request errors | Met |

Speech-to-text: 250 to 480 times real time, 4.8 GB (large-v3) or 2.7 GB (turbo). Against the official subtitles of one film the word error rate was 0.37 to 0.38 with speech detection on, and it dropped real lines spoken under music. With detection off and no carry-over it was 0.31, but it invented text over music: 56 words on a film with no speech. Neither setting is acceptable as it stands. Subtitles are not verbatim, so these rates overstate the error.

Both models on one card: 17.7 GB with the 8-bit description model and large-v3.

Cost of the model stages, from measured speeds at US$0.89 an hour: about 78 s of description and 10 s of speech per hour of footage, so about 3 minutes and under US$0.05 for a video drawing on two hours of source. Added to the render figures in test C: about 10 minutes and US$0.15 a video, about US$8 a month at 52 videos. Not included: machine start-up and model download each session (about 3 to 5 minutes here), the voice model, moving footage, storage.

Not a pass. Outstanding: build the 200-shot labelled set from channel-like footage and score accuracy; decide how to treat free-text repeatability; replace model flags with measurements where a measurement exists; find a speech setting that passes on dialogue under music.

### Labelled sets built 17 Dec 2026 (close-out)

Files: `phase0/test-e-description-model/eval/` and `phase0\e_eval` on the PC.

| Set | Contents | State |
|---|---|---|
| Footage description | 120 frames taken at even spacing from the six EP02 source files, each labelled for setting, action, on-screen text, logo, black frame and credits. Labels were drafted by the assistant from contact sheets; none is confirmed by Hamdan yet | Ready. Deviation: 120 frames, not the 200 shots first planned, and frames, not detected shots. Enough to score; widen later if results are close to a threshold |
| Speech, narration | 111 EP02 narration lines with their exact script text, 2,428 words | Ready. Clean studio speech only |
| Speech, dialogue | None | Missing. Needs a verbatim transcript of about 10 minutes of show dialogue, including speech under music |
| Scorer | `score.py`: word error rate with a list of missed capitalised words (names), and per-field agreement for flags plus a judging sheet for free text | Self-tested on made-up input only. No model output has been scored with it |

Correction to the rented-card table above: the black-frame line ("9 of 10 truly dark frames found") used mean brightness under 20 as the truth. On EP02 footage 7 of 120 frames are under 20 and only one is a black frame, so that cut-off is too loose and the 9-of-10 figure should not be relied on. The four false alarms stand.

Error categories seen so far: lines dropped under music; invented text on audio with no speech; free-text wording that changes between identical runs; flags the model does not raise (credits, logo) or raises wrongly (black frame).

Smallest corrections, in order: 1. take black frames, logos and credits from pixel measurements and text detection, not from the model; 2. judge free-text fields by meaning against the labels and fix the model's sampling settings so runs repeat; 3. tune the speech detector and add a filter that drops text where no speech is detected; 4. score both models on the sets above; 5. only if they still fail, compare one alternative of each kind.

## F. Real-footage indexing and rendering

| Field | Entry |
|---|---|
| Intended to prove | Real ingest, index, render and encode times and storage, on footage like the channels use |
| Prerequisites | A working Docker install. Runs inside the same overnight window as test B |
| Procedure | Use existing Character Trial source files (read-only). Measure: ingest time, index time per hour of footage, index size, segment render time, final encode time, card and CPU load. Kill one render on purpose and time the resume |
| Time | Inside test B's window |
| Cost | US$0 |
| Risks, safeguards | No new footage is fetched for Phase 0. Sources are not modified |
| Pass criteria | Indexing takes no longer than the footage runs. A 15-minute video renders and encodes in 45 minutes or less. Re-rendering one changed 10-second segment takes 60 seconds or less. A killed render resumes without redoing finished segments. Three runs within 15% of each other |
| Fail criteria | Indexing slower than twice real time, or a full render over 2 hours |
| Evidence to retain | Timing table, monitor logs, checksums, storage sizes |
| Status | CONDITIONAL PASS |

### Results (close-out, 17 Dec 2026)

| Criterion | Open-licence films on the rented machine (test C evidence) | Verdict |
|---|---|---|
| Indexing no longer than the footage runs | About 25 times faster than real time, three runs | Met |
| A 15-minute video renders and encodes in 45 minutes or less | About 2 minutes for segments and join; a further 3.1 minutes if the whole file is encoded again | Met |
| One changed segment in 60 seconds or less | 1.3 to 1.5 s to render, 2.5 to 2.8 s to rejoin | Met |
| A killed render resumes without redoing finished work | Killed at 36 of 90 segments; finished the rest in 72 s | Met |
| Three runs within 15% | Index 88.6 to 88.9 s; segments 116.2 to 116.8 s | Met |

Representative footage, measured in the PC's 4-thread Linux sandbox on the real EP02 source files (already on the PC, read-only, nothing fetched): decoding 60 seconds of 1080p took 2.0 to 2.1 s for H.264, 2.3 to 2.5 s for VP9 and 3.6 s for AV1; shot detection with frame extraction took 2.2 to 3.7 s per 60 seconds; 120 spaced frames were extracted in 21 s.

What this does and does not show: the pass criteria are met on open-licence footage only. On channel footage only decoding and frame extraction were measured, on a small sandbox. That the full pipeline keeps its margin on channel footage is an inference (worst codec penalty 1.75 times against margins of 15 times or more), not a measurement. Outstanding: one full index and render of EP02 footage on a rented machine, which needs a way to send the files and an approved session. Not measured anywhere: ingest from the clip folder, and storage growth over many videos.

## G. One private YouTube API upload

| Field | Entry |
|---|---|
| Intended to prove | What a new Google Cloud project is actually allowed to do, including whether its uploads are locked private |
| Prerequisites | A Google Cloud project. Character Trial connected once, by you |
| Procedure | A ten-second colour-bars clip titled "CreatorOS API test, private" is uploaded with privacy set to private. Before uploading, the script reads which channel the sign-in belongs to and stops if it is not Character Trial. The API response is saved. You then look at the video in YouTube Studio and note whether it shows as private or private and locked |
| Time | About 40 minutes of your time |
| Cost | US$0. If Google asks for a billing account, stop |
| Risks, safeguards | Wrong channel: checked before upload. Token misuse: the token stays on your PC, the app stays in Google's testing mode so the token expires within 7 days, and you revoke it after the test. The test never changes the video to public, and touches no existing video |
| Pass criteria | Upload accepted and a video ID returned. Privacy reads back as private. The video appears in Studio on the right channel. The lock state is observed and recorded |
| Fail criteria | Upload refused, or the video lands on another channel |
| Evidence to retain | API responses with tokens removed, the video ID, your Studio observation |
| Status | BLOCKED on the Google Cloud project, then Hamdan's go |

Either lock result is a valid outcome. Unlocked means API publishing is viable in the publishing phase. Locked means manual publishing stays the path until Google audits the project.

Google Cloud setup (menu names may differ slightly): create a project named "CreatorOS" while signed in as the account that owns the channels; enable "YouTube Data API v3" only; on the OAuth consent screen choose External, leave it in Testing and add yourself as the only test user; add two permissions only, upload videos and view your YouTube account; create an OAuth client of type "Desktop app" and save its file in the phase 0 folder on the PC. The file is never pasted in chat and never committed here.

Prepared 17 Dec 2026 (close-out), nothing run: `phase0/test-g-youtube-upload/README.md` (his eight set-up steps, what happens after go, limits, failure handling, evidence, pass and fail), `kit-g/upload_test.py` and `run_upload_test.cmd`, both also in the phase 0 folder on the PC. The script asks for two permissions only (upload, read-only), shows the channel name and stops unless it matches, asks for a typed YES, uploads one private 10-second colour-bars clip with subscriber notification off, reads the status back, then revokes its own permission and saves no token. The downloaded client file goes in `C:\Users\hamda\CreatorOS-secrets`, outside the repository and never in chat. One upload uses 1 of the 100 daily upload calls. It installs nothing: it runs in a throwaway container.

## H. Google account security hardening

Checklist prepared. Nothing has been changed. Account items are yours to do; system items are design controls that later phases must prove.

| # | Item | Who | Evidence | Status |
|---|---|---|---|---|
| 1 | Passkey or hardware security key as the second sign-in step on the owning Google account | You | Listed on the account's security page | Not started |
| 2 | A second owner on every channel, on a separate Google account you control | You | Shown in each channel's permissions | Not started |
| 3 | Recovery phone and email current; backup codes printed and stored offline, not in any file or chat | You | Your confirmation | Not started |
| 4 | A browser profile used only for YouTube Studio; no extensions; nothing else signed in | You | Your confirmation | Not started |
| 5 | Review of third-party access on the Google account; remove anything unused | You | Your confirmation | Not started |
| 6 | Separate read-only and publish grants per channel | System | Phase 2 exit test | Designed |
| 7 | Least-privilege scopes; Phase 0 uses upload and read-only only | System | Test G consent screen | Designed |
| 8 | Envelope encryption of stored tokens, separate keys for publish and read | System | Phase 2 exit test | Designed |
| 9 | Worker isolation: container, low-privilege user, no database access | System | Phase 1 exit test | Designed |
| 10 | Claude link limited to read and propose | System | Phase 1 exit test | Designed |
| 11 | Hash-chained audit log | System | Phase 1 exit test | Designed |
| 12 | Explicit approval for every publish; consent recorded per batch | System | Publishing phase exit test | Designed |
| 13 | Revocation and recovery procedure written and rehearsed once | Both | Phase 2 exit test | Designed |
| 14 | The PC that signs in to the owning Google account runs a supported, patched operating system. Found 17 Dec 2026: Windows 10, last updated November 2025 | You | Windows version and update date | Open. Decision needed: move to Windows 11 or accept the risk |

Pass criteria for Phase 0: items 1 to 5 confirmed by you, item 14 decided, and items 6 to 13 each tied to a named test. Status: BLOCKED on items 1 to 5 and 14, which are Hamdan's. The same list in three groups (his actions, what is prepared, Phase 1 requirements) is in `phase0/test-h-security/CHECKLIST.md`.

## I. YouTube analytics amendment

Decision (Hamdan, 17 Dec 2026): no application at this stage.

| Consequence | Enforcement |
|---|---|
| Other channels' API statistics: current numbers on demand, rolling 30-day history at most | Every row of API data carries an authorised flag and an expiry. A daily job deletes expired rows |
| No stored scores derived from other channels' API data | No such column exists in the schema. Computed figures for our own channels are labelled as ours |
| Our own written notes on titles, thumbnails and formats may be kept | Stored as findings, not as API data |
| Proof | Phase 2 exit test: a planted 31-day-old row must be deleted by the job |

Status: PASS (decision recorded). Reopened only if new information changes the picture. Verified 17 Dec 2026 against blueprint v2: the first two rows were already in its policy, schema and retention tables; the third row and "current numbers on demand" were added to its decisions table (revision 35).

---

## Open issue to flag: footage rights and platform terms

Keeping the clip-fetch tool outside CreatorOS limits the risk to the Google project. It does not make downloading from YouTube compliant with YouTube's terms. This remains an unresolved, accepted risk owned by Hamdan. Phase 0 fetches no new footage; tests B, E and F use files already on the PC, for measurement only. Test C used open-licence Blender films downloaded on the rented machine; no footage left the PC.

New with the rented-first decision: in production, source clips would be copied to object storage and to rented machines, so third-party servers would hold them. That widens the same unresolved risk and is flagged here, not assumed away.

## Costs

| Item | Amount | Status |
|---|---|---|
| Rented GPU test (C) | Expected US$2.67, hard cap US$5 | Approved 17 Dec 2026. One machine used for 38 minutes at US$0.89 an hour: about US$0.56 by rate and uptime. The account balance fell by US$0.86 over the same period (US$10.58 to US$9.72). RunPod's billing record for the machine had not posted at 20:25, so the exact figure and the US$0.30 difference are to be confirmed |
| Fish Audio sample for test D | About US$0.14 | Optional. Not approved |
| ElevenLabs characters for test D | None expected; existing audio is reused | Approved 17 Dec 2026 as a fallback only |
| Everything else | US$0 | |

Spent in Phase 0: US$2.77 from the itemised bill. Machine 1 US$0.569 and machine 2 US$0.392 (both 17 Dec, tests C and E, authorised cap US$5 each). Machine 3 US$1.809 (17 to 18 Dec, authorised cap US$3; results lost). RunPod balance US$7.44 on 18 Dec at 13:20; no machines exist. The balance also fell on 17 Dec by US$0.73 of serverless card use from another workflow on the same account, which is not Phase 0 spend.

Not Phase 0 spend, noted for the record: RunPod's billing shows US$1.37 of serverless GPU use between 09:00 and 10:00 Sydney on 17 Dec. Nothing in Phase 0 created it.

## Prerequisites from you

| # | Item | Minimum permission | Unblocks | State |
|---|---|---|---|---|
| 1 | Private GitHub repository `creatoros` | This chat has push access to that one repository | Register and evidence | Done 17 Dec 2026 |
| 2 | Docker Desktop installed and starting, NVIDIA driver current | Installed by you from official installers | B, D, E, F | Done 17 Dec 2026. Driver 581.42 |
| 3 | A new folder on the PC this chat may write to | Write access to that folder only. HQ stays read-only | B, E, F | Done 17 Dec 2026: `C:\Users\hamda\CreatorOS\phase0` |
| 4 | Voice sample | A file in that folder | D | Open |
| 5 | Google Cloud project with the YouTube Data API enabled and one desktop sign-in client | Project stays in testing mode; you are the only test user | G | Open |
| 6 | Character Trial connected once | Upload and read-only scopes only | G | Open |
| 7 | Approval of the rented GPU spend | Provider, machine, 3-hour limit, US$5 cap | C | Done 17 Dec 2026 |
| 8 | Account items 1 to 5 in test H | Done by you | H | Open |

Never send passwords, recovery codes, API secrets or key files in chat, and never commit them here.

## Project status notes (outside Phase 0)

- Character Trial EP02: uploaded manually by Hamdan. Control room record set to published on 17 Dec 2026. Video ID and publish time are not recorded.
- Benny Rewinds, Mr. Krabs episode, version 4: rendered, stored on the PC, not uploaded. Three automatic checks failed and were logged as false alarms without independent verification. Hold: no upload until those checks are investigated and the video passes review.
- Monthly spending cap: undecided.

## Architecture deviations

The three conditions on test A add requirements; they do not change the blueprint.

| Date | Deviation | Reason | Effect on the blueprint |
|---|---|---|---|
| 17 Dec 2026 | Rented machines are the first choice for production work. The home PC becomes a fallback, not the default worker | Hamdan's decision: he does not want the PC constantly loaded | No structural change. Blueprint v2 already treats cloud, home and rented workers as interchangeable. What changes: the capacity plan (s14) and cost table (s18) now assume rented time; object storage is needed from the start, because footage and results must travel; a monthly budget is needed before production |
| 17 Dec 2026 | Card video encoding is an optional capability a worker reports at start, never an assumption | Measured: it failed on the home PC until a driver update and a restart, and failed on the rented machine for two separate reasons | The worker probes the encoder at start and falls back to the processor. The benchmark kit already does this and completed unchanged |
| 17 Dec 2026 | Rendering and non-model indexing can run on processor-only machines | Measured: the rented card sat at 0% load for the whole run | Cost only. The card is needed for the AI models, not for rendering |

## Change log

| When | Change |
|---|---|
| 17 Dec 2026, 09:20 | Register opened. Test A run. Tests H and I recorded |
| 17 Dec 2026, 09:25 | Approvals recorded: PC install, ElevenLabs fallback, RunPod up to US$5 |
| 17 Dec 2026, 09:40 | Register moved into the repository with the test A harness and evidence. Docker start-up error logged under test B |
| 17 Dec 2026, 09:45 | Docker Desktop confirmed starting |
| 17 Dec 2026, 09:50 | Card verified: RTX 4060 Ti, 8 GB. Container access to the card confirmed. Evidence file added |
| 17 Dec 2026, 09:55 | Phase 0 folder connected with write access. Preflight script added: checks hardware video encode and decode from a container before the overnight run |
| 17 Dec 2026, 10:05 | Preflight run 1 recorded: card encode fails on driver 581.42 (needs 610 or newer); processor encode 7.3 to 8.9 times real time; RAM 15.9 GB; Windows 10 out of support added as security item 14 |
| 17 Dec 2026, 19:35 | Preflight run 2 recorded: driver now 621.47; card containers fail to start on a missing driver file, cause not established; processor encode 5.5 to 7.7 times real time on a busier PC. Preflight script updated to version 2 with diagnostics |
| 17 Dec 2026, 19:55 | Preflight run 3 recorded: all card tests pass after a restart; run 2 failure explained (stale driver folder). Benchmark kit for tests B and F written, tested on the processor path, copied to the PC. Test B moved to IN PROGRESS |
| 17 Dec 2026, 20:30 | Decision recorded: rented machines first, home PC parked as fallback. Test C run on a rented RTX 4090: 12 of 12 output checks passed, card encoder unusable, card idle, about US$0.11 of machine time per 15-minute video without models. Tests C and F moved to IN PROGRESS, test B to READY (parked). Three entries added under architecture deviations |
| 17 Dec 2026, 21:15 | Second rented session approved and run: description model and speech-to-text measured on a rented RTX 4090. Speed and memory fine; repeatability, flags and speech accuracy not good enough yet; no labelled set, so accuracy unmeasured. Test E moved to IN PROGRESS. Cost table updated |
| 17 Dec 2026, about 22:05 | Close-out review added. Test A reproduced on a second clean run (66 checks, 0 failed); `reset.sh` added after three failed attempts caused by unrecorded set-up steps. Blind voice pack built and delivered; OpenVoice base voices measured as female. Labelled sets for test E built from EP02 material (120 frames, 2,428 narration words) with a scorer. Real-footage decode measured on the PC sandbox. Test G script and steps, and the security checklist, written. Blueprint v2 decisions table: one sentence added on written observations and on-demand figures (revision 35). Spend corrected to US$0.96 from the itemised bill. Statuses moved to the five-word scale |
| 17 Dec 2026, 22:27 | Hamdan approved Phase 1 and a third rented session at 22:14. Phase 1 slice 1 built and tested (see `phase1/PLAN.md`). Third session prepared, not started: upload receiver tested locally, sender script placed in the phase 0 folder; the approved card type was out of stock at 22:16. Clock times in the close-out corrected: it was written at about 22:05, not 22:20, and the bill was read at about 22:10, not 22:35 |
| 18 Dec 2026, 13:30 | Found on returning to the chat: the third rented session had run for its full 2 hours on 17 Dec (US$1.81) and no results were kept. Incident section added with causes, the one surviving measurement (home upload speed), its consequences for the design, and four rules for further sessions. Stopped machine deleted at 13:24. Session scripts written during that run committed unverified. Phase 0 spend now US$2.77 |
| 18 Dec 2026, 14:50 | Session 3b run and recorded: description accuracy fails (actions about 67%, invented detail about 20%); repeatability fixed by one request at a time; narration speech-to-text passes at 1.48% with a name glossary; speech detector must stay on. All results kept in the repository and on the PC. Machine deleted |
