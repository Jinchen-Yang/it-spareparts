#!/usr/bin/env bash
# Run the shipped image with a private, disposable PostgreSQL (no ports or host data).
set -euo pipefail
cd "$(dirname "$0")/.."
base=$(awk '/^FROM / { print $2; exit }' Dockerfile)
docker image inspect "$base" postgres:15 >/dev/null
image=$(docker build --quiet --pull=false --network=none .)
name="shop-stock-test-${RANDOM}-$$"
pg=''
app=''
cleanup() {
  if [[ -n "$app" ]]; then docker stop -t 3 "$app" >/dev/null || true; fi
  if [[ -n "$pg" ]]; then docker stop -t 3 "$pg" >/dev/null || true; fi
}
trap cleanup EXIT
pg=$(docker run --rm -d --name "$name-pg" --network=none \
  --tmpfs /var/lib/postgresql/data:size=1g \
  -e POSTGRES_DB=warehouse -e POSTGRES_USER=stock -e POSTGRES_PASSWORD=test \
  postgres:15 -c fsync=off -c synchronous_commit=off)
until docker exec "$pg" pg_isready -h 127.0.0.1 -U stock -d warehouse >/dev/null; do
  if ((SECONDS > 180)); then exit 1; fi
  sleep 1
done
app=$(docker run --rm -d --name "$name" --network="container:$pg" --read-only \
  --cap-drop ALL --security-opt=no-new-privileges \
  --tmpfs /home/inventree/data:size=200m --tmpfs /tmp:size=192m \
  -e SHOP_STOCK_TOKEN=synthetic-test-token-0123456789abcdef \
  -e INVENTREE_DB_NAME=warehouse -e INVENTREE_DB_USER=stock -e INVENTREE_DB_PASSWORD=test \
  -e INVENTREE_DB_HOST=127.0.0.1 -e INVENTREE_DB_PORT=5432 "$image")
echo 'Waiting for clean migration and gunicorn health check...'
until docker exec "$app" python -c \
  'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/healthz",timeout=2)' 2>/dev/null; do
  if ((SECONDS > 900)) || ! docker inspect "$app" >/dev/null 2>&1; then
    docker logs --tail 30 "$app" || true
    exit 1
  fi
  sleep 5
done
docker exec "$app" python manage.py makemigrations --check --dry-run shop_stock
docker exec -i "$app" python manage.py shell -c 'import sys; exec(sys.stdin.read())' < tests/verify.py
