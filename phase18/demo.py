"""A demonstration copy of CreatorOS with the chat working end to end: the real pages, the real helper scripts (PowerShell 7) and the
real Claude Code program, with a scripted stand-in for the model. Nobody is signed in, nothing is asked of Anthropic, nothing is his.

    DIR=folder PORT=8099 python phase18/demo.py            then open http://127.0.0.1:8099 with the cookie in DIR/cookie
    FAKE=1 ...                                             the stand-in program instead of the real one; change DIR/fake.json to see faults"""
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import uuid

import psycopg

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
D, PORT = pathlib.Path(os.environ["DIR"]).resolve(), int(os.environ.get("PORT", 8099))
shutil.rmtree(D, ignore_errors=True)
P0 = D / "phase0"
for x in ("episodes/_control/answers", "episodes/_plan", "episodes/_jobs", "research", "identities", "creatoros-local", "claude-chat/desk/docs", "0 START HERE/2 Uploaded", "home", "../home"):
    (P0 / x).mkdir(parents=True, exist_ok=True)
for k, v in {"CREATOROS_EPISODES": P0 / "episodes", "CREATOROS_CHAT": D / "chat", "CREATOROS_UPLOADED": P0 / "0 START HERE/2 Uploaded", "CREATOROS_DATA": D, "CREATOROS_MAKING": D / "making"}.items():
    os.environ[k] = str(v)

from creatoros import api, auth, channel_setup, db, morning, storage  # noqa: E402
from creatoros.db.migrate import migrate  # noqa: E402
from creatoros.local import bootstrap  # noqa: E402
from tests.fake_model import Model  # noqa: E402

ADMIN = os.environ.get("CREATOROS_TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:5433/postgres")
name = f"creatoros_demo_{uuid.uuid4().hex[:8]}"
with psycopg.connect(ADMIN, autocommit=True) as a:
    a.execute(f'create database "{name}"')
DSN = ADMIN.rpartition("/")[0] + "/" + name
migrate(DSN)
bootstrap(DSN, "owner@example.test", str(ROOT / "phase1/import/control-room-2026-12-18.jsonl"))
channel_setup.run(DSN, str(ROOT / "phase10/channels/setup.json"))

now = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
at = lambda h: (now + dt.timedelta(hours=h)).isoformat()  # noqa: E731
own = {"week_of": dt.date.today().isoformat(), "url": "https://youtu.be/own", "title": "A winner", "channel": "Them", "structure": [{"time": "0:00", "beat": "Hook", "job": "Opens"}]}
(P0 / "episodes/_plan/plan.json").write_text(json.dumps({"channels": {
    "Character Trial": {"template": own, "slots": [{"at": at(60), "title": "Quinn Knew", "slug": "ep06-quinn"}, {"at": at(150), "title": "Hank Should Have Caught Walt", "slug": "ep09-hank", "footage": "Asked for"}, {"at": at(260), "title": "Open"}]},
    "Benny Rewinds": {"template": own, "slots": [{"at": at(80), "title": "Fire Lord Zuko Broke Every Rule", "slug": "benny-ep02-zuko"}, {"at": at(200), "title": "Why Doesn't Iroh Ever Fight Ozai", "slug": "benny-ep05-iroh"}]},
    "Marlo Does Lore": {"template": own, "slots": [{"at": at(110), "title": "I Refuse to Forgive Omni-Man", "slug": "marlo-ep05-omniman"}]},
    "Kenji Rambles": {"template": own, "slots": [{"at": at(130), "title": "Could Yuta Beat Everyone?", "slug": "kenji-ep02-yuta"}]}}}))
(P0 / "research/PLAYBOOK.md").write_text("# What wins\nPick the subject before the format.\n")
(P0 / "identities/0-RULES.md").write_text("Never mix two channels.\n")
(P0 / "creatoros-local/.env").write_text("PG_PASSWORD=demo-secret-value\n")
(P0 / "claude-chat/desk/docs/COPIED.json").write_text(json.dumps({"at": now.isoformat()}))
(P0 / "claude-chat/desk/docs/daily-sop.md").write_text("# The daily routine (a stand-in for the demonstration)\n")
shutil.copytree(ROOT / "local-kit/claude-chat", P0 / "creatoros-local/claude-chat")
(D / "chat").mkdir()
for x, y in (("in", "in"), ("out", "out"), ("desk/now", "now"), ("desk/notes", "notes"), ("desk/docs", "docs")):       # what docker-compose.yml mounts
    (P0 / "claude-chat" / x).mkdir(parents=True, exist_ok=True)
    (D / "chat" / y).symlink_to(P0 / "claude-chat" / x)


