# 同库开发环境的双向共享

在仓库根目录执行以下命令。依赖与[基础安装](compose.md)相同，另需 Python 3.10 以上。仅适用于本机隔离开发库。不要复制线上配置、订单和存储凭据。

```bash
bash ops/unified/stack.sh up
```

这条命令复用基础 Compose 的数据库卷、迁移、业务角色和一个 Web 入口。它会生成内网证书与八组配对服务凭据，启动两个应用，并从两个容器里分别验证 HTTPS 读取。首次创建实名管理员使用 `bash ops/unified/stack.sh admin chen "陈经理"`。旧的 `shared.sh up` 和 `bootstrap.sh up` 同样会保留共享层，以及已登记的[协作层](collab.md)。以下旧命令仍可使用。

- `shared.sh init` 只生成或核验文件。Windows 可通过 `PYTHON=python` 指定可用解释器。
- `shared.sh check` 核对完整配置，不启动服务。用 `--quiet` 避免输出凭据。
- `shared.sh smoke` 再次执行只读探测。每个入口都要求匿名返回 401，凭据正确时返回 200 和 JSON 对象。探测用的备件身份 1 在空库可没有库存、图片或报价。验证真实金额和图片仍需独立的业务样本。
- `python -B ops/unified/tests/test_shared.py` 在临时目录验证初始化、重复运行、篡改拒绝、双端凭据配对、开关和路由，不连数据库。

## 共享边界

| 调用方向 | 原有能力 | 演练入口 |
| --- | --- | --- |
| 商城到主站 | PN 目录、查询、参考价 | `/api/integrations/resale/parts` 下的目录和参考价按原契约共用 CatalogKey |
| 商城到主站 | 机型备件池、PN 变更、坏件只读导出 | v1、v2、v3 目录、PN 变更和返件查询分开验凭据 |
| 主站到商城 | 机型好坏件库存、图片 | 独立库存与图库凭据，保留图库经办人和写入幂等 |
| 主站到商城 | 单身份目录通知、循环可售意图 | 两条独立凭据和开关 |
| 商城到主站 | 循环重排、已售和撤销已售回调 | 保留原路由，主站沿用单独的 `CYCLE_SELL_CALLBACK_TOKEN_SHA256`。当前商城没有自动发送进程 |

`shared/data/itsp.env` 与 `shared/data/shop.env` 只为本机内网生成配对凭据和地址。商城的 `SHARED_RECEIPTS_TOKEN` 只供只读探测使用，不会自动导入返件。启用此配置会替换开发环境两份可选文件中同名的服务地址和密钥。主站和商城的人员凭据、独立业务角色及库房归属均不改变。

目录通知和循环投递在空环境默认关闭。演练双端通知时用 `SHARED_NOTIFY=true bash ops/unified/stack.sh up`。演练循环投递时使用 `SHARED_CYCLE=true bash ops/unified/stack.sh up`。后者同时开启接收凭据，先核实测试库中没有待发送的历史任务。如果单独在主站配置启用循环发送，脚本会要求显式设置双端开关，避免单向发送。启用通知或投递只配置服务通路，需执行原有流程才能产生业务事件。开关选择会保留到下次启动。按需用 `SHARED_CYCLE=false SHARED_NOTIFY=false bash ops/unified/stack.sh up` 明确关闭两项。

原有 PN 写穿、合并跟随、目录导入、AI、库房及订单开关继续由各自测试环境配置和后台进程决定。附加进程按[基础安装](compose.md)的 profiles 选择。第三方存储、模型、闲管家与外部协作表需要各自的隔离环境，本配置不会开放公网，也不会向它们发送测试请求。

## 手工同步 PN 主数据

商城的后台进程不会自动拉取 PN 主数据变更。需要刷新时，在仓库根目录执行 `bash ops/unified/stack.sh pn-sync`。命令复用正在运行的商城容器和已登记的协作配置，不启动服务，也不会修改开关。

商城容器需启用原有的 `PN_MASTER_WRITE_THROUGH`（人工编辑写回主站）或 `PN_MASTER_FOLLOW_MERGES`（跟随主站合并）。两项默认关闭，此时命令以非零状态退出，不写数据库。若调整了 `ops/unified/shop/.env`，先执行 `bash ops/unified/stack.sh up` 使配置生效。请按实际业务选择开关，启用合并跟随可能改变商城的 PN 绑定。

任务按原游标和重叠窗口读取全部分页，只刷新已有活动绑定的 PN 快照。合并跟随关闭时只统计合并记录。各页独立提交，中断后可重新执行。命令输出 JSON 状态和计数，只有 `completed` 和 `current` 返回零。遇到 `busy` 等待现有任务结束再试，`unconfigured` 或 `failed` 需检查共享配置及同步记录。即使读取完成，也应核对 `missing` 和 `follow_conflict` 等计数。查看未解决的合并冲突可在商城容器中执行 `python -m app.services.pn_master_sync --conflicts`。

## 证书和凭据

内网容器只在开发项目的 `private` 网络监听 `https://shared-api:8443`，仅转发列出的集成路径。开发机和浏览器无需安装新证书。TLS 在内网代理终止，代理到两个 API 沿用隔离网络的 HTTP。代理不传递浏览器 Cookie，不记录查询串，也不重试非幂等请求。两个应用及相关工作进程启动时，在容器可写层的 certifi 包中追加本次公有 CA 证书，保留原信任根与主机名验证。这也覆盖忽略 `SSL_CERT_FILE` 的 HTTPX 客户端。

开发 CA 私钥签发证书后即移除。证书有效期一年，服务端私钥只挂给内网代理。`ops/unified/shared/data` 目录被 Git 忽略，包含开发凭据与证书，需限制读取。初始化失败不会轮换现有凭据。证书到期时，停止相关开发容器，妥善存放旧目录并以新目录重新初始化和重建容器。不要删除与原数据库卷配套的 `ops/unified/.env`。
