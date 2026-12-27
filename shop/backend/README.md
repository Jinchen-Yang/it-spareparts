# 后端开发

已实现账号密码登录、商品图库、数量账、固定 Excel 导入、完整工作簿留档、实收 PN 归属、商品资料来源、实时搜索与 LangGraph 补全。
同一实收 PN 原子创建好件、坏件两个 SKU，图库按 PN 共用；下单 PN 只作辅助检索和方向追溯，不自动合并商品。
本轮代码及本地生产快照演练已验证，**生产本轮迁移和 AI 启动尚未执行**。部署前读 [运行手册](../docs/handoff/08-实收PN与商品资料上线.md)。

```bash
cd backend
uv sync --extra dev --frozen
export DATABASE_URL=postgresql+psycopg://shop:shop@localhost:5432/shop_test
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 28081
```

所有配置来自环境变量，完整列表见 `deploy/.env.example`。不会自动加载 `.env`。
数据库连接串、OSS 和模型凭据均以秘密字段保存，配置错误和健康检查不会返回密码。

- `GET http://127.0.0.1:28081/api/health` 只检查进程，不连接数据库。
- `GET http://127.0.0.1:28081/api/ready` 执行 `SELECT 1`；数据库不可用时返回 HTTP 503。
- 开发环境接口文档位于 `http://127.0.0.1:28081/api/docs`，生产环境关闭。
- `python -m app.worker` 消费 PostgreSQL 缩略图任务，使用租约和 `SKIP LOCKED` 支持多 worker。
- 迁移必须通过 `alembic upgrade head` 显式执行，服务启动不改数据库。

## 首个管理员与登录

系统没有默认账号。迁移完成后，在后端环境运行：

```bash
uv run python -m app.cli create-admin --username admin --display-name 管理员
```

命令交互式输入两次密码，不接受密码命令行参数，不将密码写入日志。
已有有效管理员时拒绝重复初始化，后续在网页账号管理中新增员工账号。
登录名去除首尾空白、忽略大小写，允许中文，长度为 3 至 64 个字符；密码长度为 8 至 128 个字符。

密码使用 Argon2id。会话令牌存入 `it_shop_next_session` Cookie，数据库只保存其 SHA256；
Cookie 为 HttpOnly、SameSite=Lax，生产环境额外启用 Secure，必须通过 HTTPS 访问。
`SESSION_TTL_SECONDS` 默认 28800（8 小时），允许 300 至 2592000 秒。
登录及 `/api/auth/me` 返回当前账号和 `csrf_token`，登录后所有写操作必须携带 `X-CSRF-Token`。
退出、重置密码、停用或管理员降级会撤销相应会话；最后一个有效管理员不能被停用或降级。
接口不会返回密码哈希、会话哈希或验证错误中的输入原文。
每个后端进程最多同时执行 2 次登录密码校验，超出时返回 429 和 `Retry-After: 1`。
若配置多个进程，总并发校验上限为进程数的 2 倍。

## 商品接口

所有商品接口要求登录。`/api/pn` 支持查询、分页以及品类、缺图、补全状态筛选，默认只看有库存（任一好坏件在手合计大于 0），`stock=all` 时包含有效零库存商品；建议、精确查找、详情与归档联想不受该过滤影响；`catalog_active=false` 的历史下单辅助编号隐藏。
`GET /api/pn/suggest?q=...&limit=8` 提供下拉建议，`/api/pn?q=...` 使用同一检索规则。输入端约 200 ms 防抖并取消过期请求，兼容中文输入法。
检索覆盖实收 PN、辅助下单 PN、描述、品牌、制造商、品类及参数，支持跨字段多词和 `*`、`?` 通配；`%`、`_`、反斜线按字面处理。排序为精确实收、精确下单、PN 前缀／包含、描述参数命中，结果附 `matched_ordered_pns`。PostgreSQL 本地索引与 `pg_trgm` 承担包含检索，不依赖外部搜索服务。
`/api/pn/lookup?raw=` 按归一后的 PN 整值匹配；若编号仅为历史下单辅助编号，返回 409 和实收候选，要求员工选择，避免展示误导性的空库存。
归一规则为统一 Unicode 连字符、NBSP 与空白、转大写；保留内部空格，不拆固件后缀。
新建 PN 默认 `source=self`、`fill_status=pending`、`has_image=false`，两个 SKU 库存均为 0。
人工修改参数或描述后标为 `confirmed`，库存、来源和创建人不能通过商品接口修改。
接口契约统一由前端登记并生成到 `docs/api-contract.md`。

