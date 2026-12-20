"""Phase 7 deliberate-breakage round. Each mutant breaks one Phase 7 safeguard; the Phase 7 tests must fail.
    python phase7/mutate.py [prefix ...]   -> one line per mutant: CAUGHT or MISSED
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TE, TM, TB = "tests/test_editor.py", "tests/test_methods.py", "tests/test_burst_interchange.py"
ED = "creatoros/production/editor.py"
EN = "creatoros/production/engine.py"
TL = "creatoros/production/timeline.py"
SM = "creatoros/production/steps_methods.py"
CA = "creatoros/production/capture.py"
BU = "creatoros/production/burst.py"
IC = "creatoros/production/interchange.py"
RT = "creatoros/worker/runtime.py"
PO = "creatoros/policy.py"
M = [
 ("E01 save ignores validation", ED, 'if not rep["ok"]:\n        raise EditorError(f"{len(rep[\'errors\'])}', 'if False:\n        raise EditorError(f"{len(rep[\'errors\'])}', TE),
 ("E02 unregistered steps pass", ED, '            err("step_registration", f"\'{n.get(\'step\')}\' is not a registered step", i)\n', '', TE),
 ("E03 cycles not found", ED, '        if c:\n            start = c.index(c[-1])', '        if False:\n            start = c.index(c[-1])', TE),
 ("E04 type mismatch passes", ED, '                if base_type(have) != base_type(want):\n                    err("type"', '                if False:\n                    err("type"', TE),
 ("E05 signal checks optional", ED, '    for need in REQUIRED_FINAL:\n        if need not in made:', '    for need in REQUIRED_FINAL:\n        if False:', TE),
 ("E06 unsupported treatment passes", ED, 'if t in PRODUCERS and PRODUCERS[t] not in steps_used:', 'if False:', TE),
 ("E07 editor adds unregistered steps", ED, '        if sid not in STEPS:\n            raise EditorError', '        if False:\n            raise EditorError', TE),
 ("E08 archived version activates", ED, '    if version_state(conn, name, version) == "archived":\n        raise EditorError(f"version {version} is archived', '    if False:\n        raise EditorError(f"version {version} is archived', TE),
 ("E09 archived version runs", EN, '    if editor.version_state(conn, pipeline, pdef["version"]) == "archived":', '    if False:', TE),
 ("E10 active version ignored", ED, '    act = active_version(conn, name)\n    if act is not None:\n        return act', '    act = None\n    if act is not None:\n        return act', TE),
 ("E11 conditional checks allowed", ED, 'if n.get("step") == "qc.signal" and n.get("when") is not None:', 'if False:', TE),
 ("E12 rights input not required", ED, 'if tr and tr.rights == "asset_rights" and "asset_manifest" not in', 'if False and tr and tr.rights == "asset_rights" and "asset_manifest" not in', TE),
 ("E13 rollback forward allowed", ED, '    if cur is not None and version >= cur:', '    if False:', TE),
 ("P01 editors may activate", PO, '"pipeline.activate": "owner"', '"pipeline.activate": "editor"', TE),
 ("M01 derived rights ignore parents", EN, '        for row in parents or [a]:', '        for row in [a]:', TM),
 ("M02 simulated clip not a placeholder", EN, '"generated", "simulated_fixture", "verified", f"step:{spec.key()}", True', '"generated", "simulated_fixture", "verified", f"step:{spec.key()}", False', TM),
 ("M03 unpriced paid step runs", EN, '    if cost["kind"] == "paid_api" and cost.get("usd_per_run_estimate") is None:', '    if False:', TM),
 ("M04 hero format not checked", SM, '    if problems:\n        raise RuntimeError(f"hero shot for', '    if False:\n        raise RuntimeError(f"hero shot for', TM),
 ("M05 capture takes unknown rights", CA, '    if rights_basis not in BASES:', '    if False:', TM),
 ("M06 capture takes web addresses", CA, '    if "://" in path:', '    if False:', TM),
 ("M07 capture skips decode check", CA, '    if r.returncode != 0 or r.stderr.strip():', '    if False:', TM),
 ("M08 segments outside the file", CA, '    if not 0 <= t_in < t_out <= dur + 1e-3:', '    if False:', TM),
 ("M09 planned holds not declared", TL, '                static.append([round(t + md, 3), round(t1, 3)])', '                pass', TM),
 ("M10 media timing ignored", TL, '            dur = float(m["meta"].get("duration") or 0)\n            if dur <= 0:', '            dur = 1.0\n            if dur <= 0:', TM),
 ("M11 fan-in drops sources", EN, '            inputs[slot] = [r for src, out in refs for r in art.get((src, out), [])]', '            inputs[slot] = [r for src, out in refs[:1] for r in art.get((src, out), [])]', TM),
 ("M12 2D scene not validated", "creatoros/production/anim2d.py", '        if ch and k.get("pose") and k["pose"] not in rigs[ch["rig"]].get("poses", {}):', '        if False:', TM),
 ("M13 3D lights not required", "creatoros/production/raster3d.py", '    if not sc.get("lights"):', '    if False:', TM),
 ("B01 unpriced burst allowed", BU, '    if est is None:\n        why = f"refused: {p[\'basis\']}"', '    if False:\n        why = f"refused: {p[\'basis\']}"', TB),
 ("B02 burst budget not checked", BU, '        if d.outcome != policy.ALLOW:\n            why = "refused by the budget: "', '        if False:\n            why = "refused by the budget: "', TB),
 ("B03 burst workers get the database", BU, '            env.pop("CREATOROS_DSN", None)', '            pass', TB),
 ("B04 stop does not revoke", BU, '"update worker set revoked_at = now() where burst_id = %s and revoked_at is null returning id, name"', '"select id, name from worker where burst_id = %s and revoked_at is null"', TB),
 ("B05 workers ignore revocation", RT, '            if e.code == 401:', '            if False:', TB),
 ("I01 transitions dropped silently", IC, 'unsupported.append({"what": "transition"', '(lambda *a: None)({"what": "transition"', TB),
 ("I02 effects dropped silently", IC, '        for eff in item.effects:', '        for eff in []:', TB),
 ("I03 extended clips accepted", IC, '        if start < 0 or start + dur > o["frames"]:', '        if False:', TB),
 ("I04 trims ignored", IC, '        if a == 0 and n == o["frames"]:', '        if True:', TB),
 ("I05 trim rights lost", EN, '            used |= set(s["rights_from"]) if "rights_from" in s else set(s["media"].values())', '            used |= set(s["media"].values())', TB),
 ("I06 missing media not reported", IC, '            (missing if url else unsupported).append', '            unsupported.append', TB),
 ("I07 odd rates exported to XML", IC, '    if fmt in ("fcp_xml", "cmx_3600") and plan["fps"] not in SMPTE_RATES:', '    if False:', TB),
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
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests.split()],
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
