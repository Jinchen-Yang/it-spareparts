#!/usr/bin/env bash
set -euo pipefail
python manage.py migrate --noinput --verbosity 0
exec "$@"
