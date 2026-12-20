"""Phase 9 deliberate-breakage round. Each mutant breaks one Phase 9 safeguard; the named tests must fail.
    python phase9/mutate.py [prefix ...]
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = "tests/test_variants.py"
VC = "creatoros/variants/common.py"
DE = "creatoros/variants/derivatives.py"
LO = "creatoros/variants/localise.py"
BC = "creatoros/autonomy/consent.py"
RN = "creatoros/autonomy/runs.py"
IV = "creatoros/autonomy/interventions.py"
PO = "creatoros/policy.py"
RD = "creatoros/review/readiness.py"
SI = "creatoros/review/similarity.py"
SQL = "creatoros/db/migrations/0017_variants_autonomy.sql"
M = [
 ("V01 unapproved parent accepted", VC, '        if st["state"] != "approved":\n            raise VariantError(f"the parent render is', '        if False:\n            raise VariantError(f"the parent render is', "test_04"),
 ("V03 paid steps allowed", VC, '    if paid:\n        raise VariantError("this variant would use paid steps', '    if False:\n        raise VariantError("this variant would use paid steps', "test_15"),
 ("V04 incomplete translation rendered", VC, '        if not v["script"]:\n            raise VariantError("the translation is not complete', '        if False:\n            raise VariantError("the translation is not complete', "test_06"),
 ("V05 failing translation rendered", VC, '        if crit:\n            raise VariantError("the translation fails', '        if False:\n            raise VariantError("the translation fails', "test_06"),
 ("V06 unlicensed voice used", VC, '        if why:\n            raise VariantError("the voice cannot be used', '        if False:\n            raise VariantError("the voice cannot be used', "test_08"),
 ("D01 dependent opening not seen", DE, '    if fw in DEPENDENT:', '    if False:', "test_02"),
 ("D02 unanswered question ending", DE, '    if t.endswith("?"):\n        return "the last line asks', '    if False:\n        return "the last line asks', "test_02"),
 ("D03 duplicates kept", DE, '    if dup:\n        status = "rejected"', '    if False:\n        status = "rejected"', "test_03"),
 ("D05 context problem accepted silently", DE, '    if c["context_needed"] and not keep_context_problem:', '    if False:', "test_02"),
 ("D06 aspect ratio unchecked", DE, '        shape_ok = bool(w and h) and ((h >= w) if want_vertical else (w > h))', '        shape_ok = True', "test_04"),
 ("D07 missing captions unchecked", DE, '        if not cues:\n            add("captions_readable", "fail"', '        if False:\n            add("captions_readable", "fail"', "test_04"),
 ("L01 missing translation unseen", LO, '    missing = [b["beat"] for b in v["source_beats"] if b["beat"] not in latest or not latest[b["beat"]]["text"].strip()]', '    missing = []', "test_06"),
 ("L02 untranslated line unseen", LO, '        if untranslated:', '        if False:', "test_06"),
 ("L03 names unchecked", LO, '        if lost:\n            add("names_and_terms"', '        if False:\n            add("names_and_terms"', "test_06"),
 ("L04 numbers unchecked", LO, '        if ns != nt:', '        if False:', "test_06"),
 ("L05 negation unchecked", LO, '            if (a == 0) != (c == 0):', '            if False:', "test_06"),
 ("L06 on-screen text unchecked", LO, '            elif (str(got).strip().lower() == str(val).strip().lower()', '            elif False and (str(got).strip().lower() == str(val).strip().lower()', "test_06"),
 ("L08 non-commercial voice accepted", LO, '    if p["commercial_use"] != "permitted":', '    if False:', "test_08"),
 ("L09 unchecked voice accepted", LO, '    if s["decision"] != "verified":', '    if False:', "test_08"),
 ("L10 unevaluated model translates", LO, '        if ok is None:\n            raise VariantError("no translation model', '        if False:\n            raise VariantError("no translation model', "test_06"),
 ("R01 variant judged as an ordinary video", RD, '    if variant is not None:\n        _variant_section(', '    if False:\n        _variant_section(', "test_01"),
 ("R02 variant title not required", RD, '    if t is None or t["decision"] != "approved" or t["detail"].get("title") != v["title"]:', '    if False:', "test_07"),
 ("R03 critical variant check does not block", RD, '            if c["result"] == "fail" and c["severity"] == "critical":\n                block.append(label)', '            if False:\n                block.append(label)', "test_02 or test_04"),
 ("R04 language review not required", RD, '        if not localise.language_reviewed(conn, v):', '        if False:', "test_07"),
 ("S01 variant compared with its own parent", SI, '    mine = {r["id"] for r in C.lineage(conn, prod_id)} | _family(conn, prod_id)', '    mine = {r["id"] for r in C.lineage(conn, prod_id)}', "test_01"),
 ("A01 withdrawn consent accepted", BC, '    if c["revoked_at"] is not None:\n        out.append("the batch consent was withdrawn")', '    if False:\n        out.append("the batch consent was withdrawn")', "test_11"),
 ("A02 expired consent accepted", BC, '    if c["expires_at"] <= now:', '    if False:', "test_11"),
 ("A03 other channel's consent accepted", BC, '    if str(c["channel_id"]) != str(ctx.get("channel_id")):', '    if False:', "test_11"),
 ("A04 uncovered action accepted", BC, '    if action not in c["actions"]:', '    if False:', "test_11"),
 ("A05 changed subject still covered", BC, '        if VC.fingerprint(v) != c["subjects"][sid]:', '        if False:', "test_12"),
 ("A06 uses unlimited", BC, '        if used >= c["max_uses"]:', '        if False:', "test_11"),
 ("A07 former owner's consent works", BC, '    if role is None or role["role"] != "owner":', '    if False:', "test_17"),
 ("A08 consent rule never applied", PO, '    if ctx.get("_actor_kind") != "step" or not ctx.get("autonomy_run_id") or action not in CONSEQUENTIAL:', '    if True:', "test_11"),
 ("A09 consent covers publishing", BC, 'ACTIONS = ("autonomy.run.start", "production.start")', 'ACTIONS = ("autonomy.run.start", "production.start", "publish.execute")', "test_11 or test_16"),
 ("M01 restricted mode queues outside runs", PO, '    if mode == "restricted" and not ctx.get("autonomy_run_id"):', '    if False:', "test_s2"),
 ("M02 restricted mode asks instead of refusing", PO, '        if mode == "restricted":\n            return DENY, f"restricted automation: {action} is not on', '        if False:\n            return DENY, f"restricted automation: {action} is not on', "test_s2"),
 ("U01 run ignores the stop switch", RN, '        if r["status"] not in ("cancelled", "stopped") and policy._stop_switch_engaged(conn, r["channel_id"]):', '        if False:', "test_13"),
 ("U02 open intervention ignored", RN, '                why = _blocked_by_intervention(conn, run["id"], vid, s)\n                if why:\n                    return', '                why = _blocked_by_intervention(conn, run["id"], vid, s)\n                if False:\n                    return', "test_10"),
 ("U03 retries never give up", RN, '            if s is not None and s["status"] == "failed_retryable" and s["attempts"] >= MAX_ATTEMPTS:', '            if False:', "test_s3"),
 ("U05 daily job limit ignored", RN, '    if v["format"] != "subtitles" and jobs >= lim["max_jobs_per_day"]:', '    if False:', "test_15"),
 ("U06 paid steps not flagged", RN, '    if paid:\n        problems.append("paid steps would be needed: "', '    if False:\n        problems.append("paid steps would be needed: "', "test_15"),
 ("U07 any option accepted", IV, '    if option not in i["options"]:', '    if False:', "test_10"),
 ("U08 editors resolve owner matters", IV, '    action = "intervention.resolve.owner" if i["kind"] in OWNER_KINDS else "intervention.resolve"', '    action = "intervention.resolve"', "test_13"),
 ("U09 preflight skips translation checks", RN, '        crit = [f for f in val["failed"] if f["severity"] == "critical"]', '        crit = []', "test_10"),
 ("B01 finished step rewritten", SQL, "    raise exception 'a finished step is never redone or rewritten';", "    null;", "test_09"),
 ("B02 script changed after start", SQL, "    raise exception 'a variant''s script is fixed once planned (a localisation''s, once its render starts)';", "    null;", "test_01"),
 ("B03 consent widened", SQL, "    raise exception 'a consent''s scope cannot be changed; give a new consent';", "    null;", "test_11"),
 ("B04 finished variant reopened", SQL, "    raise exception 'a finished variant does not change status';", "    null;", "test_s1"),
]


def main():
    missed = 0
    only = sys.argv[1:]
    for name, rel, old, new, sel in M:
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
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", T, "-k", sel],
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
