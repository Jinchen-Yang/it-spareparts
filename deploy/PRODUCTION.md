# 新系统生产交付与切换说明

本目录是交付文件，**云环境没有执行生产部署、旧数据迁移或切换**。新系统项目固定 `it-shop-next`，数据库、卷、容器独立。不要对 `it-shop-prod-*`、it-spareparts 或其他现有服务执行停止、重建、清理。`prod.compose.yml` 不连接既有入口网络，不改 Caddy，也没有自动部署脚本。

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

前端容器声明了唯一的外部网络 `nocodb-frontend`（默认名 `it-shop-nocodb-frontend`，变量 `NOCODB_FRONTEND_NETWORK` 与 NocoDB 栈保持一致），`/nc` 协作反代按容器名解析 NocoDB。该网络由 NocoDB 栈创建，需先按 [`nocodb/README.md`](nocodb/README.md) 起好 NocoDB 栈再启动 frontend；只重建 backend/worker/db 不受影响。重建前端容器由 Compose 自动保持网络挂载，不再依赖手工 `docker network connect`。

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
5. 确认 backend 与待启动的 `agent` 都是包含人工闸门的审核 SHA，才启动 `agent` 并恢复人工研究入口：

   ```bash
   docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next up -d --no-deps agent
   ```

   按 PN 点一次文字、一次找图，回读人工来源、能力、预算和任务；未点击的商品不应生成研究任务。不要重新启动旧镜像来“恢复队列”。

新代码的紧急停止可在商城数据库设置 `UPDATE catalog_queue_state SET research_paused=true WHERE id=1`；领取、阶段和出网检查都会复核：已领取（运行中）的请求被取消并释放租约，保留已有结果；尚未领取的排队请求不会被领取、保持 `queued`。已发出的外部调用无法撤回。解除停止设置为 `false` 后，已取消请求不会自动恢复，须由员工重新点击；仍在排队的请求会被正常领取执行，若不希望执行须在解除前另行处理。该数据库开关与 `AI_PAUSED`／`--pause-file` 的停领排空用途不同，不暂停上传、缩略图或只读目录刷新。回退时保持人工闸门，关闭新研究能力并使用兼容代码或前向修复；不回到自动研究旧版，不删除请求、预算或运行审计。


## 升级 0021 NocoDB 增量投影

以下是未来获准发布时的必做前置，本交付未执行。0021 在核心库加 dirty/死信表、完整度函数，以及 `pn`/`sku`/`image`/`import_row`/`import_batch`/`nocodb_row_state` 上的 `nocodb_dirty` 触发器，并一次性种子当前 PN 与已登记原行。须在维护窗口执行；旧 bridge 与新触发器不可并行。

**窗口前准备**：

- 先完成 0020（或确认 `alembic_version` 已是 `0020_manual_research`）。`SHOP_RELEASE` 设为含 0021 的审核提交，并回读镜像标签。
- 停桥接前备份（见“备份”），记录当前镜像标签作回退目标。

**停止旧 bridge**：

```bash
docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge stop --timeout 60 nocodb-bridge
docker ps --filter name=nocodb-bridge --format '{{.Names}} {{.Status}}'
# 输出应为空或 Exited
```

**迁移前硬核对**：`alembic_version` 恰为 `0020_manual_research`。本批迁移尚无内置 `lock_timeout`，见下方运行命令：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version"'
# 输出必须恰为一行：0020_manual_research
```

**运行 migrate**（仅本次迁移会话设 `lock_timeout`，通过 libpq 的 `PGOPTIONS`，不改数据库全局配置；等锁超时即失败退出，查清占锁会话后重试）：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next --profile migration run --rm -e PGOPTIONS='-c lock_timeout=5s' migrate
```

**迁移后硬核对**：版本为 `0021_nocodb_incremental`，且 dirty/死信表、触发器、完整度函数存在：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version"'
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from information_schema.tables where table_schema=current_schema() and table_name in ('"'"'nocodb_projection_dirty'"'"','"'"'nocodb_projection_dead_letter'"'"')" '
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select count(*) from pg_trigger where not tgisinternal and tgname='"'"'nocodb_dirty'"'"'"'
# 第二行输出必须为 2；第三行输出必须为 6
```

核对通过后相邻更新含 0021 的 backend／worker／frontend（`SHOP_RELEASE` 不变）。

**重新 bootstrap 并观察积压**：对已登记原档重新 `--bootstrap`（补缺、不覆盖草稿），再 `--grant-editor`，详见 [`nocodb/README.md`](nocodb/README.md)。启用常驻 bridge 后观察 dirty 积压与死信：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select kind, count(*) from nocodb_projection_dirty group by 1; select count(*) as dead from nocodb_projection_dead_letter"'
# 可选全量重发（保留原生草稿与死信审计）：
docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge run --rm --no-deps -T nocodb-bridge python -m app.nocodb_worker --republish --batch-size 250
docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge up -d nocodb-bridge
```

积压应持续下降；死信需人工分类，不得为排空而删审计。

**回退时的触发器处理**：

- 业务回退优先停 bridge、保留 0021 结构与队列，使用兼容代码或前向修复；不要破坏性降级。
- `downgrade` 要求 `nocodb_projection_dirty` 与 `nocodb_projection_dead_letter` 皆空，否则拒绝。若必须降级：先停 bridge，排空或显式处理队列与死信，再 `alembic downgrade 0020_manual_research`（会 DROP 六个 `nocodb_dirty` 触发器及函数/表）。
- 临时禁用触发器（仅排障，须业务授权）：`ALTER TABLE <表> DISABLE TRIGGER nocodb_dirty;` 完成后立即 `ENABLE`；禁用期间核心写不会入队，恢复后须 `--republish` 或按实体补投影。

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

