#!/bin/sh
# The PC worker: runs registered production steps handed out by CreatorOS. It has no database access;
# it talks to CreatorOS over HTTP and moves files through signed links only.
until [ -f /data/worker-token ]; do sleep 2; done
export CREATOROS_WORKER_TOKEN="$(cat /data/worker-token)"
exec python -m creatoros.worker.runtime
