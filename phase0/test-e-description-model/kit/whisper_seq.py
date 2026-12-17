# CreatorOS Phase 0: speech-to-text settings comparison (speech detection on or off, context on or off). Test code.
import re, time, json, wave, numpy as np
from faster_whisper import WhisperModel
def load(p):
    with wave.open(p) as w: return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
def norm(t): return re.sub(r"[^a-z0-9' ]+", ' ', t.lower().replace('\u2019', "'")).split()
def srt_words(p):
    out = []
    for line in open(p, encoding='utf-8', errors='ignore'):
        s = line.strip().lstrip('\ufeff')
        if not s or s.isdigit() or '-->' in s: continue
        out.append(re.sub(r'<[^>]*>|\{[^}]*\}', ' ', s))
    return norm(' '.join(out))
def wer(ref, hyp):
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1): cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / max(1, len(ref))
ref = srt_words('/w/tos_en.srt'); res = []
m = WhisperModel('large-v3', device='cuda', compute_type='float16')
for label, kw in [('seq_no_vad', dict(vad_filter=False)), ('seq_vad', dict(vad_filter=True)), ('seq_no_vad_no_context', dict(vad_filter=False, condition_on_previous_text=False))]:
    for f in ['tos', 'sintel', 'bbb']:
        a = load(f'/w/audio/{f}.wav'); t = time.time()
        segs, info = m.transcribe(a, language='en', beam_size=5, **kw); text = ' '.join(s.text.strip() for s in segs); w = time.time() - t
        r = {'mode': label, 'film': f, 'wall_s': round(w, 1), 'speed_x': round(len(a) / 16000 / w, 1), 'words': len(norm(text))}
        if f == 'tos': r['wer_vs_subtitles'] = round(wer(ref, norm(text)), 4)
        res.append(r); print(r, flush=True); open(f'/w/out/whisper_{label}_{f}.txt', 'w').write(text)
json.dump(res, open('/w/out/whisper_seq.json', 'w'), indent=1); print('SEQ_DONE', flush=True)
