"""ElevenLabs on already-paid credits: it never voices a line the plan cannot cover, never runs with overage on the
account, needs the owner's key on the worker, and returns real word timings."""
import base64
import json
import subprocess

import httpx
import pytest

from creatoros.production import voice

MARK = "UgBBYS2sOqTuMpoF3BR0"


def _mp3(tmp_path):
    p = tmp_path / "a.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=1.2", "-ar", "44100",
                    "-ac", "1", str(p)], check=True)
    return base64.b64encode(p.read_bytes()).decode()


class Fake:
    def __init__(self, tmp_path, used=1000, limit=131000, overage="0"):
        self.used, self.limit, self.overage, self.calls, self.audio = used, limit, overage, [], _mp3(tmp_path)

    def handle(self, req: httpx.Request):
        assert req.headers.get("xi-api-key") == "k"
        self.calls.append((req.method, req.url.path))
        if req.url.path == "/v1/user/subscription":
            return httpx.Response(200, json={"character_count": self.used, "character_limit": self.limit,
                                             "current_overage": {"amount": self.overage, "currency": "usd"},
                                             "can_extend_character_limit": True, "max_credit_limit_extension": "unlimited"})
        if req.url.path == "/v1/voices":
            return httpx.Response(200, json={"voices": [{"name": "Mark - Natural Conversations", "voice_id": MARK},
                                                        {"name": "Other", "voice_id": "x" * 20}]})
        if req.url.path.endswith("/with-timestamps"):
            body = json.loads(req.content)
            self.last = body
            self.used += len(body["text"])
            text = body["text"]
            return httpx.Response(200, json={"audio_base64": self.audio, "alignment": {
                "characters": list(text), "character_start_times_seconds": [i * 0.05 for i in range(len(text))],
                "character_end_times_seconds": [i * 0.05 + 0.05 for i in range(len(text))]}})
        return httpx.Response(404)


@pytest.fixture
def el(monkeypatch, tmp_path):
    def make(**kw):
        f = Fake(tmp_path, **kw)
        monkeypatch.setattr(voice, "_http", lambda: httpx.Client(transport=httpx.MockTransport(f.handle)))
        monkeypatch.setenv("CREATOROS_ELEVENLABS_PREPAID", "1")
        monkeypatch.setenv("CREATOROS_ELEVENLABS_API_KEY", "k")
        return f
    return make


def test_voices_a_line_with_real_word_timings(el, tmp_path):
    f = el()
    out = tmp_path / "line.wav"
    info = voice.synthesize("elevenlabs_prepaid", "Quinn knew all along.", "Mark - Natural Conversations", str(out), 165)
    assert out.stat().st_size > 1000 and info["placeholder"] is False and info["voice_id"] == MARK
    assert [w[0] for w in info["word_times"]] == ["Quinn", "knew", "all", "along."]
    assert info["word_times"][1][1] == 0.3 and info["characters"] == len("Quinn knew all along.")
    assert voice.PROVIDERS["elevenlabs_prepaid"]["cost"]["kind"] == "prepaid_credits"
    # the pipelines' default espeak voice name means "the channel voice"
    assert voice.synthesize("elevenlabs_prepaid", "Hello again.", "en-us+m3", str(out))["voice_id"] == MARK


def test_refuses_a_line_the_plan_cannot_cover_and_sends_nothing(el, tmp_path):
    f = el(used=131000 - 520)                       # 520 left; 500 are kept in reserve
    with pytest.raises(voice.VoiceUnavailable, match="avoid new charges"):
        voice.synthesize("elevenlabs_prepaid", "a line of more than twenty characters", "", str(tmp_path / "x.wav"))
    assert not any(p.endswith("/with-timestamps") for _, p in f.calls)


def test_refuses_when_the_account_already_has_overage(el, tmp_path):
    f = el(overage="0.42")
    with pytest.raises(voice.VoiceUnavailable, match="overage"):
        voice.synthesize("elevenlabs_prepaid", "hi there", "", str(tmp_path / "x.wav"))
    assert not any(p.endswith("/with-timestamps") for _, p in f.calls)


