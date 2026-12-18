# Speech-to-text on the EP02 narration set (111 lines, 2,429 words by the scorer's count, 962.6 s of audio)

Reference: the script text the narration was generated from (ElevenLabs voice). Clean studio speech only, so this measures the easy case.
Model: faster-whisper 1.2.1, float16, beam 5, English, each line transcribed separately, no carry-over of earlier text.
Scored with `test-e-description-model/eval/score.py` on the machine. Copied by hand from its output.

| Model | Setting | Word errors | Word error rate | Speed (times real time) | Name errors |
|---|---|---|---|---|---|
| large-v3 | plain | 47 (39 substituted, 6 dropped, 2 added) | 1.93% | 17.0 | Debra→Deborah x5, Charley→Charlie x2, LaGuerta→LaGuerda / LaGuardia x3, Doakes→Doak x1, Screen Rant→ScreenRant x1 |
| large-v3 | speech detector on | 48 | 1.98% | 9.9 | same as plain |
| large-v3 | plain plus a glossary of the episode's names | 36 (29 substituted, 5 dropped, 2 added) | 1.48% | 5.7 | none |

About a third of the substitutions are number formatting (five→5 x3, fifteen→15 x3, one→1, four→4, three→3, seven→7 x2), which a normaliser would remove. Speed was measured while the description model ran beside it on the same card.

Glossary: a list of the 22 character and place names used in the episode, passed to the model as context (`initial_prompt`). In production the script is written by the system, so this list is free. It removed every name error. Its slower speed here is because the second description run was on the card at the same time. Remaining errors are number formatting, British vs US spelling (favour→favor x2) and a few real mishearings (mistakes→steaks, bloodwork→work).

| Model | Setting | Word errors | Word error rate | Speed (times real time) | Name errors |
|---|---|---|---|---|---|
| large-v3-turbo | plain | 43 | 1.77% | 34.4 | Debra→Deborah x2, Charley→Charlie x2, LaGuerta x3 |
| large-v3-turbo | speech detector on | 44 | 1.81% | 30.4 | same as plain |
| large-v3-turbo | plain plus glossary | 41 | 1.69% | 36.2 | Charley→Charlie x1 |

Full outputs and per-setting score files: `raw/out/` (checksum of the downloaded bundle 06b6d8b5…).
