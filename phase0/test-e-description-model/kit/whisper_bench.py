# CreatorOS Phase 0: speech-to-text speed, memory and word error rate on a rented card. Test code.
import os, re, time, json, wave, threading, subprocess, gc
from faster_whisper import WhisperModel, BatchedInferencePipeline
OUT = '/w/out'; FILMS = ['tos', 'sintel', 'bbb']; REPS = int(os.environ.get('REPS', '3'))
peak = {'v': 0}; stop = {'v': False}
def gpu_mem():
    try: return int(subprocess.check_output(['nvidia-smi', '--query-gpu=memory.used', '--format=csv,noheader,nounits']).decode().split()[0])
    except Exception: return -1
def mon():
    while not stop['v']:
        peak['v'] = max(peak['v'], gpu_mem()); time.sleep(0.5)
def dur(p):
    with wave.open(p) as w: return w.getnframes() / w.getframerate()
def load(p):
    import numpy as np
    with wave.open(p) as w: return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
def norm(t):
    return re.sub(r"[^a-z0-9' ]+", ' ', t.lower().replace('\u2019', "'")).split()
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
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / max(1, len(ref))
ref = srt_words('/w/tos_en.srt') if os.path.exists('/w/tos_en.srt') else None
res = {'gpu_mem_before_mib': gpu_mem(), 'ref_words_tos': len(ref) if ref else None, 'models': []}
threading.Thread(target=mon, daemon=True).start()
for name in ['large-v3', 'large-v3-turbo']:
    m = {'model': name, 'runs': []}
    try:
        t0 = time.time(); model = WhisperModel(name, device='cuda', compute_type='float16'); bp = BatchedInferencePipeline(model=model)
        m['load_s'] = round(time.time() - t0, 1)
        for rep in range(1, REPS + 1):
            for f in FILMS:
                p = f'/w/audio/{f}.wav'; peak['v'] = 0; t = time.time()
                segs, info = bp.transcribe(load(p), batch_size=16, language='en')
                text = ' '.join(s.text.strip() for s in segs); w = time.time() - t; d = dur(p)
                r = {'film': f, 'rep': rep, 'audio_s': round(d, 1), 'wall_s': round(w, 2), 'speed_x': round(d / w, 1), 'words': len(norm(text)), 'peak_gpu_mib': peak['v']}
                if f == 'tos' and ref: r['wer_vs_subtitles'] = round(wer(ref, norm(text)), 4)
                m['runs'].append(r); print(name, r, flush=True)
                if rep == 1: open(f'{OUT}/whisper_{name}_{f}.txt', 'w').write(text)
        del bp, model; gc.collect(); time.sleep(3)
    except Exception as e:
        m['error'] = repr(e)[:400]; print('ERROR', name, m['error'], flush=True)
    res['models'].append(m)
stop['v'] = True
json.dump(res, open(f'{OUT}/whisper.json', 'w'), indent=1)
print('WHISPER_DONE', flush=True)
