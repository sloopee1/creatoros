# CreatorOS Phase 0, session 3: score footage descriptions against the 120 labelled EP02 frames. Test code.
# Flags and on-screen text are scored by rule. Setting and action are judged for meaning by a text-only
# call to the same served model, and a fixed random sample is printed for a person to check the judge.
import json, os, random, re, sys, urllib.request, concurrent.futures as cf, collections
LAB = json.load(open('/w/in/description_labels.json')); OUTP = sys.argv[1]; TAG = sys.argv[2]
URL = 'http://127.0.0.1:8000/v1/chat/completions'
def parse(t):
    t = t.strip()
    try: return json.loads(t[t.index('{'): t.rindex('}') + 1])
    except Exception: return None
out = {}
for line in open(OUTP):
    o = json.loads(line); out[o['frame'].split('/')[-1]] = parse(o['text'])
rows = [(L, out.get(L['frame'])) for L in LAB]
res = {'tag': TAG, 'frames': len(rows), 'parsed': sum(1 for _, o in rows if o), 'kinds': dict(collections.Counter(str(L.get('kind')) for L, _ in rows))}
scored = [(L, o) for L, o in rows if o and 'transition' not in str(L.get('kind', ''))]
for k in ['logo', 'black_frame', 'credits']:
    tp = sum(1 for L, o in scored if L[k] and o.get(k) is True); fn = sum(1 for L, o in scored if L[k] and o.get(k) is not True)
    fp = sum(1 for L, o in scored if not L[k] and o.get(k) is True); tn = len(scored) - tp - fn - fp
    res['flag_' + k] = {'labelled_true': tp + fn, 'found': tp, 'missed': fn, 'false_alarms': fp, 'agreement': round((tp + tn) / max(1, len(scored)), 4)}
def words(t): return set(re.sub(r'[^a-z0-9 ]+', ' ', str(t).lower()).split())
lt = [(L, o) for L, o in scored if str(L['on_screen_text']).strip()]
res['text_frames_labelled'] = len(lt)
res['text_reported_when_present'] = sum(1 for L, o in lt if str(o.get('on_screen_text', '')).strip())
res['text_share_of_label_words_read'] = round(sum(len(words(L['on_screen_text']) & words(o.get('on_screen_text', ''))) / max(1, len(words(L['on_screen_text']))) for L, o in lt) / max(1, len(lt)), 3)
res['text_reported_when_absent'] = sum(1 for L, o in scored if not str(L['on_screen_text']).strip() and str(o.get('on_screen_text', '')).strip())
def judge(pair):
    L, o = pair
    q = ('Two descriptions of the same video frame follow. The REFERENCE was written by a person looking at the frame and is correct. '
         'Judge the CANDIDATE against it. Wording may differ; judge meaning.\n'
         f'REFERENCE setting: {L["setting"]}\nREFERENCE action: {L["action"]}\n'
         f'CANDIDATE setting: {o.get("setting")}\nCANDIDATE action: {o.get("action")}\n'
         'Answer with one JSON object only: {"setting_match": true or false, "action_match": true or false, "contradiction": true or false}. '
         'setting_match: the candidate names the same kind of place. action_match: the candidate describes the same thing happening. '
         'contradiction: the candidate states something specific that the reference shows to be wrong.')
    body = {'model': 'vlm', 'temperature': 0, 'seed': 0, 'max_tokens': 60, 'messages': [{'role': 'user', 'content': q}]}
    try:
        j = json.load(urllib.request.urlopen(urllib.request.Request(URL, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'}), timeout=300))
        return parse(j['choices'][0]['message']['content'])
    except Exception: return None
with cf.ThreadPoolExecutor(16) as ex: verdicts = list(ex.map(judge, scored))
ok = [(L, o, v) for (L, o), v in zip(scored, verdicts) if v]
res['judged'] = len(ok)
for k in ['setting_match', 'action_match', 'contradiction']: res['judge_' + k] = round(sum(1 for *_, v in ok if v.get(k) is True) / max(1, len(ok)), 4)
res['judge_bits_setting_action_contradiction'] = ' '.join(f"{L['frame'][2:5]}:{int(v.get('setting_match') is True)}{int(v.get('action_match') is True)}{int(v.get('contradiction') is True)}" for L, o, v in ok)
json.dump(res, open(f'/w/out/desc_score_{TAG}.json', 'w'), indent=1); print(json.dumps(res))
random.seed(1217); sample = random.sample(ok, min(int(os.environ.get('SAMPLE', '24')), len(ok)))
with open(f'/w/out/desc_sample_{TAG}.txt', 'w') as fh:
    for L, o, v in sample:
        fh.write(f"{L['frame'][2:5]} J={int(v.get('setting_match') is True)}{int(v.get('action_match') is True)}{int(v.get('contradiction') is True)} | REF {L['setting']} / {L['action']} | GOT {o.get('setting')} / {o.get('action')}\n")
print('DESC_SCORE_DONE')
