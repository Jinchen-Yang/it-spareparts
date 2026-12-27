# 坏件循环上电商契约 v2（商城侧）

状态：2026-11-12 冻结契约。只写文档。不改应用代码，不跑迁移，不配置凭据，不部署，不打开闲管家或闲鱼发帖。

对准的代码：

- 商城 `main` = `4bd7e78a`（含 #89）。计划不对准 `release/shop-prod-candidate`。
- itsp `main` = `39ec7547`。本文件只列出 itsp 必须改的出站和回执语义。不在商城仓库改 itsp，也不给 itsp 设计库存写入。

依据：2026-11-12《坏件循环：现有数据库关联、数量流转与设计方案（第三版）》；商城 #89 的真实接收代码。第三版表草图里 `unit_id` 改成可空的那一句，以本文件为准，不照做。itsp 侧 v1 全文在 itsp `docs/integrations/cycle-sell-intent-v1.md`。

实现步骤、测试和合并顺序见 [实现计划](../plans/2026-11-12-坏件循环商城侧实现计划.md)。请求和回执的金样例是 [cycle-sell-intent-v2-examples.json](cycle-sell-intent-v2-examples.json)，itsp 原样复制该文件。2026-11-12 交叉审核（itsp #532 `1a06c8d5` × 商城 #91 `e2c2bbf6`）之后，线路以本文件和这份金样例为准。

## 1. 已经定死的业务口径

1. 循环的唯一出口是本商城。修好的数量只加商城库存。itsp 只记「出口 = 电商」和件数，不把这批货写入 itsp 主库存、前置库或变卖台账。商城不调用、不发明任何 itsp 库存写入。
2. itsp 按维修结果整批 POST 卖出意向：`qty` 为 1–1000。今天 v1 和 #89 仍把 `qty` 冻在 1。幂等键仍是 `deliveryId`。同一投递重试不得把库存再加一遍。
3. 维修员提交的修好件数在 itsp 出站开关打开后自动推到商城，商城不再做主管审核。废品本期不卖，不得变成商城可售库存。
4. 本期作废一条 itsp 维修结果时，商城不自动减库存。自动冲销只留预留入口（第 7 节），本期不注册、不调用。已入库的数量按第 6 节手工盘点减。
5. 商城继续只用管理员页「维修可买」。商品列表、详情、手机复制文案不增加维修来源、供应商、残值或修理史。
6. 本期不做：闲鱼真实发帖（保持 `HeldPublisher`）、委外、SN、外部客户送修、售出回写。
7. 仍走 #89 的 `POST /api/integrations/cycle/sell-intents` 和现有六个请求字段。不另开第二条接收入口。
8. `CYCLE_SELL_TOKEN_SHA256` 为空或不是 64 位小写十六进制时，整个循环接收入口继续 404，不解析正文。不新增默认开启的开关。

## 2. 入站：卖出意向

### 2.1 地址、凭据、传输

`POST /api/integrations/cycle/sell-intents`

- 鉴权与 #89 相同，实现在 `require_cycle_sell`：配置项 `cycle_sell_token_sha256`（环境变量 `CYCLE_SELL_TOKEN_SHA256`）保存 itsp 明文 token 的 SHA-256。商城不保存明文。
- 空、空白或非 64 位十六进制：HTTP 404，`detail` 为 `not_enabled`。不解析正文。现有测试已钉住：正文即使不合法也是 404，不是 422。
- 已配置时要求 `Authorization: Bearer <token>`。token 为 32–256 位、无空白的可见 ASCII。摘要用 `hmac.compare_digest`。失败为 HTTP 401，`detail` 为 `credential_invalid`，并带 `WWW-Authenticate: Bearer`。
- 不接受员工登录态、目录 token、图库 token。
- 成功和业务回执都是 HTTP 200，`Cache-Control: no-store`。响应不压缩（应用没有 GZip 中间件；itsp 要求 `content-encoding` 为 identity，正文不超过 4 KiB）。
- 商城不主动回调 itsp。这一次 HTTP 响应就是成功或失败回执。

### 2.2 请求

六个字段，名字和类型都不变。`extra=forbid`。整数用严格类型，拒绝布尔和字符串。

| 字段 | v1 / #89（继续接受） | v2 |
| --- | --- | --- |
| `schemaVersion` | 整数 `1` | 整数 `2` |
| `deliveryId` | UUID | 同左。幂等键 |
| `unitId` | 正整数，1 … 2^63−1 | 同左。见下方语义 |
| `partId` | 正整数，1 … 2^31−1 | 同左。itsp `part_id`，不传 PN 字符串 |
| `conditionBucket` | `good` 或 `bad` | 只对 `good` 入库。`bad` 见第 2.6 节 |
| `qty` | 整数，只能是 `1` | 整数，1–1000 |