- `GET /api/pn/{id}/sources`：有效字段来源、Excel 原描述及定位、上游商品快照与冲突候选；不含工作簿的人员、合同、来源附记和 SN。
- `GET /api/pn/{id}/receipts`：按下单 PN → 实收 PN、好坏件和批次统计有效入库数量；盘点调整单列。实收缺失仍返回原空值，不伪造自环方向。
- 商品字段优先级为人工 → 上游 → Excel → AI，参数逐键处理。人工清空同样受保护，仅实际修改键登记修订；上游空值可由 Excel 填充，冲突保留候选。
- Excel 解析使用品类规则、品牌／制造商字典和参数单位，不对 `DDR4-2666P-R` 等型号机械按短横线切碎。完整原文始终保留。


`POST /api/uploads/match` 接收 1–200 个图片文件名，只去末尾的 JPG/JPEG/PNG/WebP 扩展名，
再按同一归一规则精确匹配；不拆编号或固件后缀，不接受目录路径，不自动新建 PN。
响应保留原顺序及同名重复项，仅查询 PN 的最小商品字段，不加载图集或访问 OSS。

## 图片上传与图库

先调用 `/api/uploads/sign` 取得 10 分钟有效的临时目录直传凭证，浏览器直传完成后，
再以 `upload_id` 调用 `/api/images`。凭证绑定账号、大小和 MIME，只允许 JPEG、PNG、WebP，
每张不超过 20 MiB、4000 万像素；动画和多帧图片会被拒绝。
签名使用 OSS V4，指定目标时绑定 `pn_id`。**完整解码和 SHA256 计算在同 OSS 地域的独立云端运行端完成**，
应用服务器只交换小体积 JSON 指令和元数据，不读取或回传图片。正式名为 `PN_序号.扩展名`，
序号由数据库在 PN 下原子分配，与排序分离；原文件名留作审计。不信任客户端自报哈希或任意对象 key。
先落库处理意图，再由云端固定源 ETag 复制到正式位置，确认成功后发布图库。中途失败沿原意图重试，
独立 worker 也会恢复尚未完成的登记；不会因重试重分配编号。远程操作不持数据库行锁或连接。

同一 PN 内按 SHA256 去重。原图不修改；worker 委派云端生成长边不超过 600px 的 WebP 缩略图，
图片访问链接每次签发，有效期 1 小时。任务失败最多尝试 3 次，进程中断后租约到期可重领，
旧租约不能覆盖新 worker 的结果。删除只修改数据库状态，不删除原图；worker 不会恢复已删除图。

图库排序从 0 开始，写操作持有 PN 行锁并校验 `gallery_revision`。
PATCH 图片需要 `expected_revision`，DELETE 需要 `If-Match: "版本号"`，过期版本返回 409。
PN 通用主图选图库中第一张非瑕疵图；瑕疵图只在前端坏件视图显示。
只有瑕疵图时 `has_image=true`、`main_image=null`；候选图不计入 `has_image`。
重传图库已有图片不改变元数据、排序和版本；使用新凭证重传已删除图片会恢复原行并追加，
保留原有来源和瑕疵标记。旧凭证不能恢复删除的图片，避免请求重试撤销人工删除。

没有 OSS 或云端处理配置时服务仍可启动，但相应图片操作返回 503；不会使用本地存储或本机处理作为生产替代。
离线测试显式注入 `MemoryStorage` 和 `FakeCloudImages`。独立云运行端见 `deploy/cloud-images/`，
真实 Bucket 权限、CORS、HTTPS 与生命周期配置见 `deploy/README.md`；本地接续阶段已完成真实 OSS/FC 合成图片链路测试，业务贴码准确率另行验收。

## 手机拍照识别

先上传贴码照，再以 `upload_id` 调用 `POST /api/recognize`。接口要求登录与 CSRF，
只读取本人的有效临时票据，校验真实大小、MIME 和可解码图片；识别不会消费票据、创建 PN 或写入图库。
候选按同一 PN 归一规则去重，同值保留最高置信度，已有 PN 排在新 PN 之前。
所有候选都必须由员工确认，置信度大于 0.7 也不会自动认领；空候选或识别失败可手动输入 PN。
确认已有 PN 或明确新建后，使用同一票据以 `source=phone` 登记标签图，再继续拍摄各面。
前端保留标签文件直至登记成功；票据 10 分钟过期后需明确重新上传，不自动延长。

