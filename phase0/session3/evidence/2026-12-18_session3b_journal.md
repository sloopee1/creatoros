# Session 3b journal (re-run of the third rented session)

Approved by Hamdan, 18 Dec 2026 14:24 Sydney ("yes and i did click it"): one RunPod RTX 4090 at US$0.89 an hour, automatic stop after 60 minutes, hard cap US$1. The RTX 3090 alternative was out of stock and not used.

| Time (Sydney) | Event |
|---|---|
| 14:24:36 | Sender on the PC started waiting |
| 14:25:51 | Pod `4eqm5toop9dlja` (creatoros-p0-session3b) created; automatic stop 15:25:38; RTX 4090, 12 vCPU, 60 GB disk, secure tier |
| 14:29 | Receiver up on the machine; vLLM (FP8 description model), speech-to-text environment and film audio started in parallel |
| 14:29 | Address written to the PC as small-files-only (frames and narration; no source clips) |
| 14:30:58 | frames.tar received, 3.3 MB, checksum cd19cc79…, 47 s |
| 14:32:16 | vo.tar received, 94.2 MB, checksum c5a3d972…, 124.6 s. 111 lines converted to 16 kHz |
| 14:32 | Description model ready (13.1 GB on the card). Film audio and subtitles ready |
| 14:33–14:34 | Description run, 3 repeats on 120 frames: done. Speech-detector sweep, 6 settings: done. Both summaries copied into this folder |
| 14:34 | Hamdan asked to double-click fetch_results.cmd so raw outputs reach the PC |
| 14:34 | Scoring of descriptions against labels started; narration speech test started (2 models x 3 settings) |
| 14:35 | Description scoring done and copied; judge sample checked by hand (see 2026-12-18_desc_judge_sample_check.md) |
| 14:38 | Narration speech test, large-v3 plain and with speech detector: scored and copied. Word error rate 1.93% and 1.98% |
| 14:40 | Narration with a name glossary: 1.48% word errors, no name errors. Description model one request at a time: identical answers on both repeats, 3,970 frames an hour. Both copied |
| 14:41:44 | All speech runs done (turbo: 1.69% to 1.81% word errors at 30 to 36 times real time) |
| 14:42:02 | Results bundle (41 KB, 39 files, checksum 06b6d8b5…) downloaded to the PC by fetch_results.cmd; checksum on the PC matches the machine |
| about 14:42:30 | Machine deleted. list-pods: none |
