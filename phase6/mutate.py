"""Phase 6 deliberate-breakage round. Each mutant breaks one publishing safeguard; the publishing tests must fail.
    python phase6/mutate.py            -> one line per mutant: CAUGHT or MISSED
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = "tests/test_publishing.py"
G = "creatoros/publishing/gates.py"
CT = "creatoros/publishing/controls.py"
J = "creatoros/publishing/jobs.py"
GW = "creatoros/publishing/gateway.py"
PK = "creatoros/publishing/packages.py"
PO = "creatoros/policy.py"
SQL = "creatoros/db/migrations/0014_publishing.sql"
M = [
 ("G1 lock ignored by the gate", G, 'if job["target"] == "youtube" and controls.locked(conn):', 'if False:', T),
 ("G2 unapproved package allowed", G, 'if pkg["status"] != "approved":', 'if False:', T),
 ("G3 Phase 5 approval not needed", G, 'if r["state"] != "approved":', 'if False:', T),
 ("G4 consent not needed", G, 'if item is None:\n        why += cwhy', 'if False:\n        why += cwhy', T),
 ("G5 publish permission not needed", G, 'if pg is None:', 'if False:', T),
 ("G6 pace not enforced", G, 'if not pace["ok"]:', 'if False:', T),
 ("G7 channel identity not needed", G, 'if not ch["youtube_channel_id"]:', 'if False:', T),
 ("C1 any unlock phrase works", CT, 'if phrase != UNLOCK_PHRASE:', 'if False:', T),
 ("C2 withdrawn consent still valid", CT, 'if r["revoked_at"] is not None:', 'if False:', T),
 ("C3 changes after consent ignored", CT, 'elif r["fingerprint"] != pkg["fingerprint"] or changed:', 'elif False:', T),
 ("C4 weekly pace limit off", CT, 'if len(same_week) + 1 > lim["max_per_week"]:', 'if False:', T),
 ("C5 manual step closed without evidence", CT, 'if status == "done" and (not evidence or len(evidence.strip()) < 5):', 'if False:', T),
 ("K1 thumbnail change not noticed", PK, 'if th is None or th["status"] != "approved" or th["sha256"] != pkg["thumbnail_sha256"]:', 'if False:', T),
 ("K2 made-for-kids assumed", PK, 'if not isinstance(made_for_kids, bool):', 'if False:', T),
 ("K3 newer version not noticed", PK, 'if newer:\n        changed.append', 'if False:\n        changed.append', T),
 ("Q1 local quota guard off", GW, 'if units and used_today(self.conn, bucket, self.target) + units > lim:', 'if False:', T),
 ("Q2 quota errors not recognised", GW, 'if quota:\n            raise QuotaExhausted', 'if False:\n            raise QuotaExhausted', T),
 ("J1 wrong channel not checked", J, 'if me["id"] != job["expected_youtube_channel"] or me["id"] != grant["youtube_channel_id"]:', 'if False:', T),
 ("J2 no reconciliation before a new session", J, 'found = g.find_by_marker(uploads, job["marker"])', 'found = None', T),
 ("J3 schedule not verified", J, 'if not got or dt.datetime.fromisoformat(got.replace("Z", "+00:00")) != pkg["publish_at"]:', 'if False:', T),
 ("J4 worker skips the central gate", J, 'if d.outcome != policy.ALLOW:\n            return {"job": str(job_id), "status": job["status"], "refused": True', 'if False:\n            return {"job": str(job_id), "status": job["status"], "refused": True', T),
 ("J5 foreign playlist accepted", J, 'if pl["snippet"]["channelId"] != job["expected_youtube_channel"]:', 'if False:', T),
 ("J6 finished jobs run again", J, 'if finished(job):\n            return', 'if False:\n            return', T),
 ("P1 unlock without a real grant", PO, 'if real is None:\n            return DENY, ("no real publishing connection', 'if False:\n            return DENY, ("no real publishing connection', T),
 ("P2 a step may queue uploads", PO, 'if action == "publish.job.queue" and ctx.get("_actor_kind") != "person":', 'if False:', T),
 ("P3 publish connection with any scopes", PO, 'if set(ctx.get("scopes") or []) != PUBLISH_SCOPES:', 'if False:', T),
 ("D1 the system may unlock", SQL, "  conditions    jsonb not null default '{}',\n  created_at    timestamptz not null default now(),\n  author_kind   text not null check (author_kind = 'person'),", "  conditions    jsonb not null default '{}',\n  created_at    timestamptz not null default now(),\n  author_kind   text not null,", T),
 ("D2 packages editable", SQL, "    raise exception 'a publish package is never edited; make a new version';", "    null;", T),
 ("D3 job video id rewritable", SQL, "if old.yt_video_id is not null and new.yt_video_id is distinct from old.yt_video_id then", "if false then", T),
 ("D4 steps close manual steps", SQL, "    raise exception 'only a person closes a manual step';", "    null;", T),
 ("D5 consent rewritable", SQL, "    raise exception 'consent can only be withdrawn, never rewritten';", "    null;", T),
 ("D6 publish grants with broad scopes", SQL, "alter table youtube_grant add constraint publish_grant_scopes check (access <> 'publish' or", "alter table youtube_grant add constraint publish_grant_scopes check (true or access <> 'publish' or", T),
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
