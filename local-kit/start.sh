#!/bin/sh
# Inside the CreatorOS container: bring the database up to date, create the workspace on first start,
# prepare file storage and the PC worker's token, run the workflow engine (schedules and productions),
# and serve the web interface.
set -e
python -m creatoros.db.migrate "$CREATOROS_DSN"
python -m creatoros.local bootstrap
mkdir -p /data/files
if [ ! -f /data/files-secret ]; then python -c "import secrets;print(secrets.token_urlsafe(48))" > /data/files-secret; chmod 600 /data/files-secret; fi
export CREATOROS_FILES_DIR=/data/files
export CREATOROS_FILES_SECRET="$(cat /data/files-secret)"
python -m creatoros.production.demo worker-token /data/worker-token
CREATOROS_SCHEDULES=1 CREATOROS_EXECUTOR=pc python -m creatoros.workflows serve &
exec python -m uvicorn --factory creatoros.api:app_from_env --host 0.0.0.0 --port 8000 --log-level warning
