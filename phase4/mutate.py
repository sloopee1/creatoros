"""Phase 4 deliberate-breakage round. Each mutant breaks one planning safeguard; the tests must fail.
    python phase4/mutate.py            -> one line per mutant: CAUGHT or MISSED
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = "tests/test_planning.py"
I = "creatoros/planning/ideas.py"
C = "creatoros/planning/compare.py"
K = "creatoros/planning/capacity.py"
TR = "creatoros/planning/treatments.py"
P = "creatoros/planning/packaging.py"
X = "creatoros/planning/experiments.py"
SQL = "creatoros/db/migrations/0012_planning.sql"
M = [
 ("P1 hypothesis stored as verified", I, '        if verification not in (None, "not_verifiable"):', "        if False:", T),
 ("P2 unsupported numbers accepted", I, '        if NUMBER.search(statement) and type != "estimate":', "        if False:", T),
 ("P3 verified without a source", I, '        if verification == "verified" and not source_ref:', "        if False:", T),
 ("P4 hypothesis counts as support", I, "    ev = conn.execute(\"select id, claim_id, type, verification, statement, source, expires_at from evidence where idea_id = %s\",",
  "    ev = conn.execute(\"select id, claim_id, type, 'verified' as verification, statement, source, expires_at from evidence where idea_id = %s\",", T),
 ("P5 derived competitor numbers kept", I, '        if provenance.get("derived"):', "        if False:", T),
 ("P6 competitor evidence never purged", "creatoros/retention.py", "delete from evidence where id in (select id from evidence where retention = 'competitor_stat_29d'", "delete from evidence where id in (select id from evidence where false and retention = 'competitor_stat_29d'", T),
 ("P7 any idea can be approved", I, '            if old["status"] not in ("ready", "shortlisted"):', "            if False:", T),
 ("P8 assistant may approve", SQL, "  author_kind   text not null check (author_kind = 'person'),", "  author_kind   text not null check (author_kind in ('person', 'role', 'step')),", T),
 ("P9 assistant suggestions enter the ranking", C, "from comparison c where judge_kind = 'person'", "from comparison c where true", T),
 ("P10 stale comparisons weigh the same", C, "                w *= 0.5\n                notes.append(\"new evidence", "                w *= 1.0\n                notes.append(\"new evidence", T),
 ("P11 contradictions hidden", C, "        if len(wins) == 2:", "        if False:", T),
 ("P12 schedule ignores capacity", K, '    if load["over"]:', "    if False:", T),
 ("P13 schedule without a pipeline", K, "    if pipe is None:\n        raise CapacityError", "    if False:\n        raise CapacityError", T),
 ("P14 plan ignores missing rights", TR, '                problems.append(f"needs a registered asset for', '                (f"needs a registered asset for', T),
 ("P15 plan with problems approvable", TR, '    if p["problems"]:\n        raise', '    if False:\n        raise', T),
 ("P16 production from unapproved idea", TR, '    if idea["status"] not in ("approved", "planned"):', "    if False:", T),
 ("P17 reordered titles called distinct", P, "    if sorted(na.split()) == sorted(nb.split()):", "    if False:", T),
 ("P18 critical distinctness overridable", P, '            if f["severity"] == "critical":\n                raise', '            if False:\n                raise', T),
 ("P19 colour swaps unnoticed", P, "    if dist <= 10 and hue >= 0.15:", "    if False:", T),
 ("P20 misleading numbers pass the context test", P, '    nums = [n for n in re.findall(r"\\d[\\d,.]*", t["text"] + " " + th["overlay_text"]) if n not in ctx]', "    nums = []", T),
 ("P21 winner without YouTube's verdict", SQL, "    if new.source = 'youtube_test_and_compare' and coalesce(new.metrics->>'youtube_verdict', '') not in ('a', 'b') then", "    if false then", T),
 ("P22 inconclusive results teach lessons", X, '    if r is None or r["outcome"] not in ("a", "b"):', "    if r is None:", T),
 ("P23 experiment runs without approval", X, '        if ap is None or ap["decision"] != "approved":', "        if False:", T),
 ("P25 provisional figures confirm a comparison", X, '    if any(r["provisional"] for r in rows):', "    if False:", T),
 ("P26 critical title approvable", P, "    if crit:\n        raise I.PlanningError(f\"this {kind}", "    if False:\n        raise I.PlanningError(f\"this {kind}", T),
 ("P27 lessons leak across channels", X, "e.id = l.experiment_id where e.channel_id is not distinct from %s order", "e.id = l.experiment_id where %s is not null or true order", T),
 ("P28 channel target never warned", K, "if in_channel > tgt else []", "if False else []", T),
 ("P24 another workspace sees ideas", SQL, "call finish_table('idea');", "grant select, insert, update, delete on idea to creatoros_app;", T),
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
