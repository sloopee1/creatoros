"""Deterministic rights verdicts for outside files. No model, no guess: a licence is accepted only when the source
states it, its licence address agrees with its name, and it allows commercial use and editing. Everything else is
refused with the reason, and the search moves on.
"""
from __future__ import annotations

import re

RULE = "acquisition.rights@1"
BY_POLICY = f"policy:{RULE}"
CC = re.compile(r"^https?://creativecommons\.org/(licenses|publicdomain)/([a-z-]+)/(\d\.\d)(?:/|$)", re.I)


def _no(why, **kw):
    return {"allowed": False, "why": why, "rule": RULE, **kw}


def judge(f: dict) -> dict:
    """`f`: licence_name, licence_url, owner, restrictions, source_url, file_url, attribution. Returns the verdict."""
    url, name = (f.get("licence_url") or "").strip(), (f.get("licence_name") or "").strip()
    if not f.get("source_url"):
        return _no("no page showing where the file came from")
    if not url:
        return _no("the source gives no licence address, so the licence cannot be checked" + (f" (it says '{name}')" if name else ""))
    m = CC.match(url)
    if not m:
        return _no(f"licence not on the accepted list: {name or url}")
    code, ver = m.group(2).lower(), m.group(3)
    if "nc" in code.split("-"):
        return _no("non-commercial licence; the channels are commercial", licence=code)
    if "nd" in code.split("-"):
        return _no("no-derivatives licence; a cut or crop is a change", licence=code)
    if "sa" in code.split("-"):
        return _no("share-alike licence; it could bind the finished video", licence=code)
    if code not in ("by", "zero", "mark"):
        return _no(f"licence not on the accepted list: {code}", licence=code)
    norm = re.sub(r"[^a-z0-9]", "", name.lower())
    want = {"by": ("ccby", "by", "creativecommonsattribution"), "zero": ("cc0", "zero"), "mark": ("publicdomain", "pdm", "mark")}[code]
    if name and (not any(w in norm for w in want) or (code == "by" and re.search(r"(sa|nc|nd|sharealike|noncommercial|noderiv)", norm))):
        return _no(f"the licence name '{name}' and its address disagree")
    if (f.get("restrictions") or "").strip():
        return _no(f"the source lists other restrictions: {f['restrictions'][:120]}")
    owner = (f.get("owner") or "").strip()
    if code == "by" and not owner:
        return _no("CC BY needs a credit and the source names nobody to credit")
    basis = {"by": "cc_by", "zero": "cc0", "mark": "public_domain"}[code]
    lic = {"by": f"CC BY {ver}", "zero": "CC0 1.0", "mark": "Public Domain Mark 1.0"}[code]
    credit = f"\"{f.get('title', 'Untitled')}\" by {owner}, {lic} ({url}), via {f.get('source_url')}. Cropped and trimmed." if code == "by" else ""
    return {"allowed": True, "why": f"{lic}: commercial use and changes allowed", "rule": RULE, "basis": basis, "licence": lic, "licence_url": url,
            "owner": owner or "not named by the source", "commercial_use": True, "modification": True, "attribution_required": code == "by",
            "attribution": credit, "geography": "worldwide" if code != "mark" else "public domain as marked by the source; not checked country by country",
            "strength": {"zero": 0, "by": 1, "mark": 2}[code]}
