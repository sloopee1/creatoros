"""One job folder in, one finished video out, by itself: strict about the job, never buying a line twice, carrying on after a stop, and painting
only what a change touches. The videos here are a few seconds long; the voice is a stand-in for ElevenLabs."""
import base64
import copy
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time

import httpx
import pytest
from PIL import Image

from creatoros.maker import cards, job as J, pack, places, plan, run, speech, thumbs
from creatoros.production import framescan, voice
from tests.test_pc_episode_and_channels import ROOT

CID, WHO = "abcdefghijk", "ep99-keeper"
VOICE = places.CHANNELS["Character Trial"]["voice"]


class Eleven:
    """ElevenLabs, as far as the maker sees it. The sound is a tone as long as the words would take."""
    def __init__(self, tmp, used=1000, limit=131000):
        self.used, self.limit, self.tmp, self.said, self.breaks = used, limit, tmp, [], None

    def handle(self, req):
        if req.url.path == "/v1/user/subscription":
            return httpx.Response(200, json={"character_count": self.used, "character_limit": self.limit})
        t = json.loads(req.content)["text"]
        if self.breaks == "before":
            raise httpx.ConnectError("no route")
        self.used += len(t)
        self.said.append(t)
        if self.breaks == "after":
            raise httpx.ReadTimeout("the answer was lost")
        f = self.tmp / "tone.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=220:duration={len(t) * .05 + .1:.2f}", "-ar", "44100", "-ac", "1", str(f)], check=True)
        return httpx.Response(200, json={"audio_base64": base64.b64encode(f.read_bytes()).decode(), "alignment": {
            "characters": list(t), "character_start_times_seconds": [k * .05 for k in range(len(t))], "character_end_times_seconds": [k * .05 + .05 for k in range(len(t))]}})


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    f = tmp_path_factory.mktemp("makerfilm") / "film.mp4"
    subprocess.run([sys.executable, str(ROOT / "phase3/fixtures/make_source_film.py"), str(f)], check=True, capture_output=True)
    return f


@pytest.fixture
def pc(tmp_path, monkeypatch, film):
    for d in ("episodes/_jobs", "episodes/_control", "clips/library/dexter", "making", "saved"):
        (tmp_path / d).mkdir(parents=True)
    os.link(film, tmp_path / "clips/library/dexter" / f"{CID}.mp4")
    for k, v in (("EPISODES", "episodes"), ("CLIPS", "clips"), ("MAKING", "making"), ("VOICE_SAVED", "saved")):
        monkeypatch.setenv(f"CREATOROS_{k}", str(tmp_path / v))
    monkeypatch.setenv("CREATOROS_ELEVENLABS_PREPAID", "1")
    monkeypatch.setenv("CREATOROS_ELEVENLABS_API_KEY", "k")
    e = Eleven(tmp_path)
    monkeypatch.setattr(voice, "_http", lambda: httpx.Client(transport=httpx.MockTransport(e.handle)))
    voice._plan.clear()
    p = type("PC", (), {"tmp": tmp_path, "el": e, "jobs": tmp_path / "episodes/_jobs", "ep": tmp_path / "episodes"})
    p.want = lambda **kw: places.write(p.ep / "_control/state.json", {"making": True, "voice_allowed": True, "videos": {}, **kw})
    p.want()
    return p


def shot(a, b, **kw):
    return {"clip": CID, "from": a, "to": b, **kw}