```json
{
  "schemaVersion": 2,
  "deliveryId": "550e8400-e29b-41d4-a716-446655440000",
  "unitId": 42,
  "partId": 101,
  "conditionBucket": "good",
  "qty": 5
}
```

线路上仍然只有这六个键，`unitId` 必填。数据库列保持 `NOT NULL`。商城不把它解释成旧的 `maintenance_cycle_unit.id`。itsp 把维修结果记录的整数 id 放进 `unitId`（结果表上的整数序列，或意图行里与该结果唯一对应的 bigint）。同一个 `deliveryId` 的每次重试都带同一个 `unitId`。维修记录的 UUID（`recordId`）只留在 itsp 内部，请求和回执都不得出现这个键。一个维修结果对应一条意图、一个 `deliveryId`、一个 `unitId`、一个 `qty`（修好件数）。

禁止出现 `recordId`、项目、客户、SN、供应商、残值、成本、价格、维修人、修理史、备注。这些键会在校验阶段得到 422，不写投递行，不加库存。

`schemaVersion=1` 且 `qty≠1`，或 `qty` 为 0、1001、非整数：422，不写投递行。422 正文沿用应用现有校验形状：`{"detail":[{"loc","msg","type"}]}`，不回显请求值。422 对 itsp 是终态：同一份正文不再重试。409（商品正在合并，或在手将超过上限）、5xx、超时、401、404 都可重试，退避后用同一个 `deliveryId` 再 POST。金样例里的 422 是多了 `recordId`；金样例里的 409 是合并进行中。

### 2.3 回执

回执键与 #89 完全相同。不增加 `qty` 或其他键。itsp 的回执模型是 `extra=forbid`，多一个键就会被它判成无效回执。

```json
{
  "schemaVersion": 2,
  "deliveryId": "550e8400-e29b-41d4-a716-446655440000",
  "unitId": 42,
  "partId": 101,
  "status": "applied",
  "blockCode": null
}
```

| 键 | 规则 |
| --- | --- |
| `schemaVersion` | 回显请求里的 1 或 2 |
| `deliveryId` / `unitId` / `partId` | 回显本次请求。身份不一致时也回显本次请求，状态为 `conflict` |
| `status` | `applied`、`unchanged`、`blocked`、`conflict` |
| `blockCode` | 只有 `blocked` 时非空。`applied`、`unchanged`、`conflict` 必须是 JSON `null` |

itsp 今天的解析器对非 `blocked` 状态要求 `blockCode` 为空，否则整份回执无效。废品拒绝因此用 `conflict` + `blockCode: null`，不发明新的回执字段。

| status | 含义 | 库存 |
| --- | --- | --- |
| `applied` | 这个 `deliveryId` 第一次入账成功 | 好件（v1 也可能是坏件）在手 `+ qty`，只加这一次 |
| `unchanged` | 该投递已经 `stock_applied=true` | 不再加。商城只在这一条件下返回 `unchanged` |
| `blocked` | 条件不够，行留下，下次同一正文可再试 | 不加 |
| `conflict` | 身份对不上、商品已合并或停用，或 v2 收到 `bad` | 不加，也不改掉已经入账的数量 |

`unchanged` 只在这个 `deliveryId` 已经加过库存时返回，也就是行上 `stock_applied=true`。库存还没加过的重放，包括上一次是 `blocked` 的重放，按当前目录和经办人重新判断：条件齐了就返回 `applied` 并加一次库存，不会返回 `unchanged`。管理员保存经办人时会先把缺经办人的行入账（第 4 节）；itsp 下一次 POST 得到 `unchanged`，是因为库存已经加上，不是因为上一张回执曾经是 `blocked`。

### 2.4 幂等和身份

1. 以 `deliveryId` 为主键插入。冲突则不覆盖，再 `SELECT … FOR UPDATE` 锁住这一行。
2. 第一次收下的身份是 `schemaVersion + unitId + partId + conditionBucket + qty`。重放必须五者全同。
3. 五者全同且已入账：`unchanged`，不写第二笔流水，不再调用 `ListingPublisher`。
4. 五者全同且未入账：按当前目录和经办人再试一次，成功则 `applied`。
5. 任一身份不同：返回 `conflict`，`blockCode` 为 null。不改已保存的那一行，不加库存，也不把已入账的数量改成新数量。
6. 两笔并发的同一 `deliveryId`：一笔 `applied`，一笔 `unchanged`，在手只加一次 `qty`。
7. 库存流水的第二道门是 `stock_txn.external_reference` 唯一约束，值等于 `deliveryId` 的字符串。同一投递不能插入第二笔 `kind=in`。

