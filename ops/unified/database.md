# 一体化 PostgreSQL 15 数据库

[D-0085](../../docs/decisions/0065-统一入口与子公司边界.md) 的初始化步骤适用于专用空库或已按下表恢复的演练库。先保留两套原库及原件备份。本流程不搬运存量数据，不启动服务或外部任务。

| 用途 | schema | 迁移及对象属主（NOLOGIN） | 连接角色（LOGIN） | 版本表 |
| --- | --- | --- | --- | --- |
| 主站 | `public` | `itsp_owner` | `itsp_app` | `public.alembic_version` |
| 商城 | `shop` | `shop_owner` | `shop_app` | `shop.alembic_version` |
| 身份、返件和首次接管登记 | `unified` | `unified_owner` | 按契约分别授权 | 由 10、20 和 95 管理 |

角色在集群内共享。隔离验收、开发和生产应使用各自集群。在同一集群重设密码会影响使用该角色的所有库。安装账号需能创建角色、安装扩展和切换属主，业务进程不得持有其凭据。

## 初始化与升级

在仓库根目录用 Bash 执行。提前通过机密注入提供同一个目标库的两个连接串。变量 `ADMIN_DSN` 供 psql 使用，格式为 `postgresql://...`，`MIGRATION_URL` 供 Alembic 使用，格式为 `postgresql+psycopg://...`。可用本机套接字或受保护的密码文件，避免将口令写进命令历史。需要 PostgreSQL 15 的 pg_trgm 扩展文件和两个后端各自的 uv 环境。

```bash
set -eu
: "${ADMIN_DSN:?}" "${MIGRATION_URL:?}"
run_sql() {
  psql -X -v ON_ERROR_STOP=1 -d "$ADMIN_DSN" -f "ops/unified/$1"
}
run_sql sql/00_bootstrap.sql
(cd backend && UNIFIED_MODE=true DATABASE_URL="$MIGRATION_URL" uv run alembic upgrade head)
(cd shop/backend && UNIFIED_MODE=true DATABASE_URL="$MIGRATION_URL" uv run alembic upgrade head)
# 存量迁入时在这里暂停，按 migration.md 完成导入和核对后再继续。
run_sql sql/10_identity.sql
if [ "${INSTALL_RETURNS:-false}" = true ]; then
  run_sql sql/20_returns.sql
fi
run_sql sql/90_grants.sql
run_sql tests/database.sql
run_sql sql/95_cycle_cutover.sql
```

默认安装身份契约并执行[首次接管检查](cutover.md)。存量迁入须在首次登记前完成。演练返件时预设脚本变量 `INSTALL_RETURNS=true`，执行 20 后再授权。验收脚本自动识别已安装的返件契约并核对权限。后续省略 20 不会卸载已有契约。

首次安装后由管理员在 psql 中分别执行 `\password itsp_app` 和 `\password shop_app`，或经密钥管理系统设置两个独立密码。00 重跑不改密码。开启服务前，两个后端分别设置 `UNIFIED_MODE=true` 及各自的 `DATABASE_URL`。主站只能用 `itsp_app`，商城及其后台任务只能用 `shop_app`。用两个新业务连接分别执行 `SELECT current_database(), current_user, current_schema(), current_setting('search_path')`，核对同库、不同账号、单一搜索路径。角色默认值对既有连接不生效，需重建连接池。

每次升级都按顺序执行并复核两套 head。商城在迁移事务内切换属主。主站使用独立迁移连接，角色和搜索路径在历史并发索引 `d8f6a2c4b9e7` 的中间提交后仍然有效。此步失败可能遗留无效的 `ix_batch_source_cancel_receipts`，应按该 revision 说明核对后重试。

单步失败即停止，先前成功的步骤已提交。保持停写，核对各自版本与对象属主，在副本上修复并重跑。若需恢复，按同一时间点还原整个库及对应角色、授权和原件，再执行检查。切换之后产生的新写入需单独对账，禁止直接覆盖。

## 验收与权限

- 两个应用只能在自己的业务域读写，不能建表、清表、改版本号、接管属主或跨域读取原表。90 对现有对象授权，新增业务表或函数需重跑 90。统一契约必须写全 `unified.` 前缀，由 10、20 明确授予最小的函数或表权限。
- 商城搜索路径只有 `shop`。商城迁移依赖 `public.gin_trgm_ops`，贴码查询显式调用 `public.word_similarity(text,text)`。因此保留 `public` 的 USAGE，商城账号在该域仅获此函数执行权。NocoDB 投影继续用独立库与独立凭据。
- `tests/database.sql` 检查两套版本、业务表和序列权限、索引及搜索函数，切换角色实际尝试跨域查询，事务最后回滚。对照各自项目的 `uv run alembic heads`，以安装账号核实两个版本值均为对应 head。
- 在各自后端目录以原有隔离测试环境执行 `uv run --extra dev pytest tests/test_unified_database.py`。旧模式默认关闭一体化，商城原有 PostgreSQL 夹具继续使用注入的随机 schema。主站 pytest 会重建测试库的 public，禁止把这些夹具连接到一体化库。
