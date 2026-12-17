# CreatorOS Phase 0 execution register

Authority: CreatorOS technical blueprint v2 (https://claude.ai/artifact/SnBxUWjMmnUyBDwKkWYd4e). The v1 blueprint is superseded.
Opened: 17 Dec 2026. Last updated: 17 Dec 2026, 21:15 Sydney.
Location: this file, `phase0/register.md`, in the private repository `sloopee1/creatoros`. The Claude Project holds a mirror at `claude/creatoros/phase0-register.md`.
Rule: a test passes only on measured evidence. Estimates, demonstrations and unverified logs do not count.
Statuses: NOT STARTED, BLOCKED, READY, IN PROGRESS, PASS, CONDITIONAL PASS, FAIL.

## Status board

| ID | Test | Blueprint ref | Status | Blocked on |
|---|---|---|---|---|
| A | Workflow engine crash and recovery | s9 Workflows, s17 phase 0, s19 | CONDITIONAL PASS | Nothing. Three conditions recorded below |
| B | Home PC worker benchmark | s14 capacity, s17 phase 0 | READY | Parked by Hamdan's decision of 17 Dec, 19:42: rented machines first. Preflight passed; the benchmark kit is on the PC. Run it only if the home PC is wanted as a fallback |
| C | Rented GPU worker | s13 RunPod, s17 phase 0 | IN PROGRESS | Two rented sessions done 17 Dec: render and index (12 of 12 output checks passed), then the description and speech models. Still to measure: moving real footage to a rented machine, the voice model, and start-up overhead per session |
| D | Blind voice comparison, three options | s9 Voice, s18, s21 | BLOCKED | Voice sample; a working Docker install, to run the local models |
| E | Description and speech models on a labelled set | s9 indexing, s19 agents | IN PROGRESS | Speed, memory and repeatability measured on a rented RTX 4090 (17 Dec). Speed passes by a wide margin. Not met or not measured: accuracy against a labelled set (no set yet), repeatability of free-text fields, reliable flags, a speech setting that neither drops lines nor invents them |
| F | Real-footage indexing and rendering | s14 capacity, s17 phase 0 | IN PROGRESS | Render, change-one and resume criteria met on the rented machine with open-licence footage. Not yet measured: channel-like footage (VP9, AV1) and the model stages of indexing |
| G | One private YouTube API upload | s13 platform, s20 | BLOCKED | Google Cloud project; Character Trial connected once |
| H | Google account security hardening | s15 | READY | Your go-ahead to make the account changes yourself |
| I | Analytics amendment decision | s13, s21 | PASS | Nothing. Decision recorded |

Go/no-go for Phase 1 needs every test at PASS or CONDITIONAL PASS with its conditions accepted by you.

## Approvals log

| Date | Approved by Hamdan | Limits |
|---|---|---|
| 17 Dec 2026 | Install WSL2, Docker Desktop and NVIDIA container support on the PC | Installed by Hamdan from official installers. Per Docker's documentation, Docker Desktop's WSL2 backend with a current NVIDIA driver provides the card access, so no separate NVIDIA package is expected |
| 17 Dec 2026 | Use about 9,000 ElevenLabs characters from the existing plan for test D | Not needed after all: the existing EP02 narration on the PC (16.3 minutes, 48 kHz mono, 111 lines with their text) serves as the ElevenLabs sample. No characters will be spent unless that file proves unusable |
| 17 Dec 2026 | Rent one RunPod RTX 4090 for test C | Up to 3 hours, hard cap US$5. RunPod prepaid balance was US$11.98 on the morning of 17 Dec 2026. Rented once, 17 Dec 19:45 to 20:23 Sydney (38 minutes), then deleted |
| 17 Dec 2026, 20:34 | Rent a second RunPod RTX 4090 to test the speech and footage-description models ("Go") | US$0.89 an hour, up to 3 hours, hard cap US$5. Used 27 minutes, 20:37 to 21:04 Sydney, then deleted |
| 17 Dec 2026, 19:42 | Decision, not a spend: "First go the renting route". Rented machines become the first choice for production work; the home PC is parked as a fallback | Read as: so the PC is not constantly loaded. Confirmation of that reading requested. Production renting still needs a monthly budget, which is undecided |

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
| Status | IN PROGRESS |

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
| Status | IN PROGRESS |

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
| Status | BLOCKED |

Licence check done 17 Dec 2026: the OpenVoice repository's LICENSE file is the MIT licence, and its README states V1 and V2 are MIT licensed and free for commercial use. MeloTTS, which OpenVoice V2 uses for its base speech, carries the same permission text in its LICENSE file.

Voice sample requirements: your own voice or one you hold written permission for; no celebrities, characters, show voices or another provider's stock voices. At least 30 seconds, ideally 1 to 2 minutes, of continuous speech in one take. WAV or FLAC, mono, 44.1 or 48 kHz. Quiet room, no music, no echo, no noise-removal filter.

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
| Status | IN PROGRESS |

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
| Status | READY |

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
| Status | BLOCKED |

Either lock result is a valid outcome. Unlocked means API publishing is viable in the publishing phase. Locked means manual publishing stays the path until Google audits the project.

Google Cloud setup (menu names may differ slightly): create a project named "CreatorOS" while signed in as the account that owns the channels; enable "YouTube Data API v3" only; on the OAuth consent screen choose External, leave it in Testing and add yourself as the only test user; add two permissions only, upload videos and view your YouTube account; create an OAuth client of type "Desktop app" and save its file in the phase 0 folder on the PC. The file is never pasted in chat and never committed here.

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

Pass criteria for Phase 0: items 1 to 5 confirmed by you, item 14 decided, and items 6 to 13 each tied to a named test. Status: READY.

## I. YouTube analytics amendment

Decision (Hamdan, 17 Dec 2026): no application at this stage.

| Consequence | Enforcement |
|---|---|
| Other channels' API statistics: current numbers on demand, rolling 30-day history at most | Every row of API data carries an authorised flag and an expiry. A daily job deletes expired rows |
| No stored scores derived from other channels' API data | No such column exists in the schema. Computed figures for our own channels are labelled as ours |
| Our own written notes on titles, thumbnails and formats may be kept | Stored as findings, not as API data |
| Proof | Phase 2 exit test: a planted 31-day-old row must be deleted by the job |

Status: PASS (decision recorded). Reopened only if new information changes the picture.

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

Authorised spend: US$5 for test C only. Spent so far: the account balance fell by US$1.32 across the two rented sessions (US$10.58 to US$9.26). By hourly rate and uptime the two machines come to about US$0.96 (38 and 27 minutes). RunPod's itemised record was still posting at 21:10; the difference is to be explained from it. The monthly cap is undecided.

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