itsp 在第一次发送之后不得修改这五个身份字段。数量填错时作废未送出的意图，换一个新的 `deliveryId` 再送。不要复用旧 `deliveryId`。

一个维修结果只生成一个 `deliveryId`。商城只按 `deliveryId` 去重，不按 `partId + qty` 去重。同一结果若再发一个新的 `deliveryId`，商城会再加一次库存。禁止这件事是 itsp 的约束（一条维修记录对应一条意图）。

### 2.5 对上哪个商品、加哪一行库存

不按 PN 字符串匹配，不查商城别名，不新建商品。顺序与 #89 的 `_apply` 相同，数量从写死的 1 改为投递上的 `qty`。

1. 读 `catalog_part_link`，主键 `('itsp', partId)`。
2. 没有链接，或 `pn_id` 为空：`blocked` / `missing_catalog_identity`。不插入 `pn`、`sku`、流水、合帖。
3. 链接 `status=merged`：`conflict`。不顺着合并目标去加库存。
4. 链接 `active` 后读 `pn`。商品不存在、`catalog_active` 为假，或 `merged_into_id` 非空：`conflict`。
5. `cycle_sell_setting.operator_user_id` 为空：`blocked` / `missing_operator`。行留下。
6. `lock_writable_pns` 锁商品。正在合并（存在 `PnMergeReservation`）时抛出 HTTP 409，整个事务回滚，投递行也不留下。409 可重试：itsp 退避后再 POST 同一个 `deliveryId`。合并预留取消后，这一笔可以 `applied`。
7. 锁内再读一次链接。链接消失，或 `pn_id` 不再是刚锁住的商品：`blocked` / `missing_catalog_identity`。链接变成 `merged`：`conflict`。两种都不加库存。
8. 锁 `sku`，条件是 `pn_id` 加上 `grade = conditionBucket`。没有这行 SKU：`blocked` / `missing_catalog_identity`。商城不创建 SKU。目录导入会给 active 的 part 备好件、坏件两条零库存 SKU；导入还没跑到时，就停在这一步或第 2 步。
9. 入账在同一事务：`sku.qty_on_hand += qty`，`stock_revision += 1`。在手超过 `MAX_QUANTITY`（2_000_000_000）时 `_change` 抛 HTTP 409，整笔回滚。`qty` 本身最大 1000，只有在手已经贴近上限才会撞上。
10. 插入一条 `stock_txn`：`kind=in`，`qty` 等于本笔件数，`balance_after` 为加完后的在手，`reason` 固定「维修循环入库」，`operator_id` 为商城经办人，`external_reference` 为 `deliveryId`，`origin` 只有 `{"source":"维修"}`。不写供应商、残值、修理史、项目、客户、SN、itsp 填写人。
11. `cycle_sell_listing` 按 `(part_id, condition_bucket)` 唯一。没有就插入，`status=buyable`，`publish_status` 为 `HeldPublisher` 返回的 `held`。已有则仍标记可买，并更新 `sku_id`。合帖表不保存数量。
12. `ListingPublisher.publish` 的 `qty` 是本笔件数，不是加完后的在手总数。本期唯一实现是 `HeldPublisher`：记在进程内存里并返回 `held`，不发 HTTP。重放已入账的投递不再调用它。

v1 请求的 `bad` 仍加到坏件 SKU，并把该坏件合帖标成可买。这是 #89 已经落地的行为，本契约不收回。新的 itsp 发送方不得用 v1 送废品或坏件。

### 2.6 废品

v2 的 `conditionBucket=bad`：正文合法，HTTP 200，`status=conflict`，`blockCode=null`。保存投递行，`stock_applied=false`。不加在手，不建合帖，不写流水。同一正文再来仍是 `conflict`。

itsp 把 `conflict` 标成 `failed` 并不再自动重试。因此废品被拒后不会每 5 秒打一次商城。itsp 本期本来就不发送废品；这里是商城侧的门，防止废品被记成可售库存。

### 2.7 未知 PN

