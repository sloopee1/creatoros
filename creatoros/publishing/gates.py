"""Everything that must be true before a publishing job may touch YouTube, in one deterministic function.

The policy engine calls this for `publish.execute` and `publish.job.queue`; the worker never decides for itself.
The answer is a list of reasons; empty means allowed. The worker then also asks YouTube which channel the token
reaches (it needs the network, so it cannot happen here) and cancels the job on any mismatch.
"""
from __future__ import annotations

from ..review import readiness
from . import controls, packages as PK

RUNNABLE = ("approved", "queued", "uploading", "uploaded", "verifying", "needs_attention")


def check(conn, job) -> list[str]:
    why = []
    if job["status"] not in RUNNABLE:
        why.append(f"the job is {job['status']}")
    if job["target"] == "youtube" and controls.locked(conn):
        why.append("publishing is locked; only the owner can unlock real publishing")
    pkg = PK.get(conn, job["package_id"])
    if pkg["production_id"] != job["production_id"] or pkg["channel_id"] != job["channel_id"]:
        why.append("the job's render or channel differs from its package")
    if pkg["status"] != "approved":
        why.append(f"the publishing details (v{pkg['version']}) are {pkg['status']}, not approved")
    r = readiness.compute(conn, job["production_id"])
    if r["state"] != "approved":
        why.append(f"the video is {r['state'].replace('_', ' ')}, not approved" +
                   (f": {r['reasons'][0]}" if r["reasons"] else ""))
    item, cwhy = controls.consent_for(conn, pkg)
    if item is None:
        why += cwhy
    elif job["consent_item_id"] is not None and str(item["id"]) != str(job["consent_item_id"]):
        why.append("the job was queued under a different consent")
    ch = conn.execute("select youtube_channel_id from channel where id = %s", (job["channel_id"],)).fetchone()
    if not ch["youtube_channel_id"]:
        why.append("the channel's YouTube identity is not confirmed")
    elif ch["youtube_channel_id"] != job["expected_youtube_channel"]:
        why.append("the channel's YouTube identity differs from the one consented to")
    sim = job["target"] == "simulator"
    pg = conn.execute("select * from youtube_grant where channel_id = %s and access = 'publish' and simulated = %s"
                      " and status = 'active'", (job["channel_id"], sim)).fetchone()
    if pg is None:
        why.append("no active publishing permission for this channel" + (" (simulator)" if sim else ""))
    elif pg["youtube_channel_id"] != job["expected_youtube_channel"]:
        why.append("the publishing permission belongs to a different YouTube channel")
    if not sim:
        rg = conn.execute("select youtube_channel_id from youtube_grant where channel_id = %s and access = 'read' and"
                          " status = 'active' and not simulated", (job["channel_id"],)).fetchone()
        if rg is None or rg["youtube_channel_id"] != job["expected_youtube_channel"]:
            why.append("the read connection does not confirm the same YouTube channel")
    try:
        PK.disclosure_values(conn, job["production_id"])
    except PK.PackageError as e:
        why.append(str(e))
    pace = controls.pace_check(conn, pkg, target=job["target"], exclude_job=job["id"])
    if not pace["ok"]:
        why.append("pace: " + "; ".join(pace["problems"]))
    return why
