#!/usr/bin/env python3
"""A stand-in for the Claude Code program: answers --version, auth status and one message the way the real one does, as told by
the file named in FAKE_CLAUDE. Used where the real program would need a sign-in. It never contacts anybody."""
import json
import os
import signal
import sys
import time

cfg = json.load(open(os.environ["FAKE_CLAUDE"]))
a = sys.argv[1:]
with open(os.environ["FAKE_CLAUDE"] + ".calls", "a") as f:
    f.write(json.dumps({"args": a, "env": sorted(os.environ), "cwd": os.getcwd(), "config": os.environ.get("CLAUDE_CONFIG_DIR"), "pid": os.getpid()}) + "\n")
if a[:1] == ["--version"]:
    print(cfg.get("version", "2.1.358") + " (Claude Code)")
    sys.exit(0)
if a[:2] == ["auth", "status"]:
    how = cfg.get("login", "claude.ai")
    print(json.dumps({"loggedIn": how != "none", "authMethod": how}))
    sys.exit(0 if how != "none" else 1)
text = sys.stdin.buffer.read().decode("utf-8")
sid = a[a.index("--resume") + 1] if "--resume" in a else a[a.index("--session-id") + 1]


def out(**k):
    print(json.dumps({**k, "session_id": sid}), flush=True)


def limit(**k):
    out(type="rate_limit_event", rate_limit_info={"status": "allowed", "resetsAt": int(time.time()) + 3600, "rateLimitType": "five_hour", "isUsingOverage": False,
                                                  "unifiedWindows": {"five_hour": {"utilization": .14}, "seven_day": {"utilization": .26}}, **k})


mode = cfg.get("mode", "answer")
if mode == "lost" and "--resume" in a:
    print(f"No conversation found with session ID: {sid}", file=sys.stderr)
    out(type="result", subtype="error_during_execution", is_error=True, errors=[f"No conversation found with session ID: {sid}"], num_turns=0)
    sys.exit(1)
out(type="system", subtype="init", tools=["Glob", "Grep", "Read"])
if mode in ("signed_out", "limit", "server"):
    err, said, code = {"signed_out": ("authentication_failed", "Not logged in · Please run /login", 401), "limit": ("rate_limit", "You've hit your session limit · resets 7:10pm (Australia/Sydney)", 429),
                       "server": ("server_error", "API Error: 500 Internal server error", 500)}[mode]
    if mode == "limit":
        limit(status="rejected")
    out(type="assistant", error=err, message={"content": [{"type": "text", "text": said}]}, parent_tool_use_id=None)
    out(type="result", subtype="success", is_error=True, api_error_status=code, result=said, num_turns=1)
    sys.exit(1)
if mode == "paid":
    limit(status="rejected", isUsingOverage=True)
    time.sleep(30)
if mode == "hang":
    time.sleep(600)
limit()
for t in cfg.get("tools", []):
    out(type="assistant", message={"content": [{"type": "tool_use", "id": "t1", "name": t[0], "input": t[1]}]}, parent_tool_use_id=None)
    out(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "WHAT THE FILE SAID"}]})
answer = cfg.get("answer", "You said: {text}").replace("{text}", text)
out(type="stream_event", event={"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}, parent_tool_use_id=None)
for w in answer.split(" "):
    out(type="stream_event", event={"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": w + " "}}, parent_tool_use_id=None)
    time.sleep(cfg.get("pause", 0))
if mode == "die":
    os.kill(os.getpid(), signal.SIGKILL)
out(type="assistant", message={"content": [{"type": "text", "text": answer}]}, parent_tool_use_id=None)
out(type="result", subtype="success", is_error=False, result=answer, num_turns=1)
