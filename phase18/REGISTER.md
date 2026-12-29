# Phase 18: Talk to Claude inside CreatorOS (29 Dec 2026)

Asked for on Tue 29 Dec at 17:27 ("Is there a way i can bake this chat directly into creatoros so i can just talk to you there"). Plan approved 17:34, including installing Claude Code and signing in once. Built on phase 16 (`d62510b`).
**Order with phase 17:** phase 18 went first. On 29 Dec at 19:17 phase 17 was not on main and had no register. Phase 17 merges on top of this. Its migration may keep a lower number (0024 to 0029): the migrator applies whatever is missing, in either order. Its package must be built from main after that merge, or the chat disappears again.

## Is it allowed?
Yes. Read on 29 Dec 2026 at code.claude.com: Legal and compliance, Authentication, Headless, Permissions, Setup, CLI reference, Hooks, Environment variables, and the support page on plans.
- The plan sign-in is for "ordinary use of Claude Code"; nothing stops a person "signing in to the unmodified Claude Code binary with their own Claude subscription". What is forbidden is offering a Claude login to other people or handling their tokens. This is one owner, his own PC, the unmodified program, and Anthropic's own sign-in page.
- `claude -p` counts against the plan's normal limits when signed in with the plan (support page 15036540).
- If CreatorOS is ever offered to other people, this has to change to API keys.

## What was built
| Part | Where |
|---|---|
| Chat page `/chat`, and a panel beside every page, opened with "Talk to Claude" at the top right. Owner only | `creatoros/chat.py`, `creatoros/ui/chat_page.py`, `static/chat.js`, `static/chat.css` |
| Records: chats, messages, cards | migration `0030_chat.sql`. It only adds tables. The number leaves room for phase 17 |
| The helper on Windows | `local-kit/claude-chat/`: `start.ps1`, `keep.ps1` (restarts it), `helper.ps1`, `guard.ps1`, `common.ps1`, `INSTRUCTIONS.md` |
| One-time set-up | `0 START HERE/Set up Claude chat.cmd`, which runs `setup.ps1` |
| Start, update, stop | `START.cmd` and `UPDATE.cmd` start the helper, `STOP.cmd` stops it |

## How it works
1. He sends a message. CreatorOS writes the plan, his figures and his requests as they are now into `phase0/claude-chat/desk/now/`, and the message into `claude-chat/in/`.
2. The helper passes it to Claude Code, which runs in `claude-chat/desk`, with the conversation's own number so it remembers.
3. The answer comes back through `claude-chat/out/`. The page refreshes it about every 0.7 seconds, only while an answer is under way, so an open page does not keep an old sign-in alive.
4. No network port. Docker gets five folders of `claude-chat`, two of them read-only.

**The program's own settings, on every message:** `--restricted`, only the tools Read, Glob and Grep, mode `dontAsk`, no connected apps, no skills, no browser, deny rules for every name that looks like a key or sign-in. A second lock (`guard.ps1`) checks each read apart from that. When the helper starts on the PC it tests that both locks are right. If not, the chat stays shut and says so.

**Folders it may read:** episodes, research, identities, 0 START HERE, channel-setup, winning-template, pipeline-26dec, check-out, clip-store/transcripts, and the video work folders. A new folder in phase0 stays closed until it is added to `$Open` in `helper.ps1`. Never: creatoros-local, macbook-link, clip-store/.env, _old, _to_delete, anything outside phase0.

**Changes.** Claude writes a small block in its answer. CreatorOS checks it, says in its own words what it would do, and shows a card. Only his press sends it, through the control requests of phase 14: move, swap, skip, another topic, first in line, change a video, mark uploaded and back, pause and carry on. "Allow voicing" and "Try again" are left out because they can use credits. If the plan changed since the card was written, the press is refused. At most five cards an answer.

**Notes** are new files in `claude-chat/desk/notes/`, written by CreatorOS, never over an old one.

**Money.** Every key and token is removed from what the program can see, and only a plan sign-in is accepted. If the program reports paid usage credits, the helper stops it and stays shut until the plan opens again. One reply could already have begun by then, so "usage credits" should stay off in claude.ai, Settings, Usage.

**His sign-in** is kept by Claude Code itself in his Windows profile (`%LOCALAPPDATA%\CreatorOS-chat`), apart from any other use of Claude Code. CreatorOS, phase0 and the helper never hold it.

## What the page says when something is wrong
Helper not running, Claude Code missing, too old, signed out, signed in with a key, not signed by Anthropic, plan limit reached (with the time it opens again), Claude's own fault, no internet, took too long. Each says what to double-click or do. System, Health has a line for it too.

