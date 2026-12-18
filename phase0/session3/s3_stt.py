# CreatorOS Phase 0, session 3: speech-to-text on the 111 EP02 narration lines. Test code.
import json, os, time, wave, numpy as np
from faster_whisper import WhisperModel
def load(p):
    with wave.open(p) as w: return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
N = int(os.environ.get('NLINES', '111')); GLOSS = os.environ.get('GLOSS', '')
res = []
for name in ['large-v3', 'large-v3-turbo']:
    t = time.time(); m = WhisperModel(name, device='cuda', compute_type='float16'); load_s = round(time.time() - t, 1)
    cfgs = [('plain', dict(vad_filter=False, condition_on_previous_text=False)), ('vad', dict(vad_filter=True, condition_on_previous_text=False))]
    if GLOSS: cfgs.append(('glossary', dict(vad_filter=False, condition_on_previous_text=False, initial_prompt=GLOSS)))
    for label, kw in cfgs:
        hyp = {}; t = time.time(); dur = 0.0
        for i in range(N):
            a = load(f'/w/n16/{i}.wav'); dur += len(a) / 16000
            segs, _ = m.transcribe(a, language='en', beam_size=5, **kw); hyp[str(i)] = ' '.join(s.text.strip() for s in segs)
        w = time.time() - t
        json.dump(hyp, open(f'/w/out/stt_{name}_{label}.json', 'w'))
        r = {'model': name, 'cfg': label, 'audio_s': round(dur, 1), 'wall_s': round(w, 1), 'speed_x': round(dur / w, 1), 'load_s': load_s}
        res.append(r); print(r, flush=True)
    del m
json.dump(res, open('/w/out/stt_runs.json', 'w'), indent=1); print('STT_DONE', flush=True)
