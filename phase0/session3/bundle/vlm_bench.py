# CreatorOS Phase 0: footage-description model speed, memory and repeatability on a rented card. Test code.
import os, json, time, base64, glob, threading, subprocess, urllib.request, concurrent.futures as cf
URL = os.environ.get('VLM_URL', 'http://127.0.0.1:8000/v1/chat/completions'); MODEL = os.environ.get('VLM_MODEL', 'vlm')
CONC = int(os.environ.get('CONC', '32')); REPS = int(os.environ.get('REPS', '3')); FR = os.environ.get('FRAMES', '/w/frames'); OUT = os.environ.get('OUT', '/w/out')
KEYS = ['setting', 'action', 'on_screen_text', 'logo', 'black_frame', 'credits']
PROMPT = ('You are indexing footage for a video editor. Look at this frame and answer with one JSON object only, no other text, with these keys: '
          '"setting" (where the scene is, up to 12 words), "action" (what is happening, up to 20 words), '
          '"on_screen_text" (any readable text in the frame, or an empty string), '
          '"logo" (true if a company or channel logo or watermark is visible), '
          '"black_frame" (true if the frame is black or nearly black), '
          '"credits" (true if the frame shows opening or closing credits).')
peak = {'v': 0}; stop = {'v': False}
def gpu_mem():
    try: return int(subprocess.check_output(['nvidia-smi', '--query-gpu=memory.used', '--format=csv,noheader,nounits']).decode().split()[0])
    except Exception: return -1
def mon():
    while not stop['v']:
        peak['v'] = max(peak['v'], gpu_mem()); time.sleep(0.5)
def ask(path):
    b = base64.b64encode(open(path, 'rb').read()).decode()
    body = {'model': MODEL, 'temperature': 0, 'seed': 0, 'max_tokens': 220, 'messages': [{'role': 'user', 'content': [
        {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + b}}, {'type': 'text', 'text': PROMPT}]}]}
    t = time.time()
    try:
        req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
        j = json.load(urllib.request.urlopen(req, timeout=600))
        u = j.get('usage') or {}
        return {'ok': True, 'text': j['choices'][0]['message']['content'], 'lat': time.time() - t, 'pt': u.get('prompt_tokens', 0), 'ct': u.get('completion_tokens', 0)}
    except Exception as e:
        return {'ok': False, 'text': '', 'err': repr(e)[:200], 'lat': time.time() - t, 'pt': 0, 'ct': 0}
def parse(t):
    t = t.strip()
    if t.startswith('```'): t = t.strip('`'); t = t[4:] if t.lower().startswith('json') else t
    try:
        d = json.loads(t[t.index('{'): t.rindex('}') + 1])
        return d if all(k in d for k in KEYS) else None
    except Exception: return None
def pct(a, q): a = sorted(a); return round(a[min(len(a) - 1, int(len(a) * q))], 2) if a else None
frames = sorted(glob.glob(FR + '/*/*.jpg'))
yavg = {}
for film in sorted({os.path.basename(os.path.dirname(f)) for f in frames}):
    fl = sorted(glob.glob(f'{FR}/{film}/*.jpg')); p = f'{FR}/{film}.yavg'
    if os.path.exists(p):
        vals = [float(x) for x in open(p).read().split()]
        if len(vals) == len(fl): yavg.update(dict(zip(fl, vals)))
print('frames', len(frames), 'with brightness', len(yavg), flush=True)
for f in frames[:4]: ask(f)
threading.Thread(target=mon, daemon=True).start()
res = {'frames': len(frames), 'concurrency': CONC, 'reps': [], 'gpu_mem_idle_mib': gpu_mem()}
outs = []
for rep in range(1, REPS + 1):
    peak['v'] = 0; t0 = time.time()
    with cf.ThreadPoolExecutor(CONC) as ex: r = list(ex.map(ask, frames))
    wall = time.time() - t0; ok = [x for x in r if x['ok']]; pr = [parse(x['text']) for x in r]
    res['reps'].append({'rep': rep, 'wall_s': round(wall, 1), 'shots_per_hour': round(len(frames) / wall * 3600), 'errors': len(r) - len(ok),
                        'json_ok': sum(1 for p in pr if p), 'lat_p50_s': pct([x['lat'] for x in ok], 0.5), 'lat_p95_s': pct([x['lat'] for x in ok], 0.95),
                        'prompt_tokens': sum(x['pt'] for x in r), 'completion_tokens': sum(x['ct'] for x in r), 'peak_gpu_mib': peak['v']})
    print(res['reps'][-1], flush=True); outs.append((r, pr))
stop['v'] = True
n = len(frames)
if len(outs) > 1 and n:
    res['same_text_all_reps'] = round(sum(1 for i in range(n) if len({o[0][i]['text'] for o in outs}) == 1) / n, 4)
    for k in KEYS:
        res['same_' + k] = round(sum(1 for i in range(n) if all(o[1][i] for o in outs) and len({json.dumps(o[1][i][k]) for o in outs}) == 1) / n, 4)
p1 = outs[0][1] if outs else []
res['flag_counts'] = {k: sum(1 for p in p1 if p and p[k] is True) for k in ['logo', 'black_frame', 'credits']}
res['with_text'] = sum(1 for p in p1 if p and str(p['on_screen_text']).strip())
if yavg:
    dark = [i for i, f in enumerate(frames) if yavg.get(f, 255) < 20]; said = [i for i, p in enumerate(p1) if p and p['black_frame'] is True]
    res['black_frame_check'] = {'truly_dark_frames_brightness_under_20': len(dark), 'model_said_black': len(said), 'both': len(set(dark) & set(said))}
with open(OUT + '/vlm_rep1.jsonl', 'w') as fh:
    for f, x in zip(frames, outs[0][0] if outs else []): fh.write(json.dumps({'frame': f.replace(FR + '/', ''), 'text': x['text'], 'yavg': yavg.get(f)}) + '\n')
json.dump(res, open(OUT + '/vlm.json', 'w'), indent=1)
print(json.dumps(res), flush=True); print('VLM_DONE', flush=True)
