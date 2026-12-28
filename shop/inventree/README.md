# Shop 私有仓库服务

基于 [InvenTree 1.7.6](https://github.com/inventree/InvenTree/tree/1.7.6) 的官方镜像，Dockerfile 固定内容摘要和上游提交 `0a803ef`。上游采用 [MIT 许可](https://github.com/inventree/InvenTree/blob/1.7.6/LICENSE)。`shop_stock` 是与上游模型运行在同一数据库事务中的 Django 应用。只开放本文列出的内部端点，入口和操作权限由 Shop 管理。服务不读取维修库，也不接触 OSS、AI 或闲管家密钥。

## 数量与件况

- Shop 的 PN UUID 对应一个虚拟模板 Part。好件和坏件 SKU UUID 各对应一个可销售的 Part 变体。显示 PN 仅作绑定时的快照，后续标题、文案、价格、图片以 Shop 为准。SKU 和追踪方式绑定后不可改。
- 以 InvenTree 的 StockItem 为实物依据。调用上游的入库、扣减、盘点、转移、拆分和变体转换方法。每笔操作再读取实存验证总量与占用，任何不符整笔回滚。扩展表只记录身份、版本、订单占用、幂等回执和流水。Shop 的本地数量是兼容旧功能的投影。
- `on_hand` 是仓内实物总数，含隔离库位 `HOLD`。`reserved` 是已占用未出库件数。`available` 只计正常库位且状态为 OK 的未占用数量。坏件可以单独上架。待检的好坏件均放入 `HOLD`，状态为 QUARANTINED，不参与分配或出库。验收后通过移库转正常。库位按名称区分，最多 80 字符，`HOLD` 大小写统一。
- 普通件按件数收发，盘点填某一库位的**实数**。盘亏、移库、转档、手工出库都不能动用订单占用。没有 SN 时，系统通过单据防重、库位、数量、占用和实盘调整核账，无法识别同一实物被不同单号重复登记。
- 追踪件每件一个 SN，按 PN 跨好坏档校验，首尾去空格，区分大小写，最长 100 字符。实物操作每次最多填 500 个 SN。盘点须给出库位的完整 SN 集合，差异需核实后逐件收发或移库。出库保留原 StockItem 并分配给统一客户 Shop。退回该 SN 必须先按原档收回 `HOLD`，再验收、转档或移库。
- 每次动作 1 至 399960 件，只有盘点可为 0。每档累计最多 20 亿件。期初每档最多一行，数量大于单次上限或追踪件超过 500 时需先处理线下对账，不能直接分次绑定。

## 服务契约

只在隔离内网提供服务。健康检查 `GET /healthz` 验证数据库连接，其他均为 `POST` JSON，携带 `Authorization: Bearer <SHOP_STOCK_TOKEN>`。请求体最多 1 MiB。业务 ID 为 UUID 字符串，数量和版本必须用 JSON 整数。字段以 [contract.py](shop_stock/contract.py) 为准，示例见 [verify.py](tests/verify.py)。

| 路径 | 输入与行为 |
| --- | --- |
| `/v1/bind` | `request_id, actor, pn_id, pn, good_sku_id, bad_sku_id, tracked` 和可选 `opening`。每档期初填 `sku_id, location, quantity, serials`。绑定、两档期初与流水一次提交，返回两档余额。已绑定 PN 禁止用新单号再次导入期初。 |
| `/v1/binding` | 只需 `pn_id, request_id`，等待同单号事务结束后核实原绑定并返回最新两档余额，未绑定返回空数组，绑定原单不符或缺失返回 409。查询不创建单据。 |
| `/v1/command` | `request_id, actor, sku_id, action, location, quantity, expected_version, notes`。移库加 `destination`，追踪件实物动作加 `serials`。返回 `request_id, replayed, balances`。转档同时返回两档余额。 |
| `/v1/balances` | `sku_ids` 每次最多 200 个，采用一致的只读快照，未绑定的 SKU 省略。余额含 SKU、追踪方式、版本、实存、占用、可售和库位明细。 |
| `/v1/history` | `sku_id` 和可选 `limit`，默认 50，范围 1 至 50。按最新流水优先，含操作人、时间、单号、备注、数量、前后实存和 SN。转档两侧均有流水，接收侧含 `from_sku_id`。 |

实物动作有 `receive`、`issue`、`count`、`transfer` 和 `regrade`。转档保持原库位。订单动作 `reserve`、`release`、`ship` 由 Shop 的订单服务发起，需全局唯一的 `reservation_id`，库位传空字符串，SN 传空数组。按稳定的 StockItem 主键顺序跨库位分配，固定实物行和数量，整条订单行释放或发货。不同业务动作分别使用不同请求号。

按 PN 加行锁，包含两个档位。成功单据号全局唯一。超时须使用**同一请求号和完全一致的内容**重试，原操作人、版本、数组顺序均要保留。已成功的单据先判重再验版本，返回当前余额。HTTP 409 的 `stale_version` 表示该操作未提交，应刷新并重新确认；`request_conflict` 表示同号异参，需核实原单。其他冲突包括占用不符、缺货和重复 SN。400/422 表示输入无效，403 表示凭据错误，404 表示未绑定。服务不可用或两库数量不符时请暂停相关 SKU 销售并按单号核对。

## 启动与运维

从仓库根目录执行 `docker build -t shop-inventree:local inventree`。启动容器前准备**独立的 PostgreSQL 数据库**，角色只需拥有该库。不要让上游通用 UI、REST API、其他任务进程或人工 SQL 直接写同一库存，否则会绕过订单占用和版本校验。

| 配置 | 用途 |
| --- | --- |
| `INVENTREE_DB_HOST`、`INVENTREE_DB_PORT`、`INVENTREE_DB_NAME`、`INVENTREE_DB_USER`、`INVENTREE_DB_PASSWORD` | 库存专用 PostgreSQL，镜像已指定 `INVENTREE_DB_ENGINE=postgresql` |
| `SHOP_STOCK_TOKEN` | 至少 32 个无空格可打印 ASCII 字符的随机密钥，Shop 端同值变量为 `INVENTREE_TOKEN` |
| `INVENTREE_ALLOWED_HOSTS`、`INVENTREE_SITE_URL` | 服务主机名，默认允许容器名 inventree 和本机健康检查 |
| Shop 端 `INVENTREE_URL`、`INVENTREE_ENABLED` | 默认根地址 `http://inventree:8000`，默认关闭。跨主机使用受保护的 HTTPS |

入口先运行 `manage.py migrate --noinput`，成功后才启动 Gunicorn。首次迁移预留几分钟，升级时单实例执行。容器仅在服务网络监听 8000，不映射到公网。只读运行需挂载可写的 `/home/inventree/data` 和 `/tmp`。备份时一起保存 Shop 数据库、库存数据库、InvenTree 数据目录和密钥。回退前先暂停所有写入，核对在途单据，按一致的时间点恢复两库和镜像。不要单独回退库存库或通过重建绑定补发未确认的单据。

## 离线集成测试

预先缓存下列两个镜像后，从仓库根目录执行最后一条命令。

```bash
docker pull inventree/inventree@sha256:f41bf1b301a50533a07a9d83450284b19cdde0a3e586e5f8048d0122e5d7521a
docker pull postgres:15
bash inventree/tests/run.sh
```

脚本在无外网的临时容器中从空 PostgreSQL 开始，使用 tmpfs，不挂载宿主数据。检查迁移、Gunicorn 健康、Django 端点、上游数据行、两档期初回滚与重放、库位和隔离、SN 退货、并发重复请求和两单争抢最后一件。退出后停止并清除临时容器。不要单独对业务库运行 `verify.py`。
