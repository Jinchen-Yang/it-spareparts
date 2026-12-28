# 新系统生产交付与切换说明

本目录是交付文件，**云环境没有执行生产部署、旧数据迁移或切换**。新系统项目固定 `it-shop-next`，数据库、卷、容器独立。不要对 `it-shop-prod-*`、it-spareparts 或其他现有服务执行停止、重建、清理。`prod.compose.yml` 只让 frontend 接入既有入口网络 `it-spareparts-ingress`（见下文“前端外部网络”），不改 Caddy，也没有自动部署脚本。

## 需要现场补齐的配置

1. 业务方决定验收 HTTPS Origin；`prod.env.example` 故意不提供默认域名。手机拍照和生产 Secure Cookie 需要 HTTPS，高位 HTTP 地址只作无登录健康检查。
2. 在 `/root/IT-shop/private/` 建立权限 0700 的私有目录，将示例复制成 `next.env`（0600），填审核通过的 Git SHA、空闲高位端口、独立数据库口令与 URL。密码特殊字符需要 URL 编码；环境文件里含 `$`、`#` 或空格的值用单引号包住，不使用 `${VAR}` 引用展开。`SHOP_RUNTIME_ENV_FILE` 是该文件的绝对路径；真实密钥只从环境变量读取，不进仓库、命令行、日志或聊天。
3. 只给新系统私有 OSS Bucket 的必要前缀授权。应用侧使用公网 Endpoint 和 V4 `OSS_REGION`；完整解码、可信 SHA256、缩略图、识别副本和 ZIP 在**同地域云处理器**运行，不能把该进程放回本服务器。配置、最小 RAM、CORS 和生命周期见 [云图片处理器](cloud-images/README.md)。Bucket 必须从未启用版本控制，否则禁止覆盖标记不可靠；不迁就成可覆盖临时对象。
4. 云处理器的 HTTPS URL、至少 32 字符的共享密钥与超时填入 `CLOUD_IMAGES_URL/SECRET/TIMEOUT_SECONDS`。仅上传目录和短期派生图/ZIP 配生命周期，原图和缩略图不自动过期；对象软删除不等于物理清理。
   - 普通图片 `CLOUD_IMAGES_TIMEOUT_SECONDS=60`；ZIP 单包另设 `CLOUD_BUNDLE_TIMEOUT_SECONDS=300`（允许30–900），应用worker与云端一致，**函数计算及HTTP网关超时至少为该预算+15秒**，默认至少315秒。不能沿用普通图片65秒的函数超时来运行ZIP。
   - `BUNDLE_JOB_TIMEOUT_SECONDS=900`（允许60–1800）是跨重试的整任务预算，worker每30秒续租。ZIP不由浏览器长时间等待同步API；应用创建任务并轮询，worker到云端的独立请求使用ZIP预算，Nginx的普通API超时不代替云网关设置。
   - 水印文字 `WATERMARK_TEXT` 仅配置在应用端，留空不提供选项；默认中文字体路径 `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc` 及可选 `CLOUD_BUNDLE_FONT_PATH` **只配置在云运行端**。不在应用服务器下载图片加水印。
5. 配置账号实际可用的视觉、文本和内置搜索模型。通义搜索当前只适配纯文本 Generation 接口（例如 `qwen-plus`，原生前缀 `https://dashscope.aliyuncs.com/api/v1`）；Qwen3.5 及后续多模态模型使用另一流式接口，当前未适配，不能只更换模型名称来启用。真实贴码照仍待提供；项目回收台账 Excel 已按样例完成映射，缺 PN 或好坏件的行会跳过并留报告，维保订单号模板暂不适配。其余材料见 [待补材料](pending-samples.md)，不伪造识别准确率或猜测其他模板列。

## 新系统独立启动（由业务方执行）

从干净、CI 通过的审核提交建独立发布目录，所有文件和产物都在 `/root/IT-shop/` 下。核对现场最新 `/root/IT-shop/AGENTS.md`，不要把开发用 `docker-compose.yml` 用于生产。

```bash
# 以下均是待执行命令，本交付未运行。
# 静态预检不打印环境值；端口另用 ss -ltnp 核查。
cd backend
uv run python ../deploy/preflight.py --env-file /root/IT-shop/private/next.env
cd ..
# 避免把含密钥的完整 compose config 输出到日志，只验证语法。
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml config --quiet
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml build
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml up -d db
# 数据结构升级必须显式执行，应用启动不偷偷执行迁移。
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml --profile migration run --rm migrate
# 首次启动暂不启动agent，先完成旧图和数量迁移。
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml up -d backend worker frontend
# 首个管理员由业务方交互输入密码，没有预置账号密码。
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml exec backend python -m app.cli create-admin --username admin --display-name 管理员
```

**前端外部网络**：frontend 声明两个外部网络，其他服务都只在 `private`。

- `nocodb-frontend`（默认名 `it-shop-nocodb-frontend`，变量 `NOCODB_FRONTEND_NETWORK` 与 NocoDB 栈保持一致）：`/nc` 协作反代按容器名解析 NocoDB。该网络由 NocoDB 栈创建，需先按 [`nocodb/README.md`](nocodb/README.md) 起好 NocoDB 栈再启动 frontend。
- `ingress`（默认名 `it-spareparts-ingress`，变量 `SHOP_INGRESS_NETWORK`）：现场 Caddy 所在网络，Caddyfile 中 `shop.ybwznt.com` 按容器名 `reverse_proxy it-shop-next-frontend:80` 转发。该网络属于 it-spareparts 栈，本项目不创建、不删除；不存在时 frontend 启动会显式失败。

**外部网络名的解析（统一由脚本完成）**：0020／0021 窗口前检查、发布门禁第 5 项、回退重建与兜底重接都改由 [`scripts/check-external-networks.sh`](scripts/check-external-networks.sh) 与 [`scripts/rollback-networks.sh`](scripts/rollback-networks.sh) 执行。脚本运行 `docker compose --env-file /root/IT-shop/private/next.env -f <compose 文件> config --format json`，让 compose 自己算出真实网络名（`.networks.ingress.name`、`.networks.nocodb-frontend.name`），与 compose 实际接入的网络永远同源，不存在 shell 取值与 `--env-file` 不一致的问题（`NOCODB_FRONTEND_NETWORK` 也可能在 nocodb.env 里设置，现场值见下文 0021「现场配置」；本文脚本一律按 next 栈的 next.env 解析）。config 的完整 JSON 只在管道内交给解析器，不打印、不落日志；**绝不能 source 整个含密钥的 env 文件**，也不在 shell 里用 `grep` 按键名截取导出网络名——该方法遇 `export KEY=` 写法、行尾注释、引号或 CRLF 会取错值，而 shell 变量又优先于 `--env-file`，会让检查或兜底指向错误网络。若 shell 曾按旧说明导出过这两个变量，先 `unset SHOP_INGRESS_NETWORK NOCODB_FRONTEND_NETWORK` 再执行脚本。脚本解析 JSON 依赖主机上有 `python3` 或 `jq` 其一（优先 `python3`，两者都没有时明确失败）；2026-10-16 核实 next.env 未设置这两个键，取默认值 `it-spareparts-ingress`／`it-shop-nocodb-frontend`。脚本文件位于发布目录的 `deploy/scripts/`，**只有包含本 PR 的发布才有**；各调用处都在本次待发布提交的发布目录（或其绝对路径）下执行，见相应步骤的说明。现在到下一次发布上线之间的过渡期，现行 85ae2a1 的发布目录里没有这些脚本，回退 `up`／兜底 `reconnect` 的脚本来源与绝对路径调用见下文「回退制品」回退第 2 步的一次性过渡。

**跨项目耦合**：`ingress` 归 it-spareparts 栈拥有。it-spareparts 执行 `docker compose down`、删除或改名该网络、停止 Caddy，都会让商城公网立即 502/不可达，商城侧无法自愈；`ingress` 被删重建后，需对本项目重新 `up -d --no-deps frontend`（或按回退一节的兜底手工幂等重接）把 it-shop-next-frontend 挂回网络。it-spareparts 侧的对应操作约束见 it-spareparts 仓库 `docs/DEPLOY.md` 对应节。

**外部网络上禁止裸服务名**：Compose 会把服务名 `frontend` 作为别名加到 frontend 接入的每个网络，该默认行为无法关闭。2026-10-16 核实，`ingress` 上裸名 `frontend` 已由 it-spareparts 与旧 it-shop-prod 两栈的 frontend 容器共享（各自 compose 添加的服务名别名），本项目 frontend 接入后成为第三个，Docker DNS 会在多个地址间轮询；`nocodb-frontend` 上本项目同样带 `frontend` 别名。因此 `ingress` 上任何使用方（含 it-spareparts 的 Caddyfile）都不得按裸名 `frontend` 转发，一律用容器名 `it-shop-next-frontend`；本项目在两个外部网络上不显式声明别名或 `ipv4_address`（`prod.compose.yml` 保持纯列表，有测试守卫）。frontend 的 Nginx 上游 `backend:8000` 只在 `private` 网络解析（实测 `ingress`、`nocodb-frontend` 上都没有名为 `backend` 的容器或别名），不得向这两个外部网络添加任何叫 `backend` 的服务或别名。核实方法：

```bash
docker network inspect it-spareparts-ingress --format '{{range .Containers}}{{.Name}} {{end}}'   # 列成员
docker inspect it-shop-next-frontend --format '{{json .NetworkSettings.Networks}}'              # 看各网络内的别名
docker exec it-spareparts-caddy-1 getent hosts it-shop-next-frontend   # 必须解析到 ingress 上的地址
docker exec it-spareparts-caddy-1 getent hosts frontend                 # 多容器共享，只作风险提示，不作转发依据
```

