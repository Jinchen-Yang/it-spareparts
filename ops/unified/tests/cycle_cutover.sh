#!/usr/bin/env bash
# Synthetic rows in a disposable PG15 container with no network.
set -euo pipefail
cd -- "$(dirname -- "$0")"
sql=../sql/95_cycle_cutover.sql
test -s "$sql"
cid=$(docker run --pull never --rm -d --network none -e POSTGRES_DB=cutover_test \
  -e POSTGRES_PASSWORD="$(openssl rand -hex 32)" postgres:15)
[[ "$cid" =~ ^[0-9a-f]{64}$ ]]
trap 'docker rm -fv "$cid" >/dev/null' EXIT
for _ in {1..50}; do
  if docker exec "$cid" pg_isready -U postgres -h 127.0.0.1 -d cutover_test >/dev/null; then break; fi
  sleep 1
done
db() { docker exec -i -e "CYCLE_CUTOVER_CONFIRM=$1" "$cid" psql -XAtq -U postgres \
  -v ON_ERROR_STOP=1 -d cutover_test -f -; }
refusal() {
  local msg
  if msg=$(db "$1" < "$sql" 2>&1); then echo "expected refusal" >&2; return 1; fi
  [[ "$msg" =~ REVIEW_SHA256=([a-f0-9]{64}) ]] || { echo "$msg" >&2; return 1; }
  echo "${BASH_REMATCH[1]}"
}
db "" <<'SQL'
CREATE ROLE unified_owner;
CREATE SCHEMA unified AUTHORIZATION unified_owner;
CREATE SCHEMA shop;
CREATE TABLE public.maintenance_cycle_sell_intent (
    delivery_id integer PRIMARY KEY, state text, qty int, available_at timestamptz, lease_until timestamptz
);
CREATE TABLE shop.cycle_sell_delivery (
    delivery_id integer PRIMARY KEY, stock_applied boolean, block_code text, qty int
);
INSERT INTO shop.cycle_sell_delivery VALUES (1,false,'missing_operator',2);
SQL
first=$(refusal "")
[[ $(db "" <<<"SELECT to_regclass('unified.cycle_cutover') IS NULL") = t ]]
db "" <<<"INSERT INTO public.maintenance_cycle_sell_intent(delivery_id,state,qty) VALUES (1,'delivered',2)"
# A completed counterpart can change the meaning of an unresolved operation.
pair=$(refusal "$first")
[[ "$pair" != "$first" ]]
db "" <<<"UPDATE public.maintenance_cycle_sell_intent SET state='pending'"
db "" <<<"UPDATE shop.cycle_sell_delivery SET stock_applied=true"
pair=$(refusal "")
db "" <<<"DELETE FROM shop.cycle_sell_delivery"
missing=$(refusal "$pair")
[[ "$missing" != "$pair" ]]
db "" <<<"DELETE FROM public.maintenance_cycle_sell_intent"
db "" <<<"INSERT INTO shop.cycle_sell_delivery VALUES (1,false,'missing_operator',2)"
db "" <<<"UPDATE shop.cycle_sell_delivery SET stock_applied=true"
for state in pending blocked delivering; do
  db "" <<<"INSERT INTO public.maintenance_cycle_sell_intent VALUES (1,'$state',2,now()+interval '1 day',now()+interval '1 day')"
  refusal "$first" >/dev/null
  db "" <<<"DELETE FROM public.maintenance_cycle_sell_intent"
done
db "" <<'SQL'
INSERT INTO public.maintenance_cycle_sell_intent(delivery_id,state,qty) VALUES (1,'pending',2);
UPDATE shop.cycle_sell_delivery SET stock_applied=false;
SQL
old=$(refusal "")
db "" <<<"UPDATE shop.cycle_sell_delivery SET qty=3"
new=$(refusal "$old")
[[ "$new" != "$old" ]]
db "$new" < "$sql"
db "" <<<"UPDATE public.maintenance_cycle_sell_intent SET qty=4"
db "" < "$sql"
[[ $(db "" <<<"SELECT count(*) FROM unified.cycle_cutover") = 1 ]]
[[ $(db "" <<<"SELECT qty FROM public.maintenance_cycle_sell_intent WHERE state='pending'") = 4 ]]
[[ $(db "" <<<"SELECT qty FROM shop.cycle_sell_delivery WHERE NOT stock_applied") = 3 ]]
db "" <<'SQL'
DROP TABLE unified.cycle_cutover;
UPDATE public.maintenance_cycle_sell_intent SET state='delivered';
UPDATE shop.cycle_sell_delivery SET stock_applied=true;
SQL
db "" < "$sql"
[[ $(db "" <<<"SELECT count(*) FROM unified.cycle_cutover") = 1 ]]
echo 'PASS both queues, future retries, stale review, rollback, first startup and restart'