视觉适配器通过 `VISION_MODEL_PROVIDER/NAME/API_KEY/BASE_URL` 四项环境变量配置，
支持 `glm`、`deepseek`、`qwen` 的视觉模型请求；文本与搜索模型未配置不影响拍照识别。
缺配置返回 503，不会静默使用假模型。云运行端生成最长 2560px、至多 4 MiB JPEG 识别副本并写入 OSS，
应用端签发短时 URL 交给模型拉取，不在本机生成 Base64。识别不用 600px 缩略图，也不覆盖原图。
`VISION_MODEL_TIMEOUT_SECONDS` 默认 45 秒，允许 1–45 秒。
HTTP 响应体最多 256 KiB，模型 JSON 经过严格校验，上游原文、图片、密钥和推理内容不进入错误响应。

每个进程最多同时处理 2 个识别请求，覆盖原图读取、解码和模型等待；适配器另限制最多 2 个模型调用。
超过上限返回 429 和 `Retry-After: 1`，超时返回 504，无效模型结果返回 502，上游暂不可用返回 503。
远程存储和模型调用期间不持数据库连接或行锁；返回候选前重新检查票据，期间过期或已被登记会返回 410 或 409。
测试显式注入视觉 stub 或 HTTP MockTransport，不需要模型密钥和外网；本次未调用真实模型。

## 离线验证

依赖安装完成后，测试无需 OSS、模型密钥或外网。pytest 默认禁用外部网络，仅允许本机地址。

```bash
uv run --offline pytest
uv run --offline ruff check .
```

本机 PostgreSQL 15 启动后，以显式测试连接串运行完整验证：

```bash
TEST_DATABASE_URL=postgresql+psycopg://shop:shop@localhost:5432/shop_test uv run --offline pytest
```

没有 `TEST_DATABASE_URL` 时 PostgreSQL 集成测试跳过；CI 必须设置它。
集成测试在随机新建的 schema 中验证迁移、认证、会话撤销、权限和 PN 操作，
包含并发创建 PN、并发停用/降级管理员；结束后仅删除这个测试 schema。
不要把生产数据库连接串用于测试。

默认测试不连接 it-spareparts 或线上旧库。真实主数据只通过专用只读查询接入；生产发布和数据变更按运行手册记录备份、差异、回读和回退点。

## 手机图片打包

`GET /api/pn/{id}/bundle?grade=good|bad` 获取数量、大小和水印可用状态；`POST` 同地址携带 `grade`、`expected_revision`、`watermark` 与可选 `image_ids`，返回 202 任务；`GET /api/bundles/{id}` 仅允许创建人读取状态与下载链接。好件排除瑕疵图，快照保存当前顺序和 PN 文件名；重复创建相同快照会复用已有任务。

每次最多 1000 张 / 1 GiB，超限需选子集；每包最多 100 张 / 128 MiB。同一账号最多 2 个活跃任务，全局 100 个。应用 worker 只编排元数据和每 30 秒续租，云端逐图核对真实 SHA256 与大小，生成 ZIP 后直接上传 OSS。所有分包完成且租约有效才发布链接。固定目标名与指纹允许失败重试，整任务 `BUNDLE_JOB_TIMEOUT_SECONDS` 默认 900 秒，从首次执行起跨重试保留。

`WATERMARK_TEXT` 留空时禁用水印；字体只在云端检查，缺字不输出方框。单包云处理默认 300 秒，独立于普通图片 60 秒超时。签名下载链接最多 15 分钟，导出记录/对象按一天到期；链接过期可重新读取，文件过期需重新生成。应用服务器不读取图片或 ZIP 字节。云配置见 `deploy/cloud-images/README.md`。

## 智能补全与抓图

`python -m app.agents.worker` 独立消费 research 任务，与图片/打包 worker 分开。`POST /api/pn/{id}/refill` 需要显式人工请求正文，同 `request_id`／同正文返回原任务，不按新建或时间窗口隐式触发；旧无来源任务暂停保留历史；`GET /api/pn/{id}/runs` 和 `/api/agent-runs/{id}` 返回来源、逐节点输入输出、实际写入/保留字段、token 用量和图片处理结果。最多尝试 3 次，180 秒租约、每 30 秒续约，整次运行预算 600 秒；失租禁止发布。

文字模型和内置联网搜索分别配置；GLM、Qwen 纯文本 Generation 与 DeepSeek 原生 Anthropic 搜索均已适配结构化来源；DeepSeek 搜索使用 `/anthropic/v1/messages`，不使用 Responses 工具路径。每字段严格数值置信度大于阈值才可能应用，只有闲鱼引用时该字段减 0.1。模型返回布尔/字符串评分一律拒绝。迁移前人工值与运行中人工变更均受保护；提交前重查上游和字段来源，冲突字段不擅自裁决。模型上下文只包括实收 PN、辅助 PN、商品资料及缺项，不发送原始工作簿、SN、人员或合同数据。AI 不修改库存。

