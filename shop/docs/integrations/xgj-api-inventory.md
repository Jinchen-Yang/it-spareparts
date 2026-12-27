# 闲管家 API 能力清单

2026-12-21  ·  公开文档与代码静态核对，未访问真实店铺。字段只列业务要点，完整参数和必填条件见每行官方链接。

自研 50 条，服务商 55 条，其中 47 条共用。按官方文档 ID 去重共 58 条，含 3 项商家接收的通知、3 项测试中接口及 1 项废弃接口。 参见[自研目录](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/llms.txt)和[服务商目录](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/llms.txt)。

## 接入与业务判断

| 场景 | 结论 | 处理建议与限制 | 官方依据 |
| --- | --- | --- | --- |
| 新增店铺 | 自研模式 | 在闲管家「销售管理 → 店铺」授权后，再在 Shop 同步并选用。每个闲管家账号可绑定 30 家店，逐店订购 ERP 专业版或铂金版。授权期半年，到期手工续权。 | [自研接入教程](https://share.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/doc-8472075) |
| 店铺隔离 | 按账号授权 | 列表可覆盖账号下多个有权益店铺，详情按店铺匹配。若需从凭证层隔离，使用独立闲管家账号和应用。 | [自研接入教程](https://share.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/doc-8472075) |
| 有效性 | 两种到期时间 | user_identity 标识闲鱼号，user_name 可能变更。authorize_expires 是授权到期时间，is_valid 和 valid_end_time 描述订购状态及期限。is_pro 表示鱼小铺。 | [查询闲鱼店铺](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586388) |
| 商家与店铺 | 服务商专用 | 商家授权后取得 seller_id，再由店铺授权取得 authorize_id。服务商的授权、解绑和付费能力需要单独资质。 | [授权闲鱼店铺（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-133688165) |
| 全站同款价格 | 公开目录未见 | 未找到按 PN 或关键词查询全闲鱼同款价格的公开接口。可在本地用同 PN 同规格的自有已付订单或有效挂价提供可改单价，注明来源。无可靠匹配时留空。 | [查询商品列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586381) |
| 销售金额 | 单位为分 | goods.price 是商品单价，goods.quantity 是件数，total_amount 是下单金额，pay_amount 是实付，express_fee 是运费，refund_amount 是累计退款。分别显示支付时间与退款状态。 | [查询订单详情](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586385) |
| 成交与对账 | 核实支付 | 按 order_no 补查详情，校验 seller_name、product_id、item_id 和本地映射，按支付和退款状态统计。全额退款及未支付单排除出参考价。 | [查询订单列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-95074856) |
| 类目与属性 | 自动映射 | 从可发布类目中匹配配件类型。未知型号优先同大类的通用可发布项，缺少有效类目或必填属性时提示补齐映射。 | [查询商品类目](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-97448687) |
| 客户可见文案 | 本地生成 | 用 PN、品牌、品类、型号规格和「细节详聊」生成文案。内部库存分档、维修来源和 SN 留在后台，平台必填字段按真实情况单独校验。 | [创建商品（单个）](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586377) |
| 批量操作 | 创建与上架分开 | 批量创建单批最多 50 条且 item_key 唯一。上架按商品指定店铺，异步结果逐条回查，超时先核对远端再决定是否重试。 | [创建商品（批量）](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586378) |
| 库存管理 | 本地为准 | 数量、可选 SN、库位、待检和出入库流水由 Shop 保存。向闲管家同步可售数量，避免跨店重复占用同一份库存。 | [编辑库存](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586384) |
| 请求配额 | 自研默认 | 同一个闲管家账号共用每秒 10 次请求额度，单接口每日 10 万次。批量任务和回查共同限流，实际配额以应用开通情况为准。 | [自研接入教程](https://share.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/doc-8472075) |
| 回调处理 | 商家接收 | 验签后先持久化，再快速响应并异步回读。订单推送存在重试，按订单号及版本防止重复扣减，另用列表补漏。 | [订单推送通知](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586387) |
| SDK 差异 | 暂不启用 | Python SDK 24 个封装中 23 个可在公开 ERP 目录匹配。仅 SDK 出现 /api/open/order/cancel，当前支持情况未证实，未计入下表。 | [官方代码示例](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/doc-2686717) |

## ERP 接口明细

ERP 主动请求使用 POST，网关为 https://open.goofish.pro。三个商家接收地址由商家指定。模式按公开目录收录标注，实际调用还取决于账号授权、套餐及业务权限。

Shop 列以 PR #100 的 121fef7c 为基线，已有 10 个主动调用和 1 个订单接收入口。本轮新增店铺同步，扩展订单金额字段，共 12 项。代码支持与生产开通情况分开核验。 源码见 [商品任务](../../backend/app/xgj/open_worker.py)、[在售查询](../../backend/app/xgj/store.py)、[订单同步](../../backend/app/xgj/order_worker.py)、[订单接收](../../backend/app/api/xgj_orders.py)及[同步授权店铺](../../backend/app/api/xgj_shops.py)。

### 店铺与地址

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [01 · 查询闲鱼店铺](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586388) | `/api/open/user/authorize/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586388) | 本轮新增 | 有 | authorize_id、user_identity、user_name、is_valid、authorize_expires、valid_end_time | 同步店铺及授权、订购期限。账号名会变，保留唯一标识。 |
| [02 · 查询商家地址](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-223018343) | `/api/open/user/address/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-223018343) | 未接入 | 无 | type → address_id、is_def | 查询商家地址及默认地址，限授权用途。 |

### 实物商品与上架

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [03 · 查询商品类目](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-97448687) | `/api/open/product/category/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-97448687) | 已有 | 有 | item_biz_type、sp_biz_type → channel_cat_id、channel_cat_name | 从官方类目树选出允许发布的末级类目，用于 PN 自动归类。 |
| [04 · 查询商品属性](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-95804125) | `/api/open/product/pv/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-95804125) | 未接入 | 有 | channel_cat_id、sub_property_id、item_biz_type、sp_biz_type | 查询指定类目的属性和联动子属性。发布前校验所需字段。 |
| [05 · 查询商品列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586381) | `/api/open/product/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586381) | 已有 | 有 | page_no、page_size、update_time、sale_status、product_status | 查授权范围内近六个月修改过的商品。在售用 sale_status=2，设置 product_status 时以后者为准。 |
| [06 · 查询商品详情](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586380) | `/api/open/product/detail` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586380) | 已有 | 有 | product_id → publish_shop、item_id、outer_id、price、stock | 回读商品、店铺及闲鱼商品 ID，核实上架、编辑结果及挂价。 |
| [07 · 查询商品规格](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-165788779) | `/api/open/product/sku/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-165788779) | 未接入 | 有 | product_id | 查询多规格明细，避免拿一个规格的单价套用到其他规格。 |
| [08 · 创建商品（单个）](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586377) | `/api/open/product/create` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586377) | 已有 | 有 | item_biz_type、sp_biz_type、channel_cat_id、channel_pv、price、stock、publish_shop | 创建单条商品，保存返回的 product_id。还需执行上架。 |
| [09 · 创建商品（批量）](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586378) | `/api/open/product/batchCreate` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586378) | 未接入 | 有 | product_data、item_key | 单批最多 50 条，批内键唯一。按行核对结果，创建成功后继续上架。 |
| [10 · 上架商品](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-95038267) | `/api/open/product/publish` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-95038267) | 已有 | 有 | product_id、user_name[] | 异步上架至选定店铺。通过回调或详情核实结果。 |
| [11 · 下架商品](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586382) | `/api/open/product/downShelf` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586382) | 已有 | 有 | product_id | 下架前核对远端商品及所关联店铺，保留本地库存和历史。 |
| [12 · 编辑商品](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586379) | `/api/open/product/edit` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586379) | 已有 | 有 | product_id、price、publish_shop、channel_pv | 只传待改字段。在售时异步更新，已发布多规格至少保留一组。 |
| [13 · 编辑库存](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586384) | `/api/open/product/edit/stock` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586384) | 已有 | 有 | product_id、stock、sku_items | 在架时同步闲鱼，离架时仅更新闲管家库存。重新读取远端数量。 |
| [14 · 删除商品](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586383) | `/api/open/product/delete` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586383) | 未接入 | 有 | product_id | 限草稿或待发布商品。闲鱼 App 中的已下架条目需另行处理。 |