只重建 backend/worker/db 不受影响。重建前端容器由 Compose 自动保持两个网络挂载，不再依赖手工 `docker network connect`。2026-10-16 发布 85ae2a1 时，旧 frontend 的 ingress 挂载是手工加的，compose 重建后丢失，公网 502 约 3 分 40 秒（01:43:53–01:47:33Z），手工重接后恢复；本节即为此修正。

每次重建 frontend 后（发布与回退都一样）必须回读：

```bash
docker inspect it-shop-next-frontend --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}'
# 必须同时含 it-shop-nocodb-frontend 和 it-spareparts-ingress
curl -s -o /dev/null -w '%{http_code}\n' https://shop.ybwznt.com/healthz   # 200；502 说明 Caddy 解析不到 frontend
curl -s -o /dev/null -w '%{http_code}\n' https://shop.ybwznt.com/nc        # 302；匿名 /nc 先经鉴权重定向到 /pn，验证 frontend 的 /nc 反代配置与 backend 链路；匿名请求不触及 NocoDB 上游，nocodb-frontend 挂载以上一条 inspect 为准
```

数据库和后端不发布宿主机端口，仅前端绑定 `0.0.0.0:2xxxx`。没有注册公网域名或开放防火墙的命令。高位端口是否允许长期直达由现场入口方案决定；当前不接受通过 HTTP 登录代替 HTTPS 验收。

图片/打包编排由 `worker` 处理；迁移期间保留普通worker，但暂不运行AI消费者。LangGraph 研究由独立 `agent` 进程（`python -m app.agents.worker`）处理，两者共享新库与镜像且不发布端口。`RESEARCH_TIMEOUT_SECONDS` 默认60、最大120秒；模型/搜索请求失败留运行记录，不影响图库上传。

人工研究整请求额度由服务端 `RESEARCH_BUDGET_TOKENS` 配置（1–2147483647，默认 24000；默认来源为金臣 2026-10-15 17:47Z 裁定）。发送前预留文本、每张图片及输出上限，不能只按图片 URL 文本估算。GLM／未知模型／自定义端点的每图保守预留由 `RESEARCH_UNKNOWN_IMAGE_TOKENS` 配置（默认 16386，只允许上调至2147483647），已知官方模型规则与限制见 [P6-1A](../docs/development/P6-1A-人工研究.md)。默认整请求额度可能无法容纳两张高分辨率图片；预算不足时发送前停止，不自动提高额度。配置应在 backend 与 agent 的运行环境保持一致，修改后重建对应服务；新请求保存创建时额度，旧请求和幂等重放保持原额度。客户端可选 `budget_tokens` 接受后忽略，不能覆盖配置；本变更不新增迁移，当前唯一 head 仍为 `0020_manual_research`。

Nginx 单独覆盖配置提供 `/healthz`、300 秒 API 读取超时（覆盖登记200秒、识别240秒的前端等待预算）、同源代理；访问日志关闭以免签名查询串进入日志。后端与前端相邻更新，避免 Nginx 缓存旧后端地址。不要用 `down -v`、全局 prune 或对已有服务执行 restart。

## 升级 0020 人工研究闸门的停止顺序

以下是未来获准发布时的必做前置，本交付未执行。先在独立验收副本完成迁移和兼容回退演练、保存备份并验证可读，再进入维护窗口。迁移 `0020_manual_research` 尚未上线，不可让旧 `agent` 与新人工请求同时运行：旧代码会领取新请求，数据库加列本身不会让旧进程获得人工门禁。

**窗口前准备（先于第 0 步）**：

- `SHOP_RELEASE` 必须先设为本次审核通过的提交或发布标签（`deploy/prod.compose.yml` 的 backend/worker/agent/migrate/frontend 镜像都取自它）。只在本次发布的 shell 中导出或写入 `next.env`，执行任何 `build`／`run migrate`／`up` 前先回读确认；未设或设错会用错镜像。

  ```bash
  export SHOP_RELEASE=<审核通过的提交SHA或发布标签>
  docker image inspect it-shop-next-backend:$SHOP_RELEASE it-shop-next-frontend:$SHOP_RELEASE --format '{{.RepoTags}} {{.Id}}'
  ```

- 停服前做一次独立备份并确认可读（见下文“备份”）；同时记录当前在线镜像标签作为回退目标。

  ```bash
  bash deploy/backup-next.sh /root/IT-shop/private/next.env /root/IT-shop/backups/next
  ls -lt /root/IT-shop/backups/next | head -3
  docker ps --filter name=it-shop-next --format '{{.Names}} {{.Image}}'
  ```

- 两个外部网络都必须已存在并回读成员，存在性检查为**硬失败**：任一不存在即停止发布，不得自行创建 `ingress`（属 it-spareparts 栈）；`nocodb-frontend` 只按既有规则幂等创建，任何时候不删除。检查收进只读脚本（网络名解析方法与依赖见上文「外部网络名的解析」；脚本以非零码退出即停止发布，不在交互式 shell 里执行 `exit` 断开会话）。**执行目录**：在本次待发布提交的发布目录（`/root/IT-shop/releases/next-<发布提交短SHA>`，即本次 `SHOP_RELEASE` 指向提交的短 SHA）下执行，`deploy/scripts/` 是该目录的子目录；或直接用 `/root/IT-shop/releases/next-<发布提交短SHA>/deploy/scripts/check-external-networks.sh` 绝对路径。只有包含本 PR 的发布目录才有该脚本——目录里没有即发布准备未完成或提交不含本 PR，停止核查，不得临时改用其他来源的旧副本：

  ```bash
  bash deploy/scripts/check-external-networks.sh --env-file /root/IT-shop/private/next.env
  # 脚本先打印解析出的两个网络名，再逐个确认存在（缺任一即非零退出），最后回读成员
  ```

0. **先停旧 API。** 旧 `backend` 没有人工闸门，仍可能为新建／导入的 PN 自动排研究任务；维护窗口开始即停止旧 `backend` 写入，直到第 4 步迁移成功后再相邻启动含人工闸门的新 `backend`。窗口内员工上传暂不可用，提前通知。

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next stop --timeout 60 backend
   docker inspect --format '{{.State.Running}} {{.State.Pid}}' it-shop-next-backend
   ```

1. 暂停商城研究入口的人工提交，在发布窗口停止旧 `agent` 领取并等待在途调用收尾。`AI_PAUSED=true` 只对读取该配置的进程生效，已配置的 `--pause-file` 只停止领取；修改环境文件不会让正在运行的进程立刻暂停。部署仍必须执行下一步停止进程。
2. 只停止新系统的 AI 消费者，确认 `Running=false`、PID 为 0。普通图片 `worker` 和缩略图独立保留（上传已随第 0 步旧 API 停止而暂停）；不停止数据库或任何保护服务。

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next stop --timeout 660 agent
   docker inspect --format '{{.State.Running}} {{.State.Pid}}' it-shop-next-agent
   ```

3. 核对没有遗留的 `python -m app.agents.worker` 进程（包括额外手工启动的 `--once`），并等待所有 `kind='research' AND status='running' AND locked_until>now()` 的有效租约归零。不能手工清租约伪造已收尾。0020 的第一条 SQL 尝试获取研究进程锁 `0x495453484F504149`，随后检查有效研究租约；锁被占用或仍有有效租约时会直接拒绝，尚未变更结构和任务，查清并停止旧进程后再重试。锁在迁移事务提交／回滚时释放。
4. **迁移前硬核对**（不满足即停止，不运行 `migrate`）：当前版本必须恰为 `0019_catalog_tasks`。0020 在未发布前曾在同一 revision id 下修订；若某环境已跑过旧版 0020，`alembic_version` 已是 `0020_manual_research`，`migrate` 会静默跳过新版结构，必须先查清并按备份恢复，不得继续。

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version"'
   # 输出必须恰为一行：0019_catalog_tasks
   ```

   用审核过的新镜像显式运行 `migrate`：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next --profile migration run --rm migrate
   ```

   **迁移后硬核对**：`alembic_version` 为 `0020_manual_research`（或本次审批包含的后续 revision），且 `catalog_queue_state.research_paused` 列存在；该列不存在说明新版 0020 未实际执行，停止发布并回到备份核查。

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version"'
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from information_schema.columns where table_schema=current_schema() and table_name='"'"'catalog_queue_state'"'"' and column_name='"'"'research_paused'"'"'"'
   # 第二条输出必须为 1
   ```

   核对通过后，旧无人工来源的研究任务为 `paused`，已有结果保留。相邻更新含人工闸门的 backend／frontend；保留已有静态分层和懒加载资源（`agent` 留到第 5 步）：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next up -d --no-deps backend worker frontend
   docker ps --filter name=it-shop-next --format '{{.Names}} {{.Image}} {{.Status}}'
   ```

   随即按上文“前端外部网络”回读 frontend 的两个网络挂载与公网 `/healthz`；不是 200 即停止，先查挂载。
