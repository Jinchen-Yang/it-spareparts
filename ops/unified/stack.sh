#!/usr/bin/env bash
# Development only. One launch plan for the web, both APIs and selected workers.
set -euo pipefail
set +x
umask 077
cd -- "$(dirname -- "$0")"

fail() { printf '%s\n' "$*" >&2; exit 1; }
action=${1:-up}
case "$action" in
  init|up|check|smoke|ps|down|pn-sync) [[ $# -le 1 ]] || fail "Unexpected argument" ;;
  admin) [[ $# == 3 ]] || fail "Usage: stack.sh admin USERNAME DISPLAY_NAME" ;;
  *) fail "Usage: stack.sh [init|up|check|smoke|ps|down|pn-sync|admin USERNAME DISPLAY_NAME]" ;;
esac

project=${COMPOSE_PROJECT_NAME:-itsp-unified-dev}
[[ "$project" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fail "Invalid Compose project"
# Never source state or dotenv. Preserve the last requested overlays across shells.
state="shared/$project.stack"
saved=(8080 false "" "" "" "")
if [[ -e "$state" || -L "$state" ]]; then
  [[ -f "$state" && ! -L "$state" ]] || fail "Expected regular stack settings"
  mapfile -t saved < "$state"
  [[ ${#saved[@]} == 6 ]] || fail "Incomplete stack settings"
fi
export UNIFIED_PORT=${UNIFIED_PORT:-${saved[0]}}
export INSTALL_RETURNS=${INSTALL_RETURNS:-${saved[1]}}
export SHARED_CYCLE=${SHARED_CYCLE:-${saved[2]}}
export SHARED_NOTIFY=${SHARED_NOTIFY:-${saved[3]}}
export COMPOSE_PROFILES=${COMPOSE_PROFILES-${saved[4]}}
collab=${COLLAB_ENV:-${saved[5]}}
[[ "$UNIFIED_PORT" =~ ^[1-9][0-9]{0,4}$ && "$UNIFIED_PORT" -le 65535 ]] || fail "Invalid port"
[[ "$INSTALL_RETURNS" == true || "$INSTALL_RETURNS" == false ]] || fail "Invalid INSTALL_RETURNS"
for value in "$SHARED_CYCLE" "$SHARED_NOTIFY"; do
  [[ -z "$value" || "$value" == true || "$value" == false ]] || fail "Invalid sharing switch"
done
[[ "$COMPOSE_PROFILES" =~ ^[a-z0-9,-]*$ ]] || fail "Invalid worker profiles"

# Core credentials are always read last and cannot be replaced by shell values.
unset DEV_PG_PASSWORD DEV_ITSP_PASSWORD DEV_SHOP_PASSWORD DEV_SIGNING_KEY DEV_MANIFEST_KEY DEV_DISABLED_PASSWORD
compose=(docker compose -p "$project")
if [[ -n "$collab" ]]; then
  [[ "$project" == itsp-unified-dev ]] || fail "The native bridge requires itsp-unified-dev_private"
  [[ "$collab" != *$'\n'* && "$collab" != *$'\r'* &&
     ( "$collab" == /* || "$collab" =~ ^[A-Za-z]:[/\\] ) &&
     ! -L "$collab" ]] || fail "Expected the registered absolute COLLAB_ENV path"
  unset NOCODB_BRIDGE_ACTOR_ID NOCODB_NATIVE_USERS
  if [[ -f "$collab" && -r "$collab" ]]; then
    compose+=(--env-file "$collab")
  elif [[ ! -e "$collab" && "$collab" == "${saved[5]}" &&
          ( "$action" == ps || "$action" == down ) ]]; then
    # Compose interpolates collab.yml even for ps/down. This deliberately invalid
    # UUID must never be used for startup or passed to a running application.
    export NOCODB_BRIDGE_ACTOR_ID=unavailable-for-shutdown-only
    printf '%s\n' "Registered COLLAB_ENV missing. Restore it before restarting." >&2
  else
    fail "Restore the registered COLLAB_ENV or provide a readable regular file"
  fi
  if [[ "$action" == down ]]; then
    printf '%s\n' "Stop nocodb-bridge before core shutdown. See collab.md." >&2
  fi
fi

# Check registered overlays before generating credentials. Operational commands
# must not regenerate missing database credentials or TLS files.
if [[ "$action" == init || "$action" == up || "$action" == check ]]; then
  bash bootstrap.sh init
  python=${PYTHON:-}
  if [[ -z "$python" ]]; then
    python=python3
    if [[ -n "${MSYSTEM:-}" || "$OSTYPE" == cygwin* || "$OSTYPE" == msys* ]] &&
       python -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
      python=python
    elif ! command -v python3 >/dev/null; then
      python=python
    fi
  fi
  "$python" -B shared.py init
  [[ "$action" != init ]] || exit 0
else
  [[ -f .env && -f shared/data/itsp.env && -f shared/data/shop.env ]] ||
    fail "Run stack.sh up first"
fi

compose+=(--env-file .env -f compose.yml -f shared.yml)
if [[ -n "$collab" ]]; then compose+=(-f collab.yml); fi

case "$action" in
  check) "${compose[@]}" --profile '*' config --quiet ;;
  ps) "${compose[@]}" --profile '*' ps -a ;;
  down) "${compose[@]}" --profile '*' down ;;
  pn-sync) "${compose[@]}" exec -T shop-api python -B - < pn_sync.py ;;
  admin) "${compose[@]}" exec itsp-api python -m app.services.unified_admin \
            --username "$2" --display-name "$3" ;;
  up|smoke)
    if [[ "$action" == up ]]; then
      "${compose[@]}" --profile '*' config --quiet
      # If a build fails midway, retry with the same selection. No secrets in state.
      tmp=$(mktemp "$state.XXXXXXXX")
      trap 'rm -f -- "$tmp"' EXIT
      printf '%s\n' "$UNIFIED_PORT" "$INSTALL_RETURNS" "$SHARED_CYCLE" "$SHARED_NOTIFY" \
        "$COMPOSE_PROFILES" "$collab" >"$tmp"
      mv -f -- "$tmp" "$state"
      trap - EXIT
      "${compose[@]}" up -d --build --wait
    fi
    for service in itsp-api shop-api; do
      # Keep host paths convertible in Git Bash, except this in-container script.
      MSYS2_ARG_CONV_EXCL="${MSYS2_ARG_CONV_EXCL:+$MSYS2_ARG_CONV_EXCL;}/etc/itsp-shared.py" \
        "${compose[@]}" exec -T "$service" python -B /etc/itsp-shared.py smoke
    done
    printf 'http://127.0.0.1:%s/\n' "$UNIFIED_PORT"
    ;;
esac
