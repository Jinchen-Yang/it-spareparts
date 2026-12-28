# 原生 NocoDB 初始化与编辑权限

NocoDB 使用独立元库和独立投影库，不能连接 Shop 核心库。`init-databases.sh` 只在全新数据库卷首次启动时创建 `projection_owner` 与 `projection_editor`；它不负责后续新工作簿的表级或列级授权。

网络归属：本栈 `frontend` 网络（默认名 `it-shop-nocodb-frontend`，变量 `NOCODB_FRONTEND_NETWORK`）上只有 NocoDB 对外服务面；Shop 生产前端的 `/nc` 反代按容器名 `nocodb:8080` 解析，`deploy/prod.compose.yml` 已把该网络声明为外部网络并挂给前端容器。部署顺序必须先起本栈（网络随之创建），再启动 Shop frontend；只重建 Shop backend/worker/db 不受影响。不要改用宿主机回环端口承载反代（`127.0.0.1` 发布仅供本机排障），也不要让 NocoDB 挂进 Shop `private` 网络。

桥接容器从仓库外的 `NOCODB_BRIDGE_ENV_FILE` 读取 Shop 数据库、独立投影 owner 连接和专用同步账号配置。NocoDB 外部数据源只使用 `projection_editor`。环境文件应为 0600；命令参数与回执不放密码、连接串、token 或签名 URL。

已有独立栈和桥接镜像后，按以下顺序显式添加工作簿。`NOCODB_ENV_FILE` 指向该环境已有的 Compose 环境文件；`ARCHIVE_ID` 必须是已核对的原档 UUID。以下命令不启动常驻桥接进程，也不重启数据库。

```sh
set -C # 不覆盖已有的 bootstrap 回执
docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge run --rm --no-deps -T nocodb-bridge python -m app.nocodb_worker --bootstrap "$ARCHIVE_ID" > "$BOOTSTRAP_MANIFEST"
docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge run --rm --no-deps -T nocodb-bridge python -m app.nocodb_worker --grant-editor projection_editor
```

`BOOTSTRAP_MANIFEST` 应使用一个新的私有文件路径，保留供 `bootstrap-native.py --manifest` 使用。bootstrap 重试只补缺，不覆盖员工草稿。随后运行仓库内的 `bootstrap-native.py` 配置原生显示名、关联和 Rollup；完整参数见 `python deploy/nocodb/bootstrap-native.py --help`。它不负责给数据库 editor 提权。

**每次 bootstrap 新工作簿后，都重新运行 `--grant-editor projection_editor`。** 该命令读取 Shop 中已登记的全部投影映射，在投影库的单个事务内重复设置和核验授权：

- 允许读取已映射工作表及 `pn_stock`。
- 仅允许修改映射中实际存在的原始 `c01` 至 `c64` 列；无表头原列同样按映射保留。
- 行 ID、原行号、PN 关联、好坏件数量、版本、同步状态、错误、时间与图库链接等系统列禁止更新。
- 禁止增删行、清空表、创建触发器、外键授权或创建 schema 对象；不授予数据库或角色管理权限。
- editor 必须是专属受限角色，不得属于其他角色（包括能通过 `SET ROLE` 提权的 `NOINHERIT` 成员）。发现 owner、管理员、角色成员或 PUBLIC 越权时失败并回滚本次授权，不修改其他角色的权限；修复权限来源后再重跑。

授权命令成功返回只含角色名、表数、可编辑列数及只读校验结果的 JSON；失败退出码非零，不能据此继续开放原生编辑。`--grant-editor` 与 `--bootstrap`、`--once` 互斥，授权不会同步库存、运行模型或改变任何原始行值。

准备完成后再由正式发布步骤启用 `nocodb-bridge`。每次发布仍需用 editor 实际验证：原列 UPDATE 成功；系统列 UPDATE、INSERT、DELETE 被 PostgreSQL 拒绝。界面只读开关只作显示提示，数据库列权限是最终边界。
