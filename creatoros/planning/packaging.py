"""Title and thumbnail lab: variants, deterministic checks, distinctness and the context test.

Everything here is a rule a person can read. Nothing in this module predicts click-through rate. Where a
question needs taste (will this audience get it in a second?), the result says "needs a person" and a person
can record an assessment, kept apart from the automated checks.

Severity: 'critical' failures stop a variant from entering an experiment and cannot be overridden. 'warning'
failures can be overridden by a person, with a reason, and the override is recorded.
"""
from __future__ import annotations

import difflib
import re
import uuid

from psycopg.types.json import Jsonb

from . import ideas as I

STOP = set("a an the of to in on and or for with at by from is are was were be been it its this that these those as how why what"
           " who when where which you your we our they their he his she her i me my do does did not no yes".split())
HYPE = set("shocking insane crazy unbelievable truth real actually really totally literally ever secret secrets hidden"
           " explained explain ultimate".split())
CLAIMY = set("every all never always only first last dead died dies banned illegal proof proved proven".split())
BAIT = [r"you won'?t believe", r"(?<!\w)gone wrong", r"(?<!\w)not clickbait", r"\(gone\b", r"!!+", r"\?\?+"]


def words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", t.lower())


def stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def promise(t: str) -> frozenset:
    """The underlying promise: content words without filler or hype, roughly stemmed."""
    return frozenset(stem(w) for w in words(t) if w not in STOP and w not in HYPE)


def _r(code, ok, severity, detail):
    return {"check": code, "result": "pass" if ok else "fail", "severity": severity, "detail": detail}


# -- titles ----------------------------------------------------------------------------------------------

