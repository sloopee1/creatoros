"""plan.py + voiced line lengths + shot boundaries -> script.txt in CreatorOS beat syntax."""
import json, pathlib, re, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from plan import SEQ, SRC, T
H = pathlib.Path(__file__).parent
R, X = json.loads((H / "reels.json").read_text()), json.loads((H / "extra.json").read_text())
DUR = json.loads((H / "durations.json").read_text())
TEXT = dict(x.split("|", 1) for x in (H / "lines.txt").read_text().splitlines())
RINGS = {"O253.0": "(0.32,0.42,0.30)", "C800.9": "(0.39,0.84,0.17)", "V649.0": "(0.50,0.52,0.40)", "U690.0": "(0.28,0.45,0.33)"}
key = lambda i: re.sub(r"[^A-Za-z0-9_]", "_", i)            # noqa: E731
CUTS = {}
for k, v in R.items():
    c = [float(x) for x in (H / "shots" / f"{SRC[k][0]}.txt").read_text().split()]
    CUTS[k] = sorted(set(c + [m[2] for m in v["map"]] + [v["dur"]]))


def reel(k, t):
    for a, b, o in R[k]["map"]:
        if a - .02 <= t <= b + .02:
            return o + t - a
    raise SystemExit(f"{k}{t} is not in the cut footage")


def shot(k, t):
    r = reel(k, t)
    c = CUTS[k]
    a = max([x for x in c if x <= r + .02], default=0.0)
    b = min([x for x in c if x > r + .02], default=R[k]["dur"])
    return a + .06, b - .08


used, notes = {}, []


def footage(i, toks):
    import copy
    u, m = copy.deepcopy(used), len(notes)
    r = _footage(i, toks, True)
    if any('SHORT' in x or 'slow' in x for x in notes[m:]):          # too few usable shots: use every one listed
        used.clear(); used.update(u); del notes[m:]
        r = _footage(i, toks, False)
    return r


def _footage(i, toks, thin):
    need = DUR[i] + .2
    P = []
    n = max(1, int(need / (1.9 if i[0] == "h" else 2.3) + .5))     # about 2 s a shot in the hook, 2.3 s or more after it
    if thin and len(toks) > n + 1:
        keep = {round(j * (len(toks) - 1) / n) for j in range(n + 1)}
        toks = [t for j, t in enumerate(toks) if j in keep or t.startswith("freeze:")]
    for t in toks:
        fr = t.startswith("freeze:")
        k, s = T(t.split(":")[-1])
        if fr:
            P.append({"k": k, "a": reel(k, s), "len": 3.1 if i == "b10" else 2.4, "fr": f"{k}{s:.1f}"})
            continue
        a, b = shot(k, s)
        for x, y in sorted(used.get(k, [])):                 # never show the same moment twice
            if x < b and y > a:
                if y - a < b - x:
                    a = y + .02
                else:
                    b = x - .02
        if b - a < .55:
            notes.append(f"{i}: {t} has only {b - a:.2f} s left, dropped")
            continue
        c = reel(k, s)
        clash = [p for p in P if p["k"] == k and "fr" not in p and p["a"] < b and p["b"] > a]
        if clash:                                              # two picks from one shot: split it, or keep only the first
            p = clash[-1]
            mid = (p["c"] + c) / 2
            if len(clash) > 1 or not (p["a"] + .8 < mid < b - .8 and c > p["c"]):
                notes.append(f"{i}: {t} repeats the shot before it, dropped")
                continue
            p["b"], a = mid - .01, mid + .01
        P.append({"k": k, "a": a, "b": b, "c": c})
    fixed = sum(p["len"] for p in P if "fr" in p)
    mv = [p for p in P if "fr" not in p]
    cap = 1.0
    while True:
        tot = fixed + sum(min(p["b"] - p["a"], cap) for p in mv)
        if tot >= need or cap > 9:
            break
        cap += .05
    if tot < need:
        notes.append(f"{i}: {need - tot:.2f} s SHORT (cap {cap:.1f})")
    out, left = [], need
    for p in P:
        if left <= .02:
            break
        if "fr" in p:
            out.append(f"freeze:{key(R[p['k']]['id'])}@{p['a']:.2f}-{p['a'] + p['len'] + .6:.2f}{RINGS.get(p['fr'], "")}")
            left -= p["len"] + (.6 if p is P[-1] else 0)
            used.setdefault(p["k"], []).append((p["a"], p["a"] + .05))
            continue
        d = min(p["b"] - p["a"], cap)
        a = min(max(p["a"], p["c"] - d * .4), p["b"] - d)
        out.append(f"{key(R[p['k']]['id'])}@{a:.2f}-{a + d:.2f}")
        used.setdefault(p["k"], []).append((a, a + d))
        left -= d
    if cap > 3.6:
        notes.append(f"{i}: slow, {cap:.1f} s shots")
    return ",".join(out)


def bite(i, s):
    _, k, a, b, mute, hold = s
    for M, k2 in ((R, k), (X, k), (X, k + "2")):
        for x, y, o in M.get(k2, {"map": []})["map"]:
            if x <= a + 1e-3 and b <= y:
                f = lambda t: f"{o + t - x:.2f}"             # noqa: E731
                if M is R:
                    used.setdefault(k, []).append((o + a - x, o + b - x))
                m = f" mute={f(float(mute.split('-')[0]))}-{f(float(mute.split('-')[1]))}" if mute else ""
                m += f" hold={f(hold)}" if hold else ""
                return f"B[id={i} from={key(M[k2]['id'])} at={f(a)}-{f(b)}{m}]: {i[2:]}"
    raise SystemExit(f"{i} not cut")


q = lambda v: '"' + str(v) + '"'                             # noqa: E731
L = {i: None for i, _ in SEQ}
for i, s in SEQ:
    if s[0] == "bite":
        L[i] = bite(i, s)
for i, s in SEQ:
    if s[0] == "footage":
        L[i] = f'N[footage id={i} ranges="{footage(i, s[1])}"]: {TEXT[i]}'
    elif s[0] == "card":
        L[i] = f"C[title_card id={i} sound=hit label={q(s[2])}]: {s[1]}"
    elif s[0] == "graphic":
        kv = " ".join(f"{a}={q(b)}" for a, b in s[2].items())
        L[i] = f"N[{s[1]} id={i} {kv}]: {TEXT[i]}" if i in TEXT else f"C[case_card id={i} sound=hit {kv}]: {i}"
(H / "script.txt").write_text("TITLE: Doakes Was Right About Dexter All Along\n" + "\n".join(L[i] for i, _ in SEQ) + "\n")
print("\n".join(notes))