云端从真实来源网页提取图片地址，模型不能凭空指定抓图地址。抓图、完整解码、压缩和受控水印修补在独立云端完成；应用只接元数据，视觉模型读取短时 OSS URL 复核 PN、清晰度和水印。仅小面积边缘叠加水印可尝试修补，产品铭牌和不确定区域不处理；先保留原图，派生图与原图复核合格后才可自动进图库，其余留候选。文字可独立保存，抓图失败记录后按有限次数重试。真实模型效果与来源可访问性需配置及样例后验收。
## 数量账、实收 PN 与工作簿留档

固定模板为项目《回收台账.xlsx》的「备件明细」，适配器版本 `project-ledger-v3`。`PN` 列为下单 PN，`实物PN` 列为实收 PN；归档和库存使用非空实收 PN，否则回退下单 PN并保留缺失标记。A→B、C→B 归 B，B→A 归 A，不据此建立别名或传递合并。一行一件，空或重复 SN 不减少实物数量。

- `GET /api/imports/config` 返回当前模板与大小限制；预览接收原始文件字节（`application/octet-stream`），上限 10 MiB、5000 条非空实物明细。下单和实收均缺失，或缺好坏件时跳过，并保留报告。维保订单模板仍不支持。
- `POST /api/imports/preview?filename=...` 先校验文件结构并私有留档，再解析业务。`workbook_archive` 保存原文件字节、SHA256、工作表概要及错误；`workbook_archive_row` 保存全部工作表的有值单元格，包括坐标、原始表头、值、类型、数字格式、公式与可用缓存值。无表头列、跳过行、检测处理字段都保留。公式与外部链接不执行；损坏文件拒绝，合法但业务校验失败的文件保留档案。真实文件不进入 Git。
- 只有「备件明细」有效行生成 `ImportRow` 并贡献库存；「台账」及其他原始字段不重复计数。`ImportRow` 保存 `ordered_pn`、`received_pn`、`pn_norm`、工作表和原行号，`sku_id` 是当前库存归属。预览汇总补充描述、全部下单 PN、实收缺失数量与冲突描述。
- `GET /api/import-archives`、`GET /api/import-archives/{id}/raw-rows`、`GET /api/imports/{id}/raw-rows` 仅限管理员。原始行接口支持 `sheet_name`、`page`、`page_size`，返回 `cells`；原始业务资料不进入普通商品搜索或 AI 上下文。
- 同 SHA256 的已预览／已入库文件返回原批次提示，撤销后也不能作为新文件重复入账。`POST /api/imports/{id}/confirm` 幂等，确认时才建商品、两个 SKU 并逐行入账；同事务刷新本地商品资料，新建或恢复有效的 PN 入 AI 队列。
- `POST /api/imports/{id}/revert` 必须写原因，按明细当前 `sku_id` 整批扣减；任一余额不足就整批拒绝。历史重归属不修改原 `in`，使用成对 `reassign_out/in`，撤销只扣一次；批次保留 `original_summary`、新 `summary` 和 `receipt_backfilled_at`。
- `POST /api/sku/{id}/adjust` 接收 `quantity`、`expected_revision`、`reason`。所有登录员工可盘点，版本冲突返回 409；`/api/sku/{id}/ledger` 返回流水、余额、原因、操作人和时间，不含 SN。
- `/api/exports/stock.csv`、`products.csv`、`pending-pn.csv` 导出有效商品，带 BOM 并防公式注入；单次超过 10000 个 PN 明确拒绝。商品导出含临时主图链接，不含 SN。

历史修正 CLI 默认只读核对；仅 `--apply` 修改并提交。它逐项核对原件指纹、旧行字段和原入库流水，在同一事务内锁定批次、明细及库存并检查好坏件数量各自守恒。详情见运行手册，不用重新导入原文件代替迁移。

```bash
python -m app.services.receipt_backfill --batch-id <批次UUID> --file <私有原件路径> --actor-id <管理员UUID>
python -m app.services.receipt_backfill --batch-id <批次UUID> --file <私有原件路径> --actor-id <管理员UUID> --apply
```

`app.services.inventory.apply_opening` 仍仅用于经确认的旧库期初迁移，相同 `external_reference` 幂等。它不替代本轮重归属，不能将旧期初再次叠加到已导入回收台账。

## 上游只读同步与 AI 试运行控制

`ITSP_CATALOG_URL` 是专用接口根地址（`/api/integrations/resale/parts`），`ITSP_CATALOG_TOKEN` 只放私有环境。请求仅限两个只读 POST 查询 `/resolve` 和 `/snapshots`，每批最多 100 PN；只接受完整 PN 精确匹配，别名、模糊或歧义结果保留为待确认。本系统不持有上游数据库写连接。

