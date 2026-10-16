#!/usr/bin/env bash
# 外部网络只读检查（0020／0021 窗口前准备用）：
#   1. 用 docker compose config 让 compose 自己算出两个外部网络的真实名称
#      （.networks.ingress.name／.networks.nocodb-frontend.name），与实际接入永远同源；
#   2. 逐个 docker network inspect 确认已存在，任一缺失即非零退出（硬失败，不创建网络）；
#   3. 打印两个网络的成员容器，供窗口前回读。
# 只读、无副作用；不打印 env 文件内容或任何密钥（config 的完整 JSON 只进管道，不落日志）。
# 解析 JSON 依赖 python3 或 jq 其一（优先 python3，都缺时明确失败）。
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DEFAULT_COMPOSE=$SCRIPT_DIR/../prod.compose.yml
ENV_FILE=
COMPOSE_FILE=$DEFAULT_COMPOSE

usage() {
  cat <<'EOF'
用法: check-external-networks.sh --env-file <env文件> [--compose <compose文件>]
只读检查 frontend 的两个外部网络：解析网络名 → 确认已存在（缺任一非零退出）→ 回读成员。
默认 compose 取脚本旁的 ../prod.compose.yml；不创建、不删除、不断开任何网络。
EOF
  exit 2
}

die() { printf '错误：%s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case $1 in
    --env-file) [ $# -ge 2 ] || usage; ENV_FILE=$2; shift 2 ;;
    --compose) [ $# -ge 2 ] || usage; COMPOSE_FILE=$2; shift 2 ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done
[ -n "$ENV_FILE" ] || usage
[ -f "$ENV_FILE" ] || die "环境文件不存在：$ENV_FILE"
[ -f "$COMPOSE_FILE" ] || die "compose 文件不存在：$COMPOSE_FILE"

extract_network_name() {
  # 从 stdin 的 compose config JSON 提取 .networks.<键>.name；优先 python3，其次 jq。
  local key=$1
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import json,sys; print(json.load(sys.stdin)["networks"][sys.argv[1]]["name"])' "$key"
  elif command -v jq >/dev/null 2>&1; then
    jq -r --arg key "$key" '.networks[$key].name'
  else
    printf '错误：需要 python3 或 jq 其一解析 compose config 的 JSON\n' >&2
    exit 1
  fi
}

resolve_network_name() {
  local key=$1 name
  name=$(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" config --format json \
    | extract_network_name "$key") || die "无法从 compose 配置解析网络 $key 的名称（$COMPOSE_FILE）"
  [ -n "$name" ] || die "compose 配置中网络 $key 的名称为空"
  printf '%s' "$name"
}

INGRESS_NETWORK=$(resolve_network_name ingress)
NOCODB_FRONTEND_NETWORK=$(resolve_network_name nocodb-frontend)
printf 'ingress=%s\nnocodb-frontend=%s\n' "$INGRESS_NETWORK" "$NOCODB_FRONTEND_NETWORK"

for network in "$NOCODB_FRONTEND_NETWORK" "$INGRESS_NETWORK"; do
  docker network inspect "$network" >/dev/null 2>&1 || die "缺少外部网络 $network，停止发布"
done
printf '成员回读：\n'
for network in "$NOCODB_FRONTEND_NETWORK" "$INGRESS_NETWORK"; do
  members=$(docker network inspect "$network" --format '{{range .Containers}}{{.Name}} {{end}}') \
    || die "读取网络 $network 成员失败（可能刚被删除），停止发布"
  printf '%s: %s\n' "$network" "$members"
done