没有 `('itsp', partId)` 的 active 链接，或链接在但对应好坏件 SKU 不存在：200，`blocked` / `missing_catalog_identity`。不创建商品。目录稍后导入后，itsp 用同一 `deliveryId` 和同一身份重放，可以 `applied`。

已合并或已停用的商品是 `conflict`，itsp 停止重试。之后即使取消合并，这个 `deliveryId` 也不会自动入账。要入账必须由 itsp 换新的 `deliveryId`。商城本期不调用 requeue 去叫醒它。

### 2.8 HTTP 与业务码

| 条件 | HTTP | 结果 | 是否留下投递行 | 是否加库存 |
| --- | --- | --- | --- | --- |
| token 未配置或格式不对 | 404 `not_enabled` | 无回执 | 否 | 否 |
| token 错误 | 401 `credential_invalid` | 无回执 | 否 | 否 |
| 字段缺失、多余、类型错、`qty` 越界、v1 的 `qty≠1` | 422 | 无回执 | 否 | 否 |
| 商品正在合并 | 409 | 无回执，事务回滚 | 否 | 否 |
| 在手将超过上限 | 409 | 无回执，本次事务回滚 | 本次新插入的行不留下；此前已提交的行还在 | 否 |
| 同一身份第一次入账 | 200 | `applied` | 是 | 加 `qty` |
| 同一身份已经入账 | 200 | `unchanged` | 是 | 否 |
| 无目录身份或无 SKU | 200 | `blocked` / `missing_catalog_identity` | 是 | 否 |
| 未填经办人 | 200 | `blocked` / `missing_operator` | 是 | 否 |
| 身份不一致、已合并、已停用 | 200 | `conflict`，`blockCode` null | 第一次的行保持原样 | 否 |
| v2 且 `bad` | 200 | `conflict`，`blockCode` null | 是，且永不入账 | 否 |

`blocked` 的 `blockCode` 本期只有 `missing_catalog_identity` 和 `missing_operator`。不返回 v1 文本里的 `missing_formal_image`、`missing_category_mapping`、`missing_list_price`、`publish_disabled`、`publish_api_missing_stock_update`。#89 的口径是：目录身份和经办人齐了就入库并标成可买，标价可以空着，闲管家只记录。v2 沿用这个口径，不把缺图、缺类目、缺标价或未开 live 当成拒绝入库的理由。

重试：422 终态，不重试。409、5xx、超时、401、404 退避后重试。`blocked` 按 itsp 已有的 5 分钟 / 15 分钟 / 1 小时 / 6 小时。`conflict` 不自动重试。v1 的 `schemaVersion=1`、`qty=1` 继续接受并入账。v2 的 `bad` 是 `conflict`，废品不会变成可售库存。

## 3. 管理接口

都在 `/api/cycle-sell`，要管理员会话（`AdminDep`）。非管理员 HTTP 403。与集成 token 无关。`Cache-Control: no-store`。页面路由 `/cycle-sell` 只对管理员开放，导航放在管理员的「维修可买」。

| 方法 | 路径 | 作用 | v2 是否改动 |
| --- | --- | --- | --- |
| GET | `/api/cycle-sell/settings` | `{ operator_user_id }` | 不改 |
| PUT | `/api/cycle-sell/settings` | 选择仍在使用的账号。停用或不存在的账号 422「请选择一个仍在使用的账号」 | 行为见第 4 节，入账数量改为该投递的 `qty` |
| GET | `/api/cycle-sell/deliveries` | 分页，`page` 从 1 到 10000，`page_size` 1–100，默认 50。按 `created_at` 倒序、`delivery_id` 次序 | 每一项增加 `qty`（本笔件数） |
| PUT | `/api/cycle-sell/price` | `{ part_id, condition_bucket, list_price_cents }`。合帖还不存在则 404「这件货还没有入库」 | 不改。空标价仍然可买 |

投递列表继续只给管理员。现有字段保留：`delivery_id`、`part_id`、`condition_bucket`、`pn_display`、`qty_on_hand`、`buyable`、`list_price_cents`、`publish_status`、`status`、`block_code`。新增的 `qty` 是这一笔意向的件数。`qty_on_hand` 仍是该 SKU 的当前在手，里面可以有 Excel 入库和其他流水，不能把它说成「只来自维修的数量」。

列表不增加供应商、残值、修理史、项目、客户、SN、itsp 填写人、返还行。商品 `GET /api/pn` 和详情不增加这些字段，也不增加循环投递。