5. 确认 backend 与待启动的 `agent` 都是包含人工闸门的审核 SHA，才启动 `agent` 并恢复人工研究入口：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next up -d --no-deps agent
   ```

   按 PN 点一次文字、一次找图，回读人工来源、能力、预算和任务；未点击的商品不应生成研究任务。不要重新启动旧镜像来“恢复队列”。

新代码的紧急停止可在商城数据库设置 `UPDATE catalog_queue_state SET research_paused=true WHERE id=1`；领取、阶段和出网检查都会复核：已领取（运行中）的请求被取消并释放租约，保留已有结果；尚未领取的排队请求不会被领取、保持 `queued`。已发出的外部调用无法撤回。解除停止设置为 `false` 后，已取消请求不会自动恢复，须由员工重新点击；仍在排队的请求会被正常领取执行，若不希望执行须在解除前另行处理。该数据库开关与 `AI_PAUSED`／`--pause-file` 的停领排空用途不同，不暂停上传、缩略图或只读目录刷新。回退时保持人工闸门，关闭新研究能力并使用兼容代码或前向修复；不回到自动研究旧版，不删除请求、预算或运行审计。


## 升级 0021 NocoDB 增量投影（合并说明，未执行）

以下是获准发布时的必做步骤，本交付未执行。0021 在核心库新增：

- dirty 队列 `nocodb_projection_dirty`（含 `failure_count`、`last_error_code`、`last_failed_at` 三项失败元数据）和死信表 `nocodb_projection_dead_letter`（含 `failure_count`）；
- 完整度函数；
- `pn`/`sku`/`image`/`import_row`/`import_batch`/`nocodb_row_state` 六张表上的 `nocodb_dirty` 触发器；
- 一次性种子：当前 PN 与已登记原行；
- `ix_pn_norm_c_id` 索引，定义为 `(pn_norm COLLATE "C", id)`。

0021 的升级和降级都在迁移内执行 `SET LOCAL lock_timeout='3s'`。须在维护窗口执行，旧 bridge 与新触发器不可并行。

0021 尚未在任何生产库执行。PR #52 是在同一 revision 内修订的，没有新增分叉。**若现场 `alembic_version` 已显示 `0021_nocodb_incremental`，停止**：旧版 0021 可能已执行过，`upgrade head` 会静默跳过修订，必须先查清结构，再制定前向迁移方案。

### 现场配置（2026-10-15 只读核实，未打印密钥）

- `NOCODB_ENV_FILE=/root/IT-shop/private/nocodb-production-7c7c231ab27141488efa2ef69c3c3544/nocodb.env`。依据是 it-shop-nocodb 项目容器的 compose 标签 `environment_file`。
- `NOCODB_BRIDGE_ENV_FILE=/root/IT-shop/private/nocodb-production-7c7c231ab27141488efa2ef69c3c3544/bridge.env`。由 nocodb.env 设置，bridge 用 `env_file` 读取。
- `NOCODB_FRONTEND_NETWORK`：
  - nocodb.env 显式设为 `it-shop-nocodb-frontend`；
  - next.env 未设置，`deploy/prod.compose.yml` 取默认值，同为 `it-shop-nocodb-frontend`，两边一致；
  - 该网络已存在，成员为 `it-shop-nocodb-nocodb-1` 和 `it-shop-next-frontend`。
  - 网络只按需幂等创建（`docker network inspect it-shop-nocodb-frontend >/dev/null 2>&1 || docker network create it-shop-nocodb-frontend`），任何时候都不删除。
- `SHOP_RELEASE` 同时出现在 next.env（backend/worker/agent/migrate/frontend 镜像）和 nocodb.env（bridge 镜像）中。发布时两处必须指向同一个审核提交。只在本次发布 shell 中导出覆盖（shell 环境优先于 `--env-file`），先回读再执行；不改写含密钥的 env 文件。

### 迁移会话的超时（2026-10-15 生产规模副本实测）

- `backend/app/db.py` 的连接参数显式带 `options=-c timezone=UTC -c statement_timeout=5000`，迁移经 `alembic/env.py` 复用同一引擎。libpq 只在未显式给 `options` 时才读 `PGOPTIONS`，所以 **`-e PGOPTIONS=...` 对迁移不生效**：已用同样的连接参数验证，`SHOW statement_timeout` 仍为 5s，`lock_timeout` 仍为 0。此前文档里"用 PGOPTIONS 设 lock_timeout"的写法无效，已删除。
- 锁等待由 0021 内的 `SET LOCAL lock_timeout='3s'` 保证（3s 短于 5s 的 statement_timeout）。0020 没有内置 lock_timeout，依靠先停 agent/worker/bridge 以及 0020 自带的守护。
- 实测环境：生产 it-shop-next 库的隔离副本，取自 2026-10-15T20:54Z 的 `pg_dump`，在 ybwznt 上 internal 网络中的独立 postgres:15 tmpfs 容器里恢复。数据量为 1687 PN、3374 SKU、1537 图片、4353 原行，用 PR #52 head d457bd0 的镜像迁移。
  - 0019→0020 整个容器耗时 3.9s，0020→0021 为 6.2s，两者都含容器启动约 3s。
  - 开启 `log_min_duration_statement=100` 后，没有任何单条语句达到 100ms，种子插入和 `ix_pn_norm_c_id` 建索引都在 100ms 以内。
  - 种子写入 6046 条 dirty，6 个触发器和索引齐全。
  - 现行 5s statement_timeout 的余量大于 50 倍，本次不需要调高。
- 数据量增长一个数量级以上时须重测。若确需调高，只能改代码，在 env.py 为迁移会话单独设置；改 PGOPTIONS 或数据库/角色级全局配置都不行。

### 步骤

1. **窗口前准备**：
   - 先完成 0020（或确认 `alembic_version` 恰为 `0020_manual_research`）。
   - 记录审核提交 SHA、当前镜像标签（作回退参考）、已登记 `nocodb_sheet` 的准确 archive ID。
   - 备份核心库和投影库，并在隔离库核验可读。
   - 两个外部网络都必须已存在，检查与 0020 窗口前准备一致：**硬失败**，任一缺少即停止发布，由同一只读脚本执行（见上文「外部网络名的解析」）；不自行创建 `ingress`，`nocodb-frontend` 只按上文现场配置的既有规则幂等创建。**执行目录**与 0020 窗口前准备相同：在本次待发布提交的发布目录 `/root/IT-shop/releases/next-$RELEASE_SHA`（`RELEASE_SHA` 必设，见下文发布门禁第 5 项）下执行或用其绝对路径；只有包含本 PR 的发布目录才有 `deploy/scripts/`，没有即停止核查：

     ```bash
     bash deploy/scripts/check-external-networks.sh --env-file /root/IT-shop/private/next.env
     ```
   - 回退制品 `rb-dd9625f` 的镜像须已在主机上，并通过下文“回退制品”中的**发布门禁 1～5**（迁移 blob、镜像 ID、源码与镜像内容、回退网络 override）；任一不符停止发布。
2. **暂停商城写入与原生协作编辑，只停旧 bridge**（不停数据库，不碰其他服务）：

   ```bash
   docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge stop --timeout 60 nocodb-bridge
   docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge ps -a nocodb-bridge
   # 输出应为空或 Exited
   ```

3. **迁移前硬核对**：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version"'
   # 输出必须恰为一行：0020_manual_research
   ```