### 酒旅与地点

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [15 · 商品酒旅信息更新](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-533850401) | `/api/open/product/trip/edit` | 自研 · 测试中 | 未接入 | 无 | product_id、product_sku、product_trip | 维护酒旅商品、日期、价格和库存。 |
| [16 · 商品高德POI信息更新](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-533879528) | `/api/open/product/trip/poi/edit` | 自研 · 测试中 | 未接入 | 无 | product_id、poi、gd_poi_id | 批量更新关联地点，逐项检查失败记录。 |
| [17 · 商品高德POI列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-533879529) | `/api/open/product/trip/poi/list` | 自研 · 测试中 | 未接入 | 无 | product_id、page_no、page_size | 查看商品关联地点、品牌及位置。 |

### 销售订单与物流

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [18 · 查询订单列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-95074856) | `/api/open/order/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-95074856) | 已有 | 有 | update_time、page_no、page_size → order_no、seller_name | 按修改时间分段补单。范围限近六个月，单次检索最多一万条。 |
| [19 · 查询订单详情](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586385) | `/api/open/order/detail` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586385) | 已有 · 本轮扩展 | 有 | order_no → goods.price、goods.quantity、pay_amount、total_amount、express_fee、refund_amount | 回读单笔订单，按店铺和商品标识匹配本地销售。金额单位为分。 |
| [20 · 订单卡密列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-97142794) | `/api/open/order/kam/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-97142794) | 未接入 | 无 | order_no → card_no、card_pwd | 查询数字商品卡密。禁止把卡密写进通用订单、日志或导出表。 |
| [21 · 订单物流发货](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586386) | `/api/open/order/ship` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586386) | 未接入 | 有 | order_no、waybill_no、express_name、express_code | 登记发货及承运信息，先核对待发货状态和单号。 |
| [22 · 订单修改价格](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-333703388) | `/api/open/order/modify/price` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-333703388) | 未接入 | 有 | order_no、order_price、express_fee | 调整指定订单的价格与运费。商品挂牌价走商品编辑。 |
| [23 · 订单修改地址详情](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-494887302) | `/api/open/trade/address/modify/info` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-494887302) | 未接入 | 无 | order_no → status、old_address、new_address | 查询买家修改地址的申请及处理状态。 |
| [24 · 订单修改地址审核](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-494887303) | `/api/open/trade/address/modify/operate` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-494887303) | 未接入 | 无 | order_no、action | 对改址申请执行审核。发货前再次确认地址。 |
| [25 · 修改快递单号](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495532179) | `/api/open/trade/logistics/waybill/modify` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495532179) | 未接入 | 无 | order_no、waybill_no、express_code | 修正已登记的运单及快递公司。 |
| [26 · 无需物流发货](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495532178) | `/api/open/trade/logistics/dummy/send` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495532178) | 未接入 | 无 | order_no、send_way | 适用于平台允许免物流的订单。实物发货需按实际配送方式处理。 |