`ITSP_CATALOG_REFRESH_HOURS=24` 控制快照过期时间。正常运行的 AI worker 每分钟检查待刷新记录，任务开始前也检查该 PN；上游故障保留上次成功快照并记录状态，一小时后可重试。页面只读本地资料，不等待上游。AI 暂停或未启动时，可独立执行同步 CLI；以下命令不会调用模型：

```bash
python -m app.services.catalog_sync --all
python -m app.services.catalog_sync --all --force
```

### 目录导入（D-36，resale v1 `/list`）

同一根地址与凭据下，`app.services.catalog_import` 按服务鉴权 POST `/list` 消费主数据库整目录（契约见 [`docs/integrations/resale-catalog-v1-list.md`](../docs/integrations/resale-catalog-v1-list.md)）：keyset 水位分页、每页建议锁内幂等应用、24 小时到期全量对账。active 行保证商城存在好坏两条零库存 SKU（不写数量流水、不排研究任务）；merged 墓碑只镜像映射；纯目录壳商品可逆停用，有人工历史的转冲突开放报表。导入只写快照的 `list_seen_at`，不覆盖 `checked_at`／`attempted_at`——它们归 `/snapshots` 刷新所有；因此新建 PN 的销售聚合由 `/snapshots` 按每轮 100 条逐步补齐（3 万新建约 300 轮，属预期行为）。

重扫与重复应用跳过未变化行：映射存在、`upstream_updated_at` 与本行 `updatedAt` 相同、`pn_std`／`status`／`merged_into_part_id` 未变、绑定 PN 未被人工合并、且该 part 无未清结冲突时，整页只批量 UPDATE `link.last_seen_at`，计数进 `catalog_import_run.unchanged_count`；不重写 `itsp_snapshot`、不 `refresh_catalog`，因此不产生 NocoDB dirty、不推进 `catalog_revision`。带未清结冲突的行不跳过：照常逐行应用，冲突时间持续刷新，条件恢复（如人工重新上架）后在页尾自动清结。按号码或快照命中的既有商品若已人工停用（`catalog_active=false` 且非导入自建纯目录壳），保持停用并照常绑定映射，写 `inactive_existing` 冲突交人工；只有被墓碑下架过的纯目录壳在撤销合并时恢复 active。

NocoDB 投影只包含“有库存（好+坏>0）或数量流水、入库台账、图片（任意状态）、历史下单编号、人工资料任一命中”的 PN：纯目录零库存壳不投影，之后一旦入库或被编辑自然进入投影；升级前旧代码投影过、之后不再合格的遗留行随下一次事件清零停用，不留永久过期的 synced 行。导入建号触发的 `('pn', 壳)` dirty 事件在所在页事务内删除，不再积压投影队列（30k 规模：改动前约 9 万条积压、按每轮 1000 条约 90 轮消费，改动后剩余 0）。整页同形（纯建号／未变化／纯映射墓碑）走页级批量快路径（Core executemany，PN+SKU+link），任何异形条件整页回退逐行应用，两路产物逐字段等价（`test_bulk_page_and_per_row_fallback_produce_identical_products` 钉住，并有探针断言首轮确实走批量、回退轮不再走）。30,113 行首次全量实测 125–137s（219–241 行/秒，PM 基线 51 行/秒）；无变化全量重扫前两页 611–632 行/秒。

`CATALOG_IMPORT_ENABLED` 默认关闭，上游 `/list` 生产者发布前不要开启；页大小、响应字节上限、tick 间隔、每 tick 页数与全量对账周期分别由 `CATALOG_IMPORT_PAGE_SIZE`／`CATALOG_IMPORT_MAX_BYTES`／`CATALOG_IMPORT_INTERVAL_SECONDS`／`CATALOG_IMPORT_PAGES_PER_TICK`／`CATALOG_IMPORT_FULL_RESCAN_HOURS` 控制。CLI 支持 `--once`、`--max-pages`、`--dry-run` 与 `--report`（输出 open 冲突按类别计数），输出只含计数，不打印 PN 或凭据：

```bash
python -m app.services.catalog_import --dry-run --max-pages 1
python -m app.services.catalog_import --max-pages 10
```

参考价仍使用独立的 HTTPS GET `PRICE_REFERENCE_URL`、`PRICE_REFERENCE_TOKEN` 适配器，标记 `reference_only=true`，不写商品定价。地址为主数据库受信域下的 `/api/integrations/resale/parts/price-reference`，配置里不带 `?pn=`，由适配器按完整实收 PN 追加查询参数；沿用 5 秒整请求上限、256 KiB 响应上限、禁止重定向和压缩的既有传输约束。按金臣 2026-10-15 18:16Z 裁定 (c) 与 2026-10-16 授权机制，历史采购价属于成本，仅管理员和明确获授权员工可见；授权载体是 `users.can_view_purchase`（迁移 `0022_purchase_price_grant`），管理员恒可见。`GET /api/pn/{id}/price-ref` 继续允许所有登录员工读取售价，对无权用户整条过滤 `kind=purchase`，包括金额、币种、时间和来源。

