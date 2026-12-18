"""Phase 3 deliberate-breakage round. Each mutant breaks one production safeguard; the tests must fail.
    python phase3/mutate.py            -> one line per mutant: CAUGHT or MISSED
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = "tests/test_production.py"
E = "creatoros/production/engine.py"
M = [
 ("Q1 cache key ignores settings", E, '"code": spec.code_hash, "config": node.config}', '"code": spec.code_hash}', T),
 ("Q2 cache key ignores the item", E, '        parts["item"] = {k: item.get(k) for k in spec.item_fields}', '        parts["item"] = {}', T),
 ("Q3 cache reuses files missing from storage", E, ' and all(store.exists(ws, a["sha256"]) for a in have.values()):', ':', T),
 ("Q4 cache key ignores code changes", E, 'parts = {"step": spec.key(), "code": spec.code_hash, ', 'parts = {"step": spec.key(), ', T),
 ("Q5 unverified rights accepted", E, '    elif a["verification"] != "verified":', '    elif False:', T),
 ("Q6 rejected asset may start", E, '        if a["verification"] == "rejected":\n            raise', '        if False:\n            raise', T),
 ("Q7 paid step not refused at zero cap", E, "        if est > room:", "        if False:", T),
 ("Q8 stop switch ignored", E, "    if policy._stop_switch_engaged(conn, prod[\"channel_id\"]):", "    if False:", T),
 ("Q9 critical failure overruled", E, '    if crit or video is None:', '    if video is None:', T),
 ("Q10 every still picture excused", "creatoros/production/checks.py", "            if _source_still(files[src], sa, sb):", "            if True:", T),
 ("Q11 compiler skips type check", "creatoros/production/pipeline.py", "            if base_type(have) != base_type(want):", "            if False:", T),
 ("Q12 compiler skips cycle detection", "creatoros/production/pipeline.py", '            raise PipelineError("cycle: " + " -> ".join(path + [i]))', "            return", T),
 ("Q13 assembly accepts stale segments", "creatoros/production/steps_common.py", '            if x.meta.get("segment_key") != s["key"]:', "            if False:", T),
 ("Q14 segment frame count not verified", "creatoros/production/steps_common.py", '    if n != spec["frames"]:\n        raise RuntimeError(f"segment', '    if False:\n        raise RuntimeError(f"segment', T),
 ("Q15 worker runs unregistered steps", "creatoros/production/execute.py", "    if spec is None:\n        raise RuntimeError", "    if False:\n        raise RuntimeError", T),
 ("Q16 unsourced claims allowed", "creatoros/production/steps_doc.py", '        if ctx.config["require_sources"] and not b.get("sources"):', "        if False:", T),
 ("Q17 source ranges reused", "creatoros/production/steps_clip.py", "            if not free(key, a, e):\n                raise", "            if False:\n                raise", T),
 ("Q18 timeline accepts missing media", "creatoros/production/timeline.py", "            if not ref.target_url.startswith(CAS) or sha not in known:", "            if False:", T),
 ("Q19 asset rights editable after use", "creatoros/db/migrations/0011_production.sql",
  "create trigger asset_guard before update on asset for each row execute function asset_guard();", "", T),
 ("Q20 upload links for anyone", "creatoros/production/web.py", '                          " lease_worker_id = %s and lease_until >= now()",', '                          " lease_worker_id = %s or true",', T),
 ("Q21 beats not snapped to frames", "creatoros/production/timeline.py", "        t1 = t + ceil_frames(dur, fps) / fps", "        t1 = t + dur", T),
 ("Q22 generated asset recorded without a step run", E, ' o["sha"], f"step_run:{run[\'id\']}", f"step:{spec.key()}",', ' o["sha"], "", f"step:{spec.key()}",', T),
 ("Q23 another workspace sees productions", "creatoros/db/migrations/0011_production.sql", "call finish_table('production');", "grant select, insert, update, delete on production to creatoros_app;", T),
 ("Q24 clipping measured on a mixdown", "creatoros/production/checks.py", '["ffmpeg", "-v", "error", "-i", video, "-vn", "-f", "f32le", "-"]', '["ffmpeg", "-v", "error", "-i", video, "-vn", "-ac", "1", "-f", "f32le", "-"]', T),
]


def main():
    missed = 0
    only = sys.argv[1:]
    for name, rel, old, new, tests in M:
        if only and not any(name.startswith(o) for o in only):
            continue
        p = ROOT / rel
        src = p.read_text()
        if src.count(old) != 1:
            print(f"SKIP   {name}: pattern found {src.count(old)} times", flush=True)
            missed += 1
            continue
        p.write_text(src.replace(old, new))
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", tests],
                               cwd=ROOT, capture_output=True, text=True, timeout=1500)
            caught = r.returncode != 0
            first = next((l for l in r.stdout.splitlines() if l.startswith("FAILED")), "")
        finally:
            p.write_text(src)
        print(("CAUGHT " if caught else "MISSED ") + name + (f"  [{first[7:90]}]" if caught else ""), flush=True)
        missed += not caught
    n = len([m for m in M if not only or any(m[0].startswith(o) for o in only)])
    print(f"{n - missed}/{n} caught")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
