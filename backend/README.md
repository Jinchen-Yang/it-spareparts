# 后端开发

步骤 4 已提供账号密码登录、管理员账号管理、PN 列表与详情、OSS 直传、图库管理、批量文件名匹配和贴码图识别。
同一 PN 原子创建好件、坏件两个 SKU，图库按 PN 共用；库存流水尚未实现。
LangGraph 依赖已经锁定，新 PN 保持「待填」，步骤 6 再接补全任务。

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

所有商品接口要求登录。`/api/pn` 支持查询、分页以及品类、缺图、补全状态筛选，默认显示零库存商品。
`/api/pn/lookup?raw=` 仅按归一后的 PN 整值匹配，列表 `q` 允许搜索。
归一规则为统一 Unicode 连字符、NBSP 与空白、转大写；保留内部空格，不拆固件后缀。
新建 PN 默认 `source=self`、`fill_status=pending`、`has_image=false`，两个 SKU 库存均为 0。
人工修改参数或描述后标为 `confirmed`，库存、来源和创建人不能通过商品接口修改。
接口契约统一由前端登记并生成到 `docs/api-contract.md`。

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
真实 Bucket 权限、CORS、HTTPS 与生命周期配置见 `deploy/README.md`；云环境未访问真实 OSS。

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

当前步骤不连接 it-spareparts，不访问线上旧库；部署和切换由业务方另行执行。

## 数量账与 Excel 模板插槽

库存按 `PN + 好坏件` 汇总。模板适配器的每个有效实物行固定入库 1 件，SN 可空、重复 SN 不会吞掉实物行；SN、来源与源表描述只保存在后台导入明细，不进入商品、流水响应或导出。

- `GET /api/imports/config` 查询模板状态。当前内置适配器始终为未配置，`POST /api/imports/preview?filename=...` 返回 503；业务方给出样例后，在 `app/services/import_adapter.py` 接入具体列映射并补样例回归。没有假模板或隐式猜列入口。
- 预览接收原始文件字节（`application/octet-stream`），上限 10 MiB、5000 个实物行，服务端按文件内容 SHA256 防重。`NormalizedImportRow` 只是服务端适配协议，不是浏览器可直接入账的接口。预览仅存批次和规范行，确认时才建待填 PN、两个 SKU 并逐行入账。
- `POST /api/imports/{id}/confirm` 重试幂等；`POST /api/imports/{id}/revert` 必须写原因，任何一个 SKU 余额不足就整批失败，不部分撤销。同内容文件在撤销后也不能重新导入；保留原批次追溯。
- `POST /api/sku/{id}/adjust` 接收 `quantity`、`expected_revision` 和 `reason`。所有登录员工可盘点，过期版本返回 409，必须刷新数量再确认。读取 `/api/sku/{id}/ledger` 可见数量变更、余额、原因、操作人和时间。
- `/api/exports/stock.csv`、`products.csv`、`pending-pn.csv` 输出带 BOM 的 CSV，避免 Excel 公式注入；不含 SN。商品导出包含临时签名主图链接；链接过期可重新导出。单次超过 10000 个 PN 明确拒绝，不静默截断。
- `app.services.inventory.apply_opening` 是旧库迁移期初入口：相同 `external_reference` 幂等，允许 0、拒绝负数，只增量添加不覆盖现有数量；函数只 flush，由调用方提交同一事务。批量调用者须固定来源、SKU 顺序，所有来源必须包含旧库身份。

参考价适配器只有 GET 读取能力，配置 `PRICE_REFERENCE_URL`、`PRICE_REFERENCE_TOKEN` 后使用明确 JSON 协议；默认未配置返回 503。URL 必须为 HTTPS，不能含嵌入凭据、查询串或片段；令牌只放请求头。完整请求限时 5 秒，只接收未压缩原始响应且限制为 256 KiB，拒绝重定向。该 URL 是经确认的只读接口，不猜测 it-spareparts 的数据库表或写接口；返回历史售价和采购价始终标记 `reference_only=true`，不写商品定价。实际只读账号与接口尚待业务方提供。

`confirm_import(..., on_pn_created=...)` 提供同事务的新 PN 回调：数据库 `INSERT ... RETURNING` 精确区分本批新建 PN，幂等确认和已有 PN 不重复触发。整合 AI 模块时将其接到 `app.agents.jobs.enqueue_research(database, pn)`，只添加真实可执行任务，入队失败与入库一起回滚；本分支没有创建假任务。原表描述仍作为后台导入附记，不擅自覆盖商品描述。

## PN 别名合并的后续实现契约（设计，尚未启用）

合并必须让两个型号共用图库和数量。以下是与云端图片复制接口协作的两阶段设计，当前没有可用合并接口，不能用别名标签冒充合并。

1. **预览**：`POST /api/alias-merges/preview` 接收源 PN 与目标主 PN，返回两边品牌、描述、好坏件数量、图片与同 SHA 重复项；展示合并后的数量、保留描述、图片次序以及双方 `gallery_revision` / `stock_revision`。员工明确选主 PN；目标描述默认保留，源描述留在历史审计。不自动判断同型号。
2. **准备事务**：`POST /api/alias-merges` 带预览版本和客户端幂等键，固定 PN UUID、SKU UUID 顺序加锁，核对版本、余额上限和重定向。发现活跃上传意图、AI 或打包任务就返回冲突。独立的 `pn_merge_reservation(pn_id PRIMARY KEY, merge_id)` 同时占用双方，避免 A→B 与 B→C 并行。为目标 PN 分配新图片编号，保存快照和复制清单后提交；图库和数量此时不变。
3. **云端复制**：后台 `alias_merge` 任务在 OSS / 同地域函数计算内带源版本条件复制成目标 `PN_编号` 文件；应用服务器不接收图片字节。目的对象禁止覆盖，记录 SHA、大小和版本。同 SHA 源图去重但保留来源审计；瑕疵标记冲突在预览中明确，不能悄悄把瑕疵图当好件主图。失败可恢复，副本尚未发布，库存不动。
4. **原子发布**：再次固定顺序锁双方，核验预留、版本和全部复制结果。一个事务内发布图库、将源好坏件数量减到 0 并加到目标、两侧记 `merge` 流水、将源 `ImportRow.sku_id` 重指目标（保证历史批次未来可撤销）、源 PN 标记 `merged_into_id=目标`、增加版本并释放预留。原入库流水保留原 SKU，由双向合并流水串起去向。
5. **后续访问**：保留源 PN 和唯一 `pn_norm`，查询、精确文件名匹配及后续导入都解析到主 PN；主列表隐藏源行。所有写入口检查预留或重定向，不能继续向已合并源写入。清理只处理确定无引用的未发布副本，不删被其他请求采用的图。

拟用 `pn_merge` 字段：`id`、`source_pn_id`、`target_pn_id`、`idempotency_key`（唯一）、`status`（preparing / copying / ready / applied / failed / cancelled）、`snapshot`、`copy_manifest`、`created_by`、`created_at`、`applied_at`、`error_code`。重试复用同一合并 ID、编号和目的对象；取消释放预留。发布必须幂等，不能部分图片成功就先迁移库存。