def a_job(slug=WHO, **kw):
    at = (dt.datetime.now(places.tz()) + dt.timedelta(days=5)).replace(microsecond=0).isoformat()
    return {"format": 1, "slug": slug, "channel": "Character Trial", "slot": at, "title": "The Keeper Knew", "voice": {"voice": VOICE}, "card_seconds": 1.0,
            "lines": [{"id": "k1", "show": {"clip": CID, "ranges": [[12.0, 13.5]]}, "captions": [["Nobody has climbed these.", 0.1, 1.3]]},
                      {"id": "h1", "say": "He knew the whole time, and he said nothing.", "shots": [shot(16.2, 18.8), shot(19.3, 22.8, on="and he said")], "tag": "THE KEEPER/He knew@0.2-1.5"},
                      {"id": "X1", "card": {"label": "Exhibit 1", "title": "The stairs"}},
                      {"id": "a1", "say": "Look at the stairs again.", "shots": [shot(4.2, 7.3)], "banner": "red:THE THEORY@0-9"},
                      {"id": "r1", "picture": "rule.png", "seconds": 0.8},
                      {"id": "a2", "say": "Nobody climbs them. Somebody lights the lamp.", "shots": [shot(8.2, 9.4)], "spare": [shot(23.4, 26.8)]}],
            "thumbnails": [{"role": "Upload", "file": "THUMB_A_he_knew.jpg", "ground": {"glow": ["#DE2222", "#960C10"]},
                            "layers": [{"image": {"clip": CID, "at": 13.0}, "height": 500, "x": 500, "y": 100, "outline": 6, "shadow": True}, {"text": "HE KNEW", "size": 120, "x": 40, "y": 520, "edge": "#000000"}]}],
            "post": {"description": "A keeper.\n\n{chapters}\n\n#Keeper", "tags": ["keeper", "lamp"], "pinned": "Did he?", "settings": ["Not made for kids"], "opening": "He knew"}, **kw}


def hand_over(pc, job, passed=True, pictures=("rule.png",)):
    d = pc.jobs / job["slug"]
    (d / "pictures").mkdir(parents=True, exist_ok=True)
    for n in pictures:
        if not (d / "pictures" / n).exists():
            Image.new("RGB", (960, 540), (20, 90, 160)).save(d / "pictures" / n)
    (d / "job.json.part").write_text(json.dumps(job))
    os.utime(d / "job.json.part", (time.time() - 60,) * 2)
    (d / "job.json.part").rename(d / "job.json")
    if passed:
        (d / "review.json").write_text(json.dumps({"reviews": [{"gate": "script", "sha": J.script_sha(job), "verdict": "GO", "summary": "fine", "at": "2026-12-27T10:00:00+11:00"}]}))
    return d


def status(pc, slug=WHO):
    return places.read(pc.jobs / slug / "status.json")


def test_a_job_becomes_a_finished_video_waiting_for_its_check_and_a_change_repaints_only_what_it_touches(pc):
    job = a_job()
    hand_over(pc, job)
    m = run.Maker()
    assert m.step() is True
    s = status(pc)
    assert s["state"] == "delivered", s
    d = pc.ep / WHO
    f = d / "ep99_keeper_FINAL.mp4"
    c = places.read(d / "CHECK.json")
    assert c["state"] == "waiting for its check" and c["sha256"] == run._sha(f) == s["sha256"] and c["made_by"] == "CreatorOS"
    assert not (d / "review.json").exists()                                             # it never passes its own work
    text = (d / "POST-PACK.md").read_text()
    from creatoros import morning
    p = morning.read_pack(text)
    assert p["file"] == f.name and p["title"] == "The Keeper Knew" and p["tags"] == "keeper, lamp" and p["pinned"] == "Did he?" and p["thumbs"] == {"Upload": "THUMB_A_he_knew.jpg"}
    assert "Chapters\n0:00 He knew" in p["description"] and morning.pack_slot(p["slot"], places.tz()).minute == dt.datetime.fromisoformat(job["slot"]).minute
    assert Image.open(d / "THUMB_A_he_knew.jpg").size == (1280, 720)
    assert pc.el.said == [t for _, t in J.spoken(job)] and s["characters_bought"] == sum(map(len, pc.el.said))
    lufs, peak = run._loudness(f)
    assert -16 < lufs < -13.5 and peak <= -1.0
    assert framescan.scan(str(f))["frames"] == round(c["seconds"] * 24)
    assert any("13:00" in n for n in c["look_at"])                                      # too short, and it says so
    assert m.step() is False                                                            # nothing left to do
    # one tag changes: no voice, no cutting, and only the stretches it shows in
    n, cuts = len(pc.el.said), {x.name: x.stat().st_mtime_ns for x in (pc.tmp / "making" / WHO / "cut").glob("*.mp4")}
    new = copy.deepcopy(job)
    new["lines"][1]["tag"] = "THE KEEPER/He always knew@0.2-1.5"
    hand_over(pc, new, passed=False)                                                    # the words are the same, so the verdict on the script still holds
    assert m.step() is True and status(pc)["state"] == "delivered", status(pc)
    s2 = status(pc)
    assert len(pc.el.said) == n and {x.name: x.stat().st_mtime_ns for x in (pc.tmp / "making" / WHO / "cut").glob("*.mp4")} == cuts
    assert s2["sha256"] != s["sha256"] and s2["painted"] <= 1
    old = list((d / "_earlier").glob("*/ep99_keeper_FINAL.mp4"))
    assert len(old) == 1 and run._sha(old[0]) == s["sha256"]                            # nothing is deleted
    # a new clip for one line: that line is cut again, the others are not
    new["lines"][3]["shots"] = [shot(27.2, 30.5)]
    hand_over(pc, new, passed=False)
    assert m.step() is True and status(pc)["state"] == "delivered"
    after = {x.name: x.stat().st_mtime_ns for x in (pc.tmp / "making" / WHO / "cut").glob("*.mp4")}
    assert len(after) == len(cuts) + 1 and all(after[k] == v for k, v in cuts.items()) and len(pc.el.said) == n


