# 本地开发与云环境准备

步骤 0 提供开发配置和 CI；生产 compose、备份、旧数据迁移和切换说明在步骤 7 交付。云环境只写部署文件，不执行部署，也不访问生产服务器。

## 一次性 Codex 云环境

在环境设置中选择 Node 22（最低 22.12）、Python 3.12，并把 `bash deploy/setup-cloud.sh` 配置为联网 setup 命令。已有更新的 Node 也能运行，CI 固定使用 Node 22。脚本在一次性容器内安装依赖和 PostgreSQL 15，创建专用 `shop_test` 数据库；不要在生产服务器运行。

普通用户无需 sudo：脚本从 PostgreSQL 官方源下载 15.18，验证固定 SHA256 后，在仓库 `.tools/pg15` 内编译并启动。基础镜像需预装 `gcc`、`make`、`tar`、`bzip2`、`curl`、OpenSSL 和 zlib 开发头文件。首次编译需要几分钟，后续重复运行复用安装和数据目录；也可以单独运行 `bash deploy/setup-postgres.sh`。`.tools/` 已被 Git 忽略。root 环境使用现有 apt 源里的 `postgresql-15` 包；源里没有此版本就明确失败，不自动修改系统源，改用普通用户方式即可。

PostgreSQL 使用本机回环地址的 5432 端口，不占公网端口。若 5432 被不属于本工作区的进程占用，脚本停止准备；不会停用或改动已有数据库，请选择独立云环境。源码方式的进程日志在 `.tools/pg15/postgres.log`；停止自己创建的测试实例可运行 `.tools/pg15/install/bin/pg_ctl -D .tools/pg15/data stop`。

root 首次运行要求 5432 空闲，且 `15/main` 的配置与默认数据目录都不存在，即使已有集群处于停止状态也拒绝复用。脚本只为本次新建的集群记录 `.tools/postgres15-main-owned.json`，内容包含工作区、数据目录和 PostgreSQL `system_identifier`。后续重跑只有标记完整匹配才允许复用；创建账号前还会在同一数据库连接内核对版本、端口、目录与集群标识。标记丢失、集群重建或中途失败后未留下标记时，不会自动接管现存集群，应使用新的独立云环境，不手工补写标记来跳过检查。

运行后可在断网条件下测试：

```bash
cd backend
APP_ENV=test \
  DATABASE_URL=postgresql+psycopg://shop:shop@localhost:5432/shop_test \
  TEST_DATABASE_URL=postgresql+psycopg://shop:shop@localhost:5432/shop_test \
  uv run --offline pytest
```

`TEST_DATABASE_URL` 启用真实数据库和 Alembic 迁移往返测试，必须指向可丢弃的专用测试库。测试仅允许本机网络，不使用真实 OSS 或模型密钥。CI 使用相同 PostgreSQL 15 测试库；前端另跑类型检查、离线页面测试、构建及接口契约漂移检查。

## 本地 Docker 开发

以下命令供有 Docker 的本地机器使用；本次云环境不验证容器运行。

```bash
cp deploy/.env.example deploy/.env
docker compose --env-file deploy/.env up -d --build
```

前端为 `http://localhost:28080`，后端健康检查为 `http://localhost:28081/api/health`，数据库就绪检查为 `http://localhost:28081/api/ready`。前端把 `/api/` 代理给后端，浏览器无需配置跨域。启动前检查端口是否空闲；如有冲突，在 `deploy/.env` 内改 `SHOP_FRONTEND_PORT`、`SHOP_BACKEND_PORT`，仍使用 20000–29999。

compose 项目为 `it-shop-next`，四个容器均为 `it-shop-next-*`。数据库只在独立 compose 网络内可用，使用独立数据卷。后端先执行迁移再启动，worker 和前端等待后端数据库就绪。worker 从 PostgreSQL 领取图片缩略图任务；本地直跑时另外启动 `uv run python -m app.worker`。

`deploy/.env.example` 的数据库密码仅为本地测试值；真实 `.env` 已被 Git 忽略。修改 `POSTGRES_USER`、`POSTGRES_PASSWORD` 或 `POSTGRES_DB` 时，需同步修改 `CONTAINER_DATABASE_URL`，并对 URL 中账号和密码的特殊字符编码（例如 `@` 写为 `%40`）；`DATABASE_URL` 则供本地直跑使用。OSS 和模型配置留空仍可启动并使用账号、商品资料功能；上传会明确提示存储未配置。开发 compose 仅绑定本机回环地址，不加入生产入口网络。HTTPS 验收域名、生产切换和 PR #1 的处理留待业务方确认。

## OSS 配置说明（由业务方环境执行）

使用新系统自己的私有 bucket，`OSS_ENDPOINT` 填完整公网 HTTPS Endpoint，例如 `https://oss-cn-hangzhou.aliyuncs.com`；`OSS_BUCKET` 只填 bucket 名，`OSS_REGION` 填 `cn-hangzhou` 等地域。签名已升级 V4。RAM 仅授权该 bucket 所需对象和操作，区分应用签发端与云处理端，权限模板见 [`cloud-images/`](cloud-images/)。AccessKeySecret 只在服务环境变量，浏览器仅收到有效期 10 分钟的受限上传表单。

