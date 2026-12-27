#!/bin/sh
# The PC worker: runs registered production steps handed out by CreatorOS. It has no database access;
# it talks to CreatorOS over HTTP and moves files through signed links only.
until [ -f /data/worker-token ]; do sleep 2; done
# The maker: turns complete job folders into finished videos by itself. It has no database access and no YouTube sign-in. It carries on
# where it stopped, so it is simply started again if it ever ends. It shares this container so that painters stay at two in all.
( while true; do python -m creatoros.maker run; echo "the maker ended; starting it again in 10 seconds"; sleep 10; done ) &
export CREATOROS_WORKER_TOKEN="$(cat /data/worker-token)"
exec python -m creatoros.worker.runtime
