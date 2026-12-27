#!/usr/bin/env bash
# 仅用于一次性云环境：root 使用现有 apt 源；普通用户在工作区内编译 PostgreSQL 15。
set -euo pipefail
umask 077

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ "${EUID}" -eq 0 ]]; then
  owned_marker="${repo_dir}/.tools/postgres15-main-owned.json"
  cluster_config_dir=/etc/postgresql/15/main
  default_data_dir=/var/lib/postgresql/15/main

  # 安装包可能自动创建并启动集群；先确认不会抢占已有数据库的端口。
  require_free_test_port() {
    python3 - <<'PY'
import socket
import sys

with socket.socket() as listener:
    try:
        listener.bind(("127.0.0.1", 5432))
    except OSError:
        print("5432 已被占用，停止准备测试库；不会停用或改动已有数据库。", file=sys.stderr)
        sys.exit(1)
PY
  }

  if [[ -e "${owned_marker}" || -L "${owned_marker}" ]]; then
    created_this_run=false
    if [[ ! -x /usr/lib/postgresql/15/bin/postgres ]]; then
      echo '已记录的测试集群缺少 PostgreSQL 15 程序，停止准备；不会重新安装或收编其他集群。' >&2
      exit 1
    fi
  else
    created_this_run=true
    # 即使集群已停止，也不能把已有的 15/main 当成本脚本创建的测试库。
    if [[ -e "${cluster_config_dir}" || -L "${cluster_config_dir}" \
       || -e "${default_data_dir}" || -L "${default_data_dir}" ]]; then
      echo '发现已有 PostgreSQL 15/main 配置或数据，但本工作区没有所有权记录；拒绝复用，不启动、不创建账号。' >&2
      exit 1
    fi
    require_free_test_port
    if [[ ! -x /usr/lib/postgresql/15/bin/postgres ]]; then
      apt-get update
      if ! apt-cache show postgresql-15 >/dev/null 2>&1; then
        echo '当前系统源没有 PostgreSQL 15；请用普通用户运行本脚本，在工作区内编译。脚本不会修改 apt 源。' >&2
        exit 1
      fi
      DEBIAN_FRONTEND=noninteractive apt-get install -y postgresql-15
    fi
    # apt 可能自动创建 main；未自动创建时才创建，绝不接管运行前已有的集群。
    if [[ ! -d "${cluster_config_dir}" ]]; then
      pg_createcluster 15 main --port 5432
    fi
  fi

  cluster_port="$(pg_conftool --short 15 main show port)"
  if [[ "${cluster_port}" != 5432 ]]; then
    echo "PostgreSQL 15/main 的端口是 ${cluster_port}，不是专用测试端口 5432；停止准备，不连接其他数据库。" >&2
    exit 1
  fi
  cluster_data_dir="$(pg_conftool --short 15 main show data_directory)"
  # pg_conftool 不同版本可能保留配置值外侧的引号。
  cluster_data_dir="${cluster_data_dir#\'}"
  cluster_data_dir="${cluster_data_dir%\'}"
  if [[ -z "${cluster_data_dir}" || ! -d "${cluster_data_dir}" ]]; then
    echo '无法确认 PostgreSQL 15/main 的数据目录，停止准备测试库。' >&2
    exit 1
  fi
  cluster_data_dir="$(readlink -f -- "${cluster_data_dir}")"
  if [[ "${created_this_run}" == true && "${cluster_data_dir}" != "${default_data_dir}" ]]; then
    echo '新集群的数据目录与默认目标不符，停止准备；不会记录或复用其他目录。' >&2
    exit 1
  fi
  system_identifier="$(LC_ALL=C /usr/lib/postgresql/15/bin/pg_controldata "${cluster_data_dir}" \
    | awk -F ': *' '$1 == "Database system identifier" {print $2}')"
  if [[ ! "${system_identifier}" =~ ^[0-9]+$ ]]; then
    echo '无法确认测试集群的 system_identifier，停止准备。' >&2
    exit 1
  fi

  # 初次只记录本次新建的集群；重跑必须同时匹配工作区、数据目录和集群标识。
  # 独占创建防止覆盖标记；丢失或不匹配时拒绝收编现有数据库。
  python3 - "${owned_marker}" "${repo_dir}" "${cluster_data_dir}" \
    "${system_identifier}" "${created_this_run}" <<'PY'
import json
import stat
import sys
from pathlib import Path

marker = Path(sys.argv[1])
expected = {
    "workspace": str(Path(sys.argv[2]).resolve()),
    "data_directory": str(Path(sys.argv[3]).resolve()),
    "system_identifier": sys.argv[4],
}
try:
    if sys.argv[5] == "true":
        marker.parent.mkdir(parents=True, exist_ok=True)
        with marker.open("x", encoding="utf-8") as handle:
            json.dump(expected, handle)
    else:
        metadata = marker.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o077:
            raise ValueError("所有权标记必须是 root 私有的普通文件")
        if json.loads(marker.read_text(encoding="utf-8")) != expected:
            raise ValueError("工作区、数据目录或 system_identifier 与所有权标记不匹配")
