# 后端开发

步骤 0–6 已提供账号密码登录、管理员账号管理、PN 列表与详情、OSS 直传、图库管理、批量文件名匹配、贴码图识别、云端打包与 LangGraph 补全。
同一 PN 原子创建好件、坏件两个 SKU，图库按 PN 共用；库存流水尚未实现。
LangGraph 已由独立 AI worker 接入；新 PN 同事务排队，模型缺配置时明确记录未完成。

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

## 手机图片打包

`GET /api/pn/{id}/bundle?grade=good|bad` 获取数量、大小和水印可用状态；`POST` 同地址携带 `grade`、`expected_revision`、`watermark` 与可选 `image_ids`，返回 202 任务；`GET /api/bundles/{id}` 仅允许创建人读取状态与下载链接。好件排除瑕疵图，快照保存当前顺序和 PN 文件名；重复创建相同快照会复用已有任务。

每次最多 1000 张 / 1 GiB，超限需选子集；每包最多 100 张 / 128 MiB。同一账号最多 2 个活跃任务，全局 100 个。应用 worker 只编排元数据和每 30 秒续租，云端逐图核对真实 SHA256 与大小，生成 ZIP 后直接上传 OSS。所有分包完成且租约有效才发布链接。固定目标名与指纹允许失败重试，整任务 `BUNDLE_JOB_TIMEOUT_SECONDS` 默认 900 秒，从首次执行起跨重试保留。

`WATERMARK_TEXT` 留空时禁用水印；字体只在云端检查，缺字不输出方框。单包云处理默认 300 秒，独立于普通图片 60 秒超时。签名下载链接最多 15 分钟，导出记录/对象按一天到期；链接过期可重新读取，文件过期需重新生成。应用服务器不读取图片或 ZIP 字节。云配置见 `deploy/cloud-images/README.md`。

## 智能补全与抓图

`python -m app.agents.worker` 独立消费 research 任务，与图片/打包 worker 分开。`POST /api/pn/{id}/refill` 复用 24 小时内已有任务；`GET /api/pn/{id}/runs` 和 `/api/agent-runs/{id}` 返回来源、逐节点输入输出、实际写入/保留字段、token 用量和图片处理结果。最多尝试 3 次，180 秒租约、每 30 秒续约，整次运行预算 600 秒；失租禁止发布。

文字模型和内置联网搜索分别配置；GLM 与 Qwen 纯文本 Generation 已适配搜索来源，DeepSeek 仅用于独立文字/视觉角色。每字段严格数值置信度大于阈值才可能应用，只有闲鱼引用时该字段减 0.1。模型返回布尔/字符串评分一律拒绝。迁移前人工值与运行中人工变更均受保护；AI 不修改库存。

云端从真实来源网页提取图片地址，模型不能凭空指定抓图地址。抓图、完整解码、压缩和受控水印修补在独立云端完成；应用只接元数据，视觉模型读取短时 OSS URL 复核 PN、清晰度和水印。仅小面积边缘叠加水印可尝试修补，产品铭牌和不确定区域不处理；先保留原图，派生图与原图复核合格后才可自动进图库，其余留候选。文字可独立保存，抓图失败记录后按有限次数重试。真实模型效果与来源可访问性需配置及样例后验收。