上传使用 OSS PostObject：表单绑定唯一临时 key、类型、最大大小和禁止覆盖。独立云处理端完整解码并计算 SHA256；应用端先记录处理意图和 PN 序号，再调用云端按固定源 ETag 复制到正式目录，前端不能直写正式图片。**这个独立 bucket 不启用或暂停版本控制**；OSS 的 `x-oss-forbid-overwrite` 在这些状态下会被忽略（见 [OSS 官方 PostObject 文档](https://www.alibabacloud.com/help/en/oss/developer-reference/postobject)）。本实现以唯一不可覆盖 key + 固定 ETag 为前提；已有版本控制 bucket 应另建专用 bucket，不能直接套用配置。

云运行端部署在 **OSS 同地域的独立函数计算服务**，设置 `CLOUD_IMAGES_URL` 和至少 32 字符的 `CLOUD_IMAGES_SECRET`（两端一致）。调用请求带时间戳、请求 ID 和 HMAC，限制大小与并发；两端错误不会回显密钥或签名 URL。云运行端可用同地域 OSS 内网 Endpoint，浏览器签名端仍用公网 Endpoint。应用服务器与本机 worker 不运行图片执行器；不要把云运行端作为同机 compose 服务，否则仍占用应用服务器带宽。

登记通过用户自己的上传票据主动确认并在云端验证实际对象，不依赖浏览器声称“上传成功”，也不需要为了登记额外暴露 OSS 回调路由。处理意图持久化后，前端重试和 worker 恢复共用同一编号与目标。完整解码与 SHA256 保证继续保留，没有采用调研中的 MD5 简化方案。

bucket CORS 允许实际使用的前端 Origin 执行 `POST`、`GET`、`HEAD`，允许 `Content-Type` 请求头；不要启用跨域 Cookie。开发时可单独添加 `http://localhost:28080`。生产和验收 Origin 需采用业务方最终确认的 HTTPS 地址，此处不预选域名。

为 `uploads/`、`vision/` 和 `bundle/` 分别配置 1 天过期清理；不要对 `img/`、`thumb/` 配置相同规则。图片软删除只改数据库状态，原图继续保留。当前支持静态 JPEG、PNG、WebP，默认单张最大 20 MiB；HEIC、SVG 和动画图片会明确拒绝，需先转换格式。

云环境验证使用显式注入的内存存储替身，运行实际图片解码和缩略图处理，不请求真实 OSS。真实 bucket 的权限、CORS、生命周期与直传连通性需在业务方环境配置后验收。

## 视觉模型配置与离线验证

步骤 4 只使用 `VISION_MODEL_PROVIDER/NAME/API_KEY/BASE_URL`，四项必须填写。模型配置错误时识别返回 503，其他功能和健康检查仍可使用。`BASE_URL` 是完整 HTTPS API 前缀，不包含 `/chat/completions`、密钥、查询参数或片段；通义地址须与业务空间、地域、API Key 和模型权限一致。

以下接口按 **2026-10-11** 官方文档核对，已通过模拟 HTTP 请求验证序列化和错误处理，**三家真实 API 均未实连验证**。示例模型能否使用，以业务方账号当前权限为准。

| PROVIDER | 示例 NAME | BASE_URL 示例 | 视觉请求区别与官方文档 |
|---|---|---|---|
| `glm` | `glm-4.6v` | `https://open.bigmodel.cn/api/paas/v4` | [GLM-4.6V](https://docs.bigmodel.cn/cn/guide/models/vlm/glm-4.6v.md) 的 `image_url.url` 使用短时 OSS HTTPS URL；关闭思考，视觉 schema 不传 `response_format`，使用 JSON 提示并严格校验结果 |
| `deepseek` | `deepseek-flash` | `https://api.deepseek.com` | [视觉输入](https://api-docs.deepseek.com/guides/vision/) 使用 OSS HTTPS URL；[JSON 模式](https://api-docs.deepseek.com/guides/json_mode/)需要 `response_format=json_object` 和 JSON 提示 |
| `qwen` | `qwen3-vl-plus` 或 `qwen3-vl-flash` | `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1` | [视觉接口](https://help.aliyun.com/zh/model-studio/qwen-vl-compatible-with-openai) 使用 OSS HTTPS URL；[结构化输出](https://help.aliyun.com/zh/model-studio/qwen-structured-output)采用非思考模式的 JSON Object，仍须本地校验字段 |

识别副本在云端生成并写 OSS：长边不超过 2560、不放大、透明图叠白底、无 EXIF/GPS，最大 4 MiB JPEG；不改图库原图，不用 600px 缩略图识别贴码。模型直接通过短时 OSS URL 拉取副本。每次最多返回 10 个候选，后端按 PN 归一结果查主数据，已有 PN 优先；最终由员工选择或确认新建。`AI_CONFIDENCE_THRESHOLD` 不用于自动确认贴码识别。

`VISION_MODEL_TIMEOUT_SECONDS` 默认 45，允许 1–45 秒，限制单次模型 HTTP 请求完整接收；不自动重试。API 在读取图片前限制每进程同时识别 2 张，适配层也限制直接调用的并发；繁忙返回 429，模型超时返回 504，格式错误返回 502。响应限制为 256 KiB，不回显上游原文、URL 或密钥。测试使用显式 stub 和 `httpx.MockTransport`，没有生产假识别回退。

## AI 补全配置与运行

`TEXT_MODEL_*` 和 `SEARCH_MODEL_*` 独立配置。文本和搜索角色均支持 GLM、DeepSeek、通义。DeepSeek 搜索使用 [Anthropic 兼容接口](https://api-docs.deepseek.com/zh-cn/guides/anthropic_api/)的原生 `web_search_20250305` 工具，解析服务端结构化商品页链接；不使用忽略内置搜索工具的 Responses 路径。

- DeepSeek 搜索配置 `SEARCH_MODEL_PROVIDER=deepseek`、`SEARCH_MODEL_BASE_URL=https://api.deepseek.com/anthropic`；实际模型由账号可用模型决定。检索只保留完整 PN 对应的具体来源页，首页、列表页与无关结果不进入文字或图片候选。
- GLM 按 [对话内置搜索协议](https://docs.bigmodel.cn/cn/guide/tools/web-search)发送 `tools.web_search`，要求返回结构化来源，解析顶层 `web_search`。
- GLM 还可改用 [Anthropic 端点](https://docs.bigmodel.cn/cn/guide/develop/claude)（`SEARCH_MODEL_BASE_URL=https://open.bigmodel.cn/api/anthropic`，Coding Plan 套餐额度）：发送 Messages 协议的服务端 `web_search` 工具（请求 `max_uses=2`，仍由本地总时限限制调用），解析 `tool_result` 里的结构化来源；适配器按 `BASE_URL` 是否含 `/api/anthropic` 自动选择协议。
- 通义按 [原生 DashScope 联网搜索协议](https://help.aliyun.com/zh/model-studio/web-search/)发送 `enable_search`、`forced_search`、`enable_source`，解析 `output.search_info.search_results`。当前适配纯文本 Generation 搜索（例如账号可用的 `qwen-plus`）。Qwen3.5 等多模态搜索需要另一接口及流式协议，本适配器尚不支持，不能只更换模型名。搜索 `BASE_URL` 应为控制台的 `/api/v1` 前缀；普通 OpenAI 兼容地址不能返回本系统需要的完整来源，配置时直接拒绝。
- `RESEARCH_TIMEOUT_SECONDS` 默认 60，范围 1–120，限制完整单次 HTTP 调用；响应最多 512 KiB，不跟随重定向，不回显模型原文错误。`AI_CONFIDENCE_THRESHOLD` 默认 0.7，必须严格大于阈值且引用来自真实检索结果，才自动应用字段。

GLM 5.3 文字模型使用低推理强度，输出中文商品资料；不自行承诺质保、退换或检测结论。

`AI_WORKER_CONCURRENCY` 默认 10，允许 1–10；同库只运行一个任务池，每个任务的模型调用串行，GLM 同时请求最多 10。`--once` 强制单并发，暂停时已领取任务继续收尾。

启动 `uv run python -m app.agents.worker`；compose 的 `it-shop-next-agent` 独立运行该命令，不对外开放端口。新 PN 与任务在同一事务创建；同 PN 24 小时复用已有任务，最多尝试 3 次。180 秒租约每 30 秒续约，失效进程不能提交。后台整次执行预算 600 秒；文字结果先独立提交，抓图失败仍保留文字与错误记录。

应用不抓取网页图片字节。云运行端从搜索来源页提取真实图片 URL，模型只能在这些地址中选择；云端下载、解码和去重后，视觉模型通过短时 OSS URL 检查 PN/外观、质量与他人水印。水印只尝试小面积边缘叠加区域；型号铭牌、产品标签、中央或不确定区域不修补。原图先保留为候选，修补另存派生图，与原图复核通过才自动进图库。所有网络调用在离线测试中由录制 HTTP/显式云替身代替，真实模型、来源网页和云运行端仍须在部署环境验收。

## 生产交付

开发配置不直接用于生产。独立项目配置见 [prod.compose.yml](prod.compose.yml)，环境项见 [prod.env.example](prod.env.example)，部署、迁移顺序、备份与回退见 [PRODUCTION.md](PRODUCTION.md)。旧库只读迁移默认 dry-run，期初按来源幂等；迁移全部旧图之前保持新系统 AI 消费者停止，核对成功后才启动。云环境只验证代码和静态配置，不运行生产命令。

真实模板、贴码照和接口样例的接入位置见 [pending-samples.md](pending-samples.md)。