按金臣 2026-10-19 09:33Z 裁定，上游可在逐笔价格之外返回销售均价：统计窗口默认近 30 天（`RESALE_PRICE_REFERENCE_WINDOW_DAYS`，1–366），以 `business_today()`（Asia/Shanghai）为结束日，起始日含在窗口内；按订单日期做指数时间衰减，半衰期默认 7 天（`RESALE_PRICE_REFERENCE_HALF_LIFE_DAYS`，>0 且不超过 3650），每行权重为 `qty × 0.5^(age_days/half_life)`（数量加权）或 `0.5^(age_days/half_life)`（逐行等权）。返回同时包含含税与不含税两个加权均价，以及 `sample_count`、`order_count`、`window`、`latest_sale_date`、`oldest_sale_date`、`nominal_sample_count`；顶层 `calculation` 记录 `method`（`time_decay_qty_weighted`／`time_decay_line_weighted`）、`decay=exponential_half_life`、`window_days`、`half_life_days`、日期口径、订单状态、过滤条件、税口径、币种和汇总计数。`nominal_sample_count` = 该税基上的金额按名义 13% 推算得到的样本行数（含税行即推算含税、未税行即推算未税），不代表实际票面税率；上游不提供可信值时为 0。老上游响应没有这些字段时仍按逐笔价格正常解析和展示，不推断税基、样本或口径。商城自身只配置 `PRICE_REFERENCE_URL` 与 `PRICE_REFERENCE_TOKEN`，不读取也不覆盖窗口/半衰期环境变量；实际执行的窗口、衰减方式和筛选条件一律以响应 `calculation` 为准。

上游解析 DTO 继续严格禁止额外字段；新增的逐笔字段与顶层 `calculation` 都是可选的，仅在 `calculation` 出现时校验两税基、样本/订单计数、窗口和日期的一致性，避免把旧响应误判为非法。商城使用独立响应 DTO，必填 `purchase_restricted`。`true` 表示当前用户无权查看采购价，与上游是否存在采购记录无关；`false` 表示允许查看，空记录才代表暂无数据。该字段不加入上游契约。前端从响应字段派生「近 N 天 · 半衰期 M 天 · 时间衰减…」等标签，不硬编码窗口或半衰期；合法空样本仍展示口径并显示「售价：暂无数据」，数据源未配置或故障则返回 503，两者不混淆。本轮为本地候选，未部署，不含迁移；商品主数据同步不意味着参考价全部字段已验收。

AI worker 在单个 agent 进程内使用有界线程池，`AI_WORKER_CONCURRENCY=2` 为默认值，线程配置允许 1–10，数据库领取始终硬限 2 个活动人工请求。没有额外的预取队列：只有空闲槽位才领取一个 PostgreSQL research 任务。只有带人工请求来源的任务可领取；本次选择文字或图片能力后再分别执行搜索、文字分析或图片视觉，任务内的模型请求不并行，因此 **本阶段最多 2 个研究请求并发**。DeepSeek 的可用容量不等于本系统必须发满的并发，本轮同样受 2 个研究请求限制；网页候选发现的并行请求仅访问 FC，不占 GLM 请求数。

同一数据库通过 PostgreSQL advisory lock 只允许一个 research 任务池；第二个 agent 容器或手动启动的进程会明确退出。锁连接丢失后停止领取，已有任务正常收尾；旧任务仍持有效租约时，新进程也拒绝启动，避免重启窗口叠加模型调用。不要通过复制 agent 进程扩大并发。重试仍最多三次，各任务独立续约；模型及上游请求在短事务之外，文字和图片保持分阶段提交。

`--pn-id` 可重复以限定名单，`--max-jobs 20` 限定已领取的**任务尝试数**，不是成功 PN 数，并发任务也计入该上限。`--once` 无条件将并发降为 1，最多领取一次后退出。首次 20 PN 验收应对名单中的每个 PN 分别执行 `python -m app.agents.worker --pn-id <UUID> --once`，上一进程结束后才执行下一条，避免失败重试占用其他 PN 的覆盖名额。实际回读通过后才启动常驻的 10 并发任务池。

