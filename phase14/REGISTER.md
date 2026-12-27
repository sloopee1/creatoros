# Phase 14: he controls it from CreatorOS, and CreatorOS makes the video (27 Dec 2026)

Asked for on Sun 27 Dec at 20:26: "just do the upgrade for the pc for now ... i want to control it from creatoros". Claude keeps the thinking: research, topics, scripts, choosing shots,
stand-in checks. CreatorOS does everything after that by itself on the PC.

## What was built
**1. The job inbox** (`creatoros/maker/job.py`, format in `phase14/JOB-FORMAT.md` in the repo). Claude leaves one folder in `episodes/_jobs/<slug>/`. CreatorOS checks it strictly and
gives a plain reason, line by line, for each refusal: missing parts, clips not on the PC, pictures that do not open, another channel's voice, a cue that is not said, too few
pictures for the length of a line, no captions on a show line, over 13,000 characters, no GO from the stand-in on that exact script.

**2. The maker** (`creatoros/maker/`). A valid job becomes a finished video without a click: voice, cut, captions and graphics, sound, a look at every frame, thumbnails, post
pack, delivery to `episodes/<slug>/` with `CHECK.json` ("waiting for its check"). The look and timing rules are those of the tools in phase0/pipeline-26dec and who08; Kenji has its own painter
(`cards.py`). It works from files, so it carries on after a restart, a sleep or a lost connection. At most two painters in all. A failed step is tried again twice, then it waits.

**3. The controls** (`creatoros/control.py`), on the Morning page and one page per video.

| Control | Who carries it out |
|---|---|
| Pause or carry on: everything, one channel | CreatorOS at once; Claude's builds from the next run |
| Stop or carry on with one video | CreatorOS at once if it has the job; otherwise Claude's next run |
| Try again | CreatorOS at once |
| Put first in line | CreatorOS at once if it has the job; otherwise Claude's next run |
| Mark as uploaded, and take that back | CreatorOS at once |
| Allow or stop voicing by itself | CreatorOS at once |
| Move, swap or skip a slot, another topic, ask for a change | Claude's next run. The job of a skipped or refused video stops at once |
| Take a request back | at once, until a run has started on it |

Every press and every answer is in the audit log. Refusing a topic and skipping a slot ask once first. Nothing deletes a file.

**4. Repairs.** A changed job buys only lines whose words changed, cuts only lines whose shots changed, and paints only stretches where something visible changed. What it replaces goes into
`episodes/<slug>/_earlier/`.

**5. Voice credits.** Prepaid only. Before the first line, the whole script must fit with 1,000 to spare and 13,000 held for ep07-finale until that video is voiced by CreatorOS or a finished file
exists. At most 13,000 characters a video, changes included. Each line is written down before it is asked for: after a crash the plan's own count decides whether it was charged, and
if it may have been, Hamdan decides. The credits shown are read from ElevenLabs, with the time, or say why they are not available.

## How a Claude run answers a request (exactly)
1. Read `phase0/episodes/_control/requests.json`. **Never write to it**: CreatorOS is its only writer. If it is missing, there is nothing to do.
2. Follow `now`: `all_paused` (build nothing), `paused_channels`, `stopped_videos`, `first_in_line` (build these before others), `uploaded` (do not build or change).
3. Carry out each request with `status` "open", oldest first. `target` holds `channel`, `slot`, `title`, `slug` as they were when he asked, plus `to` (move) or `other` (swap). `words` are his own.
   If the slot is no longer as `target` says, do not guess: answer "refused" and say what changed.
   - **pause, resume**: obey it, then answer "done".
   - **move, swap, skip**: change `plan.json` (save the old one in phase0/_to_delete first) and the calendar doc. If the video has a job folder, change `slot` in its `job.json` too. Skip removes the slot; the video keeps its files.
   - **refuse_topic**: choose another topic by the normal rules, give the slot a new title and a NEW slug, and leave the old folder.
   - **first**: build it next. **change**: change the finished video, have the stand-in check it again.
4. Answer by writing ONE file, `phase0/episodes/_control/answers/<id>.json`, through a `.part` file that is then renamed:
   `{"id": "<the request's id>", "status": "working" | "done" | "refused", "result": "One plain sentence he can read.", "at": "2026-12-28T02:20:00+11:00"}`
   Write "working" before starting something long, and overwrite the same file with "done" or "refused". CreatorOS reads it within 5 minutes, or when the page is opened, shows the sentence and copies it into requests.json. "done" and "refused" are final.
5. Anything that would break a hard rule of the daily SOP is "refused", with the reason.

## Why requests.json and not plan.json
Two of Claude's runs can change plan.json at any moment, from another machine, without a lock that both sides honour. It could not be shown that a write from CreatorOS never clashes, so plan.json stays read only for
CreatorOS. Every file in `_control` has one writer: state.json and requests.json CreatorOS, each answer one run.