def test_kenjis_look_is_made_the_same_way(pc):
    k = places.CHANNELS["Kenji Rambles"]["voice"]
    job = a_job(channel="Kenji Rambles", voice={"voice": k}, credit="THE KEEPER / OWN WORK", notice="ANIME ONLY",
                lines=[{"id": "h1", "say": "This guy is scared of him.", "scenes": [
                    {"background": "blur", "elements": [{"clip": CID, "from": 16.5, "to": 18.0, "x": 500, "y": 460, "width": 640, "turn": -3, "tag": "KEEPER"}, {"text": "He is *scared*", "x": 880, "y": 420}]},
                    {"on": "of him", "background": "orange", "elements": [{"icon": "skull", "x": 960, "y": 700}, {"stamp": "RUN", "x": 960, "y": 300}]}]},
                       {"id": "a1", "card": {"label": "CASE 1", "title": "The stairs"}},
                       {"id": "b1", "show": {"clip": CID, "ranges": [[12.0, 13.2]]}, "captions": [["Nobody has climbed.", 0.1, 1.0]], "score": "LOST 1",
                        "scenes": [{"background": "blur", "elements": [{"clip": CID, "from": 12.0, "x": 960, "y": 460, "width": 700}]}]}])
    hand_over(pc, job, pictures=())
    assert run.Maker().step() is True
    s = status(pc)
    assert s["state"] == "delivered", s
    f = pc.ep / WHO / "ep99_keeper_FINAL.mp4"
    x = framescan.scan(str(f))
    assert x["frames"] == round(places.read(pc.ep / WHO / "CHECK.json")["seconds"] * 24) and x["black"] == []
    got = {}                                                                            # the painter gives the same picture twice
    lay = {"n": 48, "shots": [{"line": "a", "f0": 0, "f1": 48, "bg": "red", "sweep": True, "els": [{"icon": "crown", "t": 0.1}], "section": "X", "score": "", "k": 0}], "caps": [], "chapters": [], "credit": "", "notice": ""}
    for q in range(2):
        cards.frames(lay, lay["shots"], {}, None, lambda i, c, q=q: got.setdefault((q, i), c.copy()), want={30})
    assert (got[0, 30] == got[1, 30]).all()


