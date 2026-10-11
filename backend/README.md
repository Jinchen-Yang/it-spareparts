# 后端开发

步骤 0 提供 FastAPI、SQLAlchemy 2、Alembic 和环境配置；当前没有账号、PN 等业务表。
LangGraph 依赖已经锁定，智能体将在步骤 6 实现。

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
迁移测试在随机新建的 schema 中升级、降级和重放迁移，结束后仅删除这个测试 schema。
不要把生产数据库连接串用于测试。

步骤 0 不连接 it-spareparts，不访问线上旧库；部署和切换由业务方另行执行。