## Decisions and deviations
| What | Why |
|---|---|
| **Voicing by itself needs his OK once**, one button on the Morning page. Until then jobs that need voice wait | The existing control says a person starts anything that uses prepaid credits (the owner's Make button, and "assisted" mode). It was not removed. His one recorded, revocable OK stands in for a press on every video. The Make button on Episodes is unchanged |
| The maker runs in the worker's container, without database access and without any YouTube sign-in | It needs the voice key, which only that container has, and shares its two painting places |
| The Episodes page and its engine are unchanged. Jobs do not go through it | Its script format and timing differ from the nightly videos, and it copies every source clip into storage |
| Finished videos are named `_FINAL` before their check, with CHECK.json beside them | The Morning page looks for that name, and calls nothing ready without a GO on that exact file |
| The app may write only `episodes/_control`; the maker may not write there | Least access. Tried with Docker's own mounts |
| Leftover frames of up to 6 are covered with a short freeze by code; the rest is listed in `look_at` for the stand-in | As the nightly runs do by hand |
| Cut-out people for thumbnails come from Claude as PNG files | Cutting out needs an AI model |
| Kenji's one-off drawings (twenty fingers, nine brothers, snow, a strike-through) were not carried over | A drawn picture does the same |
| Painted pieces of a video are cleared 14 days after delivery | They are CreatorOS's own cache, about 2.5 GB a video. Jobs, voice and videos stay |
| Clip downloader, publishing lock, sign-in, policy rules: not weakened. Three person-only actions were added to the policy | |

Everything that belongs to this PC (folders, limits, Claude's run times, channel looks) is in `creatoros/maker/places.py` and the environment in docker-compose.yml.

## What was proven, and how
All of it in the build machine, with no voice credit spent and nothing run on his PC.

**A whole finished video remade: "Who Really Caught Dexter?" (Character Trial, 13:43).** Its plan and its 79 voice files went in as one job folder; the maker did the rest without a hand.
A separate stand-in agent compared the result with the file that passed: **GO, equal apart from the limits below.**
- 19,759 frames in both, lined up one to one. 99 percent differ by under 2 of 255 on average (its measure, with the passed file's slightly drifting timestamps corrected).
- One stretch shows another picture: 1:33.4 to 1:34.5. The passed file has a 3-frame flash there; the maker found it and covered it.
- Sound: -14.9 against -14.6 LUFS, peak -1.1 against -1.6 dB, matching at 0.995, 3 thousandths of a second early.
- Chapter times match the picture. A 4-frame shot at 8:53 is in both; the maker lists it for the checker.
- It took about 37 minutes on 2 processor cores that were also running tests. The PC's time is not measured.
- **Limits.** The original show clips were not used: this task had no access to the HQ folder. The passed video's own plain cut stood in for them, so choosing the frames inside real clips, the crop and the slow zoom were not
  compared with a passed video; they were tried on test footage only. The thumbnails were test designs, because the passed ones use cut-outs that were not on the PC.
- The remade show footage is about 2 of 255 darker. That is the extra pass through the cutter: the nightly tool and the new cutter give the same brightness from the same input (measured).

**A repair of that video:** 5 shots pointed at another source. 6 of 68 stretches were painted again, 62 kept, no voice bought, the old file kept in `_earlier`.

**Every control pressed in a real browser** on a demonstration copy with his real plan and all four channels (`phase14/clickthrough.py`): 22 checks, no problems, at desktop and phone width, pages looked at.

**Tests** (`tests/test_maker.py`, `tests/test_control.py`): 56 new. Among them: the program killed outright halfway and started again; a lost answer from ElevenLabs never bought twice; one character too few refuses the whole
script; 16 kinds of incomplete job sent back; answers from Claude that make no sense change nothing. The container folders and their read-only rules were tried with Docker; the full CreatorOS image could not be
built here, because the image store is not reachable from the build machine.

**Not tried:** a real purchase of voice; the installed update on his PC; a job from a real nightly run; Marlo's and Benny's looks in a full video (same painter as Character Trial, other colours and settings, taken from their passed videos).

## Not done
- No video has been made by CreatorOS on his PC yet. The nightly run keeps using its own tools until one has passed.
- Kenji's look was tried on a short test video, not against his finished one.
- Claude's nightly task does not know the job format yet. That is the switch-over below.
- When a line changes length, everything after it is painted again, because its place in time moves.
- The Benny voice setting on the Episodes page still lacks the slower speed the nightly videos use. Jobs use the right one.
- CreatorOS sees a move only after Claude's run has made it; there is no instant move.

## Switch-over steps (for a Claude run, once he has installed the update)
1. Check that `phase0/episodes/_jobs/_maker.json` exists and `alive_at` is under 3 minutes old. If not, the update is not installed: carry on as before.
2. Check `_control/state.json`: `voice_allowed` must be true. If it is false, ask him in the morning message to press "Allow it" once.
3. First video: pick one whose slot is at least 4 days away. Do research, script and shots as now. Then, instead of voicing and painting, write the job folder (JOB-FORMAT.md), run the checker, record the stand-in's
   GO on the script with the printed fingerprint, and rename job.json into place. Claim the slot as usual, and note "handed to CreatorOS".
4. Watch `status.json`. "refused" or `needs_claude`: hand over a better job. Do not run the PC's own painters while CreatorOS is making something: together they would be more than two.
5. When it says "delivered": the stand-in checks the file against the channel's template and against how the last finished video of that channel looks, and writes review.json. Faults are fixed by changing the job.
6. If it passes, change daily-sop.md: steps 6 to 9 become "write the job folder and hand it over", and the checks move to the next run or the end of the same one. Do it for one channel first, then the others. Kenji last.
7. If it does not pass in two rounds, or the slot is under 48 hours away, build that video with the old tools (keep `phase0/pipeline-26dec`) and write what went wrong here. Stop CreatorOS's copy first: ask him to press "Stop it", or move job.json out of the folder.