REFUSED = [
    ("a missing part", lambda j: j.pop("post"), "missing: post"),
    ("a word that is not in the format", lambda j: j.update(colour="red"), "not part of the format: colour"),
    ("another channel's voice", lambda j: j["voice"].update(voice=places.CHANNELS["Benny Rewinds"]["voice"]), "not Character Trial's"),
    ("a clip that is not here", lambda j: j["lines"][1]["shots"][0].update(clip="ZZZZZZZZZZZ"), "ZZZZZZZZZZZ is not on this PC"),
    ("too few pictures for a line", lambda j: j["lines"][3].update(shots=[shot(4.2, 4.9)]), "its shots fill only 0.7"),
    ("a cue that is not said", lambda j: j["lines"][1]["shots"][1].update(on="never said"), "'never said' are not in it"),
    ("a show line without captions", lambda j: j["lines"][0].pop("captions"), "has no captions"),
    ("a picture that is not there", lambda j: j["lines"][4].update(picture="other.png"), "other.png is not in the pictures folder"),
    ("a picture outside the folder", lambda j: j["lines"][4].update(picture="../job.json"), "not a plain picture name"),
    ("a slot without a time zone", lambda j: j.update(slot="2027-01-04T03:10"), "time zone"),
    ("the same line twice", lambda j: j["lines"][3].update(id="h1"), "line h1 is there twice"),
    ("a label the painter does not know", lambda j: j["lines"][3].update(banner="purple:NO@0-1"), "banner needs"),
    ("no place for the chapters", lambda j: j["post"].update(description="Hello"), "{chapters}"),
    ("no upload thumbnail", lambda j: j["thumbnails"][0].update(role="Second"), "role Upload"),
    ("a thumbnail file elsewhere", lambda j: j["thumbnails"][0].update(file="../THUMB_A.jpg"), "file name must look like"),
    ("too many characters", lambda j: j["lines"].extend({"id": f"z{k}", "say": "word " * 200, "shots": [shot(0, 70)]} for k in range(13)), "One video may use 13,000"),
]


@pytest.mark.parametrize("name,change,says", REFUSED, ids=[r[0] for r in REFUSED])
def test_an_incomplete_job_is_sent_back_with_a_plain_reason_and_costs_nothing(pc, name, change, says):
    job = a_job()
    change(job)
    hand_over(pc, job, passed=False)
    d = pc.jobs / WHO
    (d / "review.json").write_text(json.dumps({"reviews": [{"gate": "script", "sha": J.script_sha(job), "verdict": "GO", "summary": "x", "at": "1"}]}) if "lines" in job and "post" in job else "{}")
    assert run.Maker().step() is False
    s = status(pc)
    assert s["state"] == "refused" and any(says in r for r in s["reasons"]), s["reasons"]
    assert pc.el.said == [] and not (pc.ep / WHO).exists()


def test_only_a_script_the_stand_in_passed_is_made_and_a_new_word_needs_a_new_verdict(pc):
    job = a_job()
    hand_over(pc, job, passed=False)
    m = run.Maker()
    assert m.step() is False and "has not passed this exact script" in status(pc)["reasons"][0]
    sha = J.script_sha(job)
    other = copy.deepcopy(job)
    other["lines"][1]["shots"].reverse()
    assert J.script_sha(other) == sha                                                    # another shot is not another script
    other["lines"][1]["say"] += " Ever."
    assert J.script_sha(other) != sha
    (pc.jobs / WHO / "review.json").write_text(json.dumps({"reviews": [{"gate": "script", "sha": sha, "verdict": "FIX", "summary": "The date is wrong", "at": "2026-12-27"}]}))
    assert m.step() is False and "The date is wrong" in status(pc)["reasons"][0] and pc.el.said == []