def check_title(text: str, idea, context_text: str) -> list[dict]:
    n = len(text)
    out = [_r("length_limit", n <= 100, "critical", f"{n} characters; YouTube allows 100"),
           _r("length_readable", n <= 70, "warning", f"{n} characters; long titles are cut off in some views")]
    ws = re.findall(r"\S+", text)
    caps = [w for w in ws if len(w) > 2 and w.isupper()]
    out.append(_r("all_caps", len(caps) <= max(1, len(ws) // 3), "warning", f"{len(caps)} of {len(ws)} words in capitals"))
    bait = [p for p in BAIT if re.search(p, text.lower())]
    out.append(_r("bait_pattern", not bait, "warning", "matches " + ", ".join(bait) if bait else "none"))
    emoji = len(re.findall(r"[\U0001F300-\U0001FAFF]", text))
    out.append(_r("emoji", emoji <= 2, "warning", f"{emoji} emoji"))
    ctx = promise(context_text)
    shared = promise(text) & ctx
    out.append(_r("relevance", bool(shared), "warning",
                  ("shares " + ", ".join(sorted(shared)[:6])) if shared else "shares no key word with the idea or its script"))
    out.append(_r("audience_fit", True, "info", "needs a person: whether the intended audience reads it quickly"
                                                f" ({idea['audience'] or 'audience not set'})"))
    return out


def add_title(conn, idea_id, text, *, actor, replaces=None) -> uuid.UUID:
    idea = I.get(conn, idea_id)
    checks = check_title(text, idea, _context(conn, idea))
    if replaces:
        conn.execute("update title_variant set status = 'replaced' where id = %s and idea_id = %s", (replaces, idea_id))
    tid = conn.execute("insert into title_variant (workspace_id, idea_id, text, replaces, checks, author_kind, author_ref) values"
                       " (app_workspace(), %s, %s, %s, %s, %s, %s) returning id",
                       (idea_id, text, replaces, Jsonb({"checks": checks}), *actor)).fetchone()["id"]
    I._event(conn, idea_id, "packaging", None, {"title": str(tid), "text": text, "replaces": str(replaces) if replaces else None}, actor)
    return tid


def _context(conn, idea) -> str:
    plan = conn.execute("select script from treatment_plan where idea_id = %s order by version desc limit 1", (idea["id"],)).fetchone()
    return " ".join([idea["working_title"], idea["description"], idea["topic"], plan["script"] if plan else ""])


def title_distinctness(a: str, b: str) -> list[dict]:
    na, nb = " ".join(words(a)), " ".join(words(b))
    out = []
    if na == nb:
        out.append(_r("identical", False, "critical", "the same words"))
        return out
    if sorted(na.split()) == sorted(nb.split()):
        out.append(_r("reordered", False, "critical", "the same words in a different order"))
        return out
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    sa, sb = set(na.split()), set(nb.split())
    jac = len(sa & sb) / len(sa | sb)
    if ratio >= 0.85 or jac >= 0.75:
        out.append(_r("minor_wording", False, "warning", f"near-identical wording (text similarity {ratio:.2f}, shared words {jac:.2f})"))
    pa, pb = promise(a), promise(b)
    if pa == pb or (pa and pb and len(pa & pb) / len(pa | pb) >= 0.8):
        out.append(_r("same_promise", False, "warning", "promises the same thing: " + ", ".join(sorted(pa & pb))))
    return out


# -- thumbnails ------------------------------------------------------------------------------------------

def _img(store, ws, sha):
    from PIL import Image
    with store.open(ws, sha) as f:
        im = Image.open(f)
        im.load()
    return im.convert("RGB")


def _dhash(im) -> int:
    g = im.convert("L").resize((9, 8))
    px = list(g.getdata())
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (px[r * 9 + c] > px[r * 9 + c + 1])
    return bits


def _hue_hist(im):
    small = im.resize((64, 36)).convert("HSV")
    h = [0] * 12
    for hh, ss, vv in small.getdata():
        if ss > 40 and vv > 40:
            h[hh * 12 // 256] += 1
    tot = sum(h) or 1
    return [x / tot for x in h]


def check_thumbnail(im, overlay_text: str, overlay_box) -> list[dict]:
    import statistics
    w, h = im.size
    out = [_r("aspect", abs(w / h - 16 / 9) < 0.02, "critical", f"{w}x{h}; YouTube shows thumbnails at 16:9"),
           _r("resolution", w >= 1280, "warning", f"{w} px wide; 1280 recommended")]
    lum = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in im.resize((96, 54)).getdata()]
    sd = statistics.pstdev(lum)
    out.append(_r("contrast", sd >= 35, "warning", f"brightness spread {sd:.0f} (below 35 reads flat at small size)"))
    n = len(overlay_text.split())
    out.append(_r("overlay_words", n <= 4, "warning", f"{n} words of text on the thumbnail"))
    if overlay_text and overlay_box:
        lines = max(1, len(overlay_text.splitlines()))
        px = overlay_box[3] * 94 / lines          # height of one text line on a 168x94 phone thumbnail
        out.append(_r("mobile_text_size", px >= 10, "warning", f"text about {px:.0f} px tall on a phone-size thumbnail"))
        x0, y0, bw, bh = overlay_box
        box = im.crop((int(x0 * w), int(y0 * h), int((x0 + bw) * w), int((y0 + bh) * h))).resize((48, 16))
        bl = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in box.getdata()]
        spread = max(bl) - min(bl)
        out.append(_r("text_contrast", spread >= 90, "warning", f"light-dark range {spread:.0f} inside the text box"))
    return out


def add_thumbnail(conn, store, ws, idea_id, path=None, *, sha=None, actor, subject="", focal_point="", overlay_text="", overlay_box=None,
                  composition="", replaces=None) -> uuid.UUID:
    from .. import storage
    I.get(conn, idea_id)
    if path is not None:
        sha, _ = store.put_file(ws, path)
        storage.register(conn, store, ws, sha, content_type="image/png", actor=actor)
    elif not sha or not store.exists(ws, sha):
        raise I.PlanningError("upload the thumbnail image first")
    im = _img(store, ws, sha)
    checks = check_thumbnail(im, overlay_text, overlay_box)
    if replaces:
        conn.execute("update thumbnail_variant set status = 'replaced' where id = %s and idea_id = %s", (replaces, idea_id))
    tid = conn.execute(
        "insert into thumbnail_variant (workspace_id, idea_id, sha256, subject, focal_point, overlay_text, overlay_box,"
        " composition, replaces, checks, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s) returning id",
        (idea_id, sha, subject, focal_point, overlay_text, Jsonb(overlay_box) if overlay_box else None, composition, replaces,
         Jsonb({"checks": checks, "dhash": _dhash(im), "hue": _hue_hist(im)}), *actor)).fetchone()["id"]
    I._event(conn, idea_id, "packaging", None, {"thumbnail": str(tid), "subject": subject}, actor)
    return tid


def thumbnail_distinctness(a, b) -> list[dict]:
    ca, cb = a["checks"], b["checks"]
    dist = bin(ca["dhash"] ^ cb["dhash"]).count("1")
    hue = sum(abs(x - y) for x, y in zip(ca["hue"], cb["hue"])) / 2
    out = []
    if a["sha256"] == b["sha256"] or (dist <= 4 and hue < 0.15):
        out.append(_r("identical", False, "critical", f"the same picture (structure distance {dist}, colour difference {hue:.2f})"))
        return out
    if dist <= 10 and hue >= 0.15:
        out.append(_r("colour_swap", False, "warning", f"same layout, different colours (structure distance {dist}, colour {hue:.2f})"))
    elif dist <= 10:
        out.append(_r("near_identical", False, "warning", f"near-identical composition (structure distance {dist})"))
    same_text = words(a["overlay_text"]) == words(b["overlay_text"])
    same_subject = promise(a["subject"]) == promise(b["subject"]) and promise(a["subject"])
    if same_subject and same_text and promise(a["focal_point"]) == promise(b["focal_point"]):
        out.append(_r("same_concept", False, "warning", "same subject, focal point and text"))
    return out


# -- distinctness of a whole set, with overrides ---------------------------------------------------------------

def _overrides(conn) -> set:
    return {(r["detail"]["a"], r["detail"]["b"], r["detail"]["check"]) for r in conn.execute(
        "select detail from approval where subject_type = 'distinctness_override' and decision = 'approved'")}


def distinct_set(conn, idea_id) -> dict:
    """Pairwise distinctness of all live variants of an idea. Returns how many distinct concepts there really are."""
    titles = conn.execute("select * from title_variant where idea_id = %s and status in ('draft', 'approved') order by created_at",
                          (idea_id,)).fetchall()
    thumbs = conn.execute("select * from thumbnail_variant where idea_id = %s and status in ('draft', 'approved')"
                          " order by created_at", (idea_id,)).fetchall()
    ov = _overrides(conn)
    out = {"titles": [], "thumbnails": []}
    for kind, items, fn, key in (("titles", titles, lambda x, y: title_distinctness(x["text"], y["text"]), "text"),
                                 ("thumbnails", thumbs, thumbnail_distinctness, "subject")):
        clusters = []
        for i, x in enumerate(items):
            for y in items[:i]:
                for f in fn(x, y):
                    over = (str(y["id"]), str(x["id"]), f["check"]) in ov
                    if f["severity"] == "critical" or not over:
                        out[kind].append({"variant": str(x["id"]), "label": x[key], "against": str(y["id"]), **f,
                                          "overridden": False})
                    else:
                        out[kind].append({"variant": str(x["id"]), "label": x[key], "against": str(y["id"]), **f,
                                          "overridden": True})
            dup_of = {p["against"] for p in out[kind] if p["variant"] == str(x["id"]) and not p["overridden"]}
            for c in clusters:
                if c & dup_of:
                    c.add(str(x["id"]))
                    break
            else:
                clusters.append({str(x["id"])})
        out[f"distinct_{kind}"] = len(clusters)
        out[f"{kind}_count"] = len(items)
    conn.execute("insert into packaging_check (workspace_id, idea_id, kind, results, assessed_by, author_kind, author_ref)"
                 " values (app_workspace(), %s, 'distinctness', %s, 'rules', 'step', 'planning.packaging')", (idea_id, Jsonb(out)))
    return out


def override(conn, a, b, check, *, person, reason):
    """A person accepts a non-critical distinctness warning. Critical failures cannot be overridden."""
    if len(reason.strip()) < 10:
        raise I.PlanningError("an override needs a reason of at least 10 characters")
    for tbl in ("title_variant", "thumbnail_variant"):
        rows = conn.execute(f"select * from {tbl} where id = any(%s::uuid[])", ([str(a), str(b)],)).fetchall()
        if len(rows) == 2:
            x, y = sorted(rows, key=lambda r: r["created_at"])
            res = title_distinctness(y["text"], x["text"]) if tbl == "title_variant" else thumbnail_distinctness(y, x)
            f = next((r for r in res if r["check"] == check), None)
            if f is None:
                raise I.PlanningError(f"no '{check}' finding between those two variants")
            if f["severity"] == "critical":
                raise I.PlanningError(f"'{check}' is a critical failure and cannot be overridden")
            I.approve(conn, "distinctness_override", y["id"], person=person, note=reason,
                      detail={"a": str(x["id"]), "b": str(y["id"]), "check": check})
            return
    raise I.PlanningError("both variants must exist and be the same kind")


# -- context test ----------------------------------------------------------------------------------------

def context_test(conn, title_id, thumbnail_id, *, actor) -> dict:
    t = conn.execute("select * from title_variant where id = %s", (title_id,)).fetchone()
    th = conn.execute("select * from thumbnail_variant where id = %s", (thumbnail_id,)).fetchone()
    if t is None or th is None or t["idea_id"] != th["idea_id"]:
        raise I.PlanningError("title and thumbnail must belong to the same idea")
    idea = I.get(conn, t["idea_id"])
    ctx = _context(conn, idea)
    tp, sp = promise(t["text"]), promise(" ".join([th["subject"], th["focal_point"], th["overlay_text"]]))
    auto = []
    shared = tp & sp
    auto.append(_r("same_core_idea", bool(shared), "warning",
                   ("both point at " + ", ".join(sorted(shared))) if shared else "title and thumbnail share no subject"))
    ow = words(th["overlay_text"])
    adds = not ow or not set(ow) <= set(words(t["text"]))
    auto.append(_r("thumbnail_adds_information", adds, "warning",
                   "thumbnail text repeats the title" if not adds else "thumbnail text adds to the title or there is none"))
    auto.append(_r("quick_to_read", len(ow) <= 4 and len(t["text"]) <= 70, "warning",
                   f"{len(ow)} thumbnail words, {len(t['text'])} title characters"))
    ctxw = set(words(ctx)) | {stem(w) for w in words(ctx)}
    nums = [n for n in re.findall(r"\d[\d,.]*", t["text"] + " " + th["overlay_text"]) if n not in ctx]
    claims = [w for w in words(t["text"] + " " + th["overlay_text"]) if w in CLAIMY and w not in ctxw]
    ok = not nums and not claims
    auto.append(_r("accurate_to_video", ok, "critical",
                   "every number and strong claim appears in the idea or script" if ok else
                   "promises something the video does not contain: " + ", ".join(nums + claims)))
    bait = [p for p in BAIT if re.search(p, (t["text"] + " " + th["overlay_text"]).lower())]
    auto.append(_r("bait_pattern", not bait, "warning", ", ".join(bait) or "none"))
    res = {"automated": auto,
           "needs_a_person": ["Is the promise clear to the intended audience in about a second?",
                              "Is it compelling enough to click, compared with the others in the feed?"],
           "passes_automated": all(r["result"] == "pass" or r["severity"] == "info" for r in auto),
           "blocked": any(r["result"] == "fail" and r["severity"] == "critical" for r in auto),
           "note": "Automated checks are rules, not a prediction of click-through rate."}
    conn.execute("insert into packaging_check (workspace_id, idea_id, kind, title_id, thumbnail_id, results, assessed_by,"
                 " author_kind, author_ref) values (app_workspace(), %s, 'context', %s, %s, %s, 'rules', %s, %s)",
                 (idea["id"], title_id, thumbnail_id, Jsonb(res), *actor))
    return res


def person_assessment(conn, title_id, thumbnail_id, *, person, clear: bool, compelling: bool, note: str):
    t = conn.execute("select idea_id from title_variant where id = %s", (title_id,)).fetchone()
    conn.execute("insert into packaging_check (workspace_id, idea_id, kind, title_id, thumbnail_id, results, assessed_by,"
                 " author_kind, author_ref) values (app_workspace(), %s, 'context', %s, %s, %s, 'person', 'person', %s)",
                 (t["idea_id"], title_id, thumbnail_id, Jsonb({"clear": clear, "compelling": compelling, "note": note,
                                                               "kind": "subjective judgement"}), person))


def approve_variant(conn, kind, variant_id, *, person, note=""):
    """A person approves a title or thumbnail concept. A variant failing a critical check cannot be approved."""
    tbl = {"title": "title_variant", "thumbnail": "thumbnail_variant"}[kind]
    v = conn.execute(f"select * from {tbl} where id = %s", (variant_id,)).fetchone()
    if v is None or v["status"] in ("rejected", "replaced"):
        raise I.PlanningError(f"no live {kind} with that id")
    crit = [c["detail"] for c in v["checks"].get("checks", []) if c["result"] == "fail" and c["severity"] == "critical"]
    if crit:
        raise I.PlanningError(f"this {kind} fails a critical check: " + "; ".join(crit))
    I.approve(conn, kind, variant_id, person=person, note=note)
    conn.execute(f"update {tbl} set status = 'approved' where id = %s", (variant_id,))