库存流水页沿用现有 `GET /api/inventory/sku/{sku_id}/ledger`。登录员工能看到 `reason=维修循环入库` 和商城经办人 `operator_id`。这是 #89 要求写明的入库来源，不是修理史。该接口的响应模型本来就不含 `origin` 和 `external_reference`，v2 不把它们加进商品或流水的对外字段。

## 4. 成功和失败如何回到 itsp

本期没有商城发往 itsp 的 webhook。成功、可重试的阻塞、需要人工的冲突，全部体现在第 2.3 节的 HTTP 回执里。itsp `SellIntentWorker` 在发 HTTP 前就结束自己的事务，15 秒内读完回执，再用租约 CAS 落库。回执丢失时 itsp 会重试；商城按 `deliveryId` 保证至多入账一次。

经办人补齐是 #89 已经实现、并且测试钉住的行为，v2 保留：

- 投递先因 `missing_operator` 停下，库存未加。
- 管理员 `PUT /api/cycle-sell/settings` 成功时，同一事务里把所有 `stock_applied=false` 且 `block_code=missing_operator` 的投递入账。锁这些行时按 `delivery_id` 排序。
- 入账数量是每一行自己的 `qty`，不是 1。
- itsp 下一次 POST 同一正文时得到 `unchanged`。
- 若其中一笔在锁内遇到正在合并的商品，整个保存经办人的事务回滚，经办人和库存都不变。管理员再保存一次。

因此「填上经办人之后要等 itsp 再 POST 才入库」不是当前代码。实现时不要改成那样。

## 5. 现有三条 itsp 入站回调

itsp 已实现、且凭据为空就 404 的三个入口（itsp `cycle_sell_inbound`，v1 第 10 节）本期商城一个都不调用。商城配置里也没有回调明文 token，本期不新增该配置。

| itsp 入口 | 载荷 | 本期 |
| --- | --- | --- |
| `POST /api/integrations/cycle/requeue` | 只有 `{"deliveryId"}` | 不调用。itsp 自己的 blocked 退避（5 分钟 / 15 分钟 / 1 小时 / 6 小时）会重试。丢掉一次 requeue 只影响快慢 |
| `POST /api/integrations/cycle/mark-sold` | `schemaVersion`、`deliveryId`、`shopOrderLineId`、`qty` 只能为 1 | 不调用。商城没有订单行。一件意向代表 N 件时，这个 `qty=1` 的售出回调对不上数量 |
| `POST /api/integrations/cycle/revert-sold` | 与 mark-sold 相同 | 不调用。它把 itsp 单位从已售改回「到商城」，不减商城库存，也不是维修结果作废 |

以后若目录导入刚补上身份，商城可以再考虑对仍处于 `missing_catalog_identity` 的投递调用 requeue，用来提前重试。那不是本期。不得在 `set_operator` 之后调用 requeue：库存那时已经加上，再催 itsp 只会更快收到 `unchanged`。

售出回写留到以后。届时要另写契约，不能把 v1 的 mark-sold / revert-sold 直接套到 `qty>1` 的投递上。

## 6. 本期作废：手工减库存

商城没有作废接口，也不自动减库存。itsp 取消自己的发送任务，只让 worker 不再 POST，不会删掉商城已经收下的投递行。按这一行当时的状态收尾。自动冲销仍然不启用。

| 商城上这一笔 | 以后保存经办人 | 作废怎么收尾 |
| --- | --- | --- |
| 「维修可买」里没有这个 `deliveryId` | 不会入账 | itsp 在作废的同一事务里取消还没发出的意图，并且不要换一个新的 `deliveryId` 再发。管理员确认列表里没有这一笔之后，作废可以结束 |
| `buyable` 为真，已经入账 | 不会再加一次 | 立刻按第 6.1 节把本笔件数减回，然后才能勾选「商城已手工减库存」 |
| `blocked` / `missing_operator`，`buyable` 为假 | 会入账，不需要 itsp 再 POST | 勾选保持未勾。步骤在第 6.2 节。取消 itsp 重试仍然要做，但取消之后这行还在 |
| `blocked` / `missing_catalog_identity`，或 `conflict` | 不会入账。`set_operator` 只处理 `missing_operator` | itsp 不得再 POST 这个 `deliveryId`。管理员确认 `buyable` 仍为假、并且 itsp 不会再发之后，作废可以结束。若后来还是入账了，先按第 6.1 节减回，再勾选 |