4. **运行 migrate**（不加 PGOPTIONS，理由见上）。锁等待超过 3 秒或迁移失败即停止，查清占锁事务后重试，不靠提高超时硬闯：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next --profile migration run --rm migrate
   ```

5. **迁移后硬核对**，全部通过才继续：

   ```bash
   Q() { docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"$1\""; }
   Q "select version_num from alembic_version"                                   # 0021_nocodb_incremental
   Q "select count(*) from information_schema.columns where table_name='nocodb_projection_dirty' and column_name in ('failure_count','last_error_code','last_failed_at')"   # 3
   Q "select count(*) from information_schema.columns where table_name='nocodb_projection_dead_letter' and column_name='failure_count'"   # 1
   Q "select count(*) from pg_trigger where not tgisinternal and tgname='nocodb_dirty'"   # 6
   Q "select indexdef from pg_indexes where indexname='ix_pn_norm_c_id'"          # ... (pn_norm COLLATE \"C\", id)
   ```

6. 核对通过后，相邻更新含 0021 的 backend/worker/frontend（`SHOP_RELEASE` 不变），发布命令在本发布目录（`/root/IT-shop/releases/next-$RELEASE_SHA`）下执行，`deploy/prod.compose.yml` 取其子目录。前后端必须一起切换。之后按上文“前端外部网络”回读两个网络挂载与公网 `/healthz`，不是 200 即停止；并回读 backend 的 compose working_dir 标签必须恰为本次发布目录（与发布门禁第 5 项同一 `RELEASE_SHA`），不等说明 `up` 用错了目录或 compose 文件，停止核查：

   ```bash
   docker inspect it-shop-next-backend --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
   # 必须恰为 /root/IT-shop/releases/next-$RELEASE_SHA/deploy
   ```
7. **重新 bootstrap**：用新代码，对**每个已登记的 archive ID**执行 `python -m app.nocodb_worker --bootstrap <archive-id>`，再执行 `--grant-editor`，详见 [`nocodb/README.md`](nocodb/README.md)。
   - 这一步只补齐原生关联与映射，不自动发布所有档案，也不覆盖员工草稿。
   - 缺少准确 ID 的档案，停止发布该档案。
8. **只启动新的 `nocodb-bridge`，观察至少 5 分钟**：

   ```bash
   docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge up -d nocodb-bridge
   docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge run --rm --no-deps -T nocodb-bridge python -m app.nocodb_worker --status
   # 可选全量重发（保留原生草稿与死信审计）：
   docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge run --rm --no-deps -T nocodb-bridge python -m app.nocodb_worker --republish --batch-size 250
   ```

   - pending_count 应持续下降；
   - 原格和未提交草稿保留；
   - 库存与原行关联一致，没有重复入库。
9. **告警**：
   - worker 每 60 秒读取一次状态：积压 ≥1000 或最老事件 ≥300 秒时告警，出现任意死信也告警。
   - 日志只含安全分类和事件身份，不含原格、SQL 正文或 DSN。
   - 事件级可恢复失败累计 3 次进入死信；连接、事务、权限或结构类的整体故障保留在队列中。
   - 压缩独立提交。

**队列保留**：
- 未成功投影的事件不按年龄删除；压缩只删除已有更新代表的重复事件。
- 死信审计默认无限保留，纳入每日核心库备份。修复后显式执行 `--republish --batch-size 250`；重发不删死信，不能清表让告警变绿。
- 归档或清理死信须另行审批。

### 回退制品（不 downgrade）

迁移 downgrade 有破坏性，不作为回退方案：
- 0020 降级会删除人工请求表和暂停列，并在已有请求时拒绝；
- 0021 降级会删除触发器、函数和队列表，并在 dirty 或死信非空时拒绝。

在 0020/0021 上恢复原版 ae658b2 也不安全：`agent_schemas.py:14` 不接受 `paused`，旧 claimant 还会绕过 0020 人工门禁。

回退制品使用 `rollback/ae658b2-compat-0021` 分支，提交 dd9625f，即 ae658b2 加最小兼容补丁：
- 只在检测到 `manual_research_request` 表时生效：
  - 研究任务响应接受 `paused`，前端显示"已暂停"，并禁用旧补全按钮；
  - 自动入队不建任务，但不影响建 PN、入库等事务；refill/retry 返回 409；
  - 旧代码不领取、不续租研究任务；
  - 图片 worker 不重排 research。
- 0019 上行为不变。

镜像：
- `it-shop-next-backend:rb-dd9625f`（sha256:d780cd42…）
- `it-shop-next-frontend:rb-dd9625f`（sha256:6466146a…）
- 源码目录 `/root/IT-shop/releases/next-rb-dd9625f`

**本节以 main 为准**：回退分支 `rollback/ae658b2-compat-0021` 里自带的 `deploy/PRODUCTION.md` 是 ae658b2 基线版本，没有本节内容；当前生产 85ae2a1 发布目录（`/root/IT-shop/releases/next-85ae2a1`）里的副本同样早于 #56，没有 override、发布门禁第 5 项与一次性过渡说明。回退一律按 #56 之后 main 的本节执行（“回退制品（不 downgrade）”整节，行号随 main 演进、以节标题为准），不要读回退分支或旧发布目录里的那份。

**发布门禁：回退制品核对**（窗口前在主机上执行，任一项不符即停止发布，不得带着不可用的回退制品上线）：

1. 本次发布提交里的迁移 blob 必须与回退制品验证过的一致：

   ```bash
   git rev-parse <发布提交>:backend/alembic/versions/0020_manual_research.py   # 07c556e35f11dc7e6a50d3f9edd2f150cc457e2b
   git rev-parse <发布提交>:backend/alembic/versions/0021_nocodb_incremental.py # 28e2e3d66a1b5565250e94b32e49f15e17fbfc4c
   ```

   不一致说明 0020/0021 又改过，rb-dd9625f 没在这个 schema 上验证过，**不能作回退制品**；须先在新 schema 上重做兼容验证。

   发布提交一旦包含 `0022_purchase_price_grant.py`，本门禁清单虽仍会原样通过，但 rb-dd9625f 只在 0021 schema 上验证过：必须先按下文「升级 0022 采购价授权」一节完成 0022 schema 上的兼容验证（或换新 rb- 制品），并在本条追加 0022 的 blob 钉扎，才允许发布。
2. 镜像 ID 与记录一致：

   ```bash
   docker image inspect it-shop-next-backend:rb-dd9625f it-shop-next-frontend:rb-dd9625f --format '{{.RepoTags}} {{.Id}}'
   # backend  sha256:d780cd422fc893d39119eb245d3b0f742396dd02cf1092f8783a9d4fe44512f7
   # frontend sha256:6466146a4fb225af71e974b7c5e9b89f63d8bb1657dbad14ae7a390710856917
   ```

3. 主机源码目录与提交一致：`/root/IT-shop/releases/next-rb-dd9625f` 下 `backend/app`、`backend/alembic`、`frontend` 逐文件 sha256 与 `git archive dd9625f` 相同；在该目录 `docker build -q backend` 和 `docker build -q frontend` 输出的 ID 必须仍是上面两个值（不打标签，只比对）。
4. 镜像内容与提交一致：在 `--network none` 的一次性容器里对 `/app/app`、`/app/alembic`、`/app/alembic.ini` 逐文件 sha256，须与 `git archive dd9625f` 的同名文件完全相同（不含 `*.pyc`）。
5. **回退网络 override 可用（硬门禁，无过渡豁免）**：`deploy/rollback-networks.override.yml` 只存在于 #56 之后的 main（回退分支 dd9625f 里没有），回退第 2 步要从**当前上线发布目录**取该文件。门禁在发布窗口前执行，此时现行容器还是上一次发布（例如下一次发布时仍是 85ae2a1），从其 compose 标签推导出的是旧版本目录，检查过时对象没有意义（当前 85ae2a1 早于 #56，该目录里没有 override 文件，存在性检查还必然失败）；发布之后若要回退，回退第 2 步届时从现行容器推导出的就是**本次新发布**的目录。所以本项要验证的是**本次待发布提交**的发布目录，命名规则与本文既有发布目录一致（`/root/IT-shop/releases/next-<发布提交短SHA>` 的 `deploy/` 子目录），短 SHA 由下方 `RELEASE_SHA` 变量提供且必设（`:?` 防止占位符被原样复制执行），勿凭记忆另填；任一失败即停止发布——任何包含 #56 的发布提交都带有该文件，失败说明发布目录与发布提交不匹配（或该提交不含 #56，本就不在本节回退制品的适用范围内），不得带着不可用的回退制品上线。核对由只读脚本 `rollback-networks.sh gate` 完成：目录或 override 不存在、回退 compose 缺失、叠加插值失败都以明确的中文报错非零退出（网络名解析依赖见上文「外部网络名的解析」）。**执行目录**：下方命令在本项核对的同一发布目录 `/root/IT-shop/releases/next-$RELEASE_SHA` 下执行（相对路径 `deploy/scripts/` 以该目录为当前目录），或直接绝对路径 `bash /root/IT-shop/releases/next-$RELEASE_SHA/deploy/scripts/rollback-networks.sh gate …`——只有包含本 PR 的发布提交才带 `deploy/scripts/`，脚本不存在即发布目录与发布提交不匹配，按本项失败处理停止发布：

   ```bash
   RELEASE_SHA=<本次审核通过的发布提交短SHA>   # 形如 85ae2a1；不是 rb-* 回退制品
   : "${RELEASE_SHA:?须设置本次发布提交短 SHA}"
   bash deploy/scripts/rollback-networks.sh gate --release-sha "$RELEASE_SHA" \
     --env-file /root/IT-shop/private/next.env
   # 默认发布目录根 /root/IT-shop/releases、回退 compose next-rb-dd9625f，可用选项覆盖；通过时回读 NEW_DEPLOY_DIR 与 NETWORKS_OVERRIDE
   ```

   脚本内的 `config --quiet` 只验证叠加与插值，`SHOP_RELEASE` 由 `--env-file`（next.env）提供，勿在此导出 `rb-dd9625f`（回退第 4 步的警告同样适用）。现在到下一次发布上线之间如需回退，因现行 85ae2a1 的发布目录里没有该文件，只能按回退第 2 步的一次性过渡手工兜底执行（见该节）。

2026-10-15 22:27–22:30Z 已按 1～4 核对通过：发布提交 85ae2a1 的两个 blob 相符；两个镜像 ID 相符；源码目录逐文件相同；重建 ID 不变；backend 镜像 117 个文件与 dd9625f 完全一致。合并后的回退分支（5971aeb）相对 dd9625f 只多了测试，不进镜像（`.dockerignore` 排除 tests），镜像仍有效。

2026-10-15 演练：上述生产副本升到 0021（PR #52 版）后运行 rb-dd9625f 后端。
- `/api/health`、`/api/ready` 均 200。
- 把一个研究任务置为 `paused` 后，`/pn/{id}/runs` 返回 200，状态为 `paused`；`refill` 返回 409；`agent_job` 未新增。
- `/catalog-tasks`、`/imports` 均 200。
- 新建 PN 返回 201，库存调整返回 200，0021 触发器正常写入 dirty（+4），无 500。
- `/pn` 列表和详情返回 503，原因是演练容器有意未配置 OSS（"图片存储尚未配置"），与 schema 无关；回退到生产时使用生产 OSS 配置。

回退步骤：

0. **先停研究，再停 agent**。在商城数据库执行 `UPDATE catalog_queue_state SET research_paused=true WHERE id=1`，然后等待在途研究释放租约，确认后才停 agent：

   ```bash
   # Q() 的定义见上文 0021 步骤 5（compose exec db psql，不打印 env）
   Q "select count(*) from agent_job where kind='research' and (status='running' or lease_token is not null)"   # 须为 0
   ```

   直接停 agent 会让运行中的研究任务停在 running、租约要等 `locked_until` 过期；旧代码不领取也不续租研究任务，这些任务就一直卡住，期间 `alias_merges` 对涉及这些 PN 的合并返回 409。等待超过 10 分钟仍不为 0，记录任务 ID 后再停 agent，并把它们列入前向修复的处理清单（不手工改状态）。
1. 停 agent，停新 bridge 并**保持停止**；暂停 NocoDB 编辑，或告知员工自动同步已暂停。
2. 用回退分支 compose 叠加网络 override 相邻更新 backend/worker/frontend，重建直接带上两个外部网络，没有 502 窗口。**不运行 migrate**，不改 `alembic_version`，agent 保持停止。由 `rollback-networks.sh up` 执行（网络名解析依赖见上文「外部网络名的解析」）。
   - **回退分支的 compose 是 ae658b2 基线，frontend 只接 `private`**，没有 `nocodb-frontend` 和 `ingress`。`deploy/rollback-networks.override.yml` 只给 frontend 补这两个外部网络，不含其他任何配置；该文件**只存在于 main，回退分支 dd9625f 里没有**，从当前上线 main 发布目录取。路径不手填、不猜，脚本按现行容器的 compose 标签精确推导当前上线发布目录（值来源：`com.docker.compose.project.working_dir` 标签，例如当前生产 85ae2a1 为 `/root/IT-shop/releases/next-85ae2a1/deploy`）并内置护栏：标签为空、backend 与 frontend 标签不一致、推导指向回退目录 `/root/IT-shop/releases/next-rb-*`、目录内没有 override 文件——任一情况以明确的中文报错非零退出且**不执行 `up`**。推导必须发生在 `up` **之前**（`up` 之后现行容器的该标签就变成回退目录 `/root/IT-shop/releases/next-rb-dd9625f/deploy`，再推导取到的是回退分支自己的目录），脚本内即按此顺序先推导、后叠加 `up`。`SHOP_RELEASE=rb-dd9625f` 只对脚本内的这一条 compose 命令生效，不导出进当前 shell（第 4 步的警告同样适用）；`up` 后回读 frontend 网络挂载，缺任一即非零退出。**执行目录**：下方命令在现行上线发布目录（含本 PR 的发布，即脚本按容器标签推导的当前上线目录）下执行，或直接用该目录的绝对路径——执行目录只决定从哪里取脚本，override 仍由脚本按容器标签推导，不受当前目录影响；过渡期现行 85ae2a1 目录里没有脚本，改用一次性过渡准备的 tools 目录绝对路径执行（见下方一次性过渡，届时会在推导检查处停止并转手工路径）：

     ```bash
     bash deploy/scripts/rollback-networks.sh up --env-file /root/IT-shop/private/next.env
     # 默认回退 compose 为 /root/IT-shop/releases/next-rb-dd9625f/deploy/prod.compose.yml、镜像标签 rb-dd9625f，
     # 可用 --rollback-compose／--rollback-release 覆盖；脚本回读打印 frontend 网络，
     # 必须同时含 private、it-shop-nocodb-frontend 和 it-spareparts-ingress
     curl -s -o /dev/null -w '%{http_code}\n' https://shop.ybwznt.com/healthz   # 200
     curl -s -o /dev/null -w '%{http_code}\n' https://shop.ybwznt.com/nc        # 302（匿名重定向到 /pn；nocodb-frontend 挂载以脚本回读为准）
     ```

     **一次性过渡**（只适用于现在到下一次发布上线之间的回退）：当前生产 85ae2a1 的发布目录里没有 override 文件，也没有 `deploy/scripts/`（#56 与本 PR 均合并于其后），主机上再无其他目录带这些脚本——过渡期的 `up` 与兜底都不能按上面的相对路径直接调用。先做一次性准备（建议现在就提前做；这一步**只放置文件：不创建、不删除容器或网络，不改任何运行状态**）：把**本 PR 合并后的 main 提交**的 `deploy/` 目录导出到主机固定位置，`TOOLS_SHA` 必设（`:?` 防止占位符被原样复制执行），过渡期的脚本调用都用该目录的绝对路径。在任一包含该提交的 git 检出里执行（主机上没有检出时，先在有检出的机器上 `git archive` 导出 tar 包、scp 到主机后解到同一路径）：

     ```bash
     TOOLS_SHA=<本 PR 合并后 main 的提交短SHA>   # 只用于放置脚本；不是 rb-* 回退制品，也不是发布标签
     : "${TOOLS_SHA:?须设置本 PR 合并后 main 的提交短 SHA}"
     # 下方两条命令内联同名 :? 守卫：交互式 shell 原样粘贴（占位符行是语法错误、赋值被丢弃）时，
     # :? 行报错后交互 shell 不会退出，内联守卫确保 mkdir／git archive 不以空值展开、不留空 tools- 目录。
     mkdir -p "/root/IT-shop/releases/tools-${TOOLS_SHA:?}"
     git archive "${TOOLS_SHA:?}" deploy | tar -x -C "/root/IT-shop/releases/tools-${TOOLS_SHA:?}"
     # 得到 /root/IT-shop/releases/tools-$TOOLS_SHA/deploy/scripts/*.sh 及同目录 prod.compose.yml
     ```

     在下一次发布上线前若需回退，可先按绝对路径跑脚本 `up` 做与正式路径完全相同的预检（`bash "/root/IT-shop/releases/tools-$TOOLS_SHA/deploy/scripts/rollback-networks.sh" up --env-file /root/IT-shop/private/next.env`），它会在推导检查处因 override 缺失直接停止（此时还没执行任何 `up`），退回只带回退 compose 手工重建（不叠加 override），并**立刻执行下述手工兜底**：

     ```bash
     SHOP_RELEASE=rb-dd9625f docker compose --env-file /root/IT-shop/private/next.env \
       -f /root/IT-shop/releases/next-rb-dd9625f/deploy/prod.compose.yml -p it-shop-next \
       up -d --no-deps backend worker frontend   # 过渡期一次性手工命令；SHOP_RELEASE 仅对本条命令生效，不导出进 shell
     ```

     兜底有一个短暂 502 窗口（重建 frontend 到幂等 connect 完成之间），须提前告知业务方；兜底后按同上两条 curl 回读。自下一次发布上线起，当前上线发布目录即含 override 与 `deploy/scripts/`，本步可按上述命令完整执行。

   - **兜底**（override 文件确实不可用时才手工补救）：幂等重接，先查再接。过渡期主机上没有 `deploy/scripts/`（85ae2a1 发布目录不含，本 PR 合并于其后），按下方**两法其一**执行；自下一次发布上线起，直接在当前上线发布目录下执行 `bash deploy/scripts/rollback-networks.sh reconnect --env-file /root/IT-shop/private/next.env` 即可。两法都逐个网络确认存在——不存在即硬失败停止兜底、不自行创建——再查看 frontend 当前挂载，缺失才 `docker network connect`，已接入的不重复连接，最后回读 frontend 网络列表；只增加挂载，不删除、不重建、不断开网络。之后按同上两条 curl 回读。不重接 ingress 公网即 502；不重接 nocodb-frontend 则 `/nc` 不可用。手工挂载在下次重建 frontend 时会再次丢失，前向修复版本（含本节 compose）上线后恢复由 compose 管理。

     **其一（优先）：脚本兜底**，按上方一次性过渡放置 tools 目录后以绝对路径调用（`TOOLS_SHA` 已在该 shell 中设置）。reconnect 默认用脚本旁 `../prod.compose.yml` 解析网络名——tools 目录里正是 main 的 `deploy/prod.compose.yml`，定义了两个外部网络，无须 `--compose`（方法与依赖见上文「外部网络名的解析」）：

     ```bash
     bash "/root/IT-shop/releases/tools-$TOOLS_SHA/deploy/scripts/rollback-networks.sh" reconnect \
       --env-file /root/IT-shop/private/next.env
     ```

     **其二：无脚本等价兜底**（免的是脚本本身，不是 tools 目录：网络名解析同样需要一份定义了这两个外部网络的 compose——过渡期主机上只有 tools 目录里 main 的 `prod.compose.yml` 能同时解析两者，缺目录时先按上方一次性过渡放置，或把载荷里的 `compose_file` 改指任一这样的 compose）。与 reconnect 同法，整段包在 `bash -c '...'` 里——失败只退出该子 shell，**不断开交互式 SSH 会话**。网络名同样由 `docker compose config --format json` 解析（优先 `python3`、其次 `jq`，与脚本一致），先逐个 `docker network inspect` 确认存在（缺任一即报错退出、不自行创建），再回读 frontend 挂载、缺失才 connect，最后再回读核对。`tools_sha` 占位符同样必设；`TOOLS_ROOT` 仅离线演练时用于覆盖路径，生产默认即下方路径：

     ```bash
     bash -c 'set -euo pipefail
     # 与 rollback-networks.sh reconnect 同法的无脚本等价兜底：先查后接、只增挂载、硬失败；
     # 失败只退出本子 shell，不断开交互式 SSH 会话。TOOLS_ROOT 仅供离线演练覆盖路径，生产默认即下方路径。
     tools_root="${TOOLS_ROOT:-/root/IT-shop/releases}"
     tools_sha=<本 PR 合并后 main 的提交短SHA>
     : "${tools_sha:?须填写本 PR 合并后 main 的提交短 SHA，不得原样复制执行}"
     compose_file="$tools_root/tools-$tools_sha/deploy/prod.compose.yml"
     [ -f "$compose_file" ] || { printf "错误：缺少 %s，先按上文一次性过渡放置 tools 目录\n" "$compose_file" >&2; exit 1; }
     extract() {
       if command -v python3 >/dev/null 2>&1; then
         python3 -c "import json,sys; print(json.load(sys.stdin)[\"networks\"][sys.argv[1]][\"name\"])" "$1"
       elif command -v jq >/dev/null 2>&1; then
         jq -r --arg key "$1" ".networks[\$key].name"
       else
         printf "错误：需要 python3 或 jq 其一解析 compose config 的 JSON\n" >&2; exit 1
       fi
     }
     ingress=$(docker compose --env-file /root/IT-shop/private/next.env -f "$compose_file" config --format json | extract ingress)
     nocodb=$(docker compose --env-file /root/IT-shop/private/next.env -f "$compose_file" config --format json | extract nocodb-frontend)
     printf "ingress=%s\nnocodb-frontend=%s\n" "$ingress" "$nocodb"
     for network in "$ingress" "$nocodb"; do
       docker network inspect "$network" >/dev/null 2>&1 || { printf "错误：缺少外部网络 %s，停止兜底\n" "$network" >&2; exit 1; }
     done
     attached=$(docker inspect it-shop-next-frontend --format "{{range \$k, \$v := .NetworkSettings.Networks}}{{\$k}} {{end}}") || { printf "错误：无法回读 it-shop-next-frontend 的网络挂载\n" >&2; exit 1; }
     printf "frontend 网络：%s\n" "$attached"
     for network in "$ingress" "$nocodb"; do
       case " $attached " in
         *" $network "*) printf "已接入 %s，不重复连接\n" "$network" ;;
         *) docker network connect "$network" it-shop-next-frontend; printf "已重接 %s\n" "$network" ;;
       esac
     done
     attached=$(docker inspect it-shop-next-frontend --format "{{range \$k, \$v := .NetworkSettings.Networks}}{{\$k}} {{end}}") || { printf "错误：无法回读 it-shop-next-frontend 的网络挂载\n" >&2; exit 1; }
     for network in "$ingress" "$nocodb"; do
       case " $attached " in
         *" $network "*) ;;
         *) printf "错误：frontend 缺少网络 %s，公网或 /nc 将不可用，停止并核查\n" "$network" >&2; exit 1 ;;
       esac
     done
     printf "网络回读通过；另按同上两条 curl 回读（/healthz 200、/nc 302）。\n"
     '
     ```
3. 回读 health/ready、任务列表与详情、建 PN/库存写入。
4. **监控 dirty 队列（旧代码从不消费 dirty，回退期间只增不减）**。开始回退时记录基线 `select count(*) from nocodb_projection_dirty` 与 `pg_total_relation_size('nocodb_projection_dirty')`，之后每 30 分钟记录一次：
   - 告警阈值：比基线多 20000 条，或表加索引超过 256 MiB，或数据盘可用低于 20%，任一满足即告警并升级给金臣；
   - 前向修复时限：24 小时内上线修复版本（新代码 + 新 bridge 重新 bootstrap 后开始消费）；超过 24 小时或已触发告警，由金臣决定继续等待还是按下文“改回旧 bridge”的授权流程处理。不得为压低数字而清表或停触发器。
   - 新 bridge 必须保持停止：它就是这次回退要撤下的 0021 版代码，继续运行等于让出问题的版本在核心库旧代码之下继续读写 NocoDB（含原生编辑回写核心库），两套代码同时写同一批行。停止不会丢事件：队列和死信原样保留，前向修复后重新 bootstrap 即从队列继续投影。
   - **警告**：next.env 和 nocodb.env 都设了 `SHOP_RELEASE`，shell 中导出的值优先于 `--env-file`。在已 `export SHOP_RELEASE=rb-dd9625f` 的 shell 里**绝不能运行 nocodb compose**（`deploy/nocodb/compose.yml` 的任何 up/run/restart），否则 bridge 会以 rb-dd9625f 镜像启动，即不认识增量队列的旧 bridge。处理 nocodb 时开新 shell，先 `unset SHOP_RELEASE` 并回读。
5. 不 TRUNCATE 队列，不禁用触发器，不删死信。

**仅在必须改回不认识增量的旧 bridge 时**（须业务授权）：
1. 先停止核心写入和原生编辑，备份核心库与投影库。
2. 在核心事务中对六张表分别只禁用 `nocodb_dirty`，不要用 `DISABLE TRIGGER ALL`：

   ```sql
   BEGIN;
   SET LOCAL lock_timeout = '3s';
   ALTER TABLE pn DISABLE TRIGGER nocodb_dirty;
   ALTER TABLE sku DISABLE TRIGGER nocodb_dirty;
   ALTER TABLE image DISABLE TRIGGER nocodb_dirty;
   ALTER TABLE import_row DISABLE TRIGGER nocodb_dirty;
   ALTER TABLE import_batch DISABLE TRIGGER nocodb_dirty;
   ALTER TABLE nocodb_row_state DISABLE TRIGGER nocodb_dirty;
   COMMIT;
   ```

3. 核对 `pg_trigger.tgenabled='D'`，保留待处理事件。
4. 恢复时：先停旧 bridge，再 `ENABLE TRIGGER nocodb_dirty`，然后重新 bootstrap 或 republish，对账后再启动新 bridge。

**容量限制**：
- 资料待办的 COUNT 要扫描所有符合条件的行，深页 OFFSET 也要先计算再丢弃前面的结果；C 索引主要服务 CSV keyset，不能消除这部分成本。
- CSV 每 200 PN 读取一次，整个下载在一个 REPEATABLE READ 事务里持续到结束；浏览器最长等 20 分钟，并占用 Blob 内存。
- 须观察连接数、长事务、积压和磁盘。

## 升级 0022 采购价授权（合并说明，未执行）

`0022_purchase_price_grant` 只做一件事：`users` 表新增 `can_view_purchase` 布尔列（`nullable=False`、`server_default='false'`），支撑"管理员逐人授予员工查看历史采购价"（写入 `audit_log`，授权判断集中在 `app/auth.py:can_view_purchase_prices`）。提升已授权员工为管理员时，服务端在同一事务把标志清回 false 并写一条 `user.purchase_revoke` 审计（`reason=promoted_to_admin`），降级后授权不会无声恢复；停用账号同样清标志并写 `reason=deactivated` 的撤销审计，重新启用不自动恢复。迁移有对称 downgrade（直接 `drop_column`），丢弃的只有授权标志，语义回到 0021 的"仅管理员可见采购价"，无 0020/0021 那类需要守卫的业务数据。迁移带 3s lock_timeout；ADD/DROP COLUMN 的 ACCESS EXCLUSIVE 锁在等待期间会阻塞其后所有 `users` 读取（登录鉴权每个请求都读该表），**先停 backend 与 worker 是强制步骤，不是建议**（见下文「降级 0022」）。失败时 alembic_version 不变，可重试。

### 发布步骤差异（相对 0021 步骤）

- 窗口前硬核对：`alembic_version` 恰为 `0021_nocodb_incremental`（不再是 0020）。
- **与 0021 步骤顺序不同：运行 migrate 前必须先停 backend、worker、agent**（0021 步骤里这三者到第 6 步才相邻更新，此时还在运行）。0022 的 ALTER users 在锁排队期间会阻塞登录鉴权等所有 `users` 读取（见下文「降级 0022」的锁影响说明），不停机即违反强制要求：

  ```bash
  docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next stop --timeout 60 backend worker agent
  docker inspect --format '{{.Name}} {{.State.Running}}' it-shop-next-backend it-shop-next-worker it-shop-next-agent   # 三个都必须为 false
  ```

  停旧 bridge、备份等其余窗口准备仍按 0021 步骤 1～3 执行。
- migrate 命令不变（`--profile migration run --rm migrate`）。
- 迁移后硬核对改为：

  ```bash
  Q "select version_num from alembic_version"   # 0022_purchase_price_grant
  Q "select count(*) from information_schema.columns where table_name='users' and column_name='can_view_purchase' and column_default='false' and is_nullable='NO'"   # 1
  ```

- 之后的步骤沿用 0021：核对通过后按其步骤 6 相邻更新 backend/worker/frontend（`up -d` 即重新启动刚才停下的三个服务），再 bootstrap、重启 bridge；0022 不触碰 NocoDB 投影、触发器或脏队列。

### 降级 0022（必须先降到 0021；授权丢失，回升后须重授）

降级 0022 只有一种正确顺序：**先显式降到 0021，核对后再按 0021 段落的步骤继续**：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next --profile migration run --rm migrate alembic downgrade 0021_nocodb_incremental
Q "select version_num from alembic_version"   # 0021_nocodb_incremental
```

