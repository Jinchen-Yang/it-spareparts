#!/usr/bin/env bash
# 回退（rollback/ae658b2-compat-0021，dd9625f）网络脚本，四个子命令：
#   gate          只读：发布门禁第 5 项——校验待发布提交发布目录里的 rollback-networks.override.yml
#                 存在，并与回退 compose 叠加执行 docker compose config --quiet；
#   override-path 只读：按现行容器的 compose 标签推导当前上线发布目录，校验 override 文件后打印
#                 路径（推导必须在回退 up 之前：up 后标签即指向回退分支自己的目录）；
#   up            变更：override-path 校验通过后，叠加 override 执行 up -d --no-deps
#                 backend worker frontend，并回读 frontend 的网络挂载；
#   reconnect     变更：一次性过渡的手工兜底——幂等重接 frontend 的两个外部网络，只补挂载。
# gate／override-path 无副作用；up／reconnect 是本脚本仅有的两个改变状态的动作，须显式指定。
# 失败一律以非零码退出脚本本身，不断开交互式 SSH 会话；不打印 env 文件内容或任何密钥
# （config 的完整 JSON 只进管道，不落日志）；不创建、不删除、不断开任何网络。
# 解析 compose config JSON 依赖 python3 或 jq 其一（优先 python3，都缺时明确失败）。
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PROJECT=it-shop-next
BACKEND_CONTAINER=it-shop-next-backend
FRONTEND_CONTAINER=it-shop-next-frontend
RELEASES_ROOT=/root/IT-shop/releases
DEFAULT_ROLLBACK_RELEASE=rb-dd9625f
DEFAULT_ROLLBACK_COMPOSE=$RELEASES_ROOT/next-rb-dd9625f/deploy/prod.compose.yml
DEFAULT_MAIN_COMPOSE=$SCRIPT_DIR/../prod.compose.yml

ENV_FILE=
RELEASE_SHA=
ROLLBACK_COMPOSE=$DEFAULT_ROLLBACK_COMPOSE
ROLLBACK_RELEASE=$DEFAULT_ROLLBACK_RELEASE
MAIN_COMPOSE=$DEFAULT_MAIN_COMPOSE

usage() {
  cat <<EOF
用法: rollback-networks.sh <子命令> [选项]

子命令（gate／override-path 只读；up／reconnect 会改变状态，须显式指定）:
  gate           发布门禁第 5 项：校验待发布提交发布目录的 rollback-networks.override.yml，
                 并与回退 compose 叠加执行 docker compose config --quiet
  override-path  按现行容器 compose 标签推导当前上线发布目录，校验后打印 override 路径
  up             回退第 2 步：推导校验通过后叠加 override 重建 backend/worker/frontend 并回读网络
  reconnect      一次性过渡兜底：幂等重接 frontend 的两个外部网络（只增挂载，不删不断）

选项:
  --env-file <路径>          生产环境文件（gate／up／reconnect 必填）
  --release-sha <短SHA>      本次发布提交短 SHA（gate 必填，不接受 rb-* 回退制品）
  --releases-root <路径>     发布目录根，默认 $RELEASES_ROOT
  --rollback-compose <路径>  回退分支 compose，默认 $DEFAULT_ROLLBACK_COMPOSE
  --rollback-release <标签>  回退镜像标签，默认 $DEFAULT_ROLLBACK_RELEASE
  --compose <路径>           reconnect 解析网络名的 compose，默认脚本旁 ../prod.compose.yml
EOF
  exit 2
}

die() { printf '错误：%s\n' "$*" >&2; exit 1; }

require_env_file() { [ -n "$ENV_FILE" ] || die "须用 --env-file 提供生产环境文件"; }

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
  # 用法: resolve_network_name <env文件> <网络键> <compose文件>...（可叠多个 -f）
  local env_file=$1 key=$2
  shift 2
  local -a files=()
  local name
  local file
  for file in "$@"; do files+=(-f "$file"); done
  name=$(docker compose --env-file "$env_file" "${files[@]}" config --format json \
    | extract_network_name "$key") || die "无法从 compose 配置解析网络 $key 的名称（$*）"
  [ -n "$name" ] || die "compose 配置中网络 $key 的名称为空"
  printf '%s' "$name"
}