「商城已手工减库存」只表示两件事之一：这笔从未被商城收下，且 itsp 不会再发；或者这笔已经入账，并且随后的盘点已经把本笔件数减掉。`missing_operator` 的行在仍然 `blocked` 时两条都不成立，因为下一次保存经办人会把库存加上。第 6.2 节的手工收尾保留。

启用前置：itsp 打开出站之前，商城必须已经配好经办人（`cycle_sell_setting.operator_user_id` 指向一个仍在使用的账号）。这样正常发送不会先落到 `missing_operator`。第 6.2 节仍适用于开关打开前已经收下的缺经办人行，以及经办人后来被清空时新收下的行。

### 6.1 已经入账时怎么减

人在商城用现有盘点：

`POST /api/inventory/sku/{sku_id}/adjust`

```json
{
  "quantity": 12,
  "expected_revision": 3,
  "reason": "维修循环手工作废 550e8400-e29b-41d4-a716-446655440000"
}
```

- `quantity` 是减完以后的在手绝对数，不是要减的件数。登录员工都能调用（现有库存接口，不限于管理员）。
- `expected_revision` 必须等于当前 `sku.stock_revision`，否则 409「库存已被修改，请刷新数量后重新盘点」，库存不变。
- 减完小于 0 时 409，库存不变。在手已经因为商城外售出而小于本笔件数时，把绝对数改成实有数量，并在原因里写明，不能减成负数。
- 流水 `kind=adjust`，`qty` 为差额。这条流水没有 `external_reference`，所以重复提交会再减一次。操作者要按当前在手计算绝对数。
- 原因以「维修循环手工作废 」开头，后面写上每个要减的 `deliveryId`。不写供应商、残值、修理史。
- 库存流水页不返回 `external_reference`。核对时用「维修可买」上的 `delivery_id` 和本笔 `qty`，加上这条原因里的 `deliveryId`，以及减完后的在手。
- 盘点减回之后，合帖仍可能显示可买。可买表示这行曾经入账，不表示在手还含着这批件数。
- itsp 上的勾选是人工声明。商城不提供接口让 itsp 核对这笔盘点是否发生，本期也不读取该勾选。

### 6.2 已经收下、但还卡在缺经办人

`set_operator` 会在同一次保存里，把所有 `stock_applied=false` 且 `block_code=missing_operator` 的行入账，不区分这行在 itsp 是否已经作废，也不再等一次 POST。作废当时这笔还没有入账，没有件数可减；保存经办人之后才会出现可售库存。

1. 作废时从「维修可买」抄下 `delivery_id`、本笔 `qty` 和当前在手。itsp 勾选保持未勾。同时取消 itsp 上还要重试的发送。
2. 下一次保存经办人的人带着这份清单。保存会把作废行和仍有效的缺经办人行一起入账。有效行保留。
3. 保存成功后，对作废行涉及的每个 SKU 做一次第 6.1 节的盘点。绝对数量 = 保存后的在手 − 这些作废行的 `qty` 之和。同一个 SKU 上的多笔作废并成一次减法，原因里列出每个 `deliveryId`。
4. 再看「维修可买」和库存流水：在手已经减回，流水里有「维修循环手工作废」以及这些 `deliveryId`。作废行这时可以仍显示可买，按第 6.1 节理解。
5. 第 3、4 步做完，才在 itsp 勾选。在此之前作废不算处理完毕。

商城看不到 itsp 的作废。一个 itsp 仍视为有效的 `deliveryId` 会照常入账。请求已经在途、提交成功的，按已经入账处理。

## 7. 预留：以后的自动冲销

本期不注册路由，不减库存，不配置新凭据。以后做自动冲销时走下面这一条，不再另开路径。方向是 itsp 调用商城，与卖出意向相同；商城不回调 itsp，也不为此做发件箱。

`POST /api/integrations/cycle/reversals`

凭据与卖出意向相同（`CYCLE_SELL_TOKEN_SHA256`）。挂到同一路由上时，token 为空同样 404 且不解析正文。

```json
{
  "schemaVersion": 1,
  "reversalId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "deliveryId": "550e8400-e29b-41d4-a716-446655440000",
  "partId": 101,
  "qty": 5
}
```

只许这五个键。`reversalId` 是幂等键。`qty` 为 1–1000，且必须等于原投递的 `qty`。

将来实现时的回执仍只用卖出意向那六个回执键（`unitId` 回显原投递的 `unitId`），以免再造一种响应：

