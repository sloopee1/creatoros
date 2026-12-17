# CreatorOS Phase 0, test E: scoring for speech-to-text and footage-description outputs. Test code.
# Usage:
#   python3 score.py stt  <reference.json> <hypotheses.json>      hypotheses: {"<line id>": "<model text>", ...}
#   python3 score.py desc <description_labels.json> <outputs.jsonl> outputs: one {"frame": "f_000.jpg", "text": "<model JSON>"} per line
import json, re, sys, collections
def norm(t): return re.sub(r"[^a-z0-9' ]+", ' ', t.lower().replace('\u2019', "'")).split()
def align(ref, hyp):
    # word-level edit distance with the list of errors
    n, m = len(ref), len(hyp); D = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1): D[i][0] = i
    for j in range(m + 1): D[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            D[i][j] = min(D[i - 1][j] + 1, D[i][j - 1] + 1, D[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1]))
    i, j, errs = n, m, []
    while i > 0 or j > 0:
        if i > 0 and j > 0 and D[i][j] == D[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1]):
            if ref[i - 1] != hyp[j - 1]: errs.append(('sub', ref[i - 1], hyp[j - 1]))
            i -= 1; j -= 1
        elif i > 0 and D[i][j] == D[i - 1][j] + 1: errs.append(('del', ref[i - 1], '')); i -= 1
        else: errs.append(('ins', '', hyp[j - 1])); j -= 1
    return D[n][m], errs[::-1]
def stt(ref_path, hyp_path):
    ref = {str(x['id']): x['text'] for x in json.load(open(ref_path))['lines']}; hyp = json.load(open(hyp_path))
    tot = err = 0; kinds = collections.Counter(); subs = collections.Counter(); names = collections.Counter()
    for k, t in ref.items():
        r, h = norm(t), norm(hyp.get(k, '')); e, errs = align(r, h); tot += len(r); err += e
        caps = {w.lower().strip(".,'\"") for w in re.findall(r"\b[A-Z][a-zA-Z']+", t)}
        for kind, a, b in errs:
            kinds[kind] += 1
            if kind == 'sub': subs[(a, b)] += 1
            if a in caps: names[(a, b)] += 1
    print(json.dumps({'reference_words': tot, 'errors': err, 'word_error_rate': round(err / max(1, tot), 4), 'by_kind': dict(kinds),
                      'top_substitutions': [f'{a}->{b} x{n}' for (a, b), n in subs.most_common(15)],
                      'errors_on_capitalised_words': [f'{a}->{b or "(dropped)"} x{n}' for (a, b), n in names.most_common(25)]}, indent=1))
def desc(lab_path, out_path):
    lab = {x['frame']: x for x in json.load(open(lab_path))}; res = collections.Counter(); sheet = []
    for line in open(out_path):
        o = json.loads(line); f = o['frame'].split('/')[-1]; L = lab.get(f)
        if not L: continue
        try: p = json.loads(o['text'][o['text'].index('{'): o['text'].rindex('}') + 1])
        except Exception: res['unparseable'] += 1; continue
        res['frames'] += 1
        for flag in ('logo', 'black_frame', 'credits'):
            if flag != 'logo' and L.get('flag_scoring'): continue
            res[f'{flag}_total'] += 1; res[f'{flag}_right'] += (bool(p.get(flag)) == bool(L[flag]))
            if L[flag]: res[f'{flag}_present'] += 1; res[f'{flag}_found'] += bool(p.get(flag))
            elif p.get(flag): res[f'{flag}_false_alarm'] += 1
        want = set(norm(L['on_screen_text'])); got = set(norm(str(p.get('on_screen_text', ''))))
        if want: res['text_frames'] += 1; res['text_words_wanted'] += len(want); res['text_words_found'] += len(want & got)
        elif got: res['text_invented'] += 1
        sheet.append({'frame': f, 'label_setting': L['setting'], 'model_setting': p.get('setting'), 'label_action': L['action'], 'model_action': p.get('action'),
                      'setting_verdict': '', 'action_verdict': '', 'hallucination': ''})
    json.dump(sheet, open('judge_sheet.json', 'w'), indent=1)
    print(json.dumps(dict(res), indent=1)); print('judge_sheet.json written: fill each verdict with right / partly / wrong, and hallucination with what was invented, if anything.')
if __name__ == '__main__':
    (stt if sys.argv[1] == 'stt' else desc)(sys.argv[2], sys.argv[3])
