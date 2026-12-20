"""Localisation: language variants of approved videos.

Two kinds: 'revoice' (translated narration, captions and on-screen text, voiced again and rendered by the universal
engine on the parent's pipeline version) and 'subtitles' (a translated caption file timed to the parent's own
narration, for the parent's upload). Every translated beat keeps its source beat id, and every correction is a new
revision, so the mapping and the history are both on record.

Translations come from people. A model may translate only through a prompt that passed the Phase 5 evaluation gate
for the 'translator' role; none has, so model translation is refused (blocked, not faked). Voices come only from
voice profiles whose licence a person has checked; a voice that is not shown to permit commercial use is refused.

The checks here are deterministic: coverage, untranslated text, names, numbers, negations, glossary terms,
on-screen text, length, and after rendering, caption timing and caption/voice agreement. Whether the wording keeps
the meaning and reads naturally cannot be measured, so a fluent person's language review is required before a
language variant can be approved; it never inherits its source's approval.
"""
from __future__ import annotations

import re
import subprocess
import uuid

from psycopg.types.json import Jsonb

from .. import audit
from ..production import voice as VOICE
from ..review import common as RC
from . import common as C
from .common import VariantError

KINDS = ("revoice", "subtitles")
NEGATION = {
    "en": {"not", "never", "no", "none", "nobody", "nothing", "neither", "nor", "without", "cannot"},
    "es": {"no", "nunca", "jamás", "ningún", "ninguna", "ninguno", "nada", "nadie", "ni", "sin", "tampoco"},
    "fr": {"ne", "pas", "jamais", "aucun", "aucune", "rien", "personne", "sans", "ni"},
    "de": {"nicht", "nie", "niemals", "kein", "keine", "keinen", "nichts", "niemand", "ohne", "weder"},
    "pt": {"não", "nunca", "nenhum", "nenhuma", "nada", "ninguém", "sem", "nem"},
}
STOPWORDS = {
    "en": {"the", "and", "of", "to", "is", "was", "were", "in", "that", "it", "with", "for", "on", "this", "by", "from",
           "are", "be", "as", "at", "has", "have", "but", "once", "next", "year"},
    "es": {"el", "la", "los", "las", "de", "del", "y", "que", "en", "un", "una", "se", "por", "con", "para", "es", "fue",
           "año", "siguiente"},
    "fr": {"le", "la", "les", "de", "des", "et", "que", "en", "un", "une", "est", "pour", "avec", "dans", "fut"},
    "de": {"der", "die", "das", "und", "ist", "war", "ein", "eine", "mit", "für", "von", "im", "den", "dem"},
    "pt": {"o", "a", "os", "as", "de", "do", "da", "e", "que", "em", "um", "uma", "com", "para", "foi"},
}
LENGTH_RATIO = (0.5, 2.0)        # translated / source characters; outside this, a person looks for omissions
CAPTION_CPS = 20


def _lower_words(text):
    return [w.lower() for w in C.words(text)]


def detect_language(text: str) -> dict:
    """A rough guess from common words, with the counts, so a person can see what it rests on."""
    ws = _lower_words(text)
    counts = {lang: sum(1 for w in ws if w in sw) for lang, sw in STOPWORDS.items()}
    best = max(counts, key=counts.get)
    total = sum(counts.values())
    return {"language": best if total else None, "counts": counts,
            "confidence": "low" if total < 5 or counts[best] < 0.6 * total else "medium",
            "basis": "share of common words; a guess, confirmed by the person who plans the localisation"}


# -- voices ---------------------------------------------------------------------------------------------------------

def add_voice(conn, *, actor, provider, voice, language, licence="", licence_ref="", commercial_use="unknown",
              speaker_consent="", pronunciation=None, note="") -> str:
    C.ask(conn, "voice.register", actor, subject_id=None)
    vid = conn.execute(
        "insert into voice_profile (workspace_id, provider, voice, language, licence, licence_ref, commercial_use,"
        " speaker_consent, pronunciation, note, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s) returning id", (provider, voice, language, licence, licence_ref, commercial_use, speaker_consent,
                                          Jsonb(pronunciation or {}), note, *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="voice.registered", subject=str(vid),
                 detail={"provider": provider, "voice": voice, "language": language, "commercial_use": commercial_use})
    return str(vid)


def decide_voice(conn, voice_profile_id, decision, *, actor, note):
    C.ask(conn, "voice.verify", actor, subject_id=str(voice_profile_id))
    conn.execute("insert into voice_profile_decision (workspace_id, voice_profile_id, decision, note, author_kind, author_ref)"
                 " values (app_workspace(), %s, %s, %s, %s, %s)", (voice_profile_id, decision, note, *actor))
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action=f"voice.{decision}", subject=str(voice_profile_id),
                 detail={"note": note[:300]})


