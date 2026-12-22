"""python -m creatoros.acquisition selftest     one real search and one real download from each approved source

Proves, on the machine that will do the work, that the sources answer in the form CreatorOS expects and that a file
can be fetched, checked and judged. Files are thrown away; nothing is registered, published or sent to YouTube.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

from . import choose, rights, runs, sources


def selftest(term: str = "lighthouse") -> dict:
    out = {}
    for sid, s in sources.SOURCES.items():
        for media in s.media:
            k = f"{sid}/{media}"
            try:
                got = s.search([term], media)
                spec = {"subject": [term], "scene": [], "seconds": 4, "aspect": "1280:720", "stills_ok": True, "media": media}
                fit = [f for f in got if not choose.problems(spec, f)]
                may = [f for f in fit if rights.judge(f)["allowed"]]
                out[k] = {"found": len(got), "fit": len(fit), "allowed": len(may), "refused": sorted({rights.judge(f)["why"][:90] for f in fit if not rights.judge(f)["allowed"]})[:5]}
                small = sorted((f for f in may if f["bytes"]), key=lambda f: f["bytes"]) or may
                if small:
                    with tempfile.TemporaryDirectory() as d:
                        p = os.path.join(d, "f")
                        n = sources.download(small[0]["file_url"], p, media)
                        out[k].update(downloaded=n, file=runs._probe(p, media), licence=rights.judge(small[0])["licence"], page=small[0]["source_url"])
            except sources.SourceError as e:
                out.setdefault(k, {})["error"] = str(e)
    return out


if __name__ == "__main__":
    if sys.argv[1:2] != ["selftest"]:
        sys.exit(__doc__)
    r = selftest(*sys.argv[2:3])
    print(json.dumps(r, indent=1))
    sys.exit(0 if any("downloaded" in v for v in r.values()) else 1)
