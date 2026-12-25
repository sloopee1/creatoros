"""Keeps the clip store up to date: every new video in the clip folders is transcribed on this PC and becomes searchable.
It has no internet access, reads the video folders only, and writes only inside clip-store."""
import datetime as dt, glob, json, os, re, subprocess, sys, time
import numpy as np
D = os.path.dirname(os.path.abspath(__file__)); HQ = os.environ.get("HQ", "/hq"); MODEL = os.environ.get("MODEL", "/model"); R = 16000
sys.path.insert(0, D)
NOT_ENGLISH = ("arcrecap",)                       # Japanese dialogue: this model only knows English

def write(path, obj):
    with open(path + ".tmp", "w", encoding="utf-8") as f: json.dump(obj, f, indent=1)
    os.replace(path + ".tmp", path)

def read(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except FileNotFoundError: return default

def videos():
    out = {}
    for f in sorted(glob.glob(f"{HQ}/tvclips/**/*.mp4", recursive=True)):
        rel = os.path.relpath(f, HQ).replace("\\", "/"); m = re.fullmatch(r"([\w-]{11})\.mp4", os.path.basename(f))
        if m and re.search(r"/src[^/]*/|/library/", "/" + rel) and os.path.getsize(f) > 50000 and time.time() - os.path.getmtime(f) > 60: out.setdefault(m[1], rel)
    return out

def length(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], capture_output=True, text=True)
    return float(r.stdout) if r.returncode == 0 and r.stdout.strip() else 0.0

_rec = None
def recogniser():
    global _rec
    if _rec is None:
        import sherpa_onnx as so
        m = MODEL + "/"
        _rec = so.OfflineRecognizer.from_transducer(encoder=m + "encoder.int8.onnx", decoder=m + "decoder.int8.onnx", joiner=m + "joiner.int8.onnx", tokens=m + "tokens.txt", num_threads=int(os.environ.get("THREADS", "3")), model_type="nemo_transducer")
    return _rec

def transcribe(path):
    """Spoken sentences as [start, stop, text]. Sound is read a little at a time, so a four-hour video needs no more memory than a short one."""
    p = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(R), "-f", "s16le", "-"], stdout=subprocess.PIPE)
    rec, L, buf, at, full = recogniser(), [], np.zeros(0, np.float32), 0, R * 25
    while True:
        raw = p.stdout.read((full - len(buf)) * 2)
        buf = np.concatenate([buf, np.frombuffer(raw[:len(raw) // 2 * 2], np.int16).astype(np.float32) / 32768])
        if not len(buf): break
        cut = len(buf)
        if cut == full:                           # cut at the quietest moment of the last 6 s, so no word is split
            e = np.convolve((buf[-6 * R:].reshape(-1, 160) ** 2).mean(1), np.ones(15) / 15, "valid"); cut = full - 6 * R + (int(e.argmin()) + 7) * 160
        st = rec.create_stream(); st.accept_waveform(R, buf[:cut]); rec.decode_stream(st); cur = None
        for t, s in zip(st.result.tokens, st.result.timestamps):
            cur = cur or [s, s, ""]; cur[2] += t; cur[1] = s
            if t.strip() and t.strip() in ".?!": L.append([round(at / R + cur[0], 2), round(at / R + cur[1] + .3, 2), cur[2].strip()]); cur = None
        if cur: L.append([round(at / R + cur[0], 2), round(at / R + cur[1] + .3, 2), cur[2].strip()])
        at += cut; buf = buf[cut:]
    if p.wait() or not at: raise RuntimeError("the sound could not be read")
    return L, at / R

def sync():
    """Puts every video held into the catalogue. Returns the ids still to transcribe, new downloads first."""
    cat = read(f"{D}/catalogue.json", {"held": {}, "official": {}}); known = {k: v for s in cat["official"].values() for k, v in s.items()}
    fails = read(f"{D}/failed.json", {}); have = videos(); new = [k for k in have if k not in cat["held"]]
    for k in new:
        v = dict(known.get(k) or {"id": k, "title": f"{have[k].split('/')[1]} clip {k}", "channel": None, "published": None})
        cat["held"][k] = {**v, "seconds": round(length(f"{HQ}/{have[k]}")), "file": have[k], "added": dt.datetime.now(dt.timezone.utc).isoformat()}
    if new: write(f"{D}/catalogue.json", cat)
    todo = [k for k in cat["held"] if k in have and not os.path.exists(f"{D}/transcripts/{k}.json") and fails.get(k, 0) < 3 and not any(x in have[k] for x in NOT_ENGLISH)]
    return cat, have, sorted(todo, key=lambda k: ("added" not in cat["held"][k], cat["held"][k]["seconds"])), bool(new)

def rebuild():
    import page, store
    store.build(); page.build()

def once():
    """One video at most. True if there was something to do."""
    cat, have, todo, changed = sync()
    if todo:
        k = todo[0]; status(cat, todo, "transcribing " + cat["held"][k]["title"])
        try:
            L, s = transcribe(f"{HQ}/{have[k]}"); os.makedirs(f"{D}/transcripts", exist_ok=True); write(f"{D}/transcripts/{k}.json", {"id": k, "seconds": s, "lines": L}); changed = True
        except Exception as e:                    # one bad file must not stop the rest
            f = read(f"{D}/failed.json", {}); f[k] = f.get(k, 0) + 1; write(f"{D}/failed.json", f); print("failed", k, e, flush=True)
    if changed: rebuild()
    status(cat, todo[1:], "up to date" if len(todo) < 2 else "working")
    return bool(todo)

def status(cat, todo, doing):
    write(f"{D}/status.json", {"at": dt.datetime.now(dt.timezone.utc).isoformat(), "doing": doing, "clips": len(cat["held"]), "waiting": len(todo), "failed": read(f"{D}/failed.json", {})})

if __name__ == "__main__":
    if "once" in sys.argv: once(); sys.exit()
    while True:
        if not once():
            if _rec is not None: os.execv(sys.executable, [sys.executable, *sys.argv])     # nothing left: start afresh to give the model's memory back
            time.sleep(60)