| 条件 | status | blockCode | 库存 |
| --- | --- | --- | --- |
| 原投递已入账，身份和 `qty` 一致，在手足够，这个 `reversalId` 第一次成功 | `applied` | null | 在手减 `qty` |
| 这个 `reversalId` 已经减过 | `unchanged` | null | 不再减 |
| 在手不足 | `blocked` | `insufficient_stock` | 不减，也不部分减 |
| 没有原投递、原投递未入账、part 或 qty 不一致 | `conflict` | null | 不减 |

减库存的流水继续用 `kind=adjust`，不新增流水类型。`qty` 为负数，`external_reference` 为 `reversal:` 加上 `reversalId`，`reason` 固定「维修循环冲销」，`origin` 仍只有 `{"source":"维修"}`。原入库流水的 `external_reference` 保持为 `deliveryId`，两笔因此可以并存。

这条预留不是 mark-sold，也不是 revert-sold。

## 8. 重试、去重、部分批次

发件箱在 itsp，不在商城。今天是 `maintenance_cycle_sell_intent` 的租约、重试和回执；改成按维修记录发送后，仍由 itsp 的 worker 负责待发、租约和退避。商城不做发送队列。

| 发生了什么 | 商城 | itsp 应看到的结果 |
| --- | --- | --- |
| 商城已提交，响应在路上丢了 | 行上 `stock_applied=true` | 重试得到 `unchanged`，库存只加过一次 |
| 报文 422 | 不留行 | 终态，同一份正文不重试 |
| 商品正在合并的 409 | 不留行 | 可重试。退避后再 POST 同一个 `deliveryId`，合并结束后可以 `applied` |
| 商城事务回滚（409、进程中断） | 没有入账 | 重试得到 `applied` |
| itsp 在收到 `applied` 之前租约过期，另一个 worker 再 POST | 第二笔看到锁和 `stock_applied` | 一笔 `applied`，一笔 `unchanged` |
| 目录身份还没有 | `blocked` / `missing_catalog_identity` | 按 blocked 退避；身份出现后同一 `deliveryId` 可入账 |
| 经办人还没有，之后管理员保存了经办人 | 保存时入账，包括当时已在 itsp 作废、但行仍是 `missing_operator` 的投递 | 下一次 POST 为 `unchanged`。作废的那几笔按第 6.2 节在同一次操作里减回 |
| 一次维修结果拆成多条 HTTP | 每条 `deliveryId` 各算各的 | 商城不会把它们合成一批，也不会自动合并重复件数 |
| 一个 POST 里的 `qty` | 一个事务里全部加上或全部不加 | 不存在「加上 3 件、剩下 2 件失败」 |

本期没有「一个 HTTP 里带多条意向」的批量接口。一条维修结果一次 POST，正文里的 `qty` 就是整批件数。itsp 若有 10 条结果，就是 10 次独立 POST；其中 3 次失败不影响另外 7 次已经入账的数量。不要把修好 N 件再拆成 N 次 `qty=1`，同时又发一次 `qty=N`。

回调失败：本期没有商城回调，所以不存在回调失败后的补偿队列。卖出意向的响应失败由 itsp 重试覆盖。预留冲销若将来启用，也由 itsp 的出站重试覆盖，商城只保证 `reversalId` 至多减一次。

## 9. itsp 必须改的契约，以及和 v1 的兼容

对照 itsp `39ec7547` 的 `backend/app/services/cycle_sell_delivery.py` 和 v1 文档。下面是商城已经能观察到的差异，不是对 itsp 内部表的设计。

itsp 发送方要改：

