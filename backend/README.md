# 后端开发

步骤 1 已提供账号密码登录、管理员账号管理、PN 列表与详情。商品按 PN 建档，
同一 PN 原子创建好件、坏件两个 SKU，图库仍按 PN 共用；当前尚未实现图片与库存流水。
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
- `python -m app.worker` 目前仅待机并响应终止信号，不领取或处理任务。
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

## 商品接口

所有商品接口要求登录。`/api/pn` 支持查询、分页以及品类、缺图、补全状态筛选，默认显示零库存商品。
`/api/pn/lookup?raw=` 仅按归一后的 PN 整值匹配，列表 `q` 允许搜索。
归一规则为统一 Unicode 连字符、NBSP 与空白、转大写；保留内部空格，不拆固件后缀。
新建 PN 默认 `source=self`、`fill_status=pending`、`has_image=false`，两个 SKU 库存均为 0。
人工修改参数或描述后标为 `confirmed`，库存、来源和创建人不能通过商品接口修改。
接口契约统一由前端登记并生成到 `docs/api-contract.md`。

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

当前步骤不连接 it-spareparts、OSS 或模型，不访问线上旧库；部署和切换由业务方另行执行。
