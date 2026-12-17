# Model test on a rented card, 17 Dec 2026

Copied by hand from the machine's output through the RunPod command tool. The machine was deleted after the run. Raw per-frame outputs and transcripts were not copied off; the figures and samples below are what was read from them.

## Machine

- RunPod pod `gi81fl0qrdx3nb`, name `creatoros-p0-test-e`, secure tier, data centre EUR-NO-1, US$0.89 an hour.
- NVIDIA GeForce RTX 4090 reporting 23,028 MiB, driver 595.112.07. 15 processor threads and 86 GB RAM allocated, 70 GB disk.
- Image `vllm/vllm-openai:latest`: Ubuntu 24.04.4, Python 3.14.10, vLLM 0.35.0, torch 2.14.0 (CUDA 13.2), transformers 5.25.1, ffmpeg 6.1.1.
- Speech-to-text in its own Python 3.12 environment: faster-whisper 1.2.1, ctranslate2 4.9.3, PyAV 19.1.0.
- Created 09:37:30 UTC. Deleted about 10:04:40 UTC after `get-pod` showed 1,601 s of uptime. Safeguards set at creation: auto-stop at 12:27 UTC, terminate when the container exits.

## Footage

The same three open-licence Blender films as the render test (2,218 s). One frame per detected shot, 768 pixels wide: 358 frames (Tears of Steel 137, Big Buck Bunny 123, Sintel 98). Audio as 16 kHz mono. Reference text for accuracy: the official English subtitle file for Tears of Steel, 335 words after cleaning. Subtitles are not a word-for-word transcript, so the error rates below overstate the true error somewhat.

## Footage description: Qwen3-VL-8B-Instruct served by vLLM

Prompt asks for one JSON object: setting, action, on_screen_text, logo, black_frame, credits. Temperature 0, 32 requests at a time, three repeats.

| Measure | Full precision | FP8 (8-bit) version |
|---|---|---|
| Time for 358 frames | 48.2, 48.4, 48.4 s | 47.3, 47.8, 47.7 s |
| Shots per hour | 26,752, 26,650, 26,625 | 27,241, 26,960, 27,012 |
| Request errors | 0 | 0 |
| Valid JSON with all six fields | 358 of 358, every repeat | 358 of 358, every repeat |
| Peak card memory | 19,656 MiB | 12,854 MiB |
| Weights in memory | 16.49 GiB | 10.13 GiB |
| Same exact text on all three repeats | 63.4% | 64.5% |
| Same `setting` | 83.8% | 83.0% |
| Same `action` | 67.3% | 70.1% |
| Same `on_screen_text` | 98.9% | 98.6% |
| Same `logo`, `black_frame`, `credits` | 100%, 100%, 100% | 100%, 99.7%, 100% |
| Frames with on-screen text reported | 18 | 18 |
| Frames flagged logo / black / credits | 0 / 13 / 0 | 0 / 13 / 0 |

Black-frame flag against measured brightness (mean brightness under 20 of 255 counts as dark): 10 frames are truly dark; the model flagged 13; 9 are in both. One dark frame was missed (brightness 18.9). Four bright-enough frames were flagged, with brightness 32.9, 44.6, 64.1 and 254.0. The last is nearly white.

FP8 against full precision, first repeat, same field value: setting 70.9%, action 55.3%, on_screen_text 98.9%, flags 100%.

Samples read from the full-precision output: Big Buck Bunny "Purple bird perched on tree branch outdoors", "Large white rabbit looks surprised or shocked", "An angry animated squirrel perches on a branch"; Sintel "Snow-covered mountainous terrain with rocky outcrops", "Character with red hair stands on edge overlooking destruction"; Tears of Steel on_screen_text "40 YEARS LATER", "Person in tactical gear aiming rifle from cover". These match the films. No frame was viewed, so this is a plausibility check, not an accuracy score.

Start-up failures before the successful run:
1. With memory share 0.70 while the speech model was also running: not enough memory left for the model's working cache.
2. Alone with memory share 0.85: still no room for the working cache. The full-precision weights take 16.49 GiB of a 23 GB card.
3. Alone with share 0.97, context 4,096 tokens, 32 parallel requests: started, 2.59 GiB of working cache.

## Speech-to-text: faster-whisper

Batched mode with speech detection on, batch 16, English, three repeats. Card memory before loading: 1 MiB.

| Model | Tears of Steel (734 s) | Sintel (888 s) | Big Buck Bunny (596 s, no speech) | Peak card memory | Load time |
|---|---|---|---|---|---|
| large-v3 | 2.7 to 3.8 s, 250 words, error rate 0.379 | 2.3 to 2.5 s, 61 words | 1.3 to 1.4 s, 0 words | 4,798 MiB | 3.7 s |
| large-v3-turbo | 2.1 to 2.3 s, 251 words, error rate 0.373 | 1.9 to 2.5 s, 61 words | 1.2 s, 0 words | 2,654 MiB | 1.7 s |

Settings comparison, large-v3, one pass each, not batched, beam 5:

| Setting | Tears of Steel | Sintel | Big Buck Bunny (no speech) |
|---|---|---|---|
| Speech detection off | 45.5 s, 485 words, error rate 0.669 | 41.8 s, 322 words | 10.9 s, 124 words invented |
| Speech detection on | 6.5 s, 262 words, error rate 0.376 | 2.7 s, 61 words | 1.1 s, 0 words |
| Detection off, no carry-over of earlier text | 18.8 s, 370 words, error rate 0.310 | 18.7 s, 280 words | 3.7 s, 56 words invented |

Read from the transcripts: with detection on, Sintel lost real lines that the detection-off pass recovered ("This blade has a dark past. It has shed much innocent blood", "a kindred spirit", "A dangerous quest for a lone hunter"). With detection off, text was invented over music ("Thank you for watching", a repeated copyright line, a fiction disclaimer).

## Both models on one card

FP8 description model loaded (11,864 MiB idle) and speech-to-text run beside it: peak 17,679 MiB with large-v3, 15,183 MiB with large-v3-turbo. Speech speeds unchanged.

## Errors made during the session

1. The speech benchmark first failed to open audio files: the installed audio library (PyAV 19.1.0) no longer accepts an argument faster-whisper 1.2.1 passes. Fixed on the machine by loading the audio directly; the repository copy carries the same fix.
2. The settings comparison was started while the description model was loading. Both ran out of card memory. Rerun one at a time.
3. A leftover model process held 19.6 GB after its server was stopped and caused a second out-of-memory failure. Killed by process number.
4. The subtitle file was not found automatically because of a pattern error in the preparation script. Downloaded by name; pattern fixed in the repository copy.

About five minutes of rented time went on these.
