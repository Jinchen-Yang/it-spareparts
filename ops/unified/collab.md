# 原生协作表演练

仅用于本机隔离副本，默认不启用。先按[开发环境](compose.md)启动空库并完成实名管理员初始化，使用 Docker Compose 2.24.4 或更高版本。下文使用 Bash、默认项目名和端口，所有命令均在仓库根目录运行。原生服务沿用[原商城栈](../../shop/deploy/nocodb/compose.yml)锁定的 NocoDB 2026.09.1 及镜像摘要。升级时同步核对原生路径、接口、元数据脚本和授权，重新跑离线用例及真实浏览器验收。

统一入口在 `/collaboration` 校验商城管理员，打开原生 `/nc` 页面。原生页面、附件、API 与实时连接握手逐次校验统一身份。上游仍按 NocoDB 自己的实名账号登录和编辑，可能需要第二次登录。桥接服务账号只代表后台同步，不用它证明员工身份。

使用原生登录态访问 API、下载或建立实时连接时，代理要求商城复核当前原生人员。商城通过私网 `shop-collab:8081` 查询原生 `GET /api/v1/auth/user/me`，只传 `xc-auth` 或 `nc_token`。不会向原生服务传统一 Cookie，身份查询不转发请求正文或浏览器查询串。未映射、人员不符、凭据冲突或原生身份服务不可用时拒绝这次访问，返回 403。统一会话失效返回商城登录入口。访问静态页面、登录、退出和刷新原生令牌仍保留商城管理员门禁，但无需先通过原生身份复核。未携带这两种凭据时由 NocoDB 继续执行原生鉴权。

已经打开的页面和已建立的连接不会因新请求门禁自动清除。换人共用浏览器前先退出原生账号、关闭协作表页，再退出统一账号。统一退出不会撤销第三方的会话。

核心业务共用 `itsp_unified`。NocoDB 的元数据、可重建投影及附件卷沿用原有隔离边界。只有专用桥接进程可连接商城 schema 和投影库。NocoDB 不加入核心网，Web 只通过 `shop-collab` 访问原生服务。开发栈不连接已有的生产网络。

## 准备专用账号和凭据

存量演练使用原先核实过的桥接 UUID，检查商城角色有效且未绑定员工。**仅新开发空库**可通过安装账号一次建立专用账号。若同名或冲突则停止核对。不要给它分配人员或可登录密码。

```bash
docker compose --env-file ops/unified/.env -f ops/unified/compose.yml -f ops/unified/shared.yml exec -T db \
  psql -X -v ON_ERROR_STOP=1 -U installer -d itsp_unified <<'SQL'
INSERT INTO shop.users (id, username, password_hash, display_name, role, active, created_at)
VALUES (gen_random_uuid(), 'itsp-nocodb-bridge', '!', '协作表同步', 'admin', true, now())
RETURNING id;
SQL
```

在仓库外准备只有自己可读写的 `$COLLAB_ENV` 文件，使用绝对路径，各行以 `KEY=value` 写入，不加引号。不要在终端显示完整 Compose 配置，避免泄露凭据。

- 固定 `NOCODB_COMPOSE_PROJECT=itsp-unified-collab-dev`、`SHOP_PRIVATE_NETWORK=itsp-unified-dev_private` 和 `SHOP_RELEASE=unified-dev`。后两项供旧文件解析，覆盖层使用开发网和当前商城后端源码。
- 设置 `NOCODB_SITE_URL=http://127.0.0.1:8080` 和上面核对的 `NOCODB_BRIDGE_ACTOR_ID`。两端 API 和桥接必须使用同一个 UUID。后续重建核心服务仍须携带覆盖层或在两端独立配置中保留该 UUID。
- 在 `$COLLAB_ENV` 中设置 `NOCODB_NATIVE_USERS=商城UUID甲=原生ID甲,商城UUID乙=原生ID乙`，等号右侧示例均需替换为实际 ID。逐人对照已绑定的商城账号 UUID 和 NocoDB 人员记录的 `id`。每人一对，不能使用主站整数编号、昵称、邮箱、桥接号或共享管理员。新库可先留空完成原生初始化。空映射会拒绝携带原生凭据的数据请求。确定绑定或调整人员后，更新配置并运行 `bash ops/unified/stack.sh up` 使商城 API 读取新值。不要记录登录令牌或 Cookie。
- 为 `NOCODB_DB_ROOT_PASSWORD`、`NOCODB_META_PASSWORD`、`NOCODB_PROJECTION_OWNER_PASSWORD`、`NOCODB_PROJECTION_EDITOR_PASSWORD`、`NOCODB_JWT_SECRET` 分别生成独立随机值（例如 `openssl rand -hex 32`），再设置专用 `NOCODB_ADMIN_EMAIL` 和强密码 `NOCODB_ADMIN_PASSWORD`。仅用于管理和初始化。每位编辑者使用自己的原生账号。
- `NOCODB_BRIDGE_ENV_FILE` 指向仓库外独立、权限 600 的桥接配置文件，可为空。按商城实际仓库模式同步所需设置。覆盖层单独提供演练数据库连接，不把投影凭据发给两端 API。环境文件应与对应卷一起保管。

## 启动代理与原生服务

```bash
set -euo pipefail
umask 077
: "${COLLAB_ENV:?填写私有演练配置的绝对路径}"
export COLLAB_ENV
unset DEV_SHOP_PASSWORD NOCODB_BRIDGE_ACTOR_ID NOCODB_NATIVE_USERS
envs=(--env-file "$COLLAB_ENV" --env-file ops/unified/.env)
native=(docker compose -p itsp-unified-collab-dev "${envs[@]}" -f shop/deploy/nocodb/compose.yml -f ops/unified/collab-native.yml)
bash ops/unified/stack.sh check
"${native[@]}" --profile bridge config --quiet
"${native[@]}" up -d --wait nocodb
bash ops/unified/stack.sh up
"${native[@]}" --profile bridge build nocodb-bridge
```

