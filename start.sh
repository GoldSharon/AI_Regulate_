#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mode=--postgres
while (($#)); do
  case "$1" in
    --sqlite|--postgres) mode="$1" ;;
    --azure) export CLAUSEWORK_AZURE_MAPPING=1 ;;
    *) printf 'Usage: bash start.sh [--postgres|--sqlite] [--azure]\n' >&2; exit 2 ;;
  esac
  shift
done
if [[ "${CLAUSEWORK_AZURE_MAPPING:-}" == 1 && -z "${AZURE_OPENAI_API_KEY:-}" ]]; then
  [[ -t 0 ]] || { echo 'Azure mapping requires AZURE_OPENAI_API_KEY in the server environment.' >&2; exit 2; }
  read -r -s -p 'Azure API key (hidden, not saved): ' AZURE_OPENAI_API_KEY
  printf '\n' >&2
  export AZURE_OPENAI_API_KEY
fi
umask 077
mkdir -p .state
if [[ "$mode" == --postgres && -z "${DATABASE_URL:-}" ]]; then
  command -v docker >/dev/null || { echo 'Docker is required for PostgreSQL; use bash start.sh --sqlite for the offline file database.' >&2; exit 1; }
  if [[ ! -s .state/db-password ]]; then python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > .state/db-password; fi
  export CLAUSEWORK_DB_PASSWORD="$(cat .state/db-password)"
  export CLAUSEWORK_PG_PORT="${CLAUSEWORK_PG_PORT:-55438}"
  (unset AZURE_OPENAI_API_KEY CLAUSEWORK_LLM_API_KEY LANGWATCH_API_KEY; docker compose up -d --wait db)
  export DATABASE_URL="postgresql://clausework:${CLAUSEWORK_DB_PASSWORD}@127.0.0.1:${CLAUSEWORK_PG_PORT}/clausework"
elif [[ "$mode" == --sqlite ]]; then
  unset DATABASE_URL
fi
[[ -x .venv/bin/python ]] || python3 -m venv .venv
requirements=(requirements.txt)
if [[ "${CLAUSEWORK_LIVE_EVAL:-${CLAUSEWORK_AZURE_MAPPING:-0}}" == 1 ]]; then
  requirements+=(requirements-live.txt)
fi
backend_hash="$(sha256sum "${requirements[@]}" | sha256sum | cut -d' ' -f1)"
if [[ ! -f ".venv/.deps-${backend_hash}" ]]; then
  pip_args=()
  for file in "${requirements[@]}"; do pip_args+=(-r "$file"); done
  (unset AZURE_OPENAI_API_KEY CLAUSEWORK_LLM_API_KEY LANGWATCH_API_KEY DATABASE_URL CLAUSEWORK_DB_PASSWORD; .venv/bin/python -m pip install "${pip_args[@]}")
  touch ".venv/.deps-${backend_hash}"
fi
(
  unset AZURE_OPENAI_API_KEY CLAUSEWORK_LLM_API_KEY LANGWATCH_API_KEY DATABASE_URL CLAUSEWORK_DB_PASSWORD
  cd ui
  ui_hash="$(sha256sum package-lock.json | cut -d' ' -f1)"
  if [[ ! -f "node_modules/.deps-${ui_hash}" ]]; then npm ci --no-audit --no-fund; touch "node_modules/.deps-${ui_hash}"; fi
  npm run build
)
exec .venv/bin/python launcher.py
