"""Break one safety or recovery rule at a time and check that a test notices. python phase11/mutate.py"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
A, P, F = "creatoros/acquisition/", "creatoros/policy.py", "clip-fetcher/clip-fetcher.ps1"
M = [
    (A + "rights.py", 'if "nc" in code.split("-")', "if False", "acq"),
    (A + "rights.py", 'if "sa" in code.split("-")', "if False", "acq"),
    (A + "rights.py", "if not url:", "if False:", "acq"),
    (A + "rights.py", 'if (f.get("restrictions") or "").strip():', "if False:", "acq"),
    (A + "rights.py", 'if code == "by" and not owner:', "if False:", "acq"),
    (A + "sources.py", 'if u.scheme != "https" or u.hostname not in HOSTS', 'if u.scheme != "https"', "acq"),
    (A + "runs.py", 'if media not in src.media or not source_ready(conn, sid):', "if media not in src.media:", "acq"),
    (A + "runs.py", 'if f["status"] == "done":', "if False:", "acq"),
    (A + "runs.py", 'or ("" if f["rights"]["allowed"] else "rights: " + f["rights"]["why"])', 'or ""', "acq"),
    (A + "runs.py", "only=broken)\n    conn.execute(\"update acquisition_run set status = 'sourcing'", "only={b['id']: [] for b in beats if b['kind'] == 'N'})\n    conn.execute(\"update acquisition_run set status = 'sourcing'", "acq"),
    (A + "runs.py", 'or policy._stop_switch_engaged(conn, run["channel_id"])', "", "acq"),
    (A + "runs.py", 'a["rights_basis"] == "commentary_claim" and a["verification"] != "rejected" or not', "not", "acq"),
    (A + "need.py", "([] if called else", "(", "acq"),
    (A + "visuals.py", 'if spec["treatment"] == "bite":', "if False:", "acq"),
    (P, 'if str(r["channel_id"]) != str(ctx.get("channel_id")):', "if False:", "acq"),
    (P, 'if r is None or r["status"] not in ("sourcing", "producing"):', "if r is None:", "acq"),
    (F, "'unsupported_extractor', 'bot_verification', 'po_token_missing')", "'unsupported_extractor', 'po_token_missing')", "ps"),
    (F, "if ((From-Iso $script:S.cooldown_until) -gt (Now-Utc)) { return 'paused' }", "", "ps"),
    (F, "if ($script:S.strikes -ge $Cfg.breaker_after)", "if ($false)", "ps"),
    (F, "if (-not (Test-Tool $new.exe)) {", "if ($false) {", "ps"),
    (F, "'--ignore-config', '--no-plugin-dirs', '--no-cookies',", "'--ignore-config',", "ps"),
]
T = {"acq": "tests/test_acquisition.py", "ps": "tests/test_clip_fetcher.py"}
missed = 0
todo = [m for m in M if m[3] and (len(sys.argv) < 2 or sys.argv[1] in m[1])]
for path, old, new, t in todo:
    f = ROOT / path
    src = f.read_text()
    old = old.replace("if ($script:S.strikes", "elseif ($script:S.strikes") if "breaker_after" in old else old
    new = "elseif ($false)" if "breaker_after" in old else new
    assert src.count(old) >= 1, (path, old)
    f.write_text(src.replace(old, new, 1))
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", T[t]], cwd=ROOT, capture_output=True, text=True, timeout=600)
    finally:
        f.write_text(src)
    ok = r.returncode == 1
    missed += not ok
    print("caught" if ok else "MISSED", path, "|", old[:70], flush=True)
print(f"{len(todo) - missed} of {len(todo)} caught")
