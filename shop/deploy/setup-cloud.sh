#!/usr/bin/env bash
# 仅在一次性 Codex 云环境的联网 setup 阶段运行；不要在生产服务器执行。
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

if ! command -v node >/dev/null || ! node -e 'const [major, minor] = process.versions.node.split(".").map(Number); process.exit(major > 22 || (major === 22 && minor >= 12) ? 0 : 1)'; then
  echo '请先在 Codex 环境设置中选择 Node 22.12 或更新版本；CI 固定使用 Node 22。' >&2
  exit 1
fi

if ! command -v uv >/dev/null; then
  python3 -m pip install 'uv==0.12.23'
fi

# 依赖在联网阶段完整安装，测试阶段无需联网。
(
  cd "${repo_dir}/frontend"
  npm ci
)
(
  cd "${repo_dir}/backend"
  uv sync --locked --extra dev --python 3.12
)

bash "${repo_dir}/deploy/setup-postgres.sh"

echo '依赖和 PostgreSQL 15 测试库已就绪。'
echo '测试命令：cd backend && APP_ENV=test DATABASE_URL=postgresql+psycopg://shop:shop@localhost:5432/shop_test TEST_DATABASE_URL=postgresql+psycopg://shop:shop@localhost:5432/shop_test uv run --offline pytest'