`--pause-file <路径>` 在文件存在时停止领取新任务，已领取任务继续续约并收尾；`AI_PAUSED=true` 同样停止领取，修改环境后需重建 worker。SIGTERM／SIGINT 也先停止领取并等待在途任务。有限次运行遇到暂停时收尾退出，常驻 worker 保持等待。详细验收门槛见运行手册。

## PN 别名合并

已实现人工预览、后台云复制和最后原子发布。`POST /api/alias-merges/preview` 接收源 PN 与主 PN，返回双方描述、好坏件数量、图片、预计结果和版本令牌；员工确认后用 `POST /api/alias-merges` 提交相同 PN、令牌及 UUID 幂等键。`GET /api/alias-merges` 查看持久任务列表，`GET /api/alias-merges/{id}` 查询进度，`POST /{id}/retry` 重试失败任务，`POST /{id}/cancel` 取消尚未发布任务。

- 准备事务依次锁 PN、任务、SKU，双 PN 预留防止 A→B 与 B→C 同时发生；有上传、图片处理、AI 或打包任务时拒绝开始。预留期间双方不能改商品、图片或数量。
- POST 合并预览/准备会在 PN 锁内回收失败 AI 遗留的未发布预留：仅限 `source=crawl`、`status=processing`，双方无活跃任务或待完成上传意图，且该图片没有任何上传意图、已消费上传凭证或图片任务引用。只删除未发布数据库行并记下旧 ID、对象键、SHA256 的审计，绝不删 OSS 对象或回收编号；人工已接管及仍在处理的图片继续阻止合并。
- `process_one_merge` 每轮处理一张图片，先持久化源 ETag、目标编号与复制清单，调用 `CloudImages.copy` 在云端复制成主 PN 的文件名。应用只读取 HEAD 元数据，不接收图片字节。租约令牌阻止旧 worker 在重试或取消后发布；失败三次停止自动重试，员工可重试或取消。
- 所有副本准备好后，一笔事务发布图库、增加目标数量、将源数量归零、双方留下合并流水，并把历史导入明细关联到目标 SKU，保证以后整批撤销仍正确。描述保留目标版本，源描述留在合并快照。
- 同 SHA 保留目标图片身份；目标曾删除的图不复活，源已删除图不搬入图库。其余重复图只要任一方已在图库，就保留图库身份；目标原为候选时追加至图库尾部。重复图的瑕疵标记取双方较保守值，预览明确展示。新图片追加，不覆盖目标主图或顺序。
- 源 PN 永久保留为只读跳转；精确查询、文件名匹配和后续导入沿合并链归集到主 PN，主列表及导出隐藏源行。复制失败、取消和服务崩溃都不部分迁移数量。取消后未发布副本保留在任务清单中，只有确认无引用后才能回收；不能用通用生命周期直接删除 `img/`。

AI 入队、领取和结果发布、打包创建与结果发布均检查合并预留和已合并状态；合并期间不接收新任务或旧 worker 写入。当前新增迁移链为 `0009_import_skipped_rows` → `0010_receipt_archive` → `0011_catalog_sources` → `0012_catalog_search`。人工别名合并独立于下单／实收关系，导入不会自动调用它。

新增写模块必须在持有 PN 行锁后调用 `app.services.alias_guard.assert_pn_writable`；AI 入队/结果发布、打包创建也适用。`pn_merge` 与 `pn_merge_reservation` 是实际模型，不使用只打标签、不合并图库的替代实现。原库存迁移为 `0007_inventory`，合并迁移为 `0008_alias_merges`。

### PN 主数据写穿与增量同步（默认关闭）

`PN_MASTER_WRITE_THROUGH=false` 时 `PATCH /api/pn/{id}` 与既有行为完全一致。开启后，若该商品有 `catalog_part_link` 的 `source_namespace='itsp' AND status='active'` 映射，共享资料字段（品牌、制造商、品类、简介、参数）先写 itsp `/api/integrations/pn-master`，成功后才更新本地快照与投影；itsp 409／503 或 PATCH 响应缺 `updated` 时本地零改动。主数据版本取本地快照的 `pn_master_version`，首次写穿前需先跑一次增量同步。好/坏件标题与描述仍只写本地；无法映射的 shop 参数键保留为人工值，并在 PATCH 响应的 `pn_master_unmapped_specs` 中列出。服务密钥只放私有环境 `ITSP_PN_MASTER_TOKEN`（itsp 只存 SHA-256）；`ITSP_CATALOG_URL` 复用既有只读接口根地址推导同源 `/api/integrations/pn-master`。

shop 简介的读取规则：itsp `summary` 非空时用它，为空/缺失时回退 itsp `description`；两者都为空时保留 shop 已有显示值，不会因上游空值清空。写穿修改简介只发 itsp `summary`，不会改写 `description`。写穿字段与参数分两次 HTTP 写入，若第一次成功、第二次失败，两边可能短暂不一致；下一次增量同步会按 itsp 结果收敛。