不允许从 0022 直接 `downgrade 0020_manual_research`（或更低）：

- alembic 会**先执行 0022 的 `DROP COLUMN users.can_view_purchase`**：该 ALTER 要 `users` 的 ACCESS EXCLUSIVE 锁，遇到业务事务持有的外键 `FOR KEY SHARE` 时先等最多 3s lock_timeout，然后以 SQLSTATE 55P03 失败——这是错误的失败方式，占锁事务才是要排查的问题；
- 即使没有锁争用、DROP 成功，0021 降级自身的 NOWAIT 守卫（`LOCK TABLE … IN SHARE ROW EXCLUSIVE MODE NOWAIT`，以及 dirty/死信非空即拒绝的检查）也被**排到了 DROP COLUMN 之后**才执行（本仓库 alembic 在单个事务里顺序执行两步降级，守卫拒绝时整个事务连同 DROP 一起回滚，数据不会丢）。但守卫的本意是在删除任何结构**之前**先判定窗口安全，跳级等于先动结构再补检查，把安全性寄托在回滚上而不是守卫上；
- 正确路径下 0021 的守卫拒绝时整个降级回滚，`alembic_version` 停在 0022 或 0021，不会出现"0022 已降、0021 未降"的中间态被误读。

**降级即丢失全部采购价授权**：`downgrade 0022` 删除 `users.can_view_purchase`，所有员工的授权标志随之消失（语义回到"仅管理员可见"）。重新升级 0022 后**不会自动恢复**，须依据 `audit_log` 中的授予/撤销记录逐人重新授予。`audit_log.detail` 为 JSONB，原因写在 `reason` 键。下面只读 SQL 把每人最新一条采购价审计包进子查询，外层只留下「需重授清单」：最新动作为 `user.purchase_grant`、账号仍启用、且不是管理员。