container_working_dir() {
  docker inspect "$1" --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
}

derive_networks_override() {
  # 按现行容器标签推导当前上线发布目录，全部护栏通过才设置 CURRENT_DEPLOY_DIR／NETWORKS_OVERRIDE。
  # 必须在回退 up 之前调用：up 之后现行容器的 working_dir 标签就变成回退目录。
  local backend_dir frontend_dir
  backend_dir=$(container_working_dir "$BACKEND_CONTAINER") \
    || die "无法读取 $BACKEND_CONTAINER 的 compose 标签，容器是否在运行"
  [ -n "$backend_dir" ] || die "$BACKEND_CONTAINER 的 working_dir 标签为空，无法推导当前上线发布目录"
  case $backend_dir in
    /root/IT-shop/releases/next-rb-*)
      die "推导到回退目录 $backend_dir：标签必须在回退 up 之前读取（up 后即指向回退分支目录），且不得从回退目录取 override"
      ;;
  esac
  frontend_dir=$(container_working_dir "$FRONTEND_CONTAINER") \
    || die "无法读取 $FRONTEND_CONTAINER 的 compose 标签，容器是否在运行"
  [ "$backend_dir" = "$frontend_dir" ] \
    || die "backend 与 frontend 的 working_dir 标签不一致（backend=$backend_dir frontend=$frontend_dir），停止"
  CURRENT_DEPLOY_DIR=$backend_dir
  NETWORKS_OVERRIDE=$backend_dir/rollback-networks.override.yml
  [ -f "$NETWORKS_OVERRIDE" ] \
    || die "缺少回退网络 override：$NETWORKS_OVERRIDE（当前上线发布目录早于 #56 时，按 PRODUCTION.md 回退第 2 步的一次性过渡手工兜底执行）"
}

frontend_networks() {
  docker inspect "$FRONTEND_CONTAINER" \
    --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}'
}

assert_frontend_on() {
  # 断言 frontend 当前挂载包含全部期望网络（$@ 为网络名列表）。
  local attached network
  attached=$(frontend_networks) || die "无法回读 $FRONTEND_CONTAINER 的网络挂载"
  printf 'frontend 网络：%s\n' "$attached"
  for network in "$@"; do
    case " $attached " in
      *" $network "*) ;;
      *) die "frontend 缺少网络 $network，公网或 /nc 将不可用，停止并核查" ;;
    esac
  done
}

cmd_gate() {
  require_env_file
  [ -f "$ENV_FILE" ] || die "环境文件不存在：$ENV_FILE"
  [ -n "$RELEASE_SHA" ] || die "须用 --release-sha 提供本次发布提交短 SHA"
  case $RELEASE_SHA in
    rb-*) die "发布门禁检查待发布提交的发布目录（next-$RELEASE_SHA），不接受回退制品 rb-*" ;;
  esac
  local new_deploy_dir=$RELEASES_ROOT/next-$RELEASE_SHA/deploy
  local networks_override=$new_deploy_dir/rollback-networks.override.yml
  [ -d "$new_deploy_dir" ] \
    || die "待发布提交的发布目录不存在：$new_deploy_dir（--release-sha 是否为本次审核通过的短 SHA？）"
  [ -f "$networks_override" ] \
    || die "缺少回退网络 override：$networks_override——发布目录与发布提交不匹配或该提交不含 #56，不得带着不可用的回退制品上线"
  [ -f "$ROLLBACK_COMPOSE" ] || die "回退 compose 不存在：$ROLLBACK_COMPOSE"
  docker compose --env-file "$ENV_FILE" -f "$ROLLBACK_COMPOSE" -f "$networks_override" config --quiet
  printf '门禁通过：NEW_DEPLOY_DIR=%s\nNETWORKS_OVERRIDE=%s\n' "$new_deploy_dir" "$networks_override"
}

cmd_override_path() {
  derive_networks_override
  printf 'CURRENT_DEPLOY_DIR=%s\nNETWORKS_OVERRIDE=%s\n' "$CURRENT_DEPLOY_DIR" "$NETWORKS_OVERRIDE"
}

