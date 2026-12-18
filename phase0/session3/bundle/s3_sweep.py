# CreatorOS Phase 0, session 3: speech-detector and hallucination settings on open-licence film audio. Test code.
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
base = dict(language='en', beam_size=5, condition_on_previous_text=False)
cfgs = [
 ('vad_default', dict(vad_filter=True)),
 ('vad_loose', dict(vad_filter=True, vad_parameters=dict(threshold=0.25, min_silence_duration_ms=800, speech_pad_ms=600))),
 ('vad_very_loose', dict(vad_filter=True, vad_parameters=dict(threshold=0.10, min_silence_duration_ms=1500, speech_pad_ms=800))),
 ('novad_filters', dict(vad_filter=False, no_speech_threshold=0.5, log_prob_threshold=-0.8, compression_ratio_threshold=2.0)),
 ('novad_halluc_skip', dict(vad_filter=False, word_timestamps=True, hallucination_silence_threshold=2.0)),
 ('vad_loose_halluc_skip', dict(vad_filter=True, vad_parameters=dict(threshold=0.25, min_silence_duration_ms=800, speech_pad_ms=600), word_timestamps=True, hallucination_silence_threshold=2.0)),
]
for label, kw in cfgs:
    row = {'cfg': label}
    for f in ['tos', 'bbb']:
        a = load(f'/w/audio/{f}.wav'); t = time.time()
        try:
            segs, _ = m.transcribe(a, **base, **kw); text = ' '.join(s.text.strip() for s in segs)
        except Exception as e:
            row[f + '_error'] = repr(e)[:160]; continue
        row[f + '_words'] = len(norm(text)); row[f + '_s'] = round(time.time() - t, 1)
        if f == 'tos': row['tos_wer'] = round(wer(ref, norm(text)), 4)
        open(f'/w/out/sweep_{label}_{f}.txt', 'w').write(text)
    res.append(row); print(row, flush=True)
json.dump({'reference_words': len(ref), 'rows': res}, open('/w/out/sweep.json', 'w'), indent=1); print('SWEEP_DONE', flush=True)
