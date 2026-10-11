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

compose 项目为 `it-shop-next`，四个容器均为 `it-shop-next-*`。数据库只在独立 compose 网络内可用，使用独立数据卷。后端先执行迁移再启动，worker 和前端等待后端数据库就绪。步骤 0 的 worker 只提供可停止的空闲进程，步骤 2 才接入任务队列。

`deploy/.env.example` 的数据库密码仅为本地测试值；真实 `.env` 已被 Git 忽略。修改 `POSTGRES_USER`、`POSTGRES_PASSWORD` 或 `POSTGRES_DB` 时，需同步修改 `CONTAINER_DATABASE_URL`，并对 URL 中账号和密码的特殊字符编码（例如 `@` 写为 `%40`）；`DATABASE_URL` 则供本地直跑使用。OSS 和模型配置留空即可运行步骤 0。开发 compose 仅绑定本机回环地址，不加入生产入口网络。HTTPS 验收域名、生产切换和 PR #1 的处理留待业务方确认。