## Tests
- Whole suite before (main): 568 passed, 14 skipped, 1 failed. The one failure is a timing test of the burst workers, on a machine running two suites at once. It passed in the run after.
- **Whole suite after, on the finished code: 656 passed, 1 skipped, 0 failed.** 13 older PowerShell tests that used to be skipped ran this time, because PowerShell 7 was put on the build machine.
- `tests/test_chat.py` (54): page, hand-over, stop, old and new chats, every fault above, every allowed card, what a card may never ask for, planted text in a title, owner only, records that cannot be changed.
- `tests/test_chat_helper.py` (20), the real scripts in PowerShell 7: every letter arrives, one copy only, killed helper and killed keeper come back, missing, old, signed-out and wrong sign-in, stop, too long, paid use, odd files.
- **The real Claude Code program (2.1.358) with a scripted stand-in for the model:** it read what it may. It was refused 42 other things: `.env` files, keys, tokens, database copies, the clip downloader, HQ, its own sign-in file, `..`, links, network addresses, search over phase0, Bash, PowerShell, Write, Edit, web, sub-agents, voice, upload and screen tools. A planted rules file was not loaded, and "@file" in a message stayed text. Each lock was also tried alone.
- `phase18/clickthrough.py`, a real browser on a demonstration copy (`phase18/demo.py`): 39 checks, 0 problems, at 1440 and 390 px, and no page wider than the screen from 390 to 1920.
- **A separate agent that had not seen the build** tried to break it. It could not publish, run a command, read a key or act without a press. It found 15 faults. 14 are fixed: among them an answer that could lock the chat, invisible words riding on a card, a search that could read some key files, and Stop presses that got lost. Not done: page-wide browser security headers, which would touch every older page.

## Not tried
- **Nothing was run on his PC.** Windows PowerShell 5.1, Docker's shares on Windows, hidden windows, the check of Anthropic's signature, the installer and the sign-in were read through and written for, not run.
- No answer from the real Claude came through the chat. All answers in the tests were scripted.
- While looking at the program's options, one test message ("hi") went to the real Claude by accident, on the sign-in of the cloud session. It cost a sliver of plan usage and no money. Every later test was pointed at the local stand-in.
- His Mac: the page is plain web and was tried in Chromium only, not in Safari.

## Limits
- After the PC restarts, the helper runs again once he double-clicks "Start CreatorOS". It is not put into Windows start-up, because he did not ask for that.
- It is its own chat. It does not see claude.ai chats and cannot manage scheduled tasks. It shares the plan's limits with the nightly builds.
- `claude-chat/desk/docs/` is a copy made 29 Dec at 17:41: daily-sop, IDENTITIES, 15-CHECKLISTS, 13-REPORT, stand-in-reviewer, phase14-register. The page shows that date. It does not renew itself. A Claude run that changes daily-sop.md should copy it there and change `at` in `COPIED.json`.
- One message at a time. Text only, no pictures.

## Decisions and deviations from the blueprint
| What | Why |
|---|---|
| Claude gets no write tool at all, not even for notes | Fewer permissions than asked for, same result |
| Named folders are open, instead of all of phase0 with exceptions | creatoros-local holds keys and database copies. A list of what is open fails safe |
| "Mark uploaded" can also be taken back, and "pause" has "carry on" | They are the other half of the same buttons |
| A carry-on card says so when it can use voice credits | He may have allowed voicing earlier |
| The blueprint's "limited Claude link (read and propose)" is this chat, but on his plan and through files, not through an API | He asked for it to use his own plan. No spend |
| Its answers use Claude Code's default model | Nothing was asked. `--model` can be added in `helper.ps1` |

## Delivered
On 29 Dec at 19:17 to phase0/creatoros-local, every file checked by its hash. Package `creatoros-src.tar.gz`: `f35bcc3dc7eb...`, 5 changed files beside it and the new `claude-chat` folder. The files they replaced are in `phase0/_to_delete/creatoros-local-before-phase18-29dec/`. The package on the PC was still the one of 27 Dec (`403778f3...`), so nothing newer was overwritten. The docs copy is read-only for the chat and for CreatorOS; Windows itself does not lock the files.

## For later Claude runs
- To check it on the PC: `phase0/claude-chat/_helper/log.txt` should say "lock check: both locks are right". It never holds what was said.
- Do not write into `claude-chat/in`, `out` or `_helper`.
