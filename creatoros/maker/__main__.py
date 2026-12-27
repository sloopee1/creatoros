"""python -m creatoros.maker run              makes the jobs that are waiting, for as long as it runs
python -m creatoros.maker check FOLDER     says what is wrong with a job, and gives the script's fingerprint"""
import pathlib
import sys

from . import job

if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["run"]:
        from .run import serve
        serve()
    elif a[:1] == ["check"] and len(a) >= 2:
        here = "--clips-elsewhere" in a                 # in the cloud the clips are not there: check everything else
        j, bad = job.check(pathlib.Path(a[1]).resolve(), script_must_pass="--script-not-judged" not in a)
        bad = [b for b in bad if not (here and b.endswith("is not on this PC"))]
        if j and isinstance(j.get("lines"), list):
            print("script fingerprint:", job.script_sha(j))
            print("characters to voice:", sum(len(t) for _, t in job.spoken(j)))
        print("\n".join("- " + b for b in bad) or "The job is complete.")
        sys.exit(bool(bad))
    else:
        sys.exit(__doc__)
