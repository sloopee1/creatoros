#!/bin/sh
# Inside the CreatorOS container: bring the database up to date, create the workspace on first start,
# run the workflow engine with its schedules, and serve the web interface.
set -e
python -m creatoros.db.migrate "$CREATOROS_DSN"
python -m creatoros.local bootstrap
CREATOROS_SCHEDULES=1 CREATOROS_EXECUTOR=pc python -m creatoros.workflows serve &
exec python -m uvicorn --factory creatoros.api:app_from_env --host 0.0.0.0 --port 8000 --log-level warning
