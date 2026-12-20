"""Phase 8 deliberate-breakage round. Each mutant breaks one Phase 8 safeguard; tests/test_opportunity.py must fail.
    python phase8/mutate.py [prefix ...]
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = "tests/test_opportunity.py"
IN = "creatoros/opportunity/intel.py"
TR = "creatoros/opportunity/trials.py"
LE = "creatoros/opportunity/lessons.py"
RU = "creatoros/opportunity/rules.py"
CO = "creatoros/opportunity/comparer.py"
CM = "creatoros/opportunity/common.py"
PO = "creatoros/policy.py"
SQL = "creatoros/db/migrations/0016_opportunity.sql"
RE = "creatoros/retention.py"
P4 = "creatoros/planning/compare.py"
M = [
 ("O01 hypothesis recorded as verified", IN, 'if verification not in (None, "not_verifiable"):\n            raise OpportunityError(f"{type.replace', 'if False:\n            raise OpportunityError(f"{type.replace', T),
 ("O02 verified without a source reference", IN, '        if verification == "verified" and not source_ref:\n            raise OpportunityError("verified evidence needs', '        if False:\n            raise OpportunityError("verified evidence needs', T),
 ("O03 numbers in hypotheses", IN, 'if NUMBER.search(statement) and type in ("ai_hypothesis", "human_judgement"):', 'if False:', T),
 ("O04 hypothesis without its model", IN, 'if type == "ai_hypothesis" and not (prov.get("model") or prov.get("rules")):', 'if False:', T),
 ("O05 analytics ids not checked", IN, 'if verification == "verified" and (not ids or len(rows) != len(ids)):', 'if False:', T),
 ("O06 other channel's figures allowed", IN, '        if any(not can_see(conn, actor, r["channel_id"]) for r in rows):\n            raise OpportunityError("those figures belong', '        if False:\n            raise OpportunityError("those figures belong', T),
 ("O07 derived competitor figure kept", IN, '        if type != "competitor_current" or prov.get("derived"):', '        if False:', T),
 ("O08 calculation from competitor data", IN, 'if prov.get("competitor_stat_id") or calc.get("competitor_stat_ids") or any(\n                str(i).startswith("competitor") for i in calc.get("inputs", [])):', 'if False:', T),
 ("O09 one source is enough", IN, 'ok = len(ev) >= 2 and len(sources) >= 2', 'ok = len(ev) >= 1', T),
 ("O10 evaluation copies competitor figures", IN, '"statement": (e["statement"] if e["retention"] == "keep" else', '"statement": (e["statement"] if True else', T),
 ("O11 insufficient evidence never said", IN, 'if not b["backed"] or len(unknown) > len(comps) // 2:', 'if False:', T),
 ("O12 current figure without its stat", IN, '    elif type == "competitor_current":\n        raise OpportunityError("current competitor figures must cite', '    elif False:\n        raise OpportunityError("current competitor figures must cite', T),
 ("O13 adopted lessons ignored", IN, 'lessons_here = [x for x in adopted if L.COMPONENT_OF.get(x["factor"]) == key]', 'lessons_here = []', T),
 ("R01 revenue without a reference", IN, '    if classification in ("actual", "externally_reported") and not source_ref:\n        raise', '    if False:\n        raise', T),
 ("R02 competitor revenue as actual", IN, '    if subject_type == "competitor" and classification == "actual":', '    if False:', T),
 ("R03 revenue from competitor stats", IN, '    if prov.get("competitor_stat_id"):\n        raise OpportunityError("revenue calculated', '    if False:\n        raise OpportunityError("revenue calculated', T),
 ("D01 database takes unsourced actual revenue", SQL, "  check (classification not in ('actual', 'externally_reported') or source_ref <> ''),\n", '', T),
 ("D02 database takes verified hypotheses", SQL, "  check (type not in ('ai_hypothesis', 'human_judgement', 'prediction', 'estimate') or verification = 'not_verifiable'),\n  check (classification not in ('hypothesis', 'prediction') or verification = 'not_verifiable'),\n", '', T),
 ("D03 finished trial reopens", SQL, "      raise exception 'a finished trial does not change status';", "      null;", T),
 ("D04 rule decision rewritten", SQL, "    raise exception 'a rule decision is never rewritten';", "    null;", T),
 ("D05 current figure kept forever", SQL, "  check (type <> 'competitor_current' or (retention = 'competitor_stat_29d' and expires_at is not null)),\n", '', T),
 ("P01 editors approve proposals", PO, '"proposal.review": "owner"', '"proposal.review": "editor"', T),
 ("P02 editors approve trials", PO, '"trial.approve": "owner"', '"trial.approve": "editor"', T),
 ("P03 editors accept recommendations", PO, '"rules.decide": "owner"', '"rules.decide": "editor"', T),
 ("P04 editors approve lessons", PO, '"lesson.approve": "owner"', '"lesson.approve": "editor"', T),
 ("P05 editors change comparer weights", PO, '"comparer.rule_change": "owner"', '"comparer.rule_change": "editor"', T),
 ("T01 too few observations accepted", TR, '        if n < t["min_observations"]:', '        if False:', T),
 ("T02 short period accepted", TR, '        if max(days, span) < t["observation_days"]:', '        if False:', T),
 ("T03 provisional figures accepted", TR, '        if any(r["provisional"] for r in rows):\n            reasons.append', '        if False:\n            reasons.append', T),
 ("T04 inconclusive moves confidence", TR, '    if outcome == "inconclusive" or predicted == "unknown":', '    if predicted == "unknown":', T),
 ("T05 labels from one case", CM, 'LOW_N = 3', 'LOW_N = 1', T),
 ("T06 result not linked as evidence", TR, '    if t["opportunity_id"] and outcome in ("success", "failure"):', '    if False:', T),
 ("L01 lesson approved unreviewed", LE, 'if decision == "approved" and not conn.execute(', 'if False and not conn.execute(', T),
 ("L02 one trial confirms", LE, 'if len(conclusive) < 2 or len(set(conclusive)) != 1', 'if len(conclusive) < 1 or len(set(conclusive)) != 1', T),
 ("L03 contradiction not flagged", LE, '            log(conn, "lesson_event", "lesson_id", x["id"], "contradicted", actor,', '            log(conn, "lesson_event", "lesson_id", x["id"], "noted", actor,', T),
 ("C01 inconclusive scored", CO, '        if t["inconclusive"]:\n            correct, note = None, "real results were inconclusive"', '        if False:\n            correct, note = None, "real results were inconclusive"', T),
 ("C02 ties scored", CO, '        elif pick is None:\n            correct, note = None, "the comparison was a tie', '        elif False:\n            correct, note = None, "the comparison was a tie', T),
 ("C03 tiny samples judged", CO, 'MIN_RESOLVED = 10', 'MIN_RESOLVED = 2', T),
 ("C04 provisional outcome accepted", CO, '        if any(r["provisional"] for r in rows):\n            raise OpportunityError("some cited figures are still provisional; wait', '        if False:\n            raise OpportunityError("some cited figures are still provisional; wait', T),
 ("C05 weight change without evidence", CO, '    if rec is None or rec["action"] == "keep":', '    if False:', T),
 ("C06 suggest ignores weights", P4, 'score = sum(w.get(k, 1.0) * (1 if v == "a" else -1) for k, v in factors.items())', 'score = sum((1 if v == "a" else -1) for k, v in factors.items())', T),
 ("X01 launch despite a failed rule", RU, '    elif not fails and all(x["result"] == "pass" for x in results):', '    elif True:', T),
 ("X02 stop rule never triggers", RU, 'res = "trigger" if len(fails) >= r.get("failures", 2) and not succ else "pass"', 'res = "pass"', T),
 ("X03 rules without reasons", RU, '        if len((r.get("why") or "").strip()) < 20:', '        if False:', T),
 ("S01 retention keeps competitor evidence", RE, '"delete from opportunity_evidence where id in', '"delete from opportunity_evidence where false and id in', T),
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