cmd_up() {
  require_env_file
  [ -f "$ENV_FILE" ] || die "环境文件不存在：$ENV_FILE"
  [ -f "$ROLLBACK_COMPOSE" ] || die "回退 compose 不存在：$ROLLBACK_COMPOSE"
  derive_networks_override
  local ingress_network nocodb_frontend_network
  ingress_network=$(resolve_network_name "$ENV_FILE" ingress "$ROLLBACK_COMPOSE" "$NETWORKS_OVERRIDE")
  nocodb_frontend_network=$(resolve_network_name "$ENV_FILE" nocodb-frontend "$ROLLBACK_COMPOSE" "$NETWORKS_OVERRIDE")
  printf '当前上线发布目录=%s\noverride=%s\ningress=%s\nnocodb-frontend=%s\n' \
    "$CURRENT_DEPLOY_DIR" "$NETWORKS_OVERRIDE" "$ingress_network" "$nocodb_frontend_network"
  # SHOP_RELEASE 只对本条 compose 命令生效，不导出进当前 shell（PRODUCTION.md 回退第 4 步的警告）。
  SHOP_RELEASE=$ROLLBACK_RELEASE docker compose --env-file "$ENV_FILE" \
    -f "$ROLLBACK_COMPOSE" -f "$NETWORKS_OVERRIDE" -p "$PROJECT" \
    up -d --no-deps backend worker frontend
  assert_frontend_on it-shop-next_private "$ingress_network" "$nocodb_frontend_network"
  printf '网络回读通过；另按 PRODUCTION.md 回读 /healthz（200）与 /nc（302）。\n'
}

cmd_reconnect() {
  require_env_file
  [ -f "$ENV_FILE" ] || die "环境文件不存在：$ENV_FILE"
  [ -f "$MAIN_COMPOSE" ] || die "compose 文件不存在：$MAIN_COMPOSE"
  local ingress_network nocodb_frontend_network attached network
  ingress_network=$(resolve_network_name "$ENV_FILE" ingress "$MAIN_COMPOSE")
  nocodb_frontend_network=$(resolve_network_name "$ENV_FILE" nocodb-frontend "$MAIN_COMPOSE")
  printf 'ingress=%s\nnocodb-frontend=%s\n' "$ingress_network" "$nocodb_frontend_network"
  for network in "$ingress_network" "$nocodb_frontend_network"; do
    docker network inspect "$network" >/dev/null 2>&1 || die "缺少外部网络 $network，停止兜底"
  done
  attached=$(frontend_networks) || die "无法回读 $FRONTEND_CONTAINER 的网络挂载"
  for network in "$ingress_network" "$nocodb_frontend_network"; do
    case " $attached " in
      *" $network "*) printf '已接入 %s，不重复连接\n' "$network" ;;
      *)
        docker network connect "$network" "$FRONTEND_CONTAINER"
        printf '已重接 %s\n' "$network"
        ;;
    esac
  done
  assert_frontend_on "$ingress_network" "$nocodb_frontend_network"
  printf '网络回读通过；另按 PRODUCTION.md 回读两条 curl（/healthz 200、/nc 302）。\n'
}

[ $# -ge 1 ] || usage
COMMAND=$1
shift
while [ $# -gt 0 ]; do
  case $1 in
    --env-file) [ $# -ge 2 ] || usage; ENV_FILE=$2; shift 2 ;;
    --release-sha) [ $# -ge 2 ] || usage; RELEASE_SHA=$2; shift 2 ;;
    --releases-root) [ $# -ge 2 ] || usage; RELEASES_ROOT=$2; shift 2 ;;
    --rollback-compose) [ $# -ge 2 ] || usage; ROLLBACK_COMPOSE=$2; shift 2 ;;
    --rollback-release) [ $# -ge 2 ] || usage; ROLLBACK_RELEASE=$2; shift 2 ;;
    --compose) [ $# -ge 2 ] || usage; MAIN_COMPOSE=$2; shift 2 ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done

case $COMMAND in
  gate) cmd_gate ;;
  override-path) cmd_override_path ;;
  up) cmd_up ;;
  reconnect) cmd_reconnect ;;
  *) usage ;;
esac