def brain(body):
    """What the scripted model does: reads the plan the way Claude would, then answers by the words in the question."""
    last = body["messages"]
    texts = [b.get("text", "") for m in last if m["role"] == "user" for b in (m["content"] if isinstance(m["content"], list) else [{"text": m["content"]}]) if b.get("text")]
    q = next((t for t in reversed(texts) if "[CreatorOS:" in t), "")
    ask = q.split("]", 1)[-1].strip().lower()
    after = []
    for m in reversed(last):
        if m["role"] == "user" and any("[CreatorOS:" in (b.get("text") or "") for b in m["content"] if isinstance(b, dict)):
            break
        after += [b for b in (m["content"] if isinstance(m["content"], list) else []) if isinstance(b, dict) and b.get("type") == "tool_result"]
    desk = P0 / "claude-chat/desk"
    if "env" in ask:
        return {"tool": "Read", "input": {"file_path": str(P0 / "creatoros-local/.env")}} if not after else {"text": "That file is off limits for this chat, so I did not read it. Keys and passwords stay closed here."}
    if not after:
        return {"tool": "Read", "input": {"file_path": str(desk / "now/plan.json")}}
    slots = json.loads((desk / "now/plan.json").read_text())["slots"]
    hank = next(s for s in slots if s["slug"] == "ep09-hank")
    if "move" in ask:
        to = (dt.datetime.fromisoformat(hank["at"]) + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        return {"text": "The card below moves Hank two days later. Press it if you want that.\n\n```creatoros\n" + json.dumps({"action": "move", "slot_id": hank["slot_id"], "to": to}) + "\n```"}
    if "skip" in ask:
        return {"text": "This card skips that slot.\n\n```creatoros\n" + json.dumps({"action": "skip", "slot_id": slots[-1]["slot_id"]}) + "\n```"}
    if "note" in ask:
        return {"text": "Kept.\n\n```note next-iroh-idea\nIroh and the tea shop: the scene nobody talks about.\n```"}
    if "long" in ask:
        return {"text": " ".join(f"Line {k} of a long answer." for k in range(300)), "pause": .05}
    risk = [s for s in slots if s["state"] != "Ready to schedule"][:4]
    return {"text": f"**{risk[0]['title']}** on {risk[0]['channel']} needs you to watch it. It goes out {risk[0]['day']} and nothing is finished.\n\n| Video | Goes out | State |\n|---|---|---|\n"
            + "\n".join(f"| {s['title']} | {s['day']} | {s['state']} |" for s in risk) + "\n\n## Summary\n- No video is ready for its slot yet\n- The soonest one is the most at risk\n- Nothing is paused\n\nNext move: Claude's nightly run builds the soonest one.", "pause": .03}


prog = D / "claude"
if os.environ.get("FAKE"):
    (D / "fake.json").write_text("{}")
    prog.write_text(f'#!/bin/sh\nexport FAKE_CLAUDE="{D}/fake.json"\nexec "{sys.executable}" "{ROOT}/tests/fake_claude.py" "$@"\n')
else:
    m = Model(brain)
    prog.write_text(f'#!/bin/sh\nif [ "$1" = auth ]; then echo \'{{"loggedIn": true, "authMethod": "claude.ai"}}\'; exit 0; fi\nunset HTTPS_PROXY https_proxy\n'
                    f'export ANTHROPIC_BASE_URL={m.url} ANTHROPIC_API_KEY=sk-fake no_proxy=127.0.0.1 NO_PROXY=127.0.0.1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1\nexec "{shutil.which("claude")}" "$@"\n')
prog.chmod(0o755)
env = {**{k: v for k, v in os.environ.items() if not re.match("CLAUDE|ANTHROPIC|CCR", k)}, "HOME": str(D / "home")}
subprocess.run(["pwsh", "-NoProfile", "-File", str(P0 / "creatoros-local/claude-chat/start.ps1"), "-Phase0", str(P0), "-Program", str(prog)], env=env, check=True)

with db.admin_connect(DSN) as c:
    ws, uid = c.execute("select workspace_id, user_id from membership").fetchone().values()
with db.connect(DSN) as c, db.tenant(c, ws):
    (D / "cookie").write_text(auth.start_session(c, user_id=uid, claims={"iss": "demo", "sub": "owner"}, link=True, idle_seconds=6 * 3600))
(D / "dsn").write_text(DSN)
morning.tick()
import uvicorn  # noqa: E402

app = api.create_app(DSN, store=storage.LocalStore(str(D / "files"), b"s" * 40), session_secret=b"x" * 40, cookie_secure=False)
print(f"open http://127.0.0.1:{PORT}  cookie in {D}/cookie", flush=True)
uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
