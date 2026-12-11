#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

if [[ "$#" -gt 0 ]]; then
  exec "$@"
fi

case "${SERVICE_ROLE:-api}" in
  api)
    app_module="${APP_MODULE:-backend.app.app_factory:create_api_app}"
    ;;
  realtime)
    app_module="${APP_MODULE:-backend.app.app_factory:create_realtime_app}"
    ;;
  worker)
    app_module="${APP_MODULE:-backend.app.app_factory:create_worker_app}"
    ;;
  combined)
    app_module="${APP_MODULE:-backend.app.app_factory:create_combined_app}"
    ;;
  *)
    printf 'Unknown SERVICE_ROLE: %s\n' "${SERVICE_ROLE}" >&2
    exit 64
    ;;
esac

factory_args=()
if [[ "$app_module" == *":create_"* ]]; then
  factory_args+=(--factory)
fi

exec uvicorn "$app_module" \
  "${factory_args[@]}" \
  --host 0.0.0.0 \
  --port "${PORT:-8080}" \
  --proxy-headers \
  --forwarded-allow-ips='*'

