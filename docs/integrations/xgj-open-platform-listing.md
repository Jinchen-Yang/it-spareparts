# 闲管家官方开放平台挂牌契约

## 入口与开关

管理员从「更多 → 库存上架」打开页面。商城库存和店铺在售使用不同读源。商城库存按本地 SKU 展示 PN、好坏件、描述、图库、在手量和最近一次挂牌任务。店铺在售通过官方商品查询回读，按配置的店铺账号和在售状态过滤，只返回商品展示字段。

- `XGJ_OPEN_API_READ_ENABLED` 默认 false。开启后可用 AppKey、AppSecret 和店铺账号查看在售，或运行 `python -m app.xgj.open_worker --sync-categories` 同步类目。
- `XGJ_OPEN_API_ENABLED` 默认 false。开启写入还需发货区划、运费和可供闲管家抓取的 HTTPS 图库前缀。任务需要独立 worker，生产模板通过 Compose 的 `xgj` profile 显式启用。
- 账号与凭据来自运行时配置。商品调用仅走 `open.goofish.pro` 官方网关。此前 #94 的实验桥接为独立历史路线，本候选由官方链路替代。存量映射和任务用于核对并保留远端身份，官方 worker 仅处理官方路由任务。

## 商城 API

| 接口 | 行为 |
| --- | --- |
| `GET /api/cycle-sell/inventory` | 分页搜索库存和本地挂牌状态。|
| `GET /api/cycle-sell/categories` | 读取本地快照中的官方闲鱼叶子类目。|
| `GET /api/cycle-sell/store-listings` | 回读目标店铺在售商品。读取关闭或上游不可用时返回 503。|
| `POST /api/cycle-sell/inventory/{sku_id}/publish` | 提交正整数件数、整数分价格、类目叶子 ID。确认人和请求快照随任务提交，返回 202。已建挂牌保留原类目。确认时固定新建、更新或重新上架动作，并携带页面读到的挂牌版本。服务器在挂牌锁内核对两者，漂移时返回 409。|
| `POST /api/cycle-sell/inventory/{sku_id}/delist` | 对确认时的官方挂牌版本提交下架，返回 202。版本漂移时返回 409。|

## 官方调用及回读

请求按紧凑 UTF-8 JSON 计算签名，经查询参数 `appid`、`timestamp` 和 `sign` 认证。商品列表请求 `sale_status=2`，按官方返回计数分页；详情以店铺 `user_name`、商品和店铺状态、闲鱼 `item_id` 核对在售身份。类目快照当前取二手数码 `item_biz_type=2`、`sp_biz_type=9`。

发布先创建草稿再发出上架请求。挂单使用本地 SKU UUID 作为商家编码，区分闲管家 `product_id` 与闲鱼 `item_id`。请求确认前后都校验在手数量。仅改价走 `product/edit`，回读时保留店铺实际剩余量。明确改量走 `product/edit/stock`，远端数量偏离上次回读时先核对。商城库存盘点和流水使用原库存流程。后台在事务外执行官方调用，持久化阶段与商品 ID，依远端回读更新状态。网络结果不明时保留待核对状态。创建中断后，即使 worker 换到另一店铺配置，原任务也保持待核对，防止切回旧店铺时重复创建。

真实写入验收由业务方指定一个实收 PN、好坏件、可用件数、拟挂价格及可供闲管家读取的对应图片，再确认执行。验收前核对目标店铺是否已有同一商品。当前证据见[隔离验收交接](../handoff/2026-11-19-闲管家库存上架.md)。
