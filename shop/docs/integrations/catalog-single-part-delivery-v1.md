# 单 PN 创建后的目录投递 v1

决策: 无（D-36 自动发布的技术实现，见 `docs/09` §0；不改变业务口径）

状态：2026-10-29 候选，未合并、未部署。配对为[ITSP #494](https://github.com/Jinchen-Yang/it-spareparts/pull/494)与[商城 #86](https://github.com/Jinchen-Yang/spareparts-shop/pull/86)，本隔离性能线程保持Draft，只交付候选PR，不执行合并或部署；由总监督最终复核后转Ready并交接管主会话。

itsp 新 PN 在原建档事务中写持久 outbox，事务提交后由独立消费者投递。
商城接收通知后按原 `partId` 拉取当前源快照，不以事件产生时的旧内容建档。
批量导入及现有定时任务继续作为补偿路径。

## 请求和回执

`POST /api/integrations/catalog/parts/sync`，Bearer 使用单独目录通知凭据。
商城只保存它的 SHA-256，不复用图库集成凭据，也不接受员工登录态。

```json
{"schemaVersion":1,"deliveryId":"afdd1197-f913-4d53-a8c8-f55a2207fa00","partId":17}
```

仅接受上述三个键；schemaVersion 必须是整数 1，partId 是 1 至 2^63−1 的整数，
不接受布尔或字符串代替整数，deliveryId 必须是 UUID。

200 回执只包含四个键：

```json
{"schemaVersion":1,"deliveryId":"afdd1197-f913-4d53-a8c8-f55a2207fa00","partId":17,"status":"applied"}
```

status 为 `applied`、`unchanged` 或 `conflict`。人工保护导致的冲突返回
`conflict` 并保留原目录冲突记录，投递方必须进入可观测待核状态，不能把任意 200
当作发布成功。相同 UUID 与身份重放返回首次回执；相同 UUID 用于不同身份返回 409。
回执与目标镜像在同一数据库事务提交，失败均回滚。重放已确认回执不再访问上游。

未开启/未配置有效凭据为 503；凭据错误为 401；请求格式错误为 422。
源身份缺失、源不可用或格式无效、数据库锁等待超过 2 秒/事务失败返回安全的 503，
不保存成功回执，投递方持久重试。接口不回传上游正文、SQL 参数或任何密钥。
接收端预读回执与应用事务均设单条 SQL 5 秒上限；`/by-ids` 的完整 HTTP 读取有
8 秒总墙时预算，持续到达小块数据也不能无限续时。旧 `/resolve`、`/snapshots`
读取策略保持不变，HTTPS 及证书校验不放宽。

## 当前快照与并发

商城沿用独立的 `ITSP_CATALOG_URL` 与 `ITSP_CATALOG_TOKEN` 调用：

`POST /api/integrations/resale/parts/by-ids`，body `{"partIds":[17]}`。
源返回 `{"schemaVersion":1,"items":[...]}`，每项与既有 `/list` 同形。
缺失 ID 被省略时商城按可重试失败处理；merged 保留原身份和直接合并目标，
不把墓碑重定向为另一身份。只按既有字段白名单投影，不引入价格、库存或销售聚合。

HTTP 读取在数据库事务外；接收端随后取得与批量导入相同的 advisory lock，
再复核持久回执、预锁商品并复用 `apply_catalog_items`。`/changes` 的 `apply_detail`
及每日 `/resolve`、`/snapshots` 的 `sync_catalog` 同样先取得此事务锁，再读取映射和
锁定商品；尚无 link 或尚无源快照身份的首次绑定也串行化。收到旧源版本时只刷新
映射的 last_seen_at 并回执 unchanged，不改变已有更高版本的镜像、冲突或商品。
批量的快路径与逐行路径都执行此版本保护，因此先读后到的旧全扫页也不能覆盖新通知。
`updatedAt` 必须是带时区时间；比较的是源版本，而非投递顺序或本机收到时间。

三个入口共用同一比较函数：只比较同一 itsp `part_id` 的映射源时间和已锁快照中的
`upstream_updated_at`／`pn_master_version`，拒绝更旧或缺失源版本的覆盖。每日读取的
未找到／失败响应没有源版本，必须在锁后证明取数前的商品身份/版本与映射身份/状态/
版本均未变化，才可沿用原有处理；不能仅凭 `fetch_started_at` 或 `list_seen_at` 判断。
带已绑定身份的每日 exact 响应不得切换成另一 part_id，`apply_detail` 也验证请求身份。

不推进或重置全量水位，不触发全扫，不创建研究任务，不写库存数量流水。
新 active 身份仅按既有规则建好/坏两条零库存 SKU；人工字段、人工停用、历史图库
和有业务历史的墓碑继续受现有保护。纯墓碑只建映射，不自动搬库存或跟随合并。

## 接管主会话统一启用与回退

D-0048《售前发布接管与保守收口》及现有交接已授权01a188b2主会话统一集成发布，不需再次向用户请求授权。本隔离性能线程不执行以下生产步骤；接管主会话按已获授权先完成ITSP #492合入main、性能候选严格同步main及迁移单head合流，再按仓库规程备份、验证并统一发布。这是获准的正式集成，不是携入未批准实验。

1. 先发布商城接收端并升级至 `0027_catalog_delivery_receipt`，保持
   `CATALOG_SYNC_ENABLED=false`；再发布 itsp `/by-ids` 与 outbox 消费者。
2. 运维配置独立凭据：商城 `CATALOG_SYNC_TOKEN_SHA256`、itsp 明文通知 token；
   同时核对商城只读 catalog URL/token 可调用 `/by-ids`。不要把凭据放入 PR 或日志。
3. 合成环境验收完成后，先开商城 `CATALOG_SYNC_ENABLED=true`，再单独启用 itsp
   通知消费者。批量 `CATALOG_IMPORT_ENABLED` 与其 cursor 不调整。
4. 核对 outbox 待发/失败/冲突、接收回执及目标 PN；禁止用业务写入或全扫作性能探针。
   本机合成结果不代表生产端到端时延，生产效果须另有受控实测。
5. 回退时先停用投递消费者，再关闭商城通知入口。保留回执表可避免重启重复投递；
   如必须 downgrade 到 0026，只删除回执表，已镜像的 PN、SKU、映射和批量水位保留。
   降级会丢失投递去重记录，恢复后可依源版本幂等重放；不允许借回退删除商品/库存历史。

## 验证边界

`backend/tests/test_catalog_delivery.py` 覆盖严格配对信封、独立认证、默认关闭、
持久重放/ID 碰撞、并发投递、提交失败回滚、不可用后的重试、当前墓碑、人工保护、
全量水位/库存/AI 不变、延迟通知、旧全扫页（快路径和逐行）、迁移升降升。
`test_catalog_mirror_ordering.py` 通过事务提交屏障和实际 PostgreSQL 锁等待覆盖三个
入口交错、首次绑定、过期 exact/not_found/失败、墓碑仅更新映射的情形；改名详情读取
失败只返回上游成功回执及 `stale_snapshot=true`，不以部分结果写回本地镜像。
验证仅允许指定开发机或 CI 的合成数据；测试记录见[本轮交接](../handoff/2026-10-29-单PN目录通知候选.md)，不代表生产已提速。