主命令按顺序叠加 `compose.yml`、`shared.yml`、`collab.yml`。首次 `up` 会记录协作配置文件路径，此后的重建、管理和探测继续使用相同配置。文件迁移后核对原桥接 UUID 和人员映射，再通过 `COLLAB_ENV=/新绝对路径 bash ops/unified/stack.sh up` 更新。原生服务仍使用独立的卷和命令，启动核心服务前先确保原生网络存在。

此时先核对管理员能进入原生登录、普通员工被拒绝。同时核对双向读取探测仍通过。匿名访问会回商城触发统一登录。两个容器组没有新增常驻映射端口。代理健康检查只确认配置能加载，不能替代实际原生联调。

## 同一浏览器换人验收

1. 为两名演练商城管理员分别登记自己的原生 ID。用甲登录统一入口和原生服务，核对本人可查记录和附件。
2. 在隔离演练中保留甲的原生登录态，仅切换统一账号至乙。重新请求记录、附件或实时握手时应收到 403，旧身份不得产生新编辑。检查只带原生请求头、只带原生 Cookie 和两者冲突三种情况，测试日志不要写入凭据。
3. 确认乙可退出旧原生账号、登录本人账号并恢复访问。删除乙的映射并更新商城 API，已登录的乙再发起数据请求也应被拒绝。复原演练绑定后再检查一次。
4. 停用统一账号，确认新请求无法访问。重新启用后核对已提交记录和历史身份保持原样。

## 首次登记工作簿

遵守[原协作投影规则](../../shop/deploy/nocodb/README.md)。只对已核对的测试工作簿 UUID 执行。每次新增工作簿后重新授予 editor 列级权限。`bootstrap-native.py` 需要核对 Docker 容器归属和原生回环地址，初始化时短暂独占本机 28287 端口，可能重启隔离原生容器。仅在专用测试主机执行，结束时恢复并核对端口。另开终端时先重新定义前面的命令数组。

```bash
: "${ARCHIVE_ID:?填写已核实的演练工作簿 UUID}"
evidence=$(mktemp -d)
bridge=("${native[@]}" --profile bridge run --rm --no-deps -T nocodb-bridge python -m app.nocodb_worker)
"${bridge[@]}" --bootstrap "$ARCHIVE_ID" > "$evidence/manifest.json"
"${bridge[@]}" --grant-editor projection_editor
(
  close_native_port() {
    local cid mappings
    "${native[@]}" up -d --no-deps --force-recreate nocodb || return 1
    cid=$("${native[@]}" ps -q nocodb) || return 1
    mappings=$(docker port "$cid") || return 1
    test -z "$mappings"
  }
  trap 'close_native_port || { echo "未确认关闭临时端口" >&2; exit 1; }' EXIT
  "${native[@]}" -f ops/unified/collab-init.yml up -d --no-deps nocodb
  curl --retry 20 --retry-delay 2 --retry-connrefused -fsS -o /dev/null http://127.0.0.1:28287/api/v1/health
  python3 shop/deploy/nocodb/bootstrap-native.py --env-file "$COLLAB_ENV" \
    --manifest "$evidence/manifest.json" --receipt "$evidence/receipt.json" \
    --metadata-container "$("${native[@]}" ps -q nocodb-db)" \
    --app-container "$("${native[@]}" ps -q nocodb)"
)
"${native[@]}" --profile bridge up -d --no-deps nocodb-bridge
"${bridge[@]}" --status
```

如终端被强行关闭，立即使用不带 `collab-init.yml` 的 `"${native[@]}" up -d --no-deps --force-recreate nocodb` 恢复，核查 `docker port` 无输出。保存私有回执。验收时用原生编辑者修改原列、检查防抖后回写、失败提示、历史归属、好坏库存和图库链接，再验证系统列写入及增删行被拒绝。核对统一停用后的新请求失效、原生账号切换、重复同步及重启恢复。未执行这些步骤时只能报告代理和离线检查的结果。

## 停机与恢复

桥接容器连入核心的私网，协作代理连入原生前端网络。停写并核对已完成的同步后，先停止并移除无状态桥接容器，释放核心私网。随后停止核心与协作代理，释放原生网络。最后停止原生项目。保留卷、配置文件和已登记的 UUID。下列命令沿用上文定义的 `native` 数组。

```bash
"${native[@]}" --profile bridge stop nocodb-bridge
"${native[@]}" --profile bridge rm -f nocodb-bridge
bash ops/unified/stack.sh down
"${native[@]}" --profile bridge down
```

已登记的协作文件遗失时，`bash ops/unified/stack.sh ps` 仍可查看状态。若无法用原生 Compose 读取该文件，先在 Docker Desktop 或本机 Docker 管理工具核对原生项目 `itsp-unified-collab-dev` 下的 `nocodb-bridge` 服务，停止它并仅移除其无状态容器。确认没有其他桥接任务占用私网，再执行 `bash ops/unified/stack.sh down`。命令仍处理协作代理，不会替你停止桥接或原生项目。遇到网络仍被占用时先核实使用方，不强拆网络。

上述例外仅适用于已登记的普通文件路径确实缺失时。新传入的无效路径、目录和软链接仍会被拒绝。脚本不会注销协作、清空映射或改写已登记路径。先恢复受保护的原文件，核对桥接 UUID、原生人员映射及各卷对应的凭据，再按上文先启动原生服务，运行 `bash ops/unified/stack.sh check` 和 `bash ops/unified/stack.sh up` 后恢复桥接并复核同步状态。
