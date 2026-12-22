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
                small = sorted(may, key=lambda f: f["bytes"] or float("inf"))     # smallest first; unknown sizes last
                for f in small[:4]:                # one bad file or a passing server fault is not a verdict on the source
                    try:
                        with tempfile.TemporaryDirectory() as d:
                            p = os.path.join(d, "f")
                            n = sources.download(f["file_url"], p, media)
                            out[k].update(downloaded=n, file=runs._probe(p, media), licence=rights.judge(f)["licence"], page=f["source_url"])
                        break
                    except sources.SourceError as e:
                        out[k].setdefault("failed_files", []).append(f"{f['file_url'][:120]}: {e}")
                if not got:
                    out[k]["answer"] = getattr(s, "last", {})
            except sources.SourceError as e:
                out.setdefault(k, {})["error"] = str(e)
    if not any(v.get("found") for k, v in out.items() if k.startswith("wikimedia")):
        out["wikimedia_raw"] = _raw(term)
    return out


def _raw(term) -> dict:
    """Wikimedia found nothing: keep what it really says to a few plain requests, so the cause is on record."""
    base = {"action": "query", "format": "json", "formatversion": "2"}
    gen = {**base, "generator": "search", "gsrnamespace": "6", "gsrlimit": "2"}
    out = {}
    for name, q in {"search only": {**base, "list": "search", "srnamespace": "6", "srlimit": "2", "srsearch": f"filetype:video {term}"},
                    "imageinfo": {**gen, "gsrsearch": f"filetype:video {term}", "prop": "imageinfo", "iiprop": "url|size|mime"},
                    "videoinfo": {**gen, "gsrsearch": f"filetype:video {term}", "prop": "videoinfo", "viprop": "url|size|mime"},
                    "no filetype": {**gen, "gsrsearch": term, "prop": "imageinfo", "iiprop": "url|size|mime"}}.items():
        try:
            out[name] = json.dumps(sources._json("https://commons.wikimedia.org/w/api.php", q))[:900]
        except sources.SourceError as e:
            out[name] = str(e)
    return out


if __name__ == "__main__":
    if sys.argv[1:2] != ["selftest"]:
        sys.exit(__doc__)
    r = selftest(*sys.argv[2:3])
    print(json.dumps(r, indent=1))
    sys.exit(0 if any("downloaded" in v for v in r.values()) else 1)
