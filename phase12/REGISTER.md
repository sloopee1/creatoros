# Phase 12: editing, posting plan, weekly template and stand-in verdicts inside CreatorOS (25 Dec 2026)

Asked for: "Everything should be within creatoros" and "Yeah bake what i said earlier into it".

## What was added
- `video.finish` step (`production/finish.py`, `steps_finish.py`): captions, framed and full-screen clips, transitions, chapter board, name tags, place stamps, banners, movement sounds and an original music bed. Every episode started from the Episodes page uses it.
- `/schedule` page, `planned_slot`, `winning_template`, `winning_template_figures`, `standin_review` (migration 0021), `creatoros/postplan.py`.
- A prepared script cannot be made, and a finished video cannot reach "ready for approval", until the stand-in has passed that exact file.

## Decisions and deviations
| What | Why |
|---|---|
| `clip_commentary` is now version 2. Its `assemble` node is the finishing step and the plain joined cut is `join` | Review, publishing and derivatives already read the final video from `assemble`; keeping that name leaves them unchanged |
| Finishing is off by default in the pipeline and on for episodes | Existing productions, tests and derivatives keep their behaviour |
| Picture checks run on the plain cut, delivery checks on the finished file | The finished picture always moves and has music, which would hide a stalled shot or a missing line |
| The stand-in and the weekly scan still run in Claude. Their results arrive as files in `episodes/` | Running a model inside CreatorOS would cost money; the cap is US$0 |
| A verdict is stored as made by a role, append only, tied to a SHA-256, and is never an approval | The owner's approval and audit controls are unchanged |
| The posting plan is separate from the older idea calendar | That calendar holds dates for approved ideas only; slots here have a time and exist before an idea is approved |
| New dependency `opencv-python-headless` (Apache 2.0) and bundled Inter Display fonts (OFL) | The finishing pass needs both; the PC image has neither |
| Two new uses of the PC folder: `episodes/_plan` and `check-out` | How the plan gets in and how the stand-in gets to see a finished video |

## Not done
- The scan, script writing and the stand-in do not run inside CreatorOS.
- Thumbnails are still made outside it.
- Making an episode still needs a press of the Make button at the PC, because it uses prepaid voice characters.
- Publishing is still locked.

## Script options for finishing
See the top of `creatoros/production/finish.py`: `look=`, `trans=`, `say=`, `tag=`, `place=`, `banner=`, `quiet=`, `board=`.
