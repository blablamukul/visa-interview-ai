#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

cd /app/backend

task="${1:-migrate}"

case "$task" in
  migrate)
    if [[ -f alembic.ini ]]; then
      exec alembic upgrade head
    fi
    printf '%s\n' 'No Alembic configuration is packaged in this release; the current schema is empty.'
    ;;
  registry-sync)
    if python - <<'PY'
import importlib.util
import sys

try:
    available = importlib.util.find_spec("backend.scripts.sync_runtime_registries") is not None
except ModuleNotFoundError:
    available = False
sys.exit(0 if available else 1)
PY
    then
      exec python -m backend.scripts.sync_runtime_registries
    fi
    printf '%s\n' 'No code-authoritative registry module is packaged in this release; there is nothing to sync.'
    ;;
  seed)
    exec python -m backend.scripts.seed --environment "${SEED_ENV:-deployed}"
    ;;
  smoke)
    python - <<'PY'
from backend.app.app_factory import (
    create_api_app,
    create_realtime_app,
    create_worker_app,
)

for factory in (create_api_app, create_realtime_app, create_worker_app):
    app = factory()
    assert app.routes
print("backend release image imports are healthy")
PY
    ;;
  *)
    printf 'Unknown release task: %s\n' "$task" >&2
    exit 64
    ;;
esac