1. 新 worker 发送 `schemaVersion=2`，`qty` 为该维修结果的修好件数（1–1000），`conditionBucket` 固定 `good`。不发送废品，不发送项目、客户、SN、供应商、残值、价格、人员。
2. 一个维修结果一个 `deliveryId`。不要对同一结果再发 N 条 `qty=1`。旧的按件 worker 和新的按结果 worker 不得同时对同一批货发送。
3. 线路身份仍是六个键里的 `unitId`（正整数）。它取维修结果记录的整数 id，对一个 `deliveryId` 稳定。`recordId` UUID 只留在 itsp 内部，不上线路。五个身份字段发送后不可变。
4. 回执模型接受 `schemaVersion` 1 和 2，仍然 `extra=forbid`。商城不增加回执字段。
5. `BLOCK_CODES` 加入 `missing_operator`。今天这个码不在集合里，worker 会把 #89 的正常阻塞判成 `invalid_receipt`，意图停在 pending，每次数秒到一小时再试，而不是按 blocked 的 5 分钟档退避。
6. 商城的 `unchanged` 不变量：只在该 `deliveryId` 已经加过库存时返回；只是 `blocked`、库存未加的重放会重新判断，条件齐了返回 `applied`。itsp 在回显身份一致时，把 `unchanged` 视为已送达，不再要求先前 `receipt_status=applied`。今天的 R9 会把「先 `blocked`、经办人补齐后已入库、再收到 `unchanged`」判成无效回执并一直重试。入库流水恰好一笔，`external_reference` 为 `deliveryId`，`qty` 等于投递 `qty`。
7. `conflict` 且 `blockCode` 为 null 时维持今天的行为：`failed`，不自动重试。v2 废品走这条。
8. 422 是终态，同一份正文不重试。409、5xx、超时、401、404、超过 4 KiB、压缩正文，退避后重试。422 不是业务冲突码，也不会留下投递行。
9. 作废时，尚未被商城收下的意图在同一事务取消，并且不要换新的 `deliveryId` 再发。已经入账的不调用商城减库存，人按第 6.1 节盘点后再勾选。已经得到 `blocked` / `missing_operator` 的，取消 worker 不够：商城行会在以后保存经办人时入账。勾选保持未勾，直到第 6.2 节的盘点做完。不调用第 7 节的预留路径。
10. `SHOP_CYCLE_SELL_ENABLED` 保持关闭，直到商城 v2 接收端已经部署在 itsp 所指向的环境，并且该环境已经保存经办人。对着只接受 `schemaVersion=1` 的商城发送 v2 会得到 422；422 是终态，不会一直重试，这些意向会直接失败。

兼容关系：

| 组合 | 结果 |
| --- | --- |
| 旧 itsp（v1，`qty=1`，`schemaVersion=1`）→ 商城 v2 | 继续入账 +1。这是要保留的兼容 |
| 新 itsp（v2）→ 只含 #89 的商城 | 422，终态，不加库存，也不再重试。所以先部署商城接收端并配好经办人，再允许 itsp 发送 v2 |
| 新 itsp → 商城 v2，但 itsp 未改第 5、6 条 | 缺经办人时被当成无效回执；经办人补上后 `unchanged` 仍被拒绝，库存已加、itsp 却不停重试 |
| v1 的 `bad` → 商城 v2 | 仍会给坏件 SKU 加 1 并标成可买。新发送方不得使用这条路径送废品 |
| 同一 `deliveryId` 先 v1 后 v2，或两次 `qty` 不同 | `conflict`，不改已入账数量 |

v1 第 4 节「缺正式图、类目、标价或 live 未开就不入库」不适用于 #89，也不适用于本契约。那些 `blockCode` 商城不返回。v1 第 8、9 节的售出分配、超卖和订单枚举本期不做。

发布开关：不实现 v1 里的 `off` / `dry_run` / `live`、allowlist、`SHOP_CYCLE_PUBLISH_LIVE_CONFIRM`。`main.py` 继续只装配 `HeldPublisher`。代码合并和测试通过都不等于发帖，也不等于打开投递。

## 10. 扩展点

| 以后要做的事 | 落点 | 本期 |
| --- | --- | --- |
| 作废后自动减商城库存 | 第 7 节 `POST /api/integrations/cycle/reversals` | 不注册 |
| 闲鱼真实发帖 | 替换 `ListingPublisher` 的实现。库存事务提交后再读 `sku.qty_on_hand` 作为绝对数量；本笔 `ListingRequest.qty` 不是闲鱼库存。不得在持有库存事务时发 HTTP | 只有 `HeldPublisher` |
| 废品记成不可售档案 | 新的商城表或状态。不得复用 v2 的 `bad` 入账，也不得把坏件 SKU 标成 `buyable` | 不做。v2 的 `bad` 只返回 `conflict` |
| 一个 HTTP 多条意向 | 新端点。不得塞进现有六个字段的正文 | 不做。现在是一次 POST 一条意向，件数在 `qty` |
| 售出回写 | 新契约。v1 mark-sold 的 `qty=1` 不能代表本笔 N 件 | 不做 |
| 目录身份补齐后提前重试 | 可选调用现有 requeue | 不做。靠 itsp 退避 |
| Excel 再导入同一批货 | 现有导入没有 `deliveryId`，不能和循环投递自动对账 | 本期不拦 Excel。同一批货不要再导一次；这是操作约定，不是新接口 |

`HeldPublisher` 在库存事务之内被调用，只写内存，失败不会碰网络。换成真实客户端之前必须先把调用移到事务提交之后。本期不要为了「留扩展」在事务里加网络。
