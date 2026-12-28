#!/usr/bin/env bash
# Isolated Compose project only. Never source an env file as shell code.
set -euo pipefail
set +x
umask 077
cd -- "$(dirname -- "$0")"

fail() { printf '%s\n' "$*" >&2; exit 1; }

keys=(DEV_PG_PASSWORD DEV_ITSP_PASSWORD DEV_SHOP_PASSWORD
      DEV_SIGNING_KEY DEV_MANIFEST_KEY DEV_DISABLED_PASSWORD)
action=${1:-up}
case "$action" in
  init|up|check) [[ $# -le 1 ]] || fail "Unexpected argument" ;;
  admin) [[ $# == 3 ]] || fail "Usage: bash bootstrap.sh admin USERNAME DISPLAY_NAME" ;;
  *) fail "Usage: bash bootstrap.sh [init|up|check|admin USERNAME DISPLAY_NAME]" ;;
esac

# Legacy entrypoint. Only credential initialization is independent of the stack.
if [[ "$action" != init ]]; then exec bash stack.sh "$@"; fi

if [[ ! -e .env && ! -L .env ]]; then
  command -v openssl >/dev/null || fail "OpenSSL is needed to create .env"
  # Publish a complete file without replacing secrets on a parallel first run.
  tmp=$(mktemp .env.XXXXXXXX)
  trap 'rm -f -- "$tmp"' EXIT
  for key in "${keys[@]}"; do
    value=$(openssl rand -hex 32)
    printf '%s=%s\n' "$key" "$value" >> "$tmp"
  done
  ln "$tmp" .env || fail "Could not create .env without overwriting another file"
  rm -f -- "$tmp"
  trap - EXIT
  printf '%s\n' "Created ops/unified/.env. Keep it with this developer database."
fi
[[ -f .env && ! -L .env ]] || fail "Expected a regular ops/unified/.env"

# Require independent URL-safe values. Shell variables cannot override the file.
seen=()
for key in "${keys[@]}"; do
  value=$(sed -n "s/^$key=//p" .env)
  [[ "$value" =~ ^[0-9a-f]{64}$ ]] || fail "Invalid or missing $key in ops/unified/.env"
  for old in "${seen[@]}"; do
    [[ "$old" != "$value" ]] || fail "Duplicate secret in ops/unified/.env"
  done
  seen+=("$value")
  export "$key=$value"
done