```sql
SELECT username, role, active, latest_action, latest_at
  FROM (
    SELECT DISTINCT ON (u.username)
           u.username, u.role, u.active,
           l.action AS latest_action, l.created_at AS latest_at
      FROM users u
      LEFT JOIN audit_log l
             ON l.entity = 'user' AND l.entity_id = u.id
            AND l.action IN ('user.purchase_grant', 'user.purchase_revoke')
     ORDER BY u.username, l.created_at DESC
  ) latest
 WHERE latest_action = 'user.purchase_grant' AND active AND role <> 'admin';
```

（同一时刻多条审计的先后以查询返回为准；该查询只读，可在降级前先取一份。外层结果即需重授清单。grant 审计不写 reason，故清单不输出该列；如需查看撤销原因（deactivated/promoted_to_admin/admin_flag_cleanup），在内层 SELECT 加 `l.detail->>'reason' AS reason`，外层 SELECT 再选 `reason`，并去掉外层 WHERE（只保留 grant 时 reason 恒为 NULL）。）

降级再升级后，`audit_log` 中最后一条为 grant 的用户其 `users.can_view_purchase` 已为 false，审计与标志会长期不一致，直至按清单重新授予（重新授予会写新的 grant 审计）；未重授的用户审计仍显示「已授予」，审计追溯时以 `users` 标志为准。

