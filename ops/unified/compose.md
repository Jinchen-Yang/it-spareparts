# 本机统一入口开发环境

在仓库根目录使用 Bash 4 以上、Python 3.10 以上、OpenSSL、Docker Engine 和 Compose v2.24.4 以上版本。Windows 可用 Git Bash 和 Docker Desktop 的 Linux 容器。未指定 `PYTHON` 时，Git Bash 优先选用已经能运行的 Python 3.10 以上版本的 `python`，避免误用 WindowsApps 的 `python3` 占位程序。也可用 `export PYTHON='C:/路径/python.exe'` 指定解释器。脚本仅对容器内的探测脚本路径禁用参数转换，保留已有排除项和宿主机路径转换。使用本机 Docker 上下文。首次构建需要镜像和包缓存，缓存不足时 Docker 构建会下载依赖。

## 首次运行

```bash
bash ops/unified/stack.sh up
bash ops/unified/stack.sh admin chen "陈经理"
```

将示例账号和姓名换为首位管理员的个人信息。第二条命令会交互确认独立密码。已有有效管理员时，该命令拒绝覆盖。打开 [统一入口](http://127.0.0.1:8080/) 登录，在账号管理中按需开通电商权限，再访问 [商城](http://127.0.0.1:8080/shop/)。管理员身份和采购价权限按模块分别授予。

主命令 [stack.sh](stack.sh) 同时装载两个业务服务与[双向 HTTPS 共享](shared.md)，启动后自动检查双向读取。原 `bootstrap.sh up`、`shared.sh up` 和旧的管理命令使用相同的配置。新装不自动开启通知、维修投递、额外返件或后台任务。可按[协作表手册](collab.md)追加原生协作代理。不要单独用一份 Compose 文件重建服务，否则会丢失其他配置层。

`bash ops/unified/stack.sh init` 只生成或核验本机凭据。核心六个独立的 256 位随机值保存在已被 Git 忽略的 `ops/unified/.env`，旧的 `bootstrap.sh init` 仍只操作这六个值。完整初始化还会生成共享服务凭据和本机内网证书，位于 `ops/unified/shared/data`。文件与数据库卷配套保存，禁止提交、分享或在原卷上删除重建。不要将其他环境的配置复制到这里。Windows 需通过文件 ACL 限制读取。Compose 的展开配置和容器环境包含秘密，检查语法使用 `bash ops/unified/stack.sh check`。

默认项目名为 `itsp-unified-dev`。仅 Web 发布本机端口。端口占用时用 `UNIFIED_PORT=18080 bash ops/unified/stack.sh up`。两个 API、后台进程和 PostgreSQL 15 在内部网络运行，无宿主机映射端口。主站前端和商城前端分别构建到 `/srv/itsp/` 和 `/srv/itsp/shop/`，两端使用统一模式。此处的本机 HTTP 配置没有配置公网 TLS。

每次 `up` 在配置校验成功后、构建前把端口、返件开关、维修投递和通知开关、进程组合及协作配置文件绝对路径六项按项目保存在 `ops/unified/shared/<项目名>.stack`。这些设置只供本机使用。新终端或构建失败后直接执行 `up` 即复用原选择。要改变配置，在 `up` 前显式设置相应变量，布尔开关使用 `true` 或 `false`。`check` 不改变这些选择。旧环境迁入时，首次使用新命令需传入此前已启用的开关、进程组合和协作文件路径。

## 安装与复核

启动使用专用开发库 `itsp_unified`。不要把已有数据库或外部 Docker 卷接到本项目。初始化过程遵循[数据库安装约定](database.md)。

1. `db-prepare` 等待 PostgreSQL 接受 TCP 连接，再执行 00 建立角色和 schema。非交互式 psql 通过标准输入为两个业务角色分别设置口令。
2. `migrate-itsp` 和 `migrate-shop` 顺序运行各自的 Alembic。两条链分别切换到无登录权限的属主。安装账号只进入数据库和安装任务。
3. `db-check` 安装身份契约、执行授权和 [SQL 验收](tests/database.sql)，然后用两个实际业务口令分别登录并核对默认 schema。新增返件扩展默认关闭。只在专门的演练库使用 `INSTALL_RETURNS=true bash ops/unified/bootstrap.sh up`，同时安装 20、开启两个 API 的扩展并构建两端返件界面。切换开关时重新运行带构建的 `up`，只重启容器不会更新静态界面。关闭开关会保留已有表和记录。
4. `db-check` 最后执行[首次接管检查](cutover.md)。存在未核对的历史维修投递或等待经办人的回执时会阻止首次启动。正常重启不重复登记。旧库迁入请按[独立副本演练](migration.md)执行。
5. 检查通过后，主站使用 `itsp_app`，商城与商城后台进程使用 `shop_app`。两个 API 都就绪后才启动 Web。安装任务正常结束显示 `Exited (0)`。

```bash
bash ops/unified/stack.sh ps
bash ops/unified/stack.sh smoke
curl -fsS http://127.0.0.1:8080/health/db
curl -fsS http://127.0.0.1:8080/shop/api/ready
python ops/unified/tests/test_compose.py
python ops/unified/tests/test_gateway.py
python ops/unified/tests/test_stack.py
```

完整登录和撤权验证可在一次性空库使用 [portal_smoke.py](tests/portal_smoke.py)，它会创建测试管理员、员工和 PN。不要在需要保留的业务库上运行。该脚本只接收本机地址，需单独提供其文档列出的测试变量。

## 可选业务配置

主站专用变量放入 `ops/unified/itsp/.env`，商城专用变量放入 `ops/unified/shop/.env`。两者均可省略。目录、机型池、价格、图库、维修投递等功能继续使用各自原有鉴权与开关。共享层为开发环境配对服务地址、发送方凭据和接收方摘要，同名变量以共享层为准。Compose 固定数据库、统一模式和主站核心密钥，避免本地业务配置将服务指向其他数据库。独立测试凭据不得与任何正式环境混用。

开发网络默认隔离外网。跨服务读取使用私网 TLS 代理，保留原有地址校验。此栈不附带 OSS、外部仓、云识别或闲管家。原生协作表另用隔离的 NocoDB 和投影权限，网关保留商城管理员门禁。

| COMPOSE_PROFILES | 启动进程 | 使用条件 |
| --- | --- | --- |
| `workers` | 商城图片、收件和目录队列 | 按任务配好隔离的对象存储、云服务或目录服务 |
| `ai` | 资料研究 | 配置模型测试服务，仅启用一个实例 |
| `stock` | 库存对账 | 商城配置 `INVENTREE_ENABLED=true` 和 `INVENTREE_BACKEND=shop`，使用同库商城库存 |
| `stock-orders` | 订单同步 | 显式启用原有订单开关并准备测试凭据 |
| `stock-listings` | 挂牌队列 | 显式启用对应渠道开关并准备测试凭据 |

可用 `COMPOSE_PROFILES=workers,stock bash ops/unified/stack.sh up` 同时启动两类后台进程。先按下节停栈，再使用 `COMPOSE_PROFILES='' bash ops/unified/stack.sh up` 可以关闭全部选配进程。选配进程不会替代原有业务开关。默认只运行 API、Web、共享代理和数据库。

## 停止与升级

切换代码、重跑迁移或更改选配组合前，停止整个本机项目，保留数据库和原始上传文件卷。数据库升级前另做备份。安装失败时先查看对应任务的日志，在停写状态修正后重跑。不要把失败的迁移手工标记为已完成。

启用原生协作后，先按[协作表停机与恢复](collab.md#停机与恢复)停止并移除桥接进程的容器，再停核心与代理。已登记的协作配置文件遗失时，`stack.sh` 仅允许 `ps` 与 `down`，仍包含代理并保留原配置路径。恢复原文件、核对桥接身份与人员映射后方可重启。

```bash
bash ops/unified/stack.sh down
bash ops/unified/stack.sh up
```