- 业务方选定域名并对当次 Caddy 变更授权后，由现场 agent 制作精确入口变更；本目录不生成占位域名的 Caddy 配置，不自动连接旧网络。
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

## 0021 增量投影发布窗口（PR45，未执行）

0021 尚未上线，本 PR 在同一 revision 内修订失败次数列、3秒 `lock_timeout`、降级守护及 `(pn_norm COLLATE "C", id)` 索引，保持唯一 head，不新增分叉。3秒锁等待短于应用默认5秒statement_timeout，避免相同时限竞争。PostgreSQL反射不保留索引collation，因此ORM索引元数据仅登记列名；迁移显式建C索引，测试另查pg_indexes核对真实定义。下面是供现场经授权执行的步骤，不表示已部署。保留前文0020人工研究闸门和静态分层保护。

1. 先在资源受限独立副本完整验证。记录审核代码 SHA、当前 schema、已登记 `nocodb_sheet` 的准确 archive ID、核心/投影库连接和 bridge 服务账号。备份两个数据库并在隔离库核验可读性。当前应为现场确认的0019或0020；若0019，先完整遵守上面的0020排空/迁移守护。若已显示0021，**停止**：同 revision 旧版可能已执行，不能靠 `upgrade head` 静默跳过修订；先查清结构并制定前向迁移或恢复方案。
2. 暂停商城写入和原生协作编辑；只停止独立 `deploy/nocodb/compose.yml` 栈（默认项目 `it-shop-nocodb`）的旧 `nocodb-bridge` 服务并确认已退出，不停数据库，不触碰旧系统及其他保护服务。不得让旧 bridge 继续消费新队列结构。用审核镜像运行既有 `migrate`，确认唯一版本为 `0021_nocodb_incremental`、dirty表三项失败元数据、dead表failure_count、6个捕获触发器及 `ix_pn_norm_c_id` 存在。锁等待超3秒或迁移失败即停止，排查事务后重试，不提高超时硬闯。
   桥接使用独立 Compose 文件，现场先核实 `NOCODB_ENV_FILE`（仓库外私有文件）和 `NOCODB_COMPOSE_PROJECT`，按明确服务操作：

   ```sh
   docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge stop --timeout 60 nocodb-bridge
   docker compose --env-file "$NOCODB_ENV_FILE" -f deploy/nocodb/compose.yml --profile bridge ps -a nocodb-bridge
   ```

3. 使用新代码，**逐个已登记 archive ID** 执行 `python -m app.nocodb_worker --bootstrap <archive-id>`。此步补齐原生关联索引/既有映射，不自动发布所有档案，不重建或覆盖员工草稿；缺少准确ID时停止该档案的发布。核对 cNN 原格、draft_version、已接受快照与最后成功归属。
4. 只启动新的 `nocodb-bridge`，恢复已验证入口。通过 `python -m app.nocodb_worker --status` 回读 pending_count / oldest_pending_seconds / dead_letter_count，并核对实际进程、配置的投影库和服务账号。观察至少5分钟：积压应持续下降，原格/未提交草稿保留，库存/原行关联一致，无重复入库。与无关服务分别记录状态，构建、合并不等于发布。
5. worker 每60秒读取状态：积压≥1000或最老事件≥300秒告警；任意死信告警。日志仅安全分类和事件身份，不含原格、SQL正文、DSN。监控应采集这些告警和 bridge 存活；本代码提供日志与只读状态，不自动安装外部通知。事件级可恢复失败累计3次进死信，连接/事务/权限/结构整体故障保留队列。压缩独立提交，不能因投影连不上而回滚压缩。

队列保留：未成功投影事件不按年龄删除，压缩仅删除已有较新代表的重复事件；压缩后事件仍可能反复重试，以最新核心状态重建。死信审计默认无限保留，纳入每日核心库备份；每周核查并定位安全类别，修复后显式 `--republish --batch-size 250` 再观察消费。重发不删死信，历史告警需人工确认处理，不能清表使告警变绿。归档/清理死信另行审批，先导出不可变审计与备份并确认修复，不自动按天清空。投影库现有快照继续保留。

紧急回退优先停新 bridge、保留0021和队列，用兼容0020人工闸门的代码或前向修复。若确需退回不认识增量的 bridge，先停止核心写入/原生编辑，备份核心与投影库，再在核心事务中对六表分别禁用 **`nocodb_dirty`**（不是 `DISABLE TRIGGER ALL`）：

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

核对 `pg_trigger.tgenabled='D'`，保留待处理事件，不删审计。禁用期间不会捕获变化，恢复时停旧 bridge，执行对应 `ENABLE TRIGGER nocodb_dirty`、显式重新 bootstrap／republish 并对账后再启动新 bridge。不要在禁用捕获时声称增量已完整同步。

schema downgrade 到0020另要求停止所有核心写入/原生编辑和 bridge，并且 **dirty及dead均为空**。降级先以NOWAIT锁捕获表再检查空队列，其他锁等待上限3秒，非空明确拒绝；不得删除队列绕过守护。已有死信时优先兼容回退或前向修复。恢复旧备份只能到独立库验明差量后处理，不覆盖已经产生后续业务的在线库。

容量限制：资料待办的 COUNT 要扫描符合条件的数据，深页 OFFSET 仍需计算/丢弃前面结果；新增 C 索引主要服务 CSV keyset，不消除此成本。待办单请求 RR不固定多次翻页。CSV每200 PN读取、单次独立 REPEATABLE READ 持续到下载结束；浏览器最长等20分钟且收妥后仍使用Blob内存，慢下载会占数据库连接并延迟MVCC旧版本回收。观察连接数、长事务、积压和磁盘；取消/失败后重下，不能承诺20分钟内任意规模都能完成。