def voice_state(conn, voice_profile_id) -> dict:
    p = conn.execute("select * from voice_profile where id = %s", (voice_profile_id,)).fetchone()
    if p is None:
        return {"profile": None, "decision": None}
    d = conn.execute("select * from voice_profile_decision where voice_profile_id = %s order by created_at desc limit 1",
                     (voice_profile_id,)).fetchone()
    return {"profile": p, "decision": d["decision"] if d else None}


def _espeak_has(lang) -> bool:
    try:
        r = subprocess.run(["espeak-ng", f"--voices={lang}"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return len(r.stdout.strip().splitlines()) > 1


def voice_problems(conn, v) -> list[str]:
    """Why this variant's voice may not be used (empty: it may)."""
    if v["format"] == "subtitles":
        return []
    if v["voice_profile_id"] is None:
        return ["no voice profile is chosen for this language"]
    s = voice_state(conn, v["voice_profile_id"])
    p = s["profile"]
    out = []
    if p is None:
        return ["the voice profile does not exist"]
    if p["language"].split("-")[0] != v["language"].split("-")[0]:
        out.append(f"the voice speaks {p['language']}, not {v['language']}")
    if p["provider"] not in VOICE.PROVIDERS:
        out.append(f"{p['provider']} is not a voice provider CreatorOS has")
    elif VOICE.PROVIDERS[p["provider"]]["cost"]["kind"] == "paid_api":
        out.append(f"{p['provider']} is a paid service and the spending cap is US$0")
    if not p["licence"] or not p["licence_ref"]:
        out.append("the voice has no licence on record (name and where it was read)")
    if p["commercial_use"] != "permitted":
        out.append(f"the licence is not shown to permit commercial use ({p['commercial_use']})")
    if s["decision"] != "verified":
        out.append("no person has checked the voice's licence" if s["decision"] is None else "the voice's licence was rejected")
    if p["provider"] == "placeholder_espeak" and not _espeak_has(p["voice"].split("+")[0]):
        out.append(f"espeak-ng on this machine has no voice for {p['voice']}")
    return out


# -- glossary -------------------------------------------------------------------------------------------------------

def add_term(conn, *, actor, source_language, language, term, rule, target="", note="", channel_id=None) -> str:
    C.ask(conn, "glossary.edit", actor, channel_id=channel_id, subject_id=None)
    gid = conn.execute("insert into glossary_term (workspace_id, channel_id, source_language, language, term, rule, target,"
                       " note, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                       " returning id", (channel_id, source_language, language, term, rule, target, note, *actor)).fetchone()["id"]
    audit.append(conn, actor_kind=actor[0], actor_ref=actor[1], action="glossary.term_added", subject=str(gid),
                 detail={"term": term, "rule": rule, "target": target, "language": language})
    return str(gid)


def glossary(conn, source_language, language, channel_id=None) -> list[dict]:
    return conn.execute("select * from glossary_term where retired_at is null and source_language = %s and language = %s and"
                        " (channel_id is null or channel_id = %s) order by term", (source_language, language, channel_id)).fetchall()


# -- planning and translating ----------------------------------------------------------------------------------------

def plan(conn, store, ws, parent_id, language, *, actor, title, kind="revoice", voice_profile_id=None,
         source_language=None) -> str:
    if kind not in KINDS:
        raise VariantError(f"kind must be one of {', '.join(KINDS)}")
    par = C.parent(conn, store, ws, parent_id)
    C.ask(conn, "localisation.plan", actor, channel_id=par["production"]["channel_id"], subject_id=str(parent_id))
    narr_text = " ".join(b["text"] for b in par["parsed"]["beats"] if b["kind"] == "N")
    guess = detect_language(narr_text)
    src = source_language or guess["language"]
    if src is None:
        raise VariantError("the source language could not be identified; say what it is")
    if src.split("-")[0] == language.split("-")[0]:
        raise VariantError("the target language is the source language")
    params = dict(par["production"]["params"])
    if kind == "revoice":
        from ..production import pipeline as pl
        compiled = pl.compile(par["pipeline"]["body"], None)
        if "voice" not in compiled.params:
            raise VariantError(f"{par['pipeline']['name']} version {par['pipeline']['version']} has no 'voice' parameter, so"
                               " its narration cannot be voiced in another language; save a version with one in the"
                               " pipeline editor and re-render the source, or make a subtitles localisation")
        if voice_profile_id is None:
            raise VariantError("choose a voice profile for the new language")
        vp = voice_state(conn, voice_profile_id)["profile"]
        if vp is None:
            raise VariantError("no such voice profile")
        params["voice"] = vp["voice"]
    asset_ids, snap = C.rights_snapshot(conn, par["production"]["id"])
    plan_beats = {b["id"]: b for b in par["plan"]["beats"]}
    source_beats = [{"beat": b["id"], "parent_beat": b["id"], "text": "", "source_text": b["text"], "sources": b["sources"],
                     "treatment": b["treatment"], "kind": b["kind"], "parent_t0": plan_beats[b["id"]]["t0"],
                     "parent_t1": plan_beats[b["id"]]["t1"]} for b in par["parsed"]["beats"]]
    vid = conn.execute(
        "insert into variant (workspace_id, kind, parent_production_id, parent_root_id, format, source_language, language,"
        " channel_id, parent_pipeline_id, pipeline_id, voice_profile_id, title, source_beats, source_segments,"
        " source_asset_ids, rights, modifications, script, script_sha256, params, author_kind, author_ref) values"
        " (app_workspace(), 'localisation', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '', %s, %s, %s, %s)"
        " returning id",
        (par["production"]["id"], par["root"], kind, src, language, par["production"]["channel_id"], par["pipeline"]["id"],
         par["pipeline"]["id"], voice_profile_id if kind == "revoice" else None, title, Jsonb(source_beats),
         Jsonb([{"segment": s["id"], "beat": s["beat"], "t0": s["t0"], "t1": s["t1"]} for s in par["plan"]["segments"]]),
         asset_ids, Jsonb(snap), Jsonb({"source_language_guess": guess, "kind": kind}), C.sha(""), Jsonb(params),
         *actor)).fetchone()["id"]
    C.log(conn, vid, "planned", actor, parent=str(par["production"]["id"]), language=language, source_language=src, localisation=kind,
          pipeline=f"{par['pipeline']['name']}@{par['pipeline']['version']}")
    return str(vid)


def _on_screen_fields(b) -> dict:
    """What a viewer reads on screen in this beat (besides captions), and so what must be translated."""
    p = b["params"]
    out = {}
    if b["kind"] == "C":
        out["text"] = b["text"]
        if p.get("label"):
            out["label"] = p["label"]
    if b["treatment"] == "chart":
        if p.get("title"):
            out["title"] = p["title"]
        for k, (lab, _) in enumerate(p.get("data") or []):
            out[f"label{k}"] = lab
    if b["treatment"] == "text_on_screen":
        out["text"] = b["text"]
    return out


def translate(conn, store, ws, variant_id, beats: dict, *, actor, source="person", model=None) -> dict:
    """Record translated beats (each a new revision) and rebuild the script once every beat is translated."""
    v = C.get(conn, variant_id)
    if v["kind"] != "localisation":
        raise VariantError("not a localisation")
    if v["child_production_id"] is not None:
        raise VariantError("the render has started; corrections now need a new language variant")
    if source == "model":
        ok = conn.execute("select 1 from prompt_version where role = 'translator' and status = 'promoted' limit 1").fetchone()
        if ok is None:
            raise VariantError("no translation model has passed the evaluation gate (Phase 5); model translation is"
                               " blocked until a translator prompt is evaluated and promoted by the owner")
    C.ask(conn, "localisation.translate", actor, channel_id=v["channel_id"], subject_id=str(variant_id))
    known = {b["beat"]: b for b in v["source_beats"]}
    for bid, t in beats.items():
        if bid not in known:
            raise VariantError(f"beat {bid} is not in the source video")
        text = t["text"] if isinstance(t, dict) else t
        if not isinstance(text, str):
            raise VariantError(f"beat {bid}: the translation must be text")
        rev = conn.execute("select coalesce(max(revision), 0) + 1 as r from translation_beat where variant_id = %s and"
                           " beat_id = %s", (variant_id, bid)).fetchone()["r"]
        conn.execute("insert into translation_beat (workspace_id, variant_id, beat_id, revision, source_text, text, on_screen,"
                     " source, model, notes, author_kind, author_ref) values (app_workspace(), %s, %s, %s, %s, %s, %s, %s, %s,"
                     " %s, %s, %s)", (variant_id, bid, rev, known[bid]["source_text"], text,
                                      Jsonb((t.get("on_screen") if isinstance(t, dict) else None) or {}), source,
                                      Jsonb(model or {}), Jsonb((t.get("notes") if isinstance(t, dict) else None) or []),
                                      *actor))
    latest = current(conn, variant_id)
    script, mapped = "", list(v["source_beats"])
    if all(b["beat"] in latest for b in v["source_beats"]):
        par = C.parent(conn, store, ws, v["parent_production_id"])
        texts = {k: r["text"] for k, r in latest.items()}
        on = {}
        for b in par["parsed"]["beats"]:
            o = latest[b["id"]]["on_screen"]
            ps = {}
            if b["treatment"] == "chart":
                if "title" in o:
                    ps["title"] = o["title"]
                if b["params"].get("data"):
                    ps["data"] = [[o.get(f"label{k}", lab), val] for k, (lab, val) in enumerate(b["params"]["data"])]
            if b["kind"] == "C" and "label" in o:
                ps["label"] = o["label"]
            if ps:
                on[b["id"]] = ps
        script = C.script_from(v["title"], par["parsed"]["beats"], texts, on)
        mapped = [{**b, "text": latest[b["beat"]]["text"], "revision": latest[b["beat"]]["revision"]} for b in v["source_beats"]]
    conn.execute("update variant set script = %s, script_sha256 = %s, source_beats = %s where id = %s",
                 (script, C.sha(script), Jsonb(mapped), variant_id))
    C.log(conn, variant_id, "translated", actor, beats=sorted(beats), source=source, complete=bool(script),
          model=model or {})
    return {"complete": bool(script), "translated": len(latest), "of": len(v["source_beats"])}


def current(conn, variant_id) -> dict:
    rows = conn.execute("select distinct on (beat_id) * from translation_beat where variant_id = %s order by beat_id,"
                        " revision desc", (variant_id,)).fetchall()
    return {r["beat_id"]: r for r in rows}


# -- checks --------------------------------------------------------------------------------------------------------

def _names(conn, v, source_text) -> list[str]:
    """Names the translation must keep: glossary 'keep' terms in the line, and capitalised words mid-sentence."""
    gl = glossary(conn, v["source_language"], v["language"], v["channel_id"])
    keep = [g["term"] for g in gl if g["rule"] == "keep" and re.search(rf"\b{re.escape(g['term'])}\b", source_text)]
    mid = []
    for sent in re.split(r"(?<=[.!?])\s+", source_text):
        ws = sent.split()
        for w in ws[1:]:
            w2 = re.sub(r"[^\wÀ-ÿ'-]", "", w)
            if w2[:1].isupper() and not w2.isupper() and w2.lower() not in STOPWORDS.get(v["source_language"], set()):
                mid.append(w2)          # Title-case mid-sentence; all-capitals words are styling, unless in the glossary
    return sorted(set(keep) | set(mid))


def translation_checks(conn, v, latest, parent_params: dict) -> list[tuple]:
    """`parent_params`: beat id -> the parent's parsed beat parameters (for on-screen text)."""
    res = []

    def add(check, result, severity, finding="", evidence=None, beat=None):
        res.append((check, result, severity, finding, evidence or {}, beat))

    gl = glossary(conn, v["source_language"], v["language"], v["channel_id"])
    keep_terms = {g["term"].lower() for g in gl if g["rule"] == "keep"}
    src_lang, lang = v["source_language"].split("-")[0], v["language"].split("-")[0]
    missing = [b["beat"] for b in v["source_beats"] if b["beat"] not in latest or not latest[b["beat"]]["text"].strip()]
    add("translation_complete", "fail" if missing else "pass", "critical" if missing else "minor",
        f"no translation for {missing}" if missing else "", {"beats": len(v["source_beats"]), "missing": missing})
    seen_targets = {}
    for b in v["source_beats"]:
        t = latest.get(b["beat"])
        if t is None or not t["text"].strip():
            continue
        s, x = b["source_text"], t["text"]
        sw = [w for w in _lower_words(s) if len(w) > 3 and w not in keep_terms and not w.isdigit()]
        tw = _lower_words(x)
        left = [w for w in tw if w in set(sw)]
        eng = [w for w in tw if w in STOPWORDS.get(src_lang, set()) and w not in STOPWORDS.get(lang, set())]
        untranslated = x.strip().lower() == s.strip().lower() or (tw and (len(left) / len(tw) > 0.6 or len(eng) / len(tw) > 0.3))
        if untranslated:
            add("untranslated_text", "fail", "critical", "the line is still in the source language", {"source": s,
                                                                                                       "translation": x}, b["beat"])
        names = _names(conn, v, s)
        lost = [n for n in names if not re.search(rf"\b{re.escape(n)}\b", x)]
        for g in gl:
            if g["rule"] == "translate_as" and re.search(rf"\b{re.escape(g['term'])}\b", s, re.I) and \
                    not re.search(rf"\b{re.escape(g['target'])}\b", x, re.I):
                lost.append(f"{g['term']} (glossary: '{g['target']}')")
        if lost:
            add("names_and_terms", "fail", "critical", f"missing or changed: {', '.join(lost)}", {"source": s,
                                                                                                 "translation": x}, b["beat"])
        ns, nt = C.numbers(s), C.numbers(x)
        if ns != nt:
            add("numbers", "fail", "critical", f"numbers differ: source {ns}, translation {nt}", {"source": s, "translation": x},
                b["beat"])
        if src_lang in NEGATION and lang in NEGATION:
            a = sum(1 for w in _lower_words(s) if w in NEGATION[src_lang]) + s.lower().count("n't")
            c = sum(1 for w in tw if w in NEGATION[lang])
            if (a == 0) != (c == 0):
                add("meaning_negation", "fail", "critical", "a negation was added or lost, which reverses the statement",
                    {"source_negations": a, "translation_negations": c, "source": s, "translation": x}, b["beat"])
        else:
            add("meaning_negation", "not_run", "major", f"no negation word list for {src_lang}->{lang}", {}, b["beat"])
        r = len(x) / max(1, len(s))
        if not LENGTH_RATIO[0] <= r <= LENGTH_RATIO[1]:
            add("length", "warn", "major", f"the translation is {r:.1f}x the source length: check for omissions or padding",
                {"ratio": round(r, 2)}, b["beat"])
        for k, val in _on_screen_fields({"kind": b.get("kind", "N"), "treatment": b["treatment"], "text": s,
                                         "params": parent_params.get(b["beat"], {})}).items():
            if k == "text" and b.get("kind") == "C":
                got = x
            else:
                got = t["on_screen"].get(k)
            same_ok = any(isinstance(n, dict) and n.get("field") == k and n.get("same_as_source") for n in t["notes"])
            if got is None or not str(got).strip():
                add("on_screen_text", "fail", "major", f"on-screen '{k}' has no translation ('{val}')", {"field": k,
                                                                                                          "source": val}, b["beat"])
            elif (str(got).strip().lower() == str(val).strip().lower() and str(val).lower() not in keep_terms and
                  C.numbers(str(val)) != [str(val)] and not same_ok and not (k == "text" and b.get("kind") == "C")):
                add("on_screen_text", "warn", "major", f"on-screen '{k}' is the same as the source ('{val}'); confirm it is"
                    " right in the new language, or mark it as intentionally the same", {"field": k, "source": val}, b["beat"])
        for g in gl:
            if g["rule"] == "translate_as" and re.search(rf"\b{re.escape(g['term'])}\b", s, re.I):
                seen_targets.setdefault(g["term"], set()).add(g["target"] if g["target"].lower() in x.lower() else "other")
    inconsistent = [k for k, vals in seen_targets.items() if len(vals) > 1]
    add("terminology_consistent", "fail" if inconsistent else "pass", "major" if inconsistent else "minor",
        f"translated more than one way: {inconsistent}" if inconsistent else "", {"glossary_terms": len(gl)})
    for name in ("untranslated_text", "names_and_terms", "numbers", "on_screen_text"):
        if not any(r[0] == name for r in res):
            add(name, "pass", "minor")
    if not any(r[0] == "meaning_negation" for r in res):
        add("meaning_negation", "pass", "minor")
    add("meaning_review", "not_run", "major", "whether the wording keeps the meaning and reads naturally needs a fluent"
        " person; it is not measured", {"rule": "language review is required before approval"})
    return res


def _params(par) -> dict:
    return {b["id"]: b["params"] for b in par["parsed"]["beats"]}


def check(conn, store, ws, variant_id, *, actor=("step", "localise.check")) -> dict:
    """The translation checks, before anything is voiced or rendered."""
    v = C.get(conn, variant_id)
    C.ask(conn, "variant.validate", actor, channel_id=v["channel_id"], subject_id=str(variant_id))
    par = C.parent(conn, store, ws, v["parent_production_id"], require_approved=False)
    res = translation_checks(conn, v, current(conn, variant_id), _params(par))
    vp = voice_problems(conn, v)
    res.append(("voice_licence", "fail" if vp else "pass", "critical" if vp else "minor", "; ".join(vp), {}, None))
    from .derivatives import _store
    return _store(conn, v, uuid.uuid4(), res, actor)


def validate(conn, store, ws, variant_id, *, actor=("step", "localise.validate")) -> dict:
    """After the render: the translation checks again, plus caption timing and caption/voice agreement."""
    v = C.get(conn, variant_id)
    C.ask(conn, "variant.validate", actor, channel_id=v["channel_id"], subject_id=str(variant_id))
    par = C.parent(conn, store, ws, v["parent_production_id"], require_approved=False)
    latest = current(conn, variant_id)
    res = translation_checks(conn, v, latest, _params(par))
    vp = voice_problems(conn, v)
    res.append(("voice_licence", "fail" if vp else "pass", "critical" if vp else "minor", "; ".join(vp), {}, None))
    drift = C.rights_drift(conn, v)
    res.append(("rights_unchanged", "fail" if drift else "pass", "critical" if drift else "minor", "; ".join(drift), {}, None))
    from ..publishing import packages as PK
    if v["format"] == "subtitles":
        srt = subtitles_text(conn, store, ws, v, latest, par)
        plan = par["plan"]
    else:
        child = RC.production(conn, v["child_production_id"]) if v["child_production_id"] else None
        if child is None or child["status"] != "done":
            res.append(("render", "fail", "critical", "the language variant has no finished render", {}, None))
            from .derivatives import _store
            return _store(conn, v, uuid.uuid4(), res, actor)
        srt = RC.captions(conn, store, ws, child["id"])
        plan = RC.plan(conn, store, ws, child["id"])
    try:
        cues = PK.parse_srt(srt or "")
    except PK.PackageError as e:
        cues = []
        res.append(("caption_timing", "fail", "critical", str(e), {}, None))
    narr = [b for b in plan["beats"] if b["kind"] == "N"]
    vo = {a["beat"]: a for a in plan["audio"] if a["kind"] == "vo"}
    if cues:
        problems, mism = [], []
        # each cue belongs to the line that started last before it (a long line has several cues)
        starts = [((vo[b["id"]]["t"] if b["id"] in vo else b["t0"]), b) for b in narr]
        owner, used = {}, set()
        for k, cue in enumerate(cues):
            cand = [x for x in starts if x[0] <= cue["start"] + 0.25]
            if cand:
                owner.setdefault(max(cand, key=lambda x: x[0])[1]["id"], []).append(k)
                used.add(k)
        groups = [(b, vo.get(b["id"]), [cues[k] for k in owner.get(b["id"], [])]) for b in narr]
        if len(used) != len(cues):
            problems.append(f"{len(cues) - len(used)} cue(s) are shown when no line is spoken")
        for b, a, g in groups:
            want = latest[b["id"]]["text"] if b["id"] in latest else None
            if not g:
                mism.append(f"{b['id']}: no caption while the line is spoken")
                continue
            text = " ".join(" ".join(cue["text"] for cue in g).split())
            if want is not None and text != " ".join(want.split()):
                mism.append(f"{b['id']}: the caption differs from the translated line")
            if a is not None and (abs(g[0]["start"] - a["t"]) > 0.25 or g[-1]["end"] < a["t"] + a["dur"] - 0.25):
                mism.append(f"{b['id']}: the captions are not on screen while the line is spoken (cues "
                            f"{g[0]['start']:.2f}-{g[-1]['end']:.2f} s, voice {a['t']:.2f}-{a['t'] + a['dur']:.2f} s)")
            for cue in g:
                cps = len(cue["text"]) / max(0.01, cue["end"] - cue["start"])
                if cps > CAPTION_CPS * 1.5:
                    problems.append(f"{b['id']}: {cps:.0f} characters a second is too fast to read")
        res.append(("caption_timing", "fail" if problems else "pass", "major" if problems else "minor", "; ".join(problems),
                    {"cues": len(cues), "lines": len(narr)}, None))
        res.append(("caption_audio_match", "fail" if mism else "pass", "critical" if mism else "minor", "; ".join(mism),
                    {"checked": len(groups)}, None))
    from .derivatives import _store
    return _store(conn, v, uuid.uuid4(), res, actor)


def subtitles_text(conn, store, ws, v, latest, par) -> str:
    """A translated caption file timed to the parent's own narration lines."""
    vo = {a["beat"]: a for a in par["plan"]["audio"] if a["kind"] == "vo"}

    def ts(t):
        ms = int(round(t * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    out, n = [], 0
    for b in par["plan"]["beats"]:
        if b["kind"] != "N" or b["id"] not in vo:
            continue
        n += 1
        a = vo[b["id"]]
        text = latest[b["id"]]["text"] if b["id"] in latest else ""
        out.append(f"{n}\n{ts(a['t'])} --> {ts(a['t'] + a['dur'])}\n{text}\n")
    return "\n".join(out)


def _approve(conn, subject_type, subject_id, *, person, action, note, detail):
    d = C.ask(conn, action, ("person", person), subject_id=str(subject_id))
    conn.execute("insert into approval (workspace_id, subject_type, subject_id, decision, note, detail, author_kind,"
                 " author_ref, policy_decision_id) values (app_workspace(), %s, %s, 'approved', %s, %s, 'person', %s, %s)",
                 (subject_type, subject_id, note, Jsonb(detail), person, d.id))


def language_review(conn, variant_id, *, person, competence, note):
    """A fluent person confirms the wording keeps the meaning and reads naturally, for this exact script."""
    v = C.get(conn, variant_id)
    if len(competence.strip()) < 5 or len(note.strip()) < 10:
        raise VariantError("say how you know the language and what you checked")
    if not v["script"] and v["format"] != "subtitles":
        raise VariantError("the translation is not complete")
    _approve(conn, "language_review", variant_id, person=person, action="variant.language_review", note=note,
             detail={"script_sha256": v["script_sha256"], "competence": competence, "language": v["language"],
                     "revisions": {k: r["revision"] for k, r in current(conn, variant_id).items()}})
    C.log(conn, variant_id, "language_reviewed", ("person", person), competence=competence)


def language_reviewed(conn, v) -> bool:
    a = conn.execute("select * from approval where subject_type = 'language_review' and subject_id = %s order by created_at"
                     " desc limit 1", (v["id"],)).fetchone()
    return a is not None and a["decision"] == "approved" and a["detail"].get("script_sha256") == v["script_sha256"] and \
        a["detail"].get("revisions") == {k: r["revision"] for k, r in current(conn, v["id"]).items()}


def approve_subtitles(conn, store, ws, variant_id, *, person, note="") -> dict:
    """A subtitles localisation has no render of its own; it is approved here, on its own checks and review."""
    v = C.get(conn, variant_id)
    if v["format"] != "subtitles":
        raise VariantError("only a subtitles localisation is approved here; a revoiced one is approved as a video")
    from .derivatives import latest_checks
    checks = latest_checks(conn, variant_id)
    bad = [c["check_id"] for c in checks if c["result"] == "fail" and c["severity"] in ("critical", "major")]
    if not checks:
        raise VariantError("the subtitles have not been checked")
    if bad:
        raise VariantError("checks failed: " + ", ".join(bad))
    if not language_reviewed(conn, v):
        raise VariantError("a fluent person has not reviewed this exact translation")
    _approve(conn, "subtitles", variant_id, person=person, action="variant.subtitles.approve", note=note,
             detail={"script_sha256": v["script_sha256"]})
    C.set_status(conn, variant_id, "approved", ("person", person), "subtitles approved after their own checks and review")
    return dict(C.get(conn, variant_id))