def test_half_a_job_and_a_link_are_left_alone(pc):
    d = pc.jobs / WHO
    d.mkdir()
    (d / "job.json.part").write_text("{")
    m = run.Maker()
    assert m.step() is False and not (d / "status.json").exists()
    (d / "job.json").write_text("{\"format\": 1,")
    os.utime(d / "job.json", (time.time() - 60,) * 2)
    assert m.step() is False and "cannot be read" in status(pc)["reasons"][0]
    os.symlink(pc.tmp, pc.jobs / "ep98-link")
    assert m.step() is False and not (pc.tmp / "status.json").exists()


# -- the voice

def test_nothing_is_voiced_until_the_owner_allows_it_and_then_it_carries_on_by_itself(pc):
    pc.want(voice_allowed=False)
    hand_over(pc, a_job())
    m = run.Maker()
    m.step()
    s = status(pc)
    assert s["state"] == "needs_you" and "have not allowed" in s["why"] and pc.el.said == []
    assert m.step() is False                                                            # it does not keep asking
    pc.want(voice_allowed=True)
    assert m.look(pc.jobs / WHO) is not None


def test_the_whole_script_must_fit_with_what_is_kept_for_the_finale(pc):
    job = a_job()
    d, n = hand_over(pc, job), sum(len(t) for _, t in J.spoken(job))
    pc.el.used = pc.el.limit - (n + 1000 + 13000) + 1                                     # one character short
    with pytest.raises(speech.Hold, match="13,000 are kept for ep07-finale"):
        speech.speak(d, job, allowed=True)
    assert pc.el.said == []
    pc.el.used -= 1
    assert speech.speak(d, job, allowed=True) == n
    # the finale itself may use what was kept for it, and once it exists nothing is kept any more
    assert places.held_back() == {"slug": "ep07-finale", "characters": 13000}
    pc.el.used = pc.el.limit - (n + 1000)
    f = a_job("ep07-finale")
    assert speech.speak(hand_over(pc, f), f, allowed=True) == n                           # its own takes, bought for its own folder
    (pc.ep / "ep07-finale").mkdir()
    (pc.ep / "ep07-finale/x_FINAL.mp4").write_bytes(b"x")
    assert places.held_back() is None


def test_a_line_is_never_bought_twice_whatever_happens_in_between(pc, monkeypatch):
    job = a_job()
    d = hand_over(pc, job)
    monkeypatch.setattr(speech, "SETTLE", -5)
    pc.el.breaks = "before"                                                             # the line never reached ElevenLabs
    with pytest.raises(speech.Hold, match="connection to ElevenLabs broke"):
        speech.speak(d, job, allowed=True)
    pc.el.breaks = "after"                                                              # it did, and the answer was lost
    with pytest.raises(speech.Hold, match="connection to ElevenLabs broke") as e:
        speech.speak(d, job, allowed=True)
    assert len(pc.el.said) == 1 and not e.value.person
    pc.el.breaks = None
    with pytest.raises(speech.Hold, match="may have charged") as e:                       # so it is not simply asked again
        speech.speak(d, job, allowed=True)
    assert e.value.person and len(pc.el.said) == 1
    n = sum(len(t) for _, t in J.spoken(job))
    assert speech.speak(d, job, allowed=True, allow_repeat=True) == n                     # a person said yes
    assert speech.spent(d) == n + len(job["lines"][1]["say"])                             # and it counts towards the video's limit
    said = len(pc.el.said)
    assert speech.speak(d, job, allowed=True) == 0 and len(pc.el.said) == said
    # a later question right after a loss waits a minute before trusting the plan's count
    monkeypatch.setattr(speech, "SETTLE", 60)
    speech._note(d / "voice", ask="q", key="nothere", line="z", state="asked", characters=5, used_before=pc.el.used)
    job["lines"][1]["say"] = "Another line."
    with pytest.raises(speech.Hold, match="In a minute"):
        speech.speak(d, job, allowed=True)


def test_one_video_never_uses_more_than_its_share_however_often_it_changes(pc, monkeypatch):
    job = a_job()
    d = hand_over(pc, job)
    monkeypatch.setattr(places, "VIDEO_CHARACTERS", 150)
    speech.speak(d, job, allowed=True)
    job["lines"][1]["say"] = "He knew it for years and years, and he said nothing at all to anyone."
    with pytest.raises(speech.Hold, match="One video may use 150"):
        speech.speak(d, job, allowed=True)