### 售后

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [27 · 售后订单列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-469952533) | `/api/open/trade/refund/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-469952533) | 未接入 | 有 | authorize_id、order_no、refund_status、apply_time、refund_time | 按店铺、申请或退款时间查询售后，核对部分退款及售后进度。 |
| [28 · 售后订单详情](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-472549188) | `/api/open/trade/refund/detail` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-472549188) | 未接入 | 有 | order_no | 按订单查售后详情，复核退款类型、金额与状态。 |
| [29 · 售后订单同意退款](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-469952534) | `/api/open/trade/refund/operate/agree` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-469952534) | 未接入 | 有 | order_no、return_address、return_explain | 同意退款或退货申请，按业务需要传退货地址。涉及资金。 |
| [30 · 售后订单拒绝退款](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-469952535) | `/api/open/trade/refund/operate/refused` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-469952535) | 未接入 | 有 | order_no、refuse_reason、refuse_explain | 拒绝退款申请，使用平台支持的原因并附说明。 |
| [31 · 售后订单拒绝原因](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-469952536) | `/api/open/trade/refund/refused/reason` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-469952536) | 未接入 | 有 | order_no | 读取该笔售后可选的拒绝原因。 |

### 商家接收通知

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [32 · 商品回调通知](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-98676477) | 上架或编辑时传入的商家地址 | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-98676477) | 未接入 | 无 | product_id、item_id、user_name、task_type、task_result、err_msg | 接收上架和在架编辑的异步结果，按任务和店铺核实。 |
| [33 · 商品推送通知](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-108700789) | 开放平台配置的商品推送地址 | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-108700789) | 未接入 | 无 | product_id、product_status、price、stock、user_name、modify_time | 接收商品变动，按更新时间防止旧推送覆盖新状态。 |
| [34 · 订单推送通知](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-93586387) | 开放平台配置的订单推送地址 | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-93586387) | 已有 | 无 | order_no、order_status、refund_status、modify_time | 验签并去重，快速响应后异步查详情。Shop 接收路径为 /api/integrations/xgj/orders。 |

### 承运商

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [35 · 查询快递公司](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-97431955) | `/api/open/express/companies` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-97431955) | 未接入 | 有 | express_name、express_alias、is_hot | 查询快递公司及别名，用于物流字段匹配。 |

### 数字卡密

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [36 · 卡密分类编辑](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-496103512) | `/api/open/kami/category/edit` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-496103512) | 未接入 | 无 | category_id、category_name、remark | 修改卡密分类名称和备注。 |
| [37 · 卡密分类创建](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-496102577) | `/api/open/kami/category/create` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-496102577) | 未接入 | 无 | category_name、remark → category_id | 创建卡密分类。实物类目使用商品类目接口。 |
| [38 · 卡密分类删除](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-496102578) | `/api/open/kami/category/delete` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-496102578) | 未接入 | 无 | category_id | 删除卡密分类，操作前核对关联卡种。 |
| [39 · 卡密分类列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-496102579) | `/api/open/kami/category/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-496102579) | 未接入 | 无 | category_id、category_name、count | 查看卡密分类及关联数量。 |
| [40 · 发卡组合创建](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495532173) | `/api/open/kami/group/create` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495532173) | 未接入 | 无 | group_name、group_type、kind_group、items、kind_id、multiple | 创建多卡种发卡组合，配置数量倍数。 |
| [41 · 发卡组合删除](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495532174) | `/api/open/kami/group/delete` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495532174) | 未接入 | 无 | group_id | 删除发卡组合，需核对关联业务。 |
| [42 · 发卡组合修改](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-496103513) | `/api/open/kami/group/edit` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-496103513) | 未接入 | 无 | group_id、group_name、kind_group、items | 变更发卡组合及明细。 |
| [43 · 发卡组合列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495532175) | `/api/open/kami/group/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495532175) | 未接入 | 无 | group_name、group_type、status → group_id、quantity | 筛选发卡组合和可用数量。 |
| [44 · 发卡组合更新状态](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495532177) | `/api/open/kami/group/update/status` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495532177) | 未接入 | 无 | group_id、status | 变更发卡组合的启停状态。 |
| [45 · 卡种列表](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495464943) | `/api/open/kami/kind/list` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495464943) | 未接入 | 无 | kind_name、kind_category、kind_type → kind_id、stock、sold | 查询卡种、库存及已售数量。 |
| [46 · 卡种创建](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495464940) | `/api/open/kami/kind/create` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495464940) | 未接入 | 无 | kind_name、kind_category、kind_type、card_type、pwd_type、stock_warning | 创建卡种，定义卡密格式和预警参数。 |
| [47 · 卡种删除](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495464941) | `/api/open/kami/kind/delete` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495464941) | 未接入 | 无 | kind_id | 删除指定卡种，需核对余量和历史关联。 |
| [48 · 卡种详情](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-495464942) | `/api/open/kami/kind/info` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-495464942) | 未接入 | 无 | kind_id → kind_name、stock、cost、sold | 查询单个卡种的库存和成本等信息。 |
| [49 · 卡种编辑](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-496116836) | `/api/open/kami/kind/edit` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-496116836) | 未接入 | 无 | kind_id、kind_name、kind_category、stock_warning | 维护卡种属性和库存预警。 |
| [50 · 卡种添加卡密库存](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/api-496102581) | `/api/open/kami/storage/create` | [自研和服务商](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-496102581) | 未接入 | 无 | kind_id、cards、is_cover、is_repeat、is_priority | 导入数字卡密，注意重复及覆盖选项。实体配件 SN 在本地管理。 |

### 服务商专用

| 编号 · 接口及文档 | POST 路径或接收地址 | 模式 | Shop | Python SDK | 关键字段 | 用途及限制 |
| --- | --- | --- | --- | --- | --- | --- |
| [51 · 授权商家账号（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-198167826) | `/api/open/user/seller/authorize` | 仅服务商 | 未接入 | 无 | authorize_code → seller_id | 服务商通过商家授权获得商家身份。后续按商家隔离数据。 |
| [52 · 创建商家账号（服务商）-废弃](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-135058518) | `/api/open/user/seller/create` | 服务商 · 废弃 | 未接入 | 无 | seller_name、seller_mobile | 旧版商家创建入口已废弃。新接入使用商家授权。 |
| [53 · 删除商家账号（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-135066195) | `/api/open/user/seller/delete` | 仅服务商 | 未接入 | 无 | seller_id | 服务商删除指定商家账号前应核实影响范围。 |
| [54 · 查询商家账号（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-135070915) | `/api/open/user/seller/list` | 仅服务商 | 未接入 | 无 | seller_id、create_time | 查询服务商管理的商家账号。店铺列表另查。 |
| [55 · 授权闲鱼店铺（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-133688165) | `/api/open/user/authorize/create` | 仅服务商 | 未接入 | 无 | seller_id、authorize_code | 用户在授权页确认后，服务商使用授权码关联商家与闲鱼店铺。 |
| [56 · 删除闲鱼店铺（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-134810256) | `/api/open/user/authorize/delete` | 仅服务商 | 未接入 | 无 | authorize_id | 服务商删除指定店铺授权，处理前确认待执行任务。 |
| [57 · 查询钱包账户余额（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-135087528) | `/api/open/payment/wallet/account` | 仅服务商 | 未接入 | 无 | 钱包余额 | 服务商核对钱包可用余额，区别于订单成交款。 |
| [58 · 订购ERP专业版（服务商）](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/api-134048181) | `/api/open/payment/purchase/professional` | 仅服务商 | 未接入 | 无 | authorize_id、valid_end_time | 服务商为指定店铺订购 ERP 权益，涉及实际扣费。 |

## 附录 · 虚拟货源标准接口

虚拟货源商另有 17 项标准接口，全部使用 POST。前 13 项由货源商提供地址，后 4 项回调闲管家。自动调价订阅仅覆盖对应虚拟货源。Shop 实物库存未接入此协议。 参见[虚拟货源标准接口](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/doc-4985015)。

| 编号 · 接口及文档 | 调用方 → 接收方 | POST 路径 | 用途 |
| --- | --- | --- | --- |
| [V01 · 查询平台信息（必看）](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205398642) | 闲管家 → 货源商 | `/goofish/open/info` | 取得货源商平台信息，检查支持的能力。 |
| [V02 · 查询商户信息](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-208575910) | 闲管家 → 货源商 | `/goofish/user/info` | 查询货源商侧的商户账户信息。 |
| [V03 · 查询商品列表](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205405059) | 闲管家 → 货源商 | `/goofish/goods/list` | 查询货源目录中的虚拟商品。 |
| [V04 · 查询商品详情](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205405060) | 闲管家 → 货源商 | `/goofish/goods/detail` | 读取指定货源商品及规格信息。 |
| [V05 · 查询订阅商品列表（自动调价）](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205403968) | 闲管家 → 货源商 | `/goofish/goods/change/subscribe/list` | 查询已订阅变更通知的货源商品。 |
| [V06 · 订阅商品变更通知（自动调价）](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205398617) | 闲管家 → 货源商 | `/goofish/goods/change/subscribe` | 订阅货源价格等变更，供虚拟商品调价使用。 |
| [V07 · 取消商品变更通知（自动调价）](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205398623) | 闲管家 → 货源商 | `/goofish/goods/change/unsubscribe` | 取消订阅指定货源商品的变更通知。 |
| [V08 · 创建直充订单](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205398512) | 闲管家 → 货源商 | `/goofish/order/recharge/create` | 为直充类商品下供应订单。 |
| [V09 · 创建卡密订单](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205398511) | 闲管家 → 货源商 | `/goofish/order/purchase/create` | 为数字卡密类商品下供应订单。 |
| [V10 · 创建券码订单（核销类）](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-404929408) | 闲管家 → 货源商 | `/goofish/order/ticket/create` | 创建核销类券码订单，需相应权限。 |
| [V11 · 查询订单详情](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205398520) | 闲管家 → 货源商 | `/goofish/order/detail` | 跟踪货源订单的履约情况。 |
| [V12 · 订单退款申请（自动撤单）](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-405478920) | 闲管家 → 货源商 | `/goofish/order/refund/apply` | 收到退款申请后向货源商发起撤单请求。 |
| [V13 · 订单退款通知（自动撤单）](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-413329202) | 闲管家 → 货源商 | `/goofish/order/refund/notify` | 向货源商通知订单退款结果。 |
| [V14 · 商品回调通知](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205807259) | 货源商 → 闲管家 | `/api/open/callback/virtual/goods/notify/{token}` | 货源商推送已订阅的虚拟商品变更。 |
| [V15 · 订单回调通知](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-205398569) | 货源商 → 闲管家 | `/api/open/callback/virtual/order/notify/{token}` | 货源商推送订单履约结果。 |
| [V16 · 退款回调通知](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-495565474) | 货源商 → 闲管家 | `/api/open/callback/virtual/refund/notify/{token}` | 货源商通知退款处理结果。 |
| [V17 · 券码回调通知](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/api-400554005) | 货源商 → 闲管家 | `/api/open/callback/virtual/order/ticket/notify` | 货源商回传券码相关状态。 |

## 核对来源

- [自研目录](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/llms.txt)　50 条，含 3 条测试中接口。
- [服务商目录](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/llms.txt)　55 条，含 1 条废弃接口。
- [自研接入教程](https://share.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/doc-8472075)　绑定、权限、有效期、查询范围及请求配额。
- [服务商接入教程](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/doc-9547461)　服务商授权流程和使用范围。
- [服务商订购说明](https://s.apifox.cn/35842026-8755-4ac7-a61e-9b07fbcac599/doc-9570696)　订购条件及费用以平台最新页面为准。
- [开放平台接入说明](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/doc-2686716)　网关、公共参数、签名和地区数据。
- [官方代码示例](https://s.apifox.cn/3ac13d69-5a38-4536-ae9b-a54001854ef8/doc-2686717)　本表对照官方 Python SDK 20260623 的 24 个请求类。
- [虚拟货源标准接口](https://s.apifox.cn/cf4d53fd-8bb2-41c5-8da3-371ba9a38956/doc-4985015)　单列 17 条，供虚拟货源商对接。