except (OSError, ValueError) as error:
    print(f"拒绝复用测试集群：{error}", file=sys.stderr)
    sys.exit(1)
PY

  if ! pg_ctlcluster 15 main status >/dev/null; then
    require_free_test_port
    pg_ctlcluster 15 main start
  fi

  # 同一连接先核对版本、端口、目录与集群标识，再补建测试账号与数据库。
  # 显式指定 socket、端口和账号，不让 psql 默认配置选中其他集群。
  runuser -u postgres -- /usr/lib/postgresql/15/bin/psql -X \
    -h /var/run/postgresql -p 5432 -U postgres -d postgres \
    -v ON_ERROR_STOP=1 -v expected_data_directory="${cluster_data_dir}" \
    -v expected_system_identifier="${system_identifier}" <<'SQL'
SELECT set_config('it_shop_next.expected_data_directory', :'expected_data_directory', false) AS expected_data_directory \gset
SELECT set_config('it_shop_next.expected_system_identifier', :'expected_system_identifier', false) AS expected_system_identifier \gset
DO $check$
BEGIN
  IF current_setting('server_version_num')::integer / 10000 <> 15
     OR current_setting('port')::integer <> 5432
     OR current_setting('data_directory') <> current_setting('it_shop_next.expected_data_directory')
     OR (SELECT system_identifier::text FROM pg_control_system()) <> current_setting('it_shop_next.expected_system_identifier') THEN
    RAISE EXCEPTION '连接目标不是预期的 PostgreSQL 15/main 测试集群，拒绝创建账号或数据库。';
  END IF;
END;
$check$;
SELECT 'CREATE ROLE shop LOGIN PASSWORD ''shop'''
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shop')\gexec
SELECT 'CREATE DATABASE shop_test OWNER shop'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'shop_test')\gexec
SQL
  exit 0
fi

# 无 sudo 时使用官方发布源码，校验固定 SHA256 后编译，不需要 Docker 或系统服务。
pg_version=15.18
pg_sha256=11df0df97fe3ea4ba9a791faaf39cee1d2fe571e78885b5b55d8517d27c323b4
pg_dir="${SHOP_PG_DIR:-${repo_dir}/.tools/pg15}"
mkdir -p "${pg_dir}"
pg_dir="$(cd "${pg_dir}" && pwd)"
pg_bin="${pg_dir}/install/bin"

if [[ ! -x "${pg_bin}/postgres" ]]; then
  for tool in gcc make tar bzip2 curl sha256sum; do
    if ! command -v "${tool}" >/dev/null; then
      echo "缺少源码构建工具：${tool}；请在云环境基础镜像中预装。" >&2
      exit 1
    fi
  done
  (
    cd "${pg_dir}"
    archive="postgresql-${pg_version}.tar.bz2"
    if [[ ! -f "${archive}" ]]; then
      curl --fail --location --retry 3 \
        "https://ftp.postgresql.org/pub/source/v${pg_version}/${archive}" --output "${archive}"
    fi
    printf '%s  %s\n' "${pg_sha256}" "${archive}" | sha256sum --check --status
    if [[ ! -d "postgresql-${pg_version}" ]]; then
      tar -xjf "${archive}"
    fi
    cd "postgresql-${pg_version}"
    ./configure --prefix="${pg_dir}/install" --without-readline --with-openssl
    make -j "${SHOP_BUILD_JOBS:-4}"
    make install
  )
fi

mkdir -p "${pg_dir}/socket"
if [[ ! -f "${pg_dir}/data/PG_VERSION" ]]; then
  "${pg_bin}/initdb" -D "${pg_dir}/data" -U shop \
    --auth-local=trust --auth-host=scram-sha-256 \
    --pwfile=<(printf '%s\n' shop) --encoding=UTF8 --locale=C.UTF-8
fi
if ! "${pg_bin}/pg_ctl" -D "${pg_dir}/data" status >/dev/null; then
  "${pg_bin}/pg_ctl" -D "${pg_dir}/data" -l "${pg_dir}/postgres.log" \
    -o "-h 127.0.0.1 -p 5432 -k '${pg_dir}/socket'" -w start
fi
"${pg_bin}/psql" -X -h "${pg_dir}/socket" -p 5432 -U shop -d postgres -v ON_ERROR_STOP=1 <<'SQL'
SELECT 'CREATE DATABASE shop_test OWNER shop'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'shop_test')\gexec
SQL