def test_needs_the_owners_key_on_the_worker(monkeypatch, tmp_path):
    monkeypatch.delenv("CREATOROS_ELEVENLABS_PREPAID", raising=False)
    monkeypatch.setenv("CREATOROS_ELEVENLABS_API_KEY", "k")
    with pytest.raises(voice.VoiceUnavailable, match="not set up"):
        voice.synthesize("elevenlabs_prepaid", "hi", "", str(tmp_path / "x.wav"))
    # pay-as-you-go ElevenLabs stays refused
    with pytest.raises(voice.VoiceUnavailable):
        voice.synthesize("elevenlabs", "hi", "", str(tmp_path / "x.wav"))


def test_unknown_voice_name_is_refused(el, tmp_path):
    el()
    with pytest.raises(voice.VoiceUnavailable, match="not in the ElevenLabs account"):
        voice.synthesize("elevenlabs_prepaid", "hi there", "Nobody", str(tmp_path / "x.wav"))


def test_word_times_from_alignment():
    al = {"characters": list("ab cd"), "character_start_times_seconds": [0, .1, .2, .3, .4],
          "character_end_times_seconds": [.1, .2, .3, .4, .5]}
    assert voice.word_times(al) == [["ab", 0, 0.2], ["cd", 0.3, 0.5]]
    assert voice.word_times(None) == []


def test_a_channel_voice_spec_sets_model_and_settings(el, tmp_path):
    f = el()
    info = voice.synthesize("elevenlabs_prepaid", "Every Culling Game rule.", "IKne3meq5aSn9XLyUdCD;model=eleven_v4;stability=0.4;style=0.25",
                            str(tmp_path / "x.wav"))
    assert info["voice_id"] == "IKne3meq5aSn9XLyUdCD" and info["model"] == "eleven_v4"
    assert f.last["model_id"] == "eleven_v4" and f.last["voice_settings"]["stability"] == 0.4 and f.last["voice_settings"]["style"] == 0.25
    assert not any(p == "/v1/voices" for _, p in f.calls)       # an id needs no lookup


@pytest.fixture(autouse=True)
def _fresh_plan(monkeypatch):
    voice._plan.clear()
    monkeypatch.setattr(voice.time, "sleep", lambda s: None)


def test_a_line_already_paid_for_is_reused_and_costs_nothing(el, tmp_path, monkeypatch):
    f = el()
    d = tmp_path / "saved"
    d.mkdir()
    assert voice.save_line(str(d), "Said once.", MARK)["characters"] == 10
    n = len(f.calls)
    monkeypatch.setenv("CREATOROS_VOICE_SAVED", str(d))
    monkeypatch.delenv("CREATOROS_ELEVENLABS_API_KEY")                     # not even a key is needed
    r = voice.synthesize("elevenlabs_prepaid", "Said once.", MARK, str(tmp_path / "a.wav"))
    assert r["reused"] and r["characters"] == 0 and r["word_times"] and len(f.calls) == n
    with pytest.raises(voice.VoiceUnavailable):                              # other words are not
        voice.synthesize("elevenlabs_prepaid", "Said twice.", MARK, str(tmp_path / "b.wav"))


def test_waits_when_told_to_slow_down_and_does_not_read_the_plan_for_every_line(el, tmp_path):
    f = el()
    real, n = f.handle, {"429": 2}

    def handle(req):
        if n["429"]:
            n["429"] -= 1
            return httpx.Response(429, headers={"retry-after": "1"})
        return real(req)
    voice._http = lambda: httpx.Client(transport=httpx.MockTransport(handle))
    for t in ("one line here", "another line here"):
        voice.synthesize("elevenlabs_prepaid", t, MARK, str(tmp_path / "x.wav"))
    assert [p for _, p in f.calls].count("/v1/user/subscription") == 1


def test_near_the_limit_the_plan_is_read_before_every_line(el, tmp_path):
    f = el(used=131000 - 5000)
    for t in ("one line here", "another line here"):
        voice.synthesize("elevenlabs_prepaid", t, MARK, str(tmp_path / "x.wav"))
    assert [p for _, p in f.calls].count("/v1/user/subscription") == 2
