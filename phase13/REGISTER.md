# Phase 13: the morning page, every-frame checks and repairs that repaint only what broke (27 Dec 2026)

Asked for on 26 Dec: CreatorOS on a daily schedule, from research to winning template to finished video, put in front of Hamdan each morning to schedule. The nightly Claude task does the work. This phase puts the morning view and the newer tools into CreatorOS.

## What was built
**1. Morning page (`creatoros/morning.py`), now the first page.** The old home page is at `/control-room`.
- Ready to schedule, in slot order; then what is late or at risk in the next 7 days; then each channel's ready videos with slot, folder, file, title, description, tags, pinned comment (each with a Copy button), settings, both thumbnails and the stand-in's verdicts, including what it could not check.
- A video is ready only when all of these were checked and passed: exactly one finished file, fully written; a GO on the cut and on the package for that exact file (SHA-256); a post pack with title, description and tags inside YouTube's limits, naming that file; every named thumbnail there, opening, under 2 MB and not changed after the check. Anything missing, failed or still being read shows as not ready and says why. A video CreatorOS made itself also needs the owner's approval.
- Said, but not blocking: the pack's time or title differs from the plan, the pack was edited after its check, CreatorOS knows no YouTube channel for it.
- Late: under 24 hours to go, or the slot passed. At risk: in the next 7 days and not ready.
- It reads the plan, episodes and claims and writes to none of them. File fingerprints are kept in CreatorOS's own data folder and read ahead every 5 minutes.

**2. Editing and checking tools**
- `production/framescan.py`: looks at every frame. `stray_frames` finds frames of another shot at the edge of a planned shot, and flashes. `streaming_logo` finds the blue wipe.
- Logo-wipe blocker: the footage index records each wipe; shots picked by code avoid it; a chosen range or show line that runs into one is frozen just before it (up to 1 second) or refused. `wipe_ok=1` on a line says a person looked and it is not a logo.
- Freeze the last frames: `~6` after a range (`KEY@10.2-13.4~6`), `hold_frames=6` on a show line. The older `hold=` still works.
- Repairs: the finishing edit is painted in stretches of about 12 seconds, each with a key made of everything visible in it. Only stretches whose key changed are painted again; the rest come from the earlier render. The join decodes the finished file and checks every stretch is in it frame for frame. The review page says how many frames are the same and where it changed.
- At most two painters at once, held by file locks, so it also holds across processes on the machine.
- `pop_at=960,300` places a key word.

**3. Google connection.** Each button names its channel ("Connect Character Trial to YouTube"). Google's return page is a normal page in plain words for success and every refusal, with no answer from Google handled too. Scripts still get the same data as before.

**4. Part of the extra item.** The morning page shows and copies the post pack and thumbnails. The review page of a video CreatorOS finished shows its chapters with times read from its own cards.

## Measured on real files (read only, on the PC)
- All six finished videos match the fingerprint their verdict names.
- Logo wipes in a Dexter compilation fill 98 percent of the picture; the most blue in the SpongeBob video is 14 percent. The limits are set between those: 40 percent in a source, 18 percent in a cut.
- On an old Thragg cut with known leftovers, the edge rule found the ones at 1:40 and 12:29. On the passed Thragg plain cut it still points at 18 places in 13 minutes, on the passed "Who Caught Dexter" cut an earlier version of the rule pointed at one: some are real leftovers of 4 to 7 frames, some are fast drawn action. That is why these checks are "major": a person looks and can waive them with a reason.

- The real Thragg plan splits into 66 stretches. Changing one caption gives new keys to 2 of them. One stretch of 301 frames took 14 seconds to paint on the build machine, so a whole video would be about 15 minutes there and a one-line repair about half a minute, plus joining and sound. The PC's own time is not measured.

## Decisions and deviations
| What | Why |
|---|---|
| `clip_commentary` is version 3: `assemble` is now plan, paint and join. `video.finish` stays registered | Videos started on version 2 keep working. Repairs to them still repaint everything |
| `stray_frames` and `streaming_logo` are major, not critical | Lightning and blue skies are real; a critical failure can never be waived |
| Stray frames are judged on the plain cut, before transitions | On the finished file, transitions look the same as strays |
| A changed pack warns and a changed thumbnail blocks | Packs were edited after their check only to move the slot time. The verdict does not record a fingerprint of the pack |
| A thumbnail may be up to 10 minutes newer than its verdict | The checker writes the verdict while the last files are being saved |
| Uploaded videos are recognised by title, once a connected channel reports them | There is no other honest source. Until then a passed slot says CreatorOS cannot tell |
| The folder is shown as `CreatorOS\phase0\episodes\...` | CreatorOS runs in a container and does not know the drive path |
| Repair compares by the painted stretch, not the whole file | Same idea as the PC's splice.py, without choosing frames by hand |

## Not done
- Thumbnails and the post pack are still made outside CreatorOS.
- The research, scripts, stand-in and nightly edit still run in Claude.
- The nightly videos are cut with the PC tools, so CreatorOS's repair, scan and logo blocker do not run on them. They run on videos made from the Episodes page.
- The scan cannot see a slow dissolve or a logo in another colour.
- No full-length video has yet gone through the new steps inside CreatorOS on the PC. The parts were tried on the real Thragg plan (19,048 frames) in the build machine, and the whole path on short test videos.
- A repair that changes the length of a line moves everything after it, so that part is painted again.
- Publishing is still locked.
