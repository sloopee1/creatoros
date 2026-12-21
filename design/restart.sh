#!/bin/sh
# Restart the design harness on the already seeded database (after code changes).
pkill -f "design/devserver.py" ; sleep 1
cd "$(dirname "$0")/.." && REUSE=1 nohup python3 design/devserver.py > /tmp/dev.log 2>&1 &
for i in $(seq 1 60); do grep -q READY /tmp/dev.log 2>/dev/null && break; sleep 0.5; done; tail -1 /tmp/dev.log
