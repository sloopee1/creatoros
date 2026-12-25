"""The PC clip fetcher (outside CreatorOS): the real script, run in PowerShell against a stand-in yt-dlp. No request leaves."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PS1 = ROOT / "clip-fetcher/clip-fetcher.ps1"
pytestmark = pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs PowerShell")
ENV = {**os.environ, "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"}
BOT = "ERROR: [youtube] {id}: Sign in to confirm you\u2019re not a bot. This helps protect our community. Use --cookies-from-browser or --cookies for the authentication."

FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, re, shutil, sys
here = pathlib.Path(__file__).parent
ver = (here / "version").read_text().strip()
a = sys.argv[1:]
if "--version" in a: print(ver); sys.exit(0)
if "--list-extractors" in a: print("youtube" if not (here / "broken").exists() else "none"); sys.exit(0)
if a[-1] == "-v": print(f"[debug] yt-dlp version stable@{ver} from yt-dlp/yt-dlp [abc] (linux_exe)\n[debug] JS runtimes: deno-2.6.0\n[debug] Plugin directories: none"); sys.exit(2)
if "-U" in a:
    (here / "version").write_text((here / "new").read_text()); (here / "broken").touch() if (here / "breaks").exists() else None; sys.exit(0)
with open(here / "calls.jsonl", "a") as f: f.write(json.dumps(a) + "\n")
vid = re.search(r"([\w-]{11})$", a[-1]).group(1)
plan = json.loads((here / "plan.json").read_text())
ans = plan.get(vid, plan.get("*", "ok"))
if ans == "ok":
    out = a[a.index("-o") + 1].replace("%(id)s", vid).replace("%(ext)s", "mp4"); shutil.copy(here / "good.mp4", out); sys.exit(0)
print(ans.replace("{id}", vid)); sys.exit(1)
'''


@pytest.fixture()
def pc(tmp_path):
    hq, tool = tmp_path / "HQ", tmp_path / "tool"
    (hq / "tvclips").mkdir(parents=True)
    tool.mkdir()
    exe = tool / "yt-dlp"
    exe.write_text(FAKE)
    exe.chmod(0o755)
    (tool / "version").write_text("2026.12.12")
    (tool / "plan.json").write_text("{}")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-t", "3", str(tool / "good.mp4")], check=True)
    (tmp_path / "rel.json").write_text('{"tag_name": "2026.12.12"}')
    (tmp_path / "cfg.json").write_text(json.dumps({"spacing_seconds": 0, "min_free_gb": 0}))

    class PC:
        root, tools = hq, tool

        def queue(self, *ids):
            (hq / "tvclips/queue.txt").write_text("# url | folder\n" + "\n".join(f"https://www.youtube.com/watch?v={i} | tvclips/ep/src" for i in ids))

        def run(self, action="once", *extra, exe=exe):
            r = subprocess.run(["pwsh", "-NoProfile", "-File", str(PS1), "-Action", action, "-Hq", str(hq), "-StateDir", str(tmp_path / "state"),
                                "-HealthCopy", str(tmp_path / "health"), "-YtDlp", str(exe), "-ReleaseSource", str(tmp_path / "rel.json"),
                                "-ConfigFile", str(tmp_path / "cfg.json"), *extra], capture_output=True, text=True, env=ENV, timeout=240)
            assert r.returncode == 0, r.stdout + r.stderr
            assert "Exception" not in r.stderr and "Error:" not in r.stderr, r.stderr
            return r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""

        def plan(self, **p):
            (tool / "plan.json").write_text(json.dumps(p))

        def calls(self):
            f = tool / "calls.jsonl"
            return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

        def state(self):
            return json.loads((tmp_path / "state/state.json").read_text())

        def health(self):
            return json.loads((tmp_path / "health/health.json").read_text())

        def forget_pause(self):
            s = self.state()
            s["cooldown_until"] = None
            (tmp_path / "state/state.json").write_text(json.dumps(s))
        path = tmp_path
    return PC()


CASES = [  # real yt-dlp wording
    ("bot_verification", BOT),
    ("http_403", "ERROR: unable to download video data: HTTP Error 403: Forbidden"),
    ("rate_limited", "ERROR: [youtube] x: Unable to download API page: HTTP Error 429: Too Many Requests"),
    ("po_token_missing", "WARNING: [youtube] x: mweb client https formats require a GVS PO Token which was not provided. They will be skipped as they may yield HTTP Error 403.\n"
                         "ERROR: unable to download video data: HTTP Error 403: Forbidden"),
    ("private_video", "ERROR: [youtube] zGfqYh_O2mw: Private video. If the owner of this video has granted you access, please sign in."),
    ("deleted_video", "ERROR: [youtube] x: Video unavailable. This video has been removed by the uploader"),
    ("age_restricted", "ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for some users."),
    ("region_restricted", "ERROR: [youtube] x: The uploader has not made this video available in your country"),
    ("unavailable", "ERROR: [youtube] nq7KHh3G9N4: This video is not available"),
    ("network", "ERROR: [youtube] x: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed>"),
    ("disk_full", "ERROR: unable to write data: [Errno 28] No space left on device"),
    ("js_runtime", "WARNING: [youtube] No supported JavaScript runtime could be found.\nERROR: [youtube] x: Requested format is not available."),
    ("unsupported_extractor", "ERROR: Unsupported URL: https://example.com/"),
    ("corrupt_download", "ERROR: verification failed: the file does not play"),
    ("outdated_yt_dlp", "WARNING: Your yt-dlp version (2025.01.01) is older than 90 days!\nERROR: [youtube] x: Unable to extract yt initial data; please report this issue"),
    ("unknown", "ERROR: something nobody has seen before"),
    # a bot check next to a token warning is still a bot check, with the warning kept as a signal
    ("bot_verification", "WARNING: [youtube] x: web client https formats require a GVS PO Token which was not provided.\n" + BOT),
]


def test_03_every_failure_is_classified_by_what_youtube_actually_said(pc):
    for want, text in CASES:
        (pc.path / "log.txt").write_text(text, encoding="utf-8")
        got = json.loads(pc.run("classify", "-LogFile", str(pc.path / "log.txt")))
        assert got["class"] == want, (want, got, text)
        assert got["error"]
    assert got["signals"] == ["missing_po_token_warning"]


def test_01_it_identifies_the_exact_program_and_version_it_runs(pc):
    pc.run("health")
    t = pc.health()["tool"]
    assert t["exe"] == str(pc.tools / "yt-dlp") and t["version"] == "2026.12.12"
    assert t["method"] == "self" and t["js_ok"] and t["plugins"] == "none"


def test_02_an_outdated_copy_is_updated_and_a_bad_update_is_put_back(pc):
    (pc.tools / "version").write_text("2025.12.08")
    (pc.tools / "new").write_text("2026.12.12")
    r = json.loads(pc.run("maintain"))
    assert (r["before"], r["after"], r["result"]) == ("2025.12.08", "2026.12.12", "updated")
    assert json.loads(pc.run("maintain"))["result"] == "up_to_date"
    # an update that starts but no longer knows YouTube is a regression: the kept copy takes over
    (pc.path / "rel.json").write_text('{"tag_name": "2026.12.20"}')
    (pc.tools / "new").write_text("2026.12.20")
    (pc.tools / "breaks").touch()
    (pc.path / "state/version").write_text("2026.12.12")          # the kept copy's own files
    r = subprocess.run(["pwsh", "-NoProfile", "-File", str(PS1), "-Action", "maintain", "-StateDir", str(pc.path / "state"), "-ReleaseSource",
                        str(pc.path / "rel.json"), "-ConfigFile", str(pc.path / "cfg.json")], capture_output=True, text=True, timeout=120,
                       env={**ENV, "PATH": f"{pc.tools}:{os.environ['PATH']}"})
    r = json.loads(r.stdout.strip().splitlines()[-1])
    assert r["result"] == "rolled_back" and r["after"] == "2026.12.12"
    log = [json.loads(x) for x in (pc.path / "state/maintenance.jsonl").read_text().splitlines()]
    assert [x["result"] for x in log] == ["updated", "up_to_date", "rolled_back"]


@pytest.mark.skipif(not os.environ.get("FETCHER_REAL_UPDATE"), reason="installs real packages; set FETCHER_REAL_UPDATE=1")
def test_02_real_a_real_old_yt_dlp_is_really_updated(pc):
    venv = pc.path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    subprocess.run([str(venv / "bin/pip"), "-q", "install", "yt-dlp==2025.12.8"], check=True)
    r = json.loads(pc.run("maintain", exe=venv / "bin/yt-dlp"))
    assert r["method"] == "pip" and r["result"] == "updated" and r["before"] == "2025.12.08" and r["after"] >= "2026.12.12"


def test_04_a_bot_check_pauses_everything_and_repeated_ones_open_the_breaker(pc):
    pc.queue("AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC", "DDDDDDDDDDD")
    pc.plan(**{"*": BOT})
    assert pc.run() == "asked:bot_verification"
    for _ in range(3):
        assert pc.run() == "paused"
    assert len(pc.calls()) == 1                                    # nothing asked again while paused
    for _ in range(2):
        pc.forget_pause()                                          # as if a day had passed
        pc.run()
    h = pc.health()
    assert h["strikes"] == 3 and h["breaker"] == "open" and h["paused"]
    assert len(pc.calls()) == 3 and len({c[-1] for c in pc.calls()}) == 3     # one ask per pause, a different video each time
    pc.forget_pause()
    pc.plan()
    assert pc.run() == "asked:ok" and pc.calls()[-1][-1].endswith("DDDDDDDDDDD")
    assert pc.health()["breaker"] == "closed" and pc.health()["strikes"] == 0
    for _ in range(3):                                             # YouTube answers again: the refused ones are fetched, not written off
        assert pc.run() == "asked:ok"
    assert pc.run() == "idle" and not (pc.root / "tvclips/queue-failed.txt").exists()


def test_a_video_refused_five_times_is_given_up(pc):
    pc.queue("AAAAAAAAAAA")
    pc.plan(**{"*": BOT})
    for _ in range(5):
        assert pc.run() == "asked:bot_verification" and pc.run() in ("paused", "idle")
        pc.forget_pause()
    pc.queue("AAAAAAAAAAA")
    assert pc.run() == "idle" and len(pc.calls()) == 5
    assert "bot_verification" in (pc.root / "tvclips/queue-failed.txt").read_text()


def test_links_left_beside_the_fetcher_join_the_queue_once_and_respect_the_pause(pc):
    pc.queue("AAAAAAAAAAA")
    pc.plan(**{"AAAAAAAAAAA": BOT})
    assert pc.run() == "asked:bot_verification"
    s = pc.state()                                                 # a record made by the earlier version, which called this final
    s["items"]["AAAAAAAAAAA"] = {"url": "x", "class": "bot_verification", "attempts": 1, "final": True, "from_history": True}
    (pc.path / "state/state.json").write_text(json.dumps(s))
    pc.queue()
    add = pc.path / "add.txt"
    add.write_text("https://www.youtube.com/watch?v=AAAAAAAAAAA | tvclips/ep/src\nnot a link\n")
    assert pc.run("once", "-AddFile", str(add)) == "paused" and not add.exists() and pc.health()["queue"] == 1
    assert len(pc.calls()) == 1
    pc.forget_pause()
    pc.plan()
    assert pc.run("once", "-AddFile", str(add)) == "asked:ok" and pc.health()["queue"] == 0


def test_05_no_workaround_exists_in_the_fetcher_or_in_creatoros(pc):
    pc.queue("AAAAAAAAAAA")
    pc.run()
    a = pc.calls()[0]
    assert {"--ignore-config", "--no-plugin-dirs", "--no-cookies", "--no-cookies-from-browser"} <= set(a)
    assert "--proxy=" in a                          # a direct connection, whatever the PC's settings say
    assert not {"--cookies", "--cookies-from-browser", "--impersonate", "--extractor-args", "--username", "--netrc", "--source-address"} & set(a)
    code = [PS1] + list((ROOT / "creatoros/acquisition").glob("*.py"))
    bad = re.compile(r"cookies-from-browser'?,\s*'(chrome|edge|firefox|brave)|--impersonate|curl_cffi|po_token=|bgutil|getpot|visitor_data|proxy_pool|playwright|captureStream", re.I)
    for f in code:
        assert not bad.search(f.read_text()), f
    assert not (ROOT / "local-kit/clip-recorder").exists()


def test_10_the_private_teaser_is_unavailable_and_never_asked_twice(pc):
    pc.queue("zGfqYh_O2mw")
    pc.plan(**{"*": CASES[4][1]})
    assert pc.run() == "asked:private_video"
    for _ in range(3):
        pc.queue("zGfqYh_O2mw")
        assert pc.run() == "idle"
    assert len(pc.calls()) == 1 and pc.state()["items"]["zGfqYh_O2mw"]["final"] is True
    assert not pc.health()["paused"]                                # one dead video is no reason to pause the others


def test_technical_errors_back_off_and_stop_after_three_tries(pc):
    pc.queue("AAAAAAAAAAA")
    pc.plan(**{"*": CASES[9][1]})
    assert pc.run() == "asked:network" and pc.run() == "idle"       # waiting out its back-off
    for n in (2, 3):
        s = pc.state()
        s["items"]["AAAAAAAAAAA"]["next_at"] = None
        (pc.path / "state/state.json").write_text(json.dumps(s))
        assert pc.run() == "asked:network"
        assert pc.state()["items"]["AAAAAAAAAAA"]["attempts"] == n
    assert pc.run() == "idle" and len(pc.calls()) == 3


def test_history_is_imported_so_last_nights_refusals_count(pc):
    import datetime as dt
    now = dt.datetime.now().replace(microsecond=0)
    (pc.root / "tvclips/queue-failed.txt").write_text("".join(
        f"https://www.youtube.com/watch?v={i} | f  # {BOT.replace('{id}', i)}\r\n" for i in ("agUdCEmyUpc", "khSRj4SruGA")) +
        f"https://www.youtube.com/watch?v=zGfqYh_O2mw | f  # {CASES[4][1]}\r\n" +
        f"https://www.youtube.com/watch?v=G1QluSgOsaM | f  # {BOT}\r\n", encoding="utf-8")
    (pc.root / "tvclips/fetcher-log.txt").write_text(f"{now.isoformat()} FAIL https://www.youtube.com/watch?v=G1QluSgOsaM\r\n")
    pc.queue("zGfqYh_O2mw", "EEEEEEEEEEE")
    assert pc.run() == "paused"
    h = pc.health()
    assert h["breaker"] == "open" and h["strikes"] == 3 and h["failures"] == {"bot_verification": 3, "private_video": 1}
    assert pc.calls() == []


def test_a_finished_or_repeated_line_is_not_downloaded_again(pc):
    pc.queue("AAAAAAAAAAA", "AAAAAAAAAAA")
    assert pc.run() == "asked:ok"
    pc.queue("AAAAAAAAAAA")
    assert pc.run() == "idle" and len(pc.calls()) == 1


def test_a_request_made_in_creatoros_joins_the_queue_once(pc, tmp_path):
    box = tmp_path / "box"
    box.mkdir()
    (box / "a.txt").write_text("https://www.youtube.com/watch?v=AAAAAAAAAAA | tvclips/library/dexter\r\n")
    (box / "b.part").write_text("https://www.youtube.com/watch?v=BBBBBBBBBBB | tvclips/library/dexter\r\n")
    pc.plan()
    pc.queue()
    assert pc.run("once", "-RequestDir", str(box)) == "asked:ok" and (box / "a.txt.taken").exists() and (box / "b.part").exists()
    assert len(pc.calls()) == 1


def test_a_first_file_jumps_the_queue_without_doubling_a_link(pc, tmp_path):
    box = tmp_path / "ask"
    box.mkdir()
    pc.queue("aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc")
    line = "https://www.youtube.com/watch?v={} | tvclips/ep/src\n"
    (box / "first-ep05.txt").write_text(line.format("ddddddddddd") + line.format("ccccccccccc"))
    assert pc.run("once", "-RequestDir", str(box)) == "asked:ok"
    assert [c[-1][-11:] for c in pc.calls()] == ["ddddddddddd"]
    left = [x[32:43] for x in (pc.root / "tvclips/queue.txt").read_text().splitlines() if x.startswith("http")]
    assert left == ["ccccccccccc", "aaaaaaaaaaa", "bbbbbbbbbbb"]