**锁影响与停机要求（升级同样适用）**：ALTER 期间最长 3s 的锁等待不只是迁移自己等——排队的 ACCESS EXCLUSIVE 请求会让之后所有访问 `users` 的事务排在它后面，包括登录鉴权（`require_auth` 每请求读 `users`）在内的全部读取都会被阻塞。因此**先停 backend 与 worker（含 agent）是强制步骤，不是建议**；未停服务就跑迁移，等于主动把全部已登录请求卡最多 3s，且失败后还要排查是谁持锁。

### 回退制品 rb-dd9625f 在 0022 schema 上的兼容结论

结构兼容（旧代码可在 0022 schema 上运行）：

- dd9625f（= ae658b2 + 最小兼容补丁）的 ORM `User` 不含新列；它对 `users` 的 SELECT 按命名列读取，INSERT（建号）不指定该列，由 `server_default='false'` 兜底；0022 不改任何旧列、约束或索引。会话、登录、账号管理均不受影响。

但按本文件门禁的语义，**rb-dd9625f 只在 0021 schema 上做过兼容验证**（2026-10-15 副本演练）。0022 合入后发布前必须二选一，否则不得把 rb-dd9625f 继续作为回退制品：

1. 在已升到 0022 的生产副本上重跑 dd9625f 兼容演练（`/api/health`、`/api/ready`、任务列表与详情、建 PN/库存写入等，同 2026-10-15 清单），通过后在门禁 1 追加 0022 blob 钉扎并记录演练结果：

   ```bash
   git rev-parse <发布提交>:backend/alembic/versions/0022_purchase_price_grant.py   # 记录为新基准 blob
   ```

2. 或从新基线切 `rollback/<base>-compat-0022` 分支，产出新的 rb- 制品，镜像 ID、源码目录与门禁 2～4 全部换新。

**必须知晓的既有行为差异（与 0022 无关，由回退基线决定）**：rb-dd9625f 的代码早于采购价门禁（PR51），其 `/api/pn/{id}/price-ref` 对**所有登录员工返回含采购价在内的全部价格**，也不读 `can_view_purchase` 列。回退到 rb-dd9625f 期间，采购价对员工的过滤整体失效（列仍保留在库中，前向修复后授权自动恢复生效）。若回退期间也必须对员工隐藏采购价，须在上游数据源或网关层另行处理，并征得业务方确认。

## 升级 0023 目录导入（合并说明，未执行）

`0023_catalog_import`（D-36）：新增四张导入表 `catalog_part_link`／`catalog_import_conflict`／`catalog_import_state`／`catalog_import_run`（含 `unchanged_count`），并在 `pn` 上加表达式索引 `ix_pn_itsp_snapshot_part`（`(itsp_snapshot->>'part_id')`，WHERE `itsp_snapshot->>'status' = 'exact'`），供按主数据库 part_id 反查绑定。不改任何旧列；升级前旧代码只是多看见几张无人读的表。导入写出的 PN／SKU 是普通业务行，**降级不删除它们**，丢掉的只是映射、水位与冲突报告。PR #59 占用 0022 后本迁移顺延为 0023，保持单一 head（`0022_purchase_price_grant → 0023_catalog_import`）。

迁移带 `SET LOCAL lock_timeout='3s'`（升级与降级皆然）。建带指向 `pn` 外键的表以及在 `pn` 上建／删表达式索引，都要短暂锁 `pn`；锁争用超过 3s 则整次迁移回滚（SQLSTATE 55P03），不无限等待生产写事务。失败时 `alembic_version` 不变，可重试。

### 发布步骤差异（相对 0022／0021 步骤）

- 窗口前硬核对：`alembic_version` 恰为 `0022_purchase_price_grant`。
- **migrate 前必须先停 backend、worker、agent**（与 0022 相同，强制步骤）：对 `pn` 的建表／建索引锁在排队期间会阻塞商品列表、建号、库存写入等所有碰 `pn` 的请求。不停机即违反强制要求：

  ```bash
  docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next stop --timeout 60 backend worker agent
  docker inspect --format '{{.Name}} {{.State.Running}}' it-shop-next-backend it-shop-next-worker it-shop-next-agent   # 三个都必须为 false
  ```

  停旧 bridge、备份等其余窗口准备仍按 0021 步骤 1～3 执行。`CATALOG_IMPORT_ENABLED` 在 env 里须保持默认 `false`，直到下文「开启目录导入与首次全量」完成核对。
- migrate 命令不变（`--profile migration run --rm migrate`）。
- 迁移后硬核对：

  ```bash
  Q "select version_num from alembic_version"   # 0023_catalog_import
  Q "select count(*) from information_schema.tables where table_schema='public' and table_name in ('catalog_part_link','catalog_import_conflict','catalog_import_state','catalog_import_run')"   # 4
  Q "select count(*) from pg_indexes where schemaname='public' and indexname='ix_pn_itsp_snapshot_part'"   # 1
  ```

- 之后的步骤沿用 0021／0022：核对通过后相邻更新 backend／worker／frontend（`up -d` 即重新启动刚才停下的三个服务），再 bootstrap、重启 bridge。0023 不改 NocoDB 触发器语义；投影门槛在新代码里过滤纯目录壳，旧 dirty／投影行由事件路径清零。

### 降级 0023（只删四张导入表与表达式索引；不删业务 PN／SKU）

降级 0023 正确顺序：**先显式降到 0022，核对后再按需要继续 0022／0021 段落**：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next --profile migration run --rm migrate alembic downgrade 0022_purchase_price_grant
Q "select version_num from alembic_version"   # 0022_purchase_price_grant
Q "select count(*) from information_schema.tables where table_schema='public' and table_name in ('catalog_part_link','catalog_import_conflict','catalog_import_state','catalog_import_run')"   # 0
Q "select count(*) from pg_indexes where schemaname='public' and indexname='ix_pn_itsp_snapshot_part'"   # 0
```

降级实现：`SET LOCAL lock_timeout='3s'` → `LOCK TABLE pn IN SHARE ROW EXCLUSIVE MODE NOWAIT` → 删 `ix_pn_itsp_snapshot_part` → 依次 `DROP` 四张表（`catalog_import_run`／`state`／`conflict`／`part_link`）。**不动 `pn`／`sku`／库存流水／图片等业务行**；已导入的零库存商品仍留在商城，只是失去与主数据库 part_id 的映射与冲突报告。NOWAIT 拿不到 `pn` 锁时整次降级失败回滚，不卡死在 5s `statement_timeout` 上。

不允许从 0023 直接 `downgrade 0021_nocodb_incremental`（或更低）：会先跑 0023 的 DROP，再跑 0022 的 DROP COLUMN，把 0022 守卫排到结构变更之后；正确路径是先到 0022，再按「降级 0022」一节继续。

**锁影响与停机要求（升级同样适用）**：对 `pn` 的 SHARE ROW EXCLUSIVE／建删索引锁在排队期间会阻塞其后所有访问 `pn` 的事务。因此**先停 backend 与 worker（含 agent）是强制步骤**。

### 开启目录导入与首次全量验证（迁移之后、独立窗口）

默认 `CATALOG_IMPORT_ENABLED=false`。主数据库 `/list` 生产者（itsp #392）已上线且商城已部署含 0023 的代码后，再开导入：

1. 在 `/root/IT-shop/private/next.env`（及现场副本）确认／写入（勿把真实 token 写进仓库）：

   ```
   CATALOG_IMPORT_ENABLED=false          # 先保持关，干跑通过后再改 true
   CATALOG_IMPORT_PAGE_SIZE=200
   CATALOG_IMPORT_MAX_BYTES=8388608
   CATALOG_IMPORT_INTERVAL_SECONDS=300
   CATALOG_IMPORT_PAGES_PER_TICK=2
   CATALOG_IMPORT_FULL_RESCAN_HOURS=24
   ```

   上游地址与凭据复用既有 resale catalog 配置（与 `/snapshots` 同源）。改 env 后须重建／重启 worker（读环境变量的进程），backend 无导入循环也可一起 `up -d` 以保持一致。

2. **干跑**（容器内，只读上游、不写映射；输出只有计数，不打印 PN／凭据）：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec worker \
     python -m app.services.catalog_import --dry-run --max-pages 1
   ```