def test_takes_made_elsewhere_are_used(pc):
    job = a_job()
    d = hand_over(pc, job)
    speech.speak(d, job, allowed=True)
    k = voice.saved_key(job["lines"][1]["say"], VOICE)
    for e in (".wav", ".json"):
        os.replace(d / "voice" / (k + e), pc.tmp / "saved" / (k + e))
    said = len(pc.el.said)
    assert speech.speak(d, job, allowed=False) == 0 and len(pc.el.said) == said and (d / "voice" / f"{k}.wav").is_file()


# -- stopping, order, trouble

def test_what_the_owner_paused_or_stopped_is_left_alone_and_carries_on_later(pc):
    hand_over(pc, a_job())
    m = run.Maker()
    for want, says in (({"making": False}, "paused all"), ({"paused_channels": ["Character Trial"]}, "paused Character Trial"), ({"videos": {WHO: {"stopped": True}}}, "stopped this video"),
                       ({"videos": {WHO: {"uploaded": True}}}, "marked this video as uploaded"), ({"videos": {WHO: {"hold": "you said no to this topic"}}}, "said no"),
                       ({"stop_switch": True}, "stop switch"), ({"channel_problems": {"Character Trial": "this channel has no winning template of its own yet"}}, "winning template")):
        pc.want(**want)
        assert m.step() is False and says in status(pc)["why"] and status(pc)["state"] == "held"
    (pc.ep / "_control/state.json").unlink()                                             # nobody has said anything: nothing is made
    assert m.step() is False and pc.el.said == []


def test_a_stop_in_the_middle_keeps_what_is_made_and_a_new_start_does_only_the_rest(pc, monkeypatch):
    hand_over(pc, a_job())
    real, seen = run.Video.at, []

    def at(self, stage, part=0.0):
        real(self, stage, part)
        seen.append(stage)
        if stage == "cut" and part and seen.count("cut") == 3:                            # part of the way through
            pc.want(videos={WHO: {"stopped": True}})
            self._last = 0
    monkeypatch.setattr(run.Video, "at", at)
    assert run.Maker().step() is True
    s = status(pc)
    done = {f.name: f.stat().st_mtime_ns for f in (pc.tmp / "making" / WHO / "cut").glob("*.mp4") if "part" not in f.name}
    assert s["state"] == "held" and "stopped" in s["why"] and 0 < len(done) < 6 and not (pc.ep / WHO).exists()
    pc.want()
    monkeypatch.setattr(run.Video, "at", real)
    said = len(pc.el.said)
    assert run.Maker().step() is True and status(pc)["state"] == "delivered"             # a new maker, as after a restart
    now = {f.name: f.stat().st_mtime_ns for f in (pc.tmp / "making" / WHO / "cut").glob("*.mp4")}
    assert all(now[k] == v for k, v in done.items()) and len(pc.el.said) == said


