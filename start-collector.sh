#!/usr/bin/env bash
# Starts the OTel Collector (otelcol-contrib), listening on http://localhost:4318.
# Credentials come from Codespaces secrets (DT_ENDPOINT, DT_API_TOKEN) or from a local .env file.
# Usage:  ./start-collector.sh      (Ctrl+C to stop it)
set -euo pipefail
cd "$(dirname "$0")"

if [ -z "${DT_ENDPOINT:-}" ] && [ -f .env ]; then
  set -a; . ./.env; set +a
fi

: "${DT_ENDPOINT:?DT_ENDPOINT is not set (Codespaces secret or .env)}"
: "${DT_API_TOKEN:?DT_API_TOKEN is not set (Codespaces secret or .env)}"
case "${DT_ENDPOINT}" in
  *.apps.* | */api/v2/otlp*) echo "DT_ENDPOINT must not contain '.apps' or '/api/v2/otlp'"; exit 1 ;;
esac

exec ./collector/otelcol-contrib --config otel-collector-config.yaml
