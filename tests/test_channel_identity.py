"""The fixed preset of each channel (Hamdan, 27 Dec 2026): held by CreatorOS, shown read only, and used to refuse a job that does not match it."""
import copy
import json

import pytest

from creatoros import channel_setup
from creatoros.maker import job as J, places
from creatoros.production.voice import parse_voice
from creatoros.ui.identity_block import FOLLOWS, identity_block
from tests.test_maker import a_job, film, hand_over, pc as maker_pc  # noqa: F401
from tests.test_pc_episode_and_channels import ROOT, _q, pc  # noqa: F401
from tests.test_studio import S  # noqa: F401

FILE = ROOT / "phase10/channels/setup.json"
SPEC = json.loads(FILE.read_text(encoding="utf-8"))
BY = {c["name"]: c["creatoros"] for c in SPEC["channels"]}


def _profiles(dsn):
    return {r["name"]: r for r in _q(dsn, "select c.name, c.status, c.profile, t.uploads_per_week from channel c left join channel_target t on t.channel_id = c.id")}


def test_the_preset_is_complete_for_all_four_channels():
    assert set(BY) == set(places.CHANNELS) and len(BY) == 4
    for name, c in BY.items():
        i = c["identity"]
        for k in ("handle", "niche", "one_line", "question", "shows", "not", "viewer", "host", "host_note", "feels_like", "always", "never", "ending", "look"):
            assert i[k], (name, k)
        assert not set(c) & set(channel_setup.RETIRED)
    assert BY["Character Trial"]["identity"]["shows"] == ["Dexter (with Resurrection)", "Breaking Bad", "Better Call Saul"]
    assert {n: c["uploads_per_week_now"] for n, c in BY.items()} == {"Character Trial": 3, "Marlo Does Lore": 2, "Benny Rewinds": 2, "Kenji Rambles": 2}
    assert SPEC["shared"]["length"] == {"from": "13:00", "to": "14:45"} and len(SPEC["shared"]["topic_test"]) == 4


def test_the_maker_and_the_preset_never_disagree_on_voice_or_tempo():
    for name, c in BY.items():
        assert parse_voice(places.CHANNELS[name]["voice"]) == parse_voice(c["voice"]), name
        assert places.CHANNELS[name]["tempo"] == c["tempo"], name


def test_setup_replaces_saved_settings_and_touches_nothing_else(pc, tmp_path):  # noqa: F811
    dsn, _ = pc
    from psycopg.types.json import Jsonb

    from creatoros import db
    old = {"lane": "The Walking Dead from 5 Jan", "cadence": "1 upload a week", "voice": "old", "uploads_per_week_now": 1, "finish": {"music": "own"}}
    with db.admin_connect(dsn) as c:
        c.execute("update channel set profile = profile || %s where name = 'Benny Rewinds'", (Jsonb({"creatoros": old}),))
        c.execute("insert into channel_target (workspace_id, channel_id, uploads_per_week, author_kind, author_ref)"
                  " select workspace_id, id, 1, 'step', 'channel-setup' from channel where name = 'Benny Rewinds'")
        c.commit()
    before = _profiles(dsn)
    assert all("settings saved" in x for x in channel_setup.run(dsn, str(FILE)))
    after = _profiles(dsn)
    for name, r in after.items():
        a, b = dict(r["profile"]), dict(before[name]["profile"])
        held = a.pop("creatoros")
        b.pop("creatoros", None)
        assert a == b and r["status"] == before[name]["status"]
        assert held["identity"] == BY[name]["identity"] and held["shared"] == SPEC["shared"] and held["tempo"] == BY[name]["tempo"]
        assert r["uploads_per_week"] == BY[name]["uploads_per_week_now"]
    benny = after["Benny Rewinds"]["profile"]["creatoros"]
    assert "lane" not in benny and "cadence" not in benny and benny["finish"] == {"music": "own"} and "speed=0.94" in benny["voice"]
    n = _q(dsn, "select count(*) as n from audit_log where action = 'channel.setup'")[0]["n"]
    assert n == 4
    again = channel_setup.run(dsn, str(FILE))                                            # a second update changes and records nothing
    assert all("already up to date, 0 idea(s) added" in x for x in again)
    assert _profiles(dsn) == after and _q(dsn, "select count(*) as n from audit_log where action = 'channel.setup'")[0]["n"] == n


def test_the_channel_page_shows_who_the_channel_is_and_offers_no_button_for_it(S):  # noqa: F811
    ids = {r["name"]: r["id"] for r in _q(S.dsn, "select id, name from channel")}
    for name, c in BY.items():
        page = S.cl.get(f"/channels/{ids[name]}/settings")
        assert page.status_code == 200
        block = page.text.split('<section class="ident"', 1)[1].split("</section>", 1)[0]
        assert c["identity"]["one_line"] in block and FOLLOWS in block and c["identity"]["look"]["colours"][0][1] in block
        assert f"{c['uploads_per_week_now']} uploads a week" in block and "13:00 to 14:45 long" in block
        assert not any(x in block for x in ("<button", "<form", "<input", "data-act"))


def test_the_block_escapes_what_it_shows_and_is_empty_without_a_preset():
    assert identity_block("X", None) == "" and identity_block("X", {"creatoros": {"voice": "v"}}) == ""
    s = copy.deepcopy(BY["Kenji Rambles"])
    s["identity"]["host"], s["identity"]["look"]["colours"][3][1] = "<script>x</script>", "red;} body{display:none"
    out = identity_block("Kenji <b>", {"creatoros": s})
    assert "<script" not in out and "display:none" not in out and "Kenji <b>" not in out


@pytest.mark.parametrize("change, says", [
    ({"channel": "Lore Drop"}, "there is no channel called 'Lore Drop'"),
    ({"channel": "Marlo Does Lore"}, "the voice settings are not Marlo Does Lore's"),
    ({"voice": {"voice": BY["Character Trial"]["voice"].replace("stability=0.5", "stability=0.3")}}, "the voice settings are not Character Trial's"),
    ({"voice": {"voice": BY["Character Trial"]["voice"], "tempo": 1.0}}, "the tempo 1.0 is not Character Trial's. It must be 0.955"),
    ({"voice": {"voice": BY["Character Trial"]["voice"], "tempo": "fast"}}, "the tempo fast is not Character Trial's"),
])
def test_a_job_that_does_not_match_the_preset_is_refused_with_the_reason(maker_pc, change, says):  # noqa: F811
    _, bad = J.check(hand_over(maker_pc, a_job(**change)))
    assert any(says in b for b in bad), bad


def test_a_job_with_the_presets_own_tempo_passes(maker_pc):  # noqa: F811
    _, bad = J.check(hand_over(maker_pc, a_job(voice={"voice": BY["Character Trial"]["voice"], "tempo": .955})))
    assert bad == []
