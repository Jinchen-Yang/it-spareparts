#!/usr/bin/env bash
# 仅用于一次性云环境：root 使用现有 apt 源；普通用户在工作区内编译 PostgreSQL 15。
set -euo pipefail
umask 077

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ "${EUID}" -eq 0 ]]; then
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

  if [[ ! -x /usr/lib/postgresql/15/bin/postgres ]]; then
    require_free_test_port
    apt-get update
    if ! apt-cache show postgresql-15 >/dev/null 2>&1; then
      echo '当前系统源没有 PostgreSQL 15；请用普通用户运行本脚本，在工作区内编译。脚本不会修改 apt 源。' >&2
      exit 1
    fi
    DEBIAN_FRONTEND=noninteractive apt-get install -y postgresql-15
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
  if ! pg_ctlcluster 15 main status >/dev/null; then
    require_free_test_port
    pg_ctlcluster 15 main start
  fi

  # 同一连接先核对版本、端口和数据目录，再补建测试账号与数据库。
  # 显式指定 socket、端口和账号，不让 psql 默认配置选中其他集群。
  runuser -u postgres -- /usr/lib/postgresql/15/bin/psql -X \
    -h /var/run/postgresql -p 5432 -U postgres -d postgres \
    -v ON_ERROR_STOP=1 -v expected_data_directory="${cluster_data_dir}" <<'SQL'
SELECT set_config('it_shop_next.expected_data_directory', :'expected_data_directory', false) AS expected_data_directory \gset
DO $check$
BEGIN
  IF current_setting('server_version_num')::integer / 10000 <> 15
     OR current_setting('port')::integer <> 5432
     OR current_setting('data_directory') <> current_setting('it_shop_next.expected_data_directory') THEN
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