def test_the_whole_program_can_be_killed_and_started_again(pc):
    job = a_job()
    d = hand_over(pc, job)
    speech.speak(d, job, allowed=True)                                                   # the voice is there, so the real program needs no network
    pieces = lambda: {f.name: f.stat().st_mtime_ns for f in (pc.tmp / "making" / WHO / "cut").glob("*.mp4") if "part" not in f.name}  # noqa: E731
    env = {**os.environ, "CREATOROS_ELEVENLABS_API_KEY": "", "PYTHONPATH": str(ROOT)}
    start = lambda: subprocess.Popen([sys.executable, "-m", "creatoros.maker", "run"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)  # noqa: E731

    def until(what, p):
        for _ in range(1200):
            if what():
                return
            assert p.poll() is None, "the maker ended by itself"
            time.sleep(.1)
        raise AssertionError(status(pc))
    p = start()
    try:
        until(lambda: len(pieces()) >= 2, p)
    finally:
        os.killpg(p.pid, signal.SIGKILL)                                                 # as when the PC goes off
        p.wait()
    before = pieces()
    assert status(pc)["state"] == "making" and not (pc.ep / WHO).exists()
    p = start()
    try:
        until(lambda: status(pc)["state"] == "delivered", p)
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    assert all(pieces()[k] == v for k, v in before.items()) and (pc.ep / WHO / "CHECK.json").is_file() and len(pc.el.said) == 3


def test_first_in_line_goes_first_then_the_soonest_slot(pc):
    t = lambda d: (dt.datetime.now(places.tz()) + dt.timedelta(days=d)).isoformat()  # noqa: E731
    for slug, d in (("ep-a", 9), ("ep-b", 3), ("ep-c", 6)):
        hand_over(pc, a_job(slug, slot=t(d)))
    m = run.Maker()
    assert [x[2].name for x in m.queue()] == ["ep-b", "ep-c", "ep-a"]
    pc.want(first=["ep-a"])
    assert [x[2].name for x in m.queue()] == ["ep-a", "ep-b", "ep-c"]
    assert status(pc, "ep-b")["state"] == "queued" and status(pc, "ep-b")["why"] == "1 before it in line"


def test_a_step_that_fails_is_tried_again_then_waits_for_a_person(pc, monkeypatch):
    hand_over(pc, a_job())
    monkeypatch.setattr(run, "WAIT", 0)
    monkeypatch.setattr(run.Video, "voices", lambda self: 1 / 0)
    m = run.Maker()
    for n in (1, 2):
        assert m.step() is True and status(pc)["state"] == "waiting" and status(pc)["tries"] == n
    assert m.step() is True and status(pc)["state"] == "failed" and "ZeroDivisionError" in status(pc)["why"]
    assert m.step() is False
    monkeypatch.undo()
    for k, v in (("EPISODES", "episodes"), ("CLIPS", "clips"), ("MAKING", "making"), ("VOICE_SAVED", "saved")):
        os.environ[f"CREATOROS_{k}"] = str(pc.tmp / v)
    try:
        pc.want(videos={WHO: {"retry": "one"}})
        assert m.look(pc.jobs / WHO) is not None and status(pc)["retry_seen"] == "one"
    finally:
        for k in ("EPISODES", "CLIPS", "MAKING", "VOICE_SAVED"):
            os.environ.pop(f"CREATOROS_{k}", None)


def test_a_finished_video_somebody_else_made_is_never_replaced(pc):
    (pc.ep / WHO).mkdir()
    (pc.ep / WHO / "ep99_keeper_v2_FINAL.mp4").write_bytes(b"Claude's own")
    hand_over(pc, a_job())
    assert run.Maker().step() is False and "did not make" in status(pc)["reasons"][0]
    assert (pc.ep / WHO / "ep99_keeper_v2_FINAL.mp4").read_bytes() == b"Claude's own" and pc.el.said == []


def test_only_old_pieces_are_cleared_and_never_what_was_paid_for_or_finished(pc):
    for slug, days in (("ep-old", 20), ("ep-new", 2)):
        (pc.tmp / "making" / slug / "cut").mkdir(parents=True)
        (pc.jobs / slug / "voice").mkdir(parents=True)
        (pc.jobs / slug / "voice/a.wav").write_bytes(b"paid")
        places.write(pc.jobs / slug / "status.json", {"state": "delivered", "delivered_at": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat()})
    (pc.tmp / "making/ep-busy").mkdir()
    assert run.Maker().tidy() == ["ep-old"]
    assert (pc.tmp / "making/ep-new/cut").is_dir() and (pc.tmp / "making/ep-busy").is_dir() and (pc.jobs / "ep-old/voice/a.wav").read_bytes() == b"paid"


def test_the_heartbeat_gives_the_real_count_or_says_why_not(pc, monkeypatch):
    m = run.Maker()
    m.beat()
    b = places.read(pc.jobs / "_maker.json")
    assert b["credits"]["left"] == 130000 and b["held_back"]["characters"] == 13000 and "k" not in json.dumps(b["credits"]).split('"')
    monkeypatch.setenv("CREATOROS_ELEVENLABS_API_KEY", "")
    m = run.Maker()
    m.beat()
    assert "left" not in places.read(pc.jobs / "_maker.json")["credits"] and "not set up" in places.read(pc.jobs / "_maker.json")["credits"]["problem"]


# -- small parts

def test_shots_fill_a_line_exactly_and_say_when_they_cannot():
    words = [["He", 0, .3], ["knew", .3, .6], ["and", 2.0, 2.2], ["left", 2.2, 2.6]]
    a, b, c = shot(0, 1.2), shot(5, 9), shot(20, 21)
    got = plan.fill("x", [a, {**b, "on": "and left"}], [c], 3.0, words)
    assert [s["from"] for s, _ in got] == [0, 20, 5] and abs(sum(d for _, d in got) - 3.0) < .001 and abs(got[0][1] + got[1][1] - 2.06) < .001
    with pytest.raises(J.JobError, match="line x needs 0.9 more seconds"):
        plan.fill("x", [a], [], 2.06, words)
    assert plan.fill("x", [{**a, "seconds": .5}, {**b, "seconds": 1.5}], [], 2.0, words)[0][1] == .5


def test_small_leftovers_are_covered_and_the_rest_is_for_a_person():
    base = [{"n": 48, "src": CID, "a": 1.0, "bite": False, "id": "h1"}, {"n": 40, "src": CID, "a": 9.0, "bite": True, "id": "k1"}]
    k0, k1 = (x[2] for x in plan.spans(base))
    found = [{"kind": "leftover", "edge": "end", "frames": 3, "frame": 45, "segment": k0}, {"kind": "leftover", "edge": "start", "frames": 2, "frame": 48, "segment": k1},
             {"kind": "flash", "frames": 2, "frame": 20}]
    fixes, look = plan.fixes_for(found, base, {})
    assert fixes == {k0: {"end": 3}} and len(look) == 2


def test_chapters_follow_youtubes_rules():
    job = a_job()
    assert pack.chapters(job, [("X1", "A", 4.0), ("X2", "B", 31.9), ("X3", "C", 38.0), ("X4", "D", 700.2)]) == [("0:00", "He knew"), ("0:32", "B"), ("11:40", "D")]


def test_the_next_run_is_worked_out_from_the_schedule(monkeypatch):
    at = lambda *a: dt.datetime(*a, tzinfo=places.tz())  # noqa: E731
    assert places.next_claude_run(at(2026, 12, 27, 21, 0)) == (at(2026, 12, 28, 2, 11), "the nightly run")
    assert places.next_claude_run(at(2027, 1, 3, 3, 0)) == (at(2027, 1, 3, 13, 38), "the Sunday research")
    monkeypatch.setenv("CREATOROS_CLAUDE_RUNS", "")
    assert places.next_claude_run() is None


def test_a_thumbnail_is_refused_for_what_it_cannot_paint():
    t = a_job()["thumbnails"][0]
    assert thumbs.problems(t) == []
    assert thumbs.problems({**t, "layers": [{"text": "X", "size": 5000}]}) and thumbs.problems({**t, "ground": {"colour": "red"}}) and thumbs.problems({**t, "layers": []})


def test_the_maker_holds_no_sign_in_and_no_database():
    """It reads and writes files. Nothing in it can reach YouTube, the database or the clip downloader."""
    for f in (ROOT / "creatoros/maker").glob("*.py"):
        t = f.read_text()
        for word in ("psycopg", "CREATOROS_DSN", "youtube_fetch", "googleapis", "oauth", "yt_dlp", "from .. import db", "clip-requests"):
            assert word not in t, (f.name, word)