3. **限页实跑**（写入映射；仍保持 `CATALOG_IMPORT_ENABLED=false`，避免 worker tick 并行抢同一水位）：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec worker \
     python -m app.services.catalog_import --max-pages 10
   Q "select status, mode, pages, created_count, bound_count, updated_count, unchanged_count, tombstone_count, conflict_count, error from catalog_import_run order by started_at desc limit 3"
   Q "select count(*) from catalog_part_link where source_namespace='itsp'"
   ```

4. **首次全量**：在维护窗口执行无 `--max-pages` 限制的一次完整遍历（或把 `CATALOG_IMPORT_ENABLED=true` 后由 worker 按 `PAGES_PER_TICK` 多 tick 追平；全量未完成前不要开第二套手工进程）。预期量级约 2.8 万 PN：本地规模证据约 219–241 行/秒（≥200 为目标，属本地实测，不是 CI 闸）。核对：

   ```bash
   Q "select status, mode, pages, created_count, unchanged_count, conflict_count, error, started_at, finished_at from catalog_import_run order by started_at desc limit 1"   # status=completed, error IS NULL
   Q "select cursor is not null, last_full_pass_completed_at is not null from catalog_import_state where source_namespace='itsp'"   # t t
   Q "select kind, count(*) from catalog_import_conflict where status='open' group by 1 order by 1"   # 人工消化；V 码差异等只报告不自动绑定
   ```

5. 全量 `completed` 且水位非空后，将 `CATALOG_IMPORT_ENABLED=true` 写入 env 并重启 worker，进入增量＋24h 全量对账。关闭时改回 `false` 并重启 worker；已写入的映射与商品保留。


### 0035 增量同步与全量对账

升级前暂停当前定时目录 worker，并从生产备份演练 0035 升级及上一版本的读取兼容性。迁移将原有 `cursor` 原样复制给 `incremental_cursor`。若旧全量尚在进行，两个任务都从最后提交的游标接续，增量首次会追赶此前积压。全量对账继续用 `cursor`，并用 `full_generation` 识别已结束的旧批次。回退旧 worker 时保留新版表结构，可从原全量位置续跑。

新版 worker 每轮先跑增量，到期或尚未完成时再推进全量。`CATALOG_IMPORT_INCREMENTAL_PAGES_PER_TICK` 控制增量页数，`CATALOG_IMPORT_PAGES_PER_TICK` 控制全量页数，默认分别为 2。`CATALOG_IMPORT_LANE_SECONDS` 是每路每轮的时间预算，默认 10 秒。

定向排查时，给 `app.services.catalog_import` 加 `--mode incremental` 或 `--mode full`。`--mode auto` 沿用单路命令的自动选择。部署后查 `catalog_import_run` 的两类记录，并核对 `catalog_import_state` 的 `incremental_cursor`、`cursor` 与实际全量完成时点。单次限页任务结束只表示该轮结束。

## 旧数据迁移

[迁移工具说明](migrate_legacy/README.md)列出仅允许读取的旧表、文件根目录和幂等规则。优先在隔离机器恢复旧库备份，文件卷只读挂载；执行端一次性把照片传到 OSS，不让新应用服务器承接图片处理流量。

**整个迁移窗口保持新系统 `agent` 停止。** 0020 和人工闸门代码启用后，新 PN 和历史迁移只建商品／资料待办，不自动排研究。旧照片迁移及核对完成前也不开放人工找图，防止研究图与迁移图竞争主图或生成同 SHA 候选；首次启动命令因此只启动 backend、worker 和 frontend。已有系统先遵循上面的 0020 停止顺序。

若 `it-shop-next-agent` 此前已经启动，业务方在预检/迁移前只停止这个新系统AI进程，并等命令完成、确认进程已经退出：

```bash
# 仅操作it-shop-next，禁止套用到it-shop-prod或it-spareparts。
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next stop --timeout 180 agent
# 已创建过该容器时，结果必须为 false 0；未退出则不得开始迁移。
docker inspect --format '{{.State.Running}} {{.State.Pid}}' it-shop-next-agent
```

停止进程不会撤销此前已生成的 AI 图片；若曾运行，先按 dry-run 冲突报告核对已有图库／候选图，不自动删除或挪图。0020 将旧无人工来源的排队和过期运行任务保留为暂停，不会恢复自动研究；有效人工请求按当前门禁和租约处理，不手工删除任务或清空租约。

先 dry-run，核对报告与旧系统显示；旧系统冻结写入并再次备份后，针对同一不可变快照执行显式 `--apply`。工具仅迁移 PN、未删除的 PN 层图片、旧 PN 数量账余额。**旧数量账仅坏件**，不把旧单件档案、待确认候选、SN 条数或历史流水当期初重复增加。任何负余额、缺文件、哈希不符、归一冲突都阻止整批预检通过。

**全部旧 PN、照片和数量迁移成功，且报告与图库／期初核对通过后**，再由业务方显式启动含人工闸门的 AI 消费者并开放人工点击。任何中断、失败或重跑期间都保持 agent 停止，不能先启动它“继续补全”再回来重跑迁移：

```bash
# 只在迁移与核对全部成功后执行；仅启动新系统agent，不重建其他服务。
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next up -d --no-deps agent
```

## 验收、切换与回退

生产即时目录通知由 ITSP 向商城投递。切流控制器在候选 API 就绪后运行第一条命令，返回非零即停止切换。切流后立即运行第二条；返回非零时按该次发布的入口回退步骤处理。两步都通过才能登记发布成功。部署只调整专用接收路由时，`SHOP_CATALOG_RECEIVER` 填该路由指向的容器名。两个变量均为运行中的容器名或 ID。

```bash
python3 deploy/scripts/check_catalog_delivery.py candidate \
  --sender "$ITSP_SENDER" --receiver "$SHOP_CATALOG_RECEIVER"
# 执行已批准的切流步骤后
python3 deploy/scripts/check_catalog_delivery.py live \
  --sender "$ITSP_SENDER" --receiver "$SHOP_CATALOG_RECEIVER"
```

两步各自核对投递开关和配对凭据。切前在商城候选 API 上校验，切后从 ITSP 发送容器走配置的生产 HTTPS 入口。探针固定发送空 JSON，预期匿名请求返回 401，已认证请求返回 422。发布记录保存两次退出状态。生产环境文件须持久配置 `CATALOG_SYNC_ENABLED` 和 `CATALOG_SYNC_TOKEN_SHA256`，以免后续 Compose 重建恢复默认关闭状态。

- 业务方选定域名并对当次 Caddy 变更授权后，由现场 agent 制作精确入口变更；本目录不生成占位域名的 Caddy 配置、不改 Caddy。frontend 已由 `prod.compose.yml` 接入既有入口网络（见上文“前端外部网络”），不再依赖手工连接。
- 真实 Bucket 验证 CORS、V4签名、登录后拖到多个 PN、重复图去重、上传失败重试、直传登记失败后的恢复、手机首图识别/人工确认、连拍、整套下载；从应用服务器网络日志确认不发生图片下载/回传。用用户提供的 10–20 张去敏贴码照记录模型版本与识别结果。
- 核对迁移报告 PN、图片引用数、唯一图片数、每 PN 坏件期初及总数；确认新系统库存、描述、图片与旧账一致。旧系统冻结后再核对报告快照哈希。
- **切换前先获得业务方当次明确授权**。备份 Caddyfile，仅更改目标站点转发并 validate/reload，不重启既有 Caddy，不改其他站点。旧系统保留至少两周，数据库和卷不删除。
- 回退入口可以恢复旧转发，但新系统上线后的新增图库/库存不能凭入口回退自动带回旧库。先暂停新增写入、备份新库并核对差量，由业务方决定回退窗口；不盲目 downgrade 或恢复覆盖有新数据的库。

## 备份

`backup-next.sh` 用目录锁防止并发覆盖，同秒已有产物不覆写；只备份 `it-shop-next` 独立数据库，自检 dump 目录后保留 14 天。业务方将脚本纳入既有调度；不由本交付修改 cron、systemd 或其他系统配置。至少做一次隔离库恢复核验（使用另一个独立卷/库名，不能覆盖在线库）。OSS 原图另按业务备份策略保存；不能把生命周期或对象存储可靠性当成误删恢复方案。

```bash
bash deploy/backup-next.sh /root/IT-shop/private/next.env /root/IT-shop/backups/next
```

步骤6远程抓图、网页发现和清理链路需在相应功能合入、离线测试及真实账号验收后才宣称可用；不能把配置入口作为上线完成证据。

云环境仅做 Python、离线 PostgreSQL 和配置结构测试；没有 Docker，未声称容器构建、真实 OSS、TLS 或生产切换已通过。
