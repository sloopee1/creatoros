# Speech-to-text on the EP02 narration set (111 lines, 2,429 words by the scorer's count, 962.6 s of audio)

Reference: the script text the narration was generated from (ElevenLabs voice). Clean studio speech only, so this measures the easy case.
Model: faster-whisper 1.2.1, float16, beam 5, English, each line transcribed separately, no carry-over of earlier text.
Scored with `test-e-description-model/eval/score.py` on the machine. Copied by hand from its output.

| Model | Setting | Word errors | Word error rate | Speed (times real time) | Name errors |
|---|---|---|---|---|---|
| large-v3 | plain | 47 (39 substituted, 6 dropped, 2 added) | 1.93% | 17.0 | Debra→Deborah x5, Charley→Charlie x2, LaGuerta→LaGuerda / LaGuardia x3, Doakes→Doak x1, Screen Rant→ScreenRant x1 |
| large-v3 | speech detector on | 48 | 1.98% | 9.9 | same as plain |

About a third of the substitutions are number formatting (five→5 x3, fifteen→15 x3, one→1, four→4, three→3, seven→7 x2), which a normaliser would remove. Speed was measured while the description model ran beside it on the same card.

Further rows (glossary, turbo) are added below if they finish before the machine stops.