参数写入与清洗共用 `normalize_spec_units`：中文键映射成 itsp 英文键后，按 `ITSP_SPEC_UNITS` 补齐容量 GB、转速 RPM、速率 Gbps、缓存 MB、频率 MHz 等规范单位；`None` 表示删除该手工参数，原样保留。

```bash
python -m app.services.pn_master_sync --once
python -m app.services.pn_master_sync --max-pages 10
```

同步按 `/changes` 增量读取：每轮首页用 `since=<cursor_updated_at - PN_MASTER_SYNC_OVERLAP_SECONDS>`（默认 600 秒）回退重读，续页一律用 `after=<next_cursor>`；首次运行不带 `since`/`after` 全量翻页。`after` 是不透明游标，不能自行构造；`since` 失败按整轮失败处理，不推进水位。重复行按 `version` 去重；只处理 active link 的 part，用 `/parts/batch-get` 取详情后更新快照与投影；merged 墓碑只计数。另一个同步进程持顾问锁时命令返回 `busy`。PATCH 的 `locked_fields` 表示人工改过、重导不覆盖，不是写入拒绝；写穿只认响应 `updated`。

### PN 主数据清洗（D1–D7，先演练后执行）

清洗命令按「合并历史 → 唯一重复组 → 六个对接 → 其余建档 → 人工资料并入 → 同步 → 前后核对」顺序执行，每一步先读当前状态、已完成即跳过：

```bash
python -m app.services.pn_master_cleanse plan  --out <目录>              # 只读：生成 before.json / plan.json / REPORT.md
python -m app.services.pn_master_cleanse apply --out <目录> \
    [--decisions <csv>] [--near-dup-decisions <csv>] [--force-create <csv>]
```

S4 之后、S5 之前有独立的「确保别名」步骤（S4.5）：扫描所有 shop 写法与 itsp `pn_std` 不同的已绑定商品，别名缺失则用确定性 uuid5 请求号补登记，已存在则零请求；用于 link 已绑定但上次在登记别名前中断的重跑。

S5 使用 PartDetail 的 `locked_fields`：锁定且值不同转人工、锁定且同值只清本地、未锁定或 itsp 为空则写入；旧 itsp 没有该键时按保守口径全部视为锁定，并在 `REPORT.md` 计数提示。

`apply` 在 `--out` 下写 `before.json`、`after.json`、`journal.jsonl`、`near_duplicates.csv`、`conflicts.csv`、`manual_conflicts.csv` 与 `REPORT.md`。itsp 写请求的 `X-Request-Id` 由 `uuid5(固定命名空间, "<步骤>:<shop pn_id 或 part_id>")` 生成，中断后重跑命中 itsp 幂等回放；`X-Actor-User` 固定 `pn-cleanse`。每个商品的 shop 侧改动在 itsp 成功之后单独小事务提交，并写 `audit_log`（`actor_id` 为空、`detail.actor="pn-cleanse"`）。

配置沿用 `DATABASE_URL`、`ITSP_CATALOG_URL`（推导同源 `/api/integrations/pn-master`）与 `ITSP_PN_MASTER_TOKEN`；本地 http 演练可加设 `ITSP_BASE_URL` 显式指定服务根地址，生产无需配置。S7 任一断言失败时命令以非零退出并在 `REPORT.md` 标 `❌`。`conflicts.csv` 是需要人工裁决的映射冲突；`near_duplicates.csv` 是 itsp 判定近似重复而未建档的商品；`manual_conflicts.csv` 沿用业务提供的《待人工裁决_字段冲突18处.csv》列格式，填好「裁决」列后通过 `--decisions` 重跑即可按 `itsp` / `shop` / 自定义新值处理。

近似重复按 D8 挂起：默认写 `near_duplicates.csv`，不建档；业务填好《待人工审核_近似重复63个.csv》后，用 `--near-dup-decisions <csv>` 按「新建 / 候选1-3 / 其他已有PN」执行（`候选 1` 等带空格写法等价），空裁决继续挂起，无法执行（lookup 不到、目标 part 已绑定其他有效商品等）转 `conflicts.csv`。`--force-create <csv>` 追加需要强制新建的 shop PN（D10 默认已含 `中兴R5300G4服务器整机`，仅此一个）。S4 先用 `lookup` 预检，命中 active part 直接绑定；上一轮已知的近似重复（当前 `--out` 的 CSV/journal 或 shop 审计留档）在无新裁决/强制清单时直接跳过，第二次 apply 不再发 `POST /parts`。
