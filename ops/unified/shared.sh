#!/usr/bin/env bash
# Backwards-compatible alias. Never reconstruct a different set of overlays.
set -euo pipefail
set +x
umask 077
cd -- "$(dirname -- "$0")"
exec bash stack.sh "$@"
