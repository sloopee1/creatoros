"""The per-channel look: running counts, coloured banners and key words."""
import pytest

from creatoros.production import finish

KEYS = "crime:CRIMES:#FF5C5C|arrest:ARRESTS:#FFF6E0"


def lay(params, counter=KEYS):
    plan = {"fps": 24, "frames": 240, "size": [1920, 1080], "duration": 10.0, "audio": [{"kind": "vo", "beat": "a", "t": 0.1}],
            "beats": [{"id": "a", "t0": 0.0, "t1": 5.0, "treatment": "footage"}, {"id": "b", "t0": 5.0, "t1": 10.0, "treatment": "footage"}],
            "segments": [{"t0": 0.0, "t1": 10.0, "beat": "a", "renderer": "footage", "frames": 240, "params": {}, "media": {}}]}
    return finish.layout(plan, [{"id": "a", "params": params}, {"id": "b", "params": {"count": "crime+arrest@1"}}],
                         {"a": {"words": [["Hello.", 0, .4]]}, "b": {"words": []}}, {"board": True, "counter": counter})


def test_counts_run_on_from_beat_to_beat():
    ev = lay({"count_show": "0.5", "count": "crime@2"})["tracker"]["events"]
    assert [(e["i"], e["state"], e["up"]) for e in ev] == [
        (12, {"crime": 0, "arrest": 0}, []), (48, {"crime": 1, "arrest": 0}, ["crime"]), (144, {"crime": 2, "arrest": 1}, ["crime", "arrest"])]


@pytest.mark.parametrize("bad", ["theft@2", "crime"])
def test_a_count_must_be_named_and_timed(bad):
    with pytest.raises(finish.FinishError, match="count needs names"):
        lay({"count": bad})


def test_banner_colours_and_key_words():
    got = {x["kind"]: x for x in lay({"banner": "#78CDFF:Fine@1-2", "pop": "$1.99@0-1"})["labels"]}
    assert got["banner"]["colour"] == "#78CDFF" and got["banner"]["text"] == "FINE" and got["pop"]["text"] == "$1.99"
    with pytest.raises(finish.FinishError):
        lay({"banner": "pink:Fine@1-2"})
