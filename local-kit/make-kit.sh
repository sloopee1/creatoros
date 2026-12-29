#!/bin/sh
# Builds the PC kit folder: the kit files plus one archive of the code (no tests, no secrets).
set -e
cd "$(dirname "$0")/.."
out=${1:-/tmp/creatoros-local}
rm -rf "$out" && mkdir -p "$out"
cp local-kit/Dockerfile local-kit/docker-compose.yml local-kit/start.sh local-kit/worker.sh local-kit/setup.ps1 local-kit/elevenlabs-key.ps1 local-kit/*.cmd local-kit/README.txt "$out"/
mkdir -p "$out/clip-fetcher" "$out/downloader-health" && cp clip-fetcher/clip-fetcher.ps1 clip-fetcher/install.ps1 "$out/clip-fetcher"/
mkdir -p "$out/claude-chat" && cp local-kit/claude-chat/*.ps1 local-kit/claude-chat/INSTRUCTIONS.md "$out/claude-chat"/
tar -czf "$out/creatoros-src.tar.gz" --exclude='__pycache__' --exclude='*.pyc' \
  pyproject.toml creatoros phase1/import/control-room-2026-12-18.jsonl phase3/fixtures phase10
(cd "$out" && find . -type f ! -name SHA256SUMS.txt -printf '%P\0' | sort -z | xargs -0 sha256sum > SHA256SUMS.txt)
echo "$out"
