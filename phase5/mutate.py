"""Phase 5 deliberate-breakage round. Each mutant breaks one review, compliance or gate safeguard; the tests must fail.
    python phase5/mutate.py            -> one line per mutant: CAUGHT or MISSED
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = "tests/test_review.py"
R = "creatoros/review/readiness.py"
PO = "creatoros/policy.py"
SQL = "creatoros/db/migrations/0013_review.sql"
F = "creatoros/review/findings.py"
M = [
 ("R1 missing mandatory check ignored", R, 'if cid not in checks:\n            block.append(f"mandatory check', 'if False:\n            block.append(f"mandatory check', T),
 ("R2 critical check failure not blocking", R, 'if r["severity"] == "critical":\n                block.append(f"{cid} failed', 'if False:\n                block.append(f"{cid} failed', T),
 ("R3 captions rule off", R, 'if ev.get("narrated_lines", 0) > 0 and', 'if False and', T),
 ("R4 review need not run", R, 'block.append("the targeted review has not run")', 'pass', T),
 ("R5 confirmed model finding ignored", R, 'elif f["decision"] == "confirmed":', 'elif False:', T),
 ("R6 unconfirmed model findings ignored", R, 'review.append(f"unconfirmed model finding', 'notes.append(f"unconfirmed model finding', T),
 ("R7 open repairs ignored", R, 'changes.append(f"open repair', 'notes.append(f"open repair', T),
 ("R8 rights failures not blocking", R, 'block.append(f"rights: {pr[\'title\']}: {pr[\'why\']}")', 'pass', T),
 ("R9 similarity need not run", R, 'block.append("the similarity check has not run")', 'pass', T),
 ("R10 disclosure decisions not needed", R, 'review.append(f"disclosure decision needed', 'notes.append(f"disclosure decision needed', T),
 ("P1 exception for any rights problem", PO, 'if action == "rights.exception" and ctx.get("problem") not in EXCEPTIONABLE:', 'if False:', T),
 ("P2 AI may approve", PO, 'if ctx.get("_actor_kind") != "person":\n        return DENY, f"only a person may', 'if False:\n        return DENY, f"only a person may', T),
 ("P3 roles not checked", PO, 'if ROLE_RANK.get(role, 0) < ROLE_RANK[need]:', 'if False:', T),
 ("P4 approve without readiness", PO, 'if st["state"] != "ready_for_approval":', 'if False:', T),
 ("P5 channel access off", PO, 'if not auth.may_reach_channel(conn, ref, ch):', 'if False:', T),
 ("P6 risk limits off", PO, 'if r["kind"] == "threshold_reached" and action in r["restricted_actions"]:', 'if False:', T),
 ("P7 manual mode lets steps run", PO, 'if mode == "manual":\n        return DENY', 'if False:\n        return DENY', T),
 ("P8 supervised daily limit off", PO, 'if used >= a["max_per_day"]:', 'if False:', T),
 ("P9 stop switch rule off", PO, 'if _stop_switch_engaged(conn, ctx.get("channel_id")):', 'if False:', T),
 ("P10 promotion without evaluation", PO, 'if ok is None:\n            return DENY, "no passing evaluation', 'if False:\n            return DENY, "no passing evaluation', T),
 ("P11 critical failures waivable", PO, 'if action in ("check.waive", "warning.accept") and ctx.get("severity") == "critical":', 'if False:', T),
 ("P12 refusals not audited", PO, 'if decision.outcome != ALLOW:\n        from . import audit', 'if False:\n        from . import audit', T),
 ("B1 broker ignores the stop switch", "creatoros/broker.py", "and not stop_engaged(t.channel_id)", "and true", T),
 ("B2 production starts skip policy", "creatoros/production/engine.py", 'policy.enforce(conn, action="production.start", actor_kind=actor[0], actor_ref=actor[1],', 'dict(action="production.start", actor_kind=actor[0], actor_ref=actor[1],', T),
 ("E1 evaluation passes everything", "creatoros/review/evals.py", '"pass": not why,', '"pass": True,', T),
 ("F1 model may cite frames it never got", F, "if cited - frame_ids:", "if False:", T),
 ("F2 factual check off", F, "if n not in have_nums:", "if False:", T),
 ("F3 picture faults get no frames", F, "if cid in FRAME_CHECKS and at is not None:", "if False:", T),
 ("S1 near-duplicate scripts missed", "creatoros/review/similarity.py", "elif j >= NEAR:", "elif False:", T),
 ("S2 repeated sequences missed", "creatoros/review/similarity.py", "if ov >= 1.0:", "if False:", T),
 ("D1 model findings may be certain", SQL, "check (source <> 'model' or (model is not null and certainty = 'uncertain' and confidence <> 'measured')),", "check (true),", T),
 ("D2 visual claims confirmed without frames", SQL, "if new.decision = 'confirmed' and f.source = 'model'", "if false and f.source = 'model'", T),
 ("D3 required disclosure decided away", SQL, "if new.decision = 'do_not_disclose' and exists", "if false and exists", T),
 ("D4 approvals without a policy decision", SQL, "  if new.subject_type in ('video', 'rights_exception'", "  if false and new.subject_type in ('video', 'rights_exception'", T),
 ("D5 repair requests rewritable", SQL, "  if (new.video_id, new.production_id", "  if false and (new.video_id, new.production_id", T),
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
