# 前端对后端的接口契约（由 frontend/src/api/index.ts 自动生成）

> 页面接口有变更时执行：`cd frontend && npm run api-contract`。这里只列当前前端已接入的接口；后端基础设施接口和后续步骤的计划接口不在本清单中。

共 104 个接口，涉及 19 个页面。

## 按接口

| 方法 | 路径 | 用途 | 请求 | 响应 | 备注 | 使用页面 |
| --- | --- | --- | --- | --- | --- | --- |
| POST | `/api/uploads/sign` | 获取单张图片的 OSS 直传签名 | { filename, bytes, content_type, pn_id? } | UploadTicket { upload_id, method, url, fields, headers, expires_at, max_bytes } | 已知归属时绑定 pn_id；手机首张可暂不绑定。JPEG / PNG / WebP，单张最多 20 MiB；浏览器直传，不向 OSS 附带系统 cookie 或 CSRF 令牌。 | 商品列表、PN 详情、批量上传、手机拍照建档 |
| POST | `/api/images` | OSS 上传完成后登记到 PN 图集 | { upload_id, pn_id, source: phone\|upload, is_defect? } | ImageRegistration { image, duplicate, restored, gallery_revision } | 新建 201；去重或恢复 200。同 PN 内按文件内容去重，上传成功后才能登记；登记失败可使用原 upload_id 重试。 | 商品列表、PN 详情、批量上传、手机拍照建档 |
| PATCH | `/api/images/{id}` | 排序、选择通用主图、标记瑕疵或移入图集 | { expected_revision, sort_order?, is_defect?, status?: gallery } | ImageUpdateResult { image, gallery_revision } | sort_order 是含瑕疵图的完整图库的零起始位置；非瑕疵图移到 0 即通用主图。候选图转入时只传 status。409 后重新读取 PN 详情，不自动重放修改。 | PN 详情 |
| DELETE | `/api/images/{id}` | 软删除 PN 图片或候选图 | header If-Match: "&lt;gallery_revision&gt;" | 204，无响应体；ETag 为新版本 | 缺失版本为 428，版本冲突为 409；前端成功或冲突后刷新 PN 详情。 | PN 详情 |
| POST | `/api/uploads/match` | 批量按图片文件名精确匹配已有 PN | { filenames: string[] }，1–200 个不含目录的文件名 | { items: [{ filename, raw_pn, pn_norm, pn: { id, pn_display, pn_norm, brand, category_major } \| null }] } | 保留输入顺序与重复文件名；仅去最后一个图片扩展名，再按 PN 规则归一并整值匹配。不拆编号或固件后缀，不按目录归类，不自动新建 PN。 | 批量上传 |
| GET | `/api/system/cloud-images` | 读取图片服务暂停与恢复状态 | — | CloudServiceStatus { state, reason_code, message, paused_at, next_probe_at, last_probe_at, recovered_at } | 认证只读；展示安全中文原因和下次检查时间，不返回云地址、凭据或原始错误。低频恢复探测由后台执行。 | 全局上传队列、PN 详情、PN 别名合并 |
| POST | `/api/uploads/resumable` | 幂等创建图片分片上传会话 | { client_request_id, filename, bytes, content_type, pn_id? } | ResumableSession { upload_id, status, part_size, parts, expires_at, bytes, filename, content_type, pn_id } | 相同 client_request_id 和内容元数据返回同一会话；每片 1 MiB，图片最多 20 MiB。原图分片直传 OSS。 | 全局上传队列 |
| GET | `/api/uploads/{id}/resumable` | 核对 OSS 已上传分片与会话状态 | — | ResumableSession，parts 来自 OSS ListParts | 暂停后恢复以服务端分片列表为准，仅续传缺片；失效会话需要明确重新上传。 | 全局上传队列 |
| POST | `/api/uploads/{id}/parts/{number}/sign` | 签发单片 OSS PUT 地址 | — | { url, headers, expires_at } | 签名绑定分片序号和大小；过期重签前先核对 OSS 已完成片，不携带应用 cookie 或 CSRF。 | 全局上传队列 |
| POST | `/api/uploads/{id}/complete` | 幂等合并 OSS 图片分片 | — | ResumableSession | 无请求体；服务端核对真实分片后合并。结果未知时查询会话并以原 upload_id 重试，不重传整图。 | 全局上传队列 |
| DELETE | `/api/uploads/{id}/resumable` | 取消分片会话并清理未完成分片 | — | 204，无响应体 | 仅明确取消时调用；暂停只 abort 当前请求，不删除已上传分片。 | 全局上传队列 |
| POST | `/api/inbox` | 把本人完整上传交给共享收件箱后台接收 | { upload_id, group_id?, client_order?, source, target_pn_id?, recognize?, is_defect? } | InboxItem，202 | 原 upload_id 幂等。receiving 不等于图片已持久保存；ready 后全员可接手。明确 target_pn_id 才自动后台归档，文件名与识别不自动决定归属。 | 共享图片收件箱、手机拍照建档、批量上传 |
| GET | `/api/inbox` | 分页读取员工共享图片待办 | query: status, mine, group_id, page, page_size | {items: InboxItem[],total,page,page_size} | 浏览器本地未传完文件不在共享待办中；mine 按上传人筛选；指定 group_id 后按不可变 client_order、创建时间和 ID 升序。 | 共享图片收件箱、手机拍照建档、批量上传 |
| GET | `/api/inbox/{id}` | 读取共享图片状态、候选与领取信息 | — | InboxItem | — | 共享图片收件箱、手机拍照建档、批量上传 |
| POST | `/api/inbox/{id}/recognize` | 明确请求后台识别 PN | {expected_revision} | InboxItem | 服务端保存结果，离页继续；必须人工确认归属。 | 共享图片收件箱、手机拍照建档、批量上传 |
| POST | `/api/inbox/{id}/claim` | 领取或明确接管图片归类 | {expected_revision,take_over?} | InboxItem | — | 共享图片收件箱、手机拍照建档、批量上传 |
| DELETE | `/api/inbox/{id}/claim` | 释放图片待办领取 | query: expected_revision | InboxItem | — | 共享图片收件箱、手机拍照建档、批量上传 |
| POST | `/api/inbox/{id}/confirm` | 人工确认共享照片归入已有或新建 PN | {expected_revision,idempotency_key,pn_id? \| new_pn?,is_defect?} | InboxItem，202 | 目标二选一；未知结果重试相同键与目标。接收后后台登记，不能把 assigning 当成已归档。新 PN 冲突需人工选择已有商品。 | 共享图片收件箱、手机拍照建档、批量上传 |
| POST | `/api/inbox/{id}/retry` | 重试共享图片后台失败步骤 | {expected_revision} | InboxItem | — | 共享图片收件箱、手机拍照建档、批量上传 |
| DELETE | `/api/inbox/{id}` | 有审计地移除尚未归类的共享图片 | query: expected_revision | InboxItem | — | 共享图片收件箱、手机拍照建档、批量上传 |
| GET | `/api/catalog-tasks` | 按PN查看资料缺项和负责人 | q,status=incomplete\|complete\|all,assignee=me\|unassigned\|UUID,reason=missing\|conflict,scope=default\|all,page,page_size | PageResult&lt;CatalogTask&gt; | 默认人口排除导入的零库存 PN：好坏库存合计大于 0、上游 needs_review 或已指派任一命中即保留，scope=all 返回全部有效 PN；排序口径不变。数据库先筛选，再按好坏库存合计降序、销售记录数降序（NULL最后）、PN.id升序分页；搜索只筛选，精确匹配不越过裁定排序。计数和当前页共用REPEATABLE READ快照，多次翻页不固定为同一快照。销售记录数只消费主数据库v1 /snapshots可信聚合值，旧版缺字段保持NULL；仅用于排序，不返回计数或销售明细。完整度独立于AI任务与图片状态，不返回工作簿个人业务字段。 | 资料待办 |
| GET | `/api/catalog-tasks/assignees` | 读取可分派资料的员工 | — | { items: CatalogAssignee[] } | 所有员工可读，仅有效员工id和显示名。 | 资料待办 |
| POST | `/api/pn/{id}/catalog-assignment` | 认领、分派或释放PN资料待办 | { expected_revision, assignee_id: UUID\|null } | { pn_id, assignee_id, revision } | 负责人版本不一致返回409，审计操作者和前后负责人。 | 资料待办 |
| GET | `/api/pn/{id}/catalog-audit` | 查看逐字段人工修改记录 | — | PageResult&lt;CatalogAudit&gt; | 包含操作者、前后值与资料版本，AI原始来源记录另行保留。 | PN 详情、资料待办 |
| POST | `/api/recognize` | 识别已临时上传的贴码照片中的 PN 候选与物品品类 | { upload_id } | { item_category?, category_confidence?, candidates: [{ raw_pn, pn_norm, confidence, pn: MatchedPn \| null, match_type?: exact \| similar \| new, category_consistency?: consistent \| mismatch \| unknown }] } | 已有 PN 按目标 pn.id 去重，最多 5 条（精确或近似）；可能的新 PN 保留最多 10 个原始 OCR 值，不因已有候选截断。raw_pn/pn_norm 始终是触发匹配的 OCR 值，pn 对象为目标商品，多个目标可共用同一 OCR 值。item_category 是模型在同一次调用里判定的规范品类（列表外或不确定为 null），图片文字本身不可信。识别品类可信时，品类不符的近似匹配不再与正确候选平级出现（原 OCR 值保留为新 PN）；完全相同编号即便品类不符也保留并标 category_consistency=mismatch，可能是库里品类错了；库内品类无法归并标 unknown。前端兼容缺少这些字段的旧响应；仅 similar 明示近似并要求核对，不推断同款。不消费票据、不自动新建或登记，需人工点选确认。识别失败可手动输入 PN，过期需重新上传。含云端图片校验，前端最长等待 240 秒，离开页面中断。 | 手机拍照建档 |
| GET | `/api/pn/{id}/bundle` | 读取当前好坏件的图片导出数量、资源限制与水印可用性 | query: grade=good\|bad | BundleOptions { pn_id, grade, gallery_revision, image_count, total_bytes, watermark_available, limits } | 数量限制只针对一次任务，不限制图库总张数。好件不含瑕疵，坏件含瑕疵；不导出候选或已删除图片。 | 手机商品 |
| POST | `/api/pn/{id}/bundle` | 创建图片 ZIP 导出任务 | { grade, expected_revision, watermark, image_ids?: UUID[] } | 202，ImageBundle | 省略 image_ids 表示该视图全部图片；可选子集分批导出。409 需刷新图集后重新选择。水印仅作用于导出副本，默认关闭。 | 手机商品 |
| GET | `/api/bundles/{id}` | 查询本人的图片导出进度和分包下载链接 | — | ImageBundle { id, status, grade, gallery_revision, image_count, total_bytes, archives, error, expires_at } | 完成后逐包直接打开临时 OSS 签名地址，不把 ZIP 读入前端内存；过期 410 后可重新生成。 | 手机商品 |
| POST | `/api/pn/{id}/refill` | 人工请求补全 PN 文字或查找图片 | { request_id: UUID, capabilities: [text] \| [images], max_searches: 2 } | 202，{ job: ResearchJob, created, message } | 只在人工点击后发起；token预算取服务端RESEARCH_BUDGET_TOKENS配置，默认24000，客户端不能提高；兼容可选整数budget_tokens（或null）接受后忽略，不影响幂等。已有请求沿创建时预算快照，配置变化只影响新请求。估算逐张计入视觉输入。同 request_id、同内容重放返回原请求，不同内容返回409。文字和图片分别授权，每种能力各允许一个活动请求；无人工来源的旧待执行任务暂停保留，不因建档、上传或页面读取重新入队。 | PN 详情、手机商品 |
| GET | `/api/pn/{id}/runs` | 查看 PN 最近补全任务及运行记录 | query: limit=20（1–100） | ResearchHistory { latest_job, active_jobs, runs, threshold, image_recoveries } | active_jobs返回当前PN全部排队或运行任务，按job.capabilities区分文字和图片，latest_job继续保留最新历史。记录阈值、来源、实际生效和跳过字段、候选图片、节点过程及 token 用量。job.status=paused表示旧自动任务暂停等待人工触发；manual_request_id记录人工请求来源。waiting_cloud 表示保留当前尝试等待云服务恢复，不等同仍在执行。image_recoveries 最多100条安全恢复状态与中文原因，不返回内部对象位置；图片只展示 OSS 图库中的结果，不自动加载来源站图片。 | PN 详情、手机商品 |
| GET | `/api/agent-runs/{id}` | 读取单次补全运行详情 | — | AgentRun { status, steps, result, models, cost_tokens, threshold, error } | — | PN 详情、手机商品 |
| POST | `/api/pn/{id}/retry-research` | 明确重试已失败的资料任务 | { job_id: UUID, request_id: UUID, capabilities: [text] \| [images], max_searches: 2 } | 202，{ job, created, message } | token预算取服务端RESEARCH_BUDGET_TOKENS配置，默认24000；兼容可选整数budget_tokens（或null）接受后忽略，不影响幂等。新重试保存当时服务端预算，重放沿原快照。估算逐张计入视觉输入。人工选择本次重试能力，原记录保留；断线重试沿用原request_id与内容，不同内容返回409；重试不自动授权其他能力。 | PN 详情 |
| GET | `/api/imports/config` | 读取 Excel 模板配置状态 | — | ImportConfiguration | 默认支持项目回收台账 .xlsx 的「备件明细」；含维保订单号的模板暂不支持。停用适配器时 configured=false，禁止提交。 | 库存导入 |
| GET | `/api/imports` | 查询导入批次 | query: page, page_size | PageResult&lt;ImportBatch&gt; | total_rows 为非空明细总行数，rows 为有效入库行数，skipped_count 为跳过行数；仅汇总数量，不返回 SN、来源和原表明细。 | 库存导入 |
| GET | `/api/imports/{id}` | 查看批次预览和当前状态 | — | ImportBatch | — | 库存导入 |
| GET | `/api/imports/{id}/skipped-rows` | 分页查看批次跳过行号及原因 | query: page, page_size（默认 20，最大 100） | PageResult&lt;SkippedImportRow&gt; | 仅返回 Excel 原行号 row_number 和固定 reason_code：missing_pn、missing_grade、missing_pn_and_grade；不返回单元格原值、SN 或来源。历史批次仍可查询。 | 库存导入 |
| POST | `/api/imports/preview` | 上传 Excel 并预览各 PN 增加数量 | query: filename；body: 原始文件字节 application/octet-stream | 201，ImportBatch | 仅 .xlsx 项目回收台账「备件明细」，最多 10 MiB、5000 个非空明细行；有效行每行 +1，SN 可空。缺少 PN 或好坏件的行自动跳过，全部跳过仍建立零入库行预览。台账汇总不计数；业务校验失败返回 422，但可读取工作簿会保留管理员原始档案和错误报告。相同文件 SHA256 返回 409，预览不增加库存。 | 库存导入 |
| POST | `/api/imports/{id}/confirm` | 确认整批入库 | — | ImportBatch | 确认重试幂等。只入库有效行，零有效行批次返回 409。新 PN 自动建好坏件 SKU，数量按各行归集。 | 库存导入 |
| POST | `/api/imports/{id}/revert` | 按原因撤销整批入库 | { reason } | ImportBatch | 任一 SKU 库存不足则整批拒绝，不部分撤销。 | 库存导入 |
| POST | `/api/sku/{id}/adjust` | 按盘点结果修正数量 | { quantity, expected_revision, reason } | Sku | 所有登录员工可修正，必须写原因。版本冲突后重新读取数量，由员工重新确认。 | PN 详情 |
| GET | `/api/sku/{id}/ledger` | 读取数量变动流水 | query: page, page_size | PageResult&lt;StockLedgerItem&gt; | 仅数量、原因、操作人和时间，不含 SN。 | PN 详情 |
| GET | `/api/pn/{id}/price-ref` | 只读查询有权查看的历史售价、采购价及双税基均价 | — | PriceReference { pn, prices, reference_only, purchase_restricted, calculation? } | 所有登录员工可查售价和销售均价；采购价仅管理员和被管理员授权的员工可查（账号管理里的“查看采购价”授权）。无权时按 users.can_view_purchase 整条过滤 purchase 记录且 purchase_restricted=true，管理员恒可见；false 且没有 purchase 条目时只显示“采购价：暂无数据”，不附窗口或天数；“暂无数据”表示本次响应没有采购价条目；在 itsp 已提供采购均价时通常意味着窗口内无合格采购样本，但商城无法区分上游未提供的情况，不表示历史从未采购。it-spareparts 从销售单、采购单分别计算销售均价、采购均价，共用最近 N 个日历日（默认含今天 30 天）、指数时间衰减半衰期（默认 7 天）与加权方法；采购来源为 itsp采购均价。每类均价返回含税/不含税两条及该类样本行数、订单数、窗口、最近/最旧日期、名义样本数；purchase 复用 latest_sale_date/oldest_sale_date 表示采购日期，nominal_sample_count = 该税基上的金额按名义 13% 推算得到的样本行数（含税行即推算含税、未税行即推算未税），不代表实际票面税率。purchase 带口径字段时独立校验两条税基不同且字段完整，不与 calculation 的销售样本校验；旧逐笔 purchase 仍兼容。顶层 calculation 仅描述销售样本，回显实际窗口、衰减和筛选口径，旧上游未提供时为空；前端从采购行 window 计算 N，不借销售样本计数或日期。库存上架仅按同 PN 人民币未税采购均价的 60% 四舍五入到元，作为可改建议价，无可用值时回退同档上次成交价或留空。上游 409 对应商城 409，detail 为“该 PN 在主数据库中对应多个型号，无法给出参考价”，前端提示在主数据库处理别名或合并并隐藏刷新；未配置、其它数据源故障或响应无效仍返回 503，与合法空样本 200 区分。成功、PN 不存在、身份歧义及数据源故障响应继续 no-store, private，不向 it-spareparts 写入数据。需与 itsp 配套 PR 同步部署并由 itsp 先上线，否则授权用户仍会看到采购暂无数据。 | PN 详情、库存上架 |
| GET | `/api/exports/{kind}.csv` | 导出库存、商品或待填 PN | kind: stock / products / pending-pn | 带 BOM 的流式 CSV 文件 | 固定读取快照，每批200个PN，按COLLATE C字节序PN升序；库存与待填导出不查询图库，商品导出每PN只查一张通用主图。不含SN；前导空白后=、@以及正负号后的函数/引用运算公式加单引号，保留正负号后紧跟数字的值（-48V、+5V、负数）及所有负号开头PN；前导tab/CR/LF仍转义。下载最多等待20分钟，浏览器收妥Blob后保存，文件仍受本机可用内存限制；商品主图链接会过期。 | 库存导入 |
| GET | `/api/import-archives` | 管理员查询原始工作簿档案 | query: page, page_size | PageResult&lt;ImportArchive&gt; | 含业务校验失败但工作簿可读取的档案；只在管理员页面展示。 | 原始导入档案 |
| GET | `/api/import-archives/{id}/raw-rows` | 管理员逐行查看原始工作簿 | query: sheet_name?, page, page_size | RawImportRows { archive, items, total, page, page_size } | 保留表头、无表头列、原始类型、格式、公式及缓存值。 | 原始导入档案 |
| GET | `/api/imports/{id}/raw-rows` | 管理员查看批次原始单元格 | query: sheet_name?, page, page_size | RawImportRows { archive, items, total, page, page_size } | 原始业务字段不进入商品搜索或 AI 上下文。 | 库存导入、原始导入档案 |
| GET | `/api/warehouse/skus` | 管理员按 PN 查询好坏件及库位余额 | search, page, page_size=20 | PageResult&lt;WarehousePn&gt; & { enabled, backend: shop 或 external } | 每档 preview_images 按首发顺序返回 0–9 张图片的 id 和预览 url，独立于手选 image_ids。商城库房批量入库可自动绑定两档零库存的 PN。 | 库房管理 |
| POST | `/api/warehouse/receipts` | 管理员向商城库房批量入库 | { request_id, notes, lines: [{ pn, grade, location, quantity, serials? }] } | { request_id, replayed, lines, quantity } | 按主 PN 追加库存，每批 1–100 行，每行最多 500 个 SN，整批最多 2000 个。整批成功或回滚，超时使用相同单号与内容重试。 | 库房管理 |
| POST | `/api/warehouse/bind` | 管理员绑定 PN 和两档 SKU，核对原库存并建立期初 | { request_id, pn_id, tracked, opening: StockOpening[] } | WarehousePn | — | 库房管理 |
| POST | `/api/warehouse/commands` | 管理员按库位收货、出库、调拨、盘点或改判 | WarehouseCommand，含 request_id、expected_version、件数、原因及追踪件序列号 | { request_id, balances: StockBalance[], replayed } | 盘点数量为该库位实数。超时用同一请求号和原内容重试。 | 库房管理 |
| GET | `/api/warehouse/skus/{sku_id}/history` | 管理员核查库存凭证 | — | { items: StockHistory[] } | — | 库房管理 |
| PUT | `/api/warehouse/skus/{sku_id}/offer` | 管理员设置单档默认售价与首发选图 | { price_cents（分或 null）, image_ids（0–9 张）, expected_version } | WarehouseSku | 空选图按正式图库规则自动筛选，不改动已有挂牌。 | 库房管理 |
| GET | `/api/xgj/orders` | 管理员核对闲管家订单的库存处理状态 | page, page_size=20, review_only, sold_only | PageResult&lt;WarehouseOrder&gt; & { enabled, cursor } | — | 库房管理 |
| POST | `/api/xgj/orders/{order_no}/retry` | 管理员重新同步待核对订单 | query: shop? | 202 { order_no, status: pending } | — | 库房管理 |
| GET | `/api/return-handoffs` | 维保返件交接列表 | scope=open\|all, page, page_size=20 | PageResult&lt;ReturnHandoff&gt; | 仅商城管理员可用。统一返件交接扩展默认关闭，未启用时返回 404。 | 库房管理 |
| GET | `/api/return-handoffs/{handoff_id}` | 按原单核对交接进度 | — | ReturnHandoff | 仅商城管理员可用。统一返件交接扩展默认关闭，未启用时返回 404。 | 库房管理 |
| POST | `/api/return-handoffs/{handoff_id}/receive` | 按实物分次核收至 HOLD | request_id, version, quantity, grade, serials | HandoffResult | 仅商城管理员可用。统一返件交接扩展默认关闭，未启用时返回 404。核收需启用商城库房。 | 库房管理 |
| POST | `/api/return-handoffs/{handoff_id}/reject` | 拒收交接单全部余量 | request_id, version | HandoffResult | 仅商城管理员可用。统一返件交接扩展默认关闭，未启用时返回 404。 | 库房管理 |
| GET | `/api/model-parts/master-catalog` | 读取机型、可选 PN 及逐条适用依据 | — | { catalog, canMaintain, maintenanceUrl } | 按主档大类或机型内的自定义组整理清单，保留部位、配置及来源。主库目录暂时不可用时返回 503。 | 机型备件池 |
| POST | `/api/model-parts/images` | 批量读取备件主图 | { partIds } | { items } | — | 机型备件池 |
| POST | `/api/model-parts/export` | 导出整机备件池 Excel | { modelIds, partIds?, pendingIds?, memberKeys?, includeImages, expectedRevision, composition? } | Excel 工作簿 | 分组目录的筛选和勾选导出在 memberKeys 中附归属版本、组名、大类和分类。目录或范围已变更时返回 409，需刷新重选。 | 机型备件池 |
| GET | `/api/cycle-sell/store-listings` | 商城员工查看配置店铺的真实在售商品 | query: page, page_size, shop? | { items: XgjStoreListing[], total, shop } | — | 库存上架 |
| GET | `/api/cycle-sell/inventory` | 商城员工查看闲鱼上架库存与多店任务状态 | query: q, page, page_size, shop?, include_zero_stock? | { items: XgjInventoryItem[]（含 listings[] 多店挂牌摘要、gallery_images[] 可选图库及可选 default_price_cents 库房默认售价）, total, enabled, warehouse_enabled, auto_stock_cap_enabled?, shops } | — | 库存上架 |
| GET | `/api/cycle-sell/categories` | 商城员工查看闲鱼可选类目 | — | { items: { id, name }[] } | — | 库存上架 |
| POST | `/api/cycle-sell/inventory/{sku_id}/publish` | 提交闲鱼上架或更新任务 | { quantity, price（分）, shop?, category_id?（省略时自动匹配）, mode, expected_revision, title?（仅首次创建时）, description?（仅首次创建时）, image_ids?（仅首次创建时，1–9 张）, content_revision?（独立库存时必填） } | 202 { job_id, status } | — | 库存上架 |
| POST | `/api/cycle-sell/inventory/batches` | 商城员工按请求号提交批量上架或下架 | { request_id, items: [{ sku_id, action, payload }]（1–200 条，批内按 (sku_id, shop) 去重） } | 202 XgjBatch（逐项任务、店铺及拒绝原因） | — | 库存上架 |
| GET | `/api/cycle-sell/inventory/batches` | 查看本人最近提交的库存上架批次 | query: limit | { items: XgjBatch[] } | — | 库存上架 |
| GET | `/api/cycle-sell/inventory/batches/{request_id}` | 按请求号回查上架批次中每项任务的执行结果 | — | XgjBatch | — | 库存上架 |
| POST | `/api/cycle-sell/inventory/{sku_id}/delist` | 提交闲鱼下架任务 | { expected_revision, shop? } | 202 { job_id, status } | — | 库存上架 |
| POST | `/api/cycle-sell/inventory/{sku_id}/description` | 提交已有闲鱼挂牌的商品图文编辑任务 | { description, title?, image_ids?, expected_revision, shop? } | 202 { job_id, status } | — | 库存上架 |
| GET | `/api/cycle-sell/inventory/images/{image_id}` | 商城员工通过短时签名查看库存图库图片 | — | 302 跳转至 OSS | — | 库存上架、库房管理 |
| GET | `/api/cycle-sell/shops` | 查看已同步的闲管家店铺与 ERP 权益 | — | ShopRegistry | — | 库存上架 |
| POST | `/api/cycle-sell/shops/sync` | 同步当前自研应用的店铺授权列表 | — | ShopRegistry | — | 库存上架 |
| POST | `/api/cycle-sell/shops/{authorize_id}/enable` | 添加有效授权的店铺到本地管理 | — | ShopRegistry | — | 库存上架 |
| POST | `/api/cycle-sell/categories/sync` | 从闲管家刷新可发布的闲鱼类目 | — | { count } | — | 库存上架 |
| POST | `/api/alias-merges/preview` | 预览两个 PN 合并后的数量及图片处理 | { source_pn_id, target_pn_id } | MergePreview { source, target, quantities, images, version_token } | 主 PN 的商品资料保留；预览不变更库存。前台不展示 SN。 | PN 别名合并 |
| POST | `/api/alias-merges` | 确认预览并创建 PN 别名合并任务 | { source_pn_id, target_pn_id, version_token, idempotency_key } | 202，AliasMerge | 同一次确认重试沿用 UUID；409 时重新预览并确认。云端完成图片复制后一次性发布数量与图库。 | PN 别名合并 |
| GET | `/api/alias-merges` | 读取 PN 合并任务记录 | query: page=1, page_size=20 | PageResult&lt;AliasMerge&gt; | — | PN 别名合并 |
| GET | `/api/alias-merges/{id}` | 读取合并进度与结果 | — | AliasMerge { status, copied, total, attempts, error_code } | — | PN 别名合并 |
| POST | `/api/alias-merges/{id}/retry` | 恢复失败的 PN 合并任务 | — | AliasMerge | 沿原快照和已完成的图片复制继续，不重新记账。 | PN 别名合并 |
| POST | `/api/alias-merges/{id}/cancel` | 取消尚未完成的 PN 合并并解除预留 | — | AliasMerge | 已写穿主数据的任务返回 409（只能重试）；已完成的合并不能撤销；取消后重新操作必须重新预览。 | PN 别名合并 |
| GET | `/api/pn/{id}/master` | 读取商品对应的 itsp 主数据 | — | MasterPart；未对接或开关关闭为 404 | 只读展示 itsp 主档、来源和别名；不改变 shop 实收 PN。 | PN 详情 |
| POST | `/api/pn/{id}/master/rename` | 修改 itsp 主档 PN | { new_pn_std, reason } | MasterPart | 成功后只更新 link 的 pn_std 与快照，shop 的 pn_display 不变。 | PN 详情 |
| POST | `/api/pn/{id}/master/aliases` | 登记 shop 来源的 itsp 别名 | { pn_raw } | MasterAlias | 同一 part 已存在时返回已有别名；属于其他 part 时 409。 | PN 详情 |
| DELETE | `/api/pn/{id}/master/aliases/{alias_id}` | 停用 shop 来源的 itsp 别名 | — | { deleted, alias_id } | 只能停用当前 part 下的 shop 来源别名。 | PN 详情 |
| POST | `/api/auth/login` | 账号密码登录 | { username, password } | Session { user, csrf_token } | 服务端设置 HttpOnly 会话 cookie；密码和令牌不写入浏览器持久存储。 | 登录 |
| GET | `/api/auth/me` | 恢复当前登录状态 | — | Session { user, csrf_token } | 401 时清除前端用户数据和 CSRF 令牌，返回登录页。 | 登录、商品列表、PN 详情、批量上传、手机拍照建档、账号管理 |
| POST | `/api/auth/logout` | 注销当前会话 | — | 204，无响应体 | 写请求携带 X-CSRF-Token；服务端清除会话 cookie。 | 商品列表、PN 详情、批量上传、手机拍照建档、账号管理 |
| GET | `/api/pn` | 查询 PN 商品列表 | query: q, category, missing_image, fill_status, stock=in_stock\|all（默认 in_stock）, page, page_size | PageResult&lt;Pn&gt;，含 display_summary、main_image 和 gallery_revision | display_summary 是只读派生的中文展示简介，原始 summary 保留；category 为大类；q 同时检索实收/下单 PN、描述、品牌、制造商、品类和参数，支持 *、? 通配。默认只看有库存（任一好坏件在手合计大于 0），stock=all 包含有效零库存商品；隐藏仅作辅助下单编号的历史记录。零库存商品详情、联想和检索不受影响，仍可补图和编辑资料。列表仅加载主图缩略图；通用主图排除瑕疵图。仅有瑕疵图时 has_image=true、main_image=null。 | 商品列表、手机商品 |
| GET | `/api/pn/{id}` | 读取 PN 详情、图库、候选图与好坏件描述 | — | Pn，含 display_summary、两个 SKU、images、candidates、main_image、gallery_revision | display_summary 仅用于展示；编辑仍读取原始 summary。图库和候选只返回未删除图片；瑕疵图只在坏件视图展示。缩略图未就绪时不自动加载原图。全局上传队列在登记完成后限时回读缩略图元数据。 | PN 详情、库房管理、手机拍照建档、手机商品、手机原图、PN 别名合并、全局上传队列 |
| GET | `/api/pn/suggest` | 实时联想商品 | query: q, limit（默认 8；归档、合并与手机拍摄选择器为 10，范围 1–20） | { items: PnSuggestion[], query } | 检索实收 PN、辅助下单 PN、描述、品牌、制造商、品类和参数，支持 *、? 通配；命中辅助 PN 时返回 matched_ordered_pns。 | 商品列表、手机商品、混合批量上传、PN 别名合并、手机拍照建档 |
| GET | `/api/pn/{id}/sources` | 读取商品字段来源和 Excel 辅助描述 | — | PnSources { field_sources, source_conflicts, excel_descriptions, itsp_snapshot } | 逐字段保留人工、上游、Excel 和 AI 来源；仅包含商品资料。 | PN 详情 |
| GET | `/api/pn/{id}/receipts` | 读取下单与实收 PN 的入库方向及独立盘点调整 | — | PnReceipts { items, adjustments, total_quantity } | 按方向、好坏件、批次统计有效入库，实收缺失保持空值；不将下单 PN 作为商品合并依据。 | PN 详情 |
| POST | `/api/pn` | 确认新建 PN | { pn_display } | 201，Pn | 归一后精确去重；新建状态为待填，好坏件各一份零库存 SKU。 | 商品列表、手机拍照建档 |
| GET | `/api/pn/lookup` | 按完整 PN 精确查找已有资料 | query: raw | Pn，未找到为 404 | 用于手动确认 PN 和并发新建冲突恢复。未找到才提供明确新建按钮；网络失败不会被当作新 PN。 | 手机拍照建档 |
| PATCH | `/api/pn/{id}` | 人工修改 PN 参数和好坏件描述 | PnUpdate { expected_catalog_revision, brand?, manufacturer?, category_major?, category_minor?, summary?, specs_patch?, skus?: [{ grade, title?, description? }] } | Pn | 必传打开编辑时的 expected_catalog_revision；缺失或过期返回409，保留输入供人工核对，不自动重试覆盖。通常仅提交实际变更字段，库房主动确认文案会同时提交本档标题和描述；specs_patch 仅含变更键，null 删除参数；SKU 仅含变更的标题/描述，保留并发补全的其他值。人工清空也保留意图。不在此调整库存。 | PN 详情、库房管理 |
| GET | `/api/users` | 管理员查看账号列表 | query: page, page_size（默认 20，上限 100）, q?（账号或显示名）, role?（admin/user）, active?, newest_first?（默认 false） | PageResult&lt;User&gt; | — | 账号管理、维修可买 |
| POST | `/api/users` | 管理员创建账号 | { username, password, display_name, role, can_view_purchase? } | 201，User | 账号去首尾空白后长度 3–64；密码 8–128；显示名 1–100。can_view_purchase 默认 false，创建时授权会写审计。 | 账号管理 |
| PATCH | `/api/users/{id}` | 修改账号显示名、角色、启停状态和采购价授权 | { display_name?, role?, active?, can_view_purchase? } | User | 仅管理员；后端保护最后一个有效管理员。can_view_purchase 授予/撤销写审计，对被授权账号的下一个请求立即生效；停用账号同时撤销授权（审计 reason=deactivated），停用状态不可授予，重新启用不自动恢复。前端仅发送被实际改动过的字段（含采购价开关），避免并发编辑时覆盖他人改动；无改动时不发请求；停用请求不携带授权 true，显式撤销的 false 仍发送。 | 账号管理 |
| POST | `/api/users/{id}/reset-password` | 管理员重置账号密码 | { password } | 204，无响应体 | 重置后撤销该账号已有会话，需要重新登录。 | 账号管理 |
| GET | `/api/cycle-sell/settings` | 查看维修入库经办人 | — | { operator_user_id } | — | 维修可买 |
| GET | `/api/cycle-sell/deliveries` | 查看维修送过来的可买货 | — | { items: CycleDelivery[], total, page, page_size } | page 从 1 开始，page_size 默认 50、最大 100。按入库时间倒序，不截断更早的货。每一项的 qty 是这一笔意向的件数；qty_on_hand 仍是该 SKU 当前在手。 | 维修可买 |
| PUT | `/api/cycle-sell/settings` | 保存维修入库经办人 | { operator_user_id } | { operator_user_id } | — | 维修可买 |
| PUT | `/api/cycle-sell/price` | 填写可买货的标价 | { part_id, condition_bucket, list_price_cents } | { ok: true } | — | 维修可买 |

## 按页面

### 商品列表

- `POST /api/uploads/sign` — 获取单张图片的 OSS 直传签名
- `POST /api/images` — OSS 上传完成后登记到 PN 图集
- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话
- `GET /api/pn` — 查询 PN 商品列表
- `GET /api/pn/suggest` — 实时联想商品
- `POST /api/pn` — 确认新建 PN

### PN 详情

- `POST /api/uploads/sign` — 获取单张图片的 OSS 直传签名
- `POST /api/images` — OSS 上传完成后登记到 PN 图集
- `PATCH /api/images/{id}` — 排序、选择通用主图、标记瑕疵或移入图集
- `DELETE /api/images/{id}` — 软删除 PN 图片或候选图
- `GET /api/system/cloud-images` — 读取图片服务暂停与恢复状态
- `GET /api/pn/{id}/catalog-audit` — 查看逐字段人工修改记录
- `POST /api/pn/{id}/refill` — 人工请求补全 PN 文字或查找图片
- `GET /api/pn/{id}/runs` — 查看 PN 最近补全任务及运行记录
- `GET /api/agent-runs/{id}` — 读取单次补全运行详情
- `POST /api/pn/{id}/retry-research` — 明确重试已失败的资料任务
- `POST /api/sku/{id}/adjust` — 按盘点结果修正数量
- `GET /api/sku/{id}/ledger` — 读取数量变动流水
- `GET /api/pn/{id}/price-ref` — 只读查询有权查看的历史售价、采购价及双税基均价
- `GET /api/pn/{id}/master` — 读取商品对应的 itsp 主数据
- `POST /api/pn/{id}/master/rename` — 修改 itsp 主档 PN
- `POST /api/pn/{id}/master/aliases` — 登记 shop 来源的 itsp 别名
- `DELETE /api/pn/{id}/master/aliases/{alias_id}` — 停用 shop 来源的 itsp 别名
- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话
- `GET /api/pn/{id}` — 读取 PN 详情、图库、候选图与好坏件描述
- `GET /api/pn/{id}/sources` — 读取商品字段来源和 Excel 辅助描述
- `GET /api/pn/{id}/receipts` — 读取下单与实收 PN 的入库方向及独立盘点调整
- `PATCH /api/pn/{id}` — 人工修改 PN 参数和好坏件描述

### 批量上传

- `POST /api/uploads/sign` — 获取单张图片的 OSS 直传签名
- `POST /api/images` — OSS 上传完成后登记到 PN 图集
- `POST /api/uploads/match` — 批量按图片文件名精确匹配已有 PN
- `POST /api/inbox` — 把本人完整上传交给共享收件箱后台接收
- `GET /api/inbox` — 分页读取员工共享图片待办
- `GET /api/inbox/{id}` — 读取共享图片状态、候选与领取信息
- `POST /api/inbox/{id}/recognize` — 明确请求后台识别 PN
- `POST /api/inbox/{id}/claim` — 领取或明确接管图片归类
- `DELETE /api/inbox/{id}/claim` — 释放图片待办领取
- `POST /api/inbox/{id}/confirm` — 人工确认共享照片归入已有或新建 PN
- `POST /api/inbox/{id}/retry` — 重试共享图片后台失败步骤
- `DELETE /api/inbox/{id}` — 有审计地移除尚未归类的共享图片
- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话

### 手机拍照建档

- `POST /api/uploads/sign` — 获取单张图片的 OSS 直传签名
- `POST /api/images` — OSS 上传完成后登记到 PN 图集
- `POST /api/inbox` — 把本人完整上传交给共享收件箱后台接收
- `GET /api/inbox` — 分页读取员工共享图片待办
- `GET /api/inbox/{id}` — 读取共享图片状态、候选与领取信息
- `POST /api/inbox/{id}/recognize` — 明确请求后台识别 PN
- `POST /api/inbox/{id}/claim` — 领取或明确接管图片归类
- `DELETE /api/inbox/{id}/claim` — 释放图片待办领取
- `POST /api/inbox/{id}/confirm` — 人工确认共享照片归入已有或新建 PN
- `POST /api/inbox/{id}/retry` — 重试共享图片后台失败步骤
- `DELETE /api/inbox/{id}` — 有审计地移除尚未归类的共享图片
- `POST /api/recognize` — 识别已临时上传的贴码照片中的 PN 候选与物品品类
- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话
- `GET /api/pn/{id}` — 读取 PN 详情、图库、候选图与好坏件描述
- `GET /api/pn/suggest` — 实时联想商品
- `POST /api/pn` — 确认新建 PN
- `GET /api/pn/lookup` — 按完整 PN 精确查找已有资料

### 全局上传队列

- `GET /api/system/cloud-images` — 读取图片服务暂停与恢复状态
- `POST /api/uploads/resumable` — 幂等创建图片分片上传会话
- `GET /api/uploads/{id}/resumable` — 核对 OSS 已上传分片与会话状态
- `POST /api/uploads/{id}/parts/{number}/sign` — 签发单片 OSS PUT 地址
- `POST /api/uploads/{id}/complete` — 幂等合并 OSS 图片分片
- `DELETE /api/uploads/{id}/resumable` — 取消分片会话并清理未完成分片
- `GET /api/pn/{id}` — 读取 PN 详情、图库、候选图与好坏件描述

### PN 别名合并

- `GET /api/system/cloud-images` — 读取图片服务暂停与恢复状态
- `POST /api/alias-merges/preview` — 预览两个 PN 合并后的数量及图片处理
- `POST /api/alias-merges` — 确认预览并创建 PN 别名合并任务
- `GET /api/alias-merges` — 读取 PN 合并任务记录
- `GET /api/alias-merges/{id}` — 读取合并进度与结果
- `POST /api/alias-merges/{id}/retry` — 恢复失败的 PN 合并任务
- `POST /api/alias-merges/{id}/cancel` — 取消尚未完成的 PN 合并并解除预留
- `GET /api/pn/{id}` — 读取 PN 详情、图库、候选图与好坏件描述
- `GET /api/pn/suggest` — 实时联想商品

### 共享图片收件箱

- `POST /api/inbox` — 把本人完整上传交给共享收件箱后台接收
- `GET /api/inbox` — 分页读取员工共享图片待办
- `GET /api/inbox/{id}` — 读取共享图片状态、候选与领取信息
- `POST /api/inbox/{id}/recognize` — 明确请求后台识别 PN
- `POST /api/inbox/{id}/claim` — 领取或明确接管图片归类
- `DELETE /api/inbox/{id}/claim` — 释放图片待办领取
- `POST /api/inbox/{id}/confirm` — 人工确认共享照片归入已有或新建 PN
- `POST /api/inbox/{id}/retry` — 重试共享图片后台失败步骤
- `DELETE /api/inbox/{id}` — 有审计地移除尚未归类的共享图片

### 资料待办

- `GET /api/catalog-tasks` — 按PN查看资料缺项和负责人
- `GET /api/catalog-tasks/assignees` — 读取可分派资料的员工
- `POST /api/pn/{id}/catalog-assignment` — 认领、分派或释放PN资料待办
- `GET /api/pn/{id}/catalog-audit` — 查看逐字段人工修改记录

### 手机商品

- `GET /api/pn/{id}/bundle` — 读取当前好坏件的图片导出数量、资源限制与水印可用性
- `POST /api/pn/{id}/bundle` — 创建图片 ZIP 导出任务
- `GET /api/bundles/{id}` — 查询本人的图片导出进度和分包下载链接
- `POST /api/pn/{id}/refill` — 人工请求补全 PN 文字或查找图片
- `GET /api/pn/{id}/runs` — 查看 PN 最近补全任务及运行记录
- `GET /api/agent-runs/{id}` — 读取单次补全运行详情
- `GET /api/pn` — 查询 PN 商品列表
- `GET /api/pn/{id}` — 读取 PN 详情、图库、候选图与好坏件描述
- `GET /api/pn/suggest` — 实时联想商品

### 库存导入

- `GET /api/imports/config` — 读取 Excel 模板配置状态
- `GET /api/imports` — 查询导入批次
- `GET /api/imports/{id}` — 查看批次预览和当前状态
- `GET /api/imports/{id}/skipped-rows` — 分页查看批次跳过行号及原因
- `POST /api/imports/preview` — 上传 Excel 并预览各 PN 增加数量
- `POST /api/imports/{id}/confirm` — 确认整批入库
- `POST /api/imports/{id}/revert` — 按原因撤销整批入库
- `GET /api/exports/{kind}.csv` — 导出库存、商品或待填 PN
- `GET /api/imports/{id}/raw-rows` — 管理员查看批次原始单元格

### 库存上架

- `GET /api/pn/{id}/price-ref` — 只读查询有权查看的历史售价、采购价及双税基均价
- `GET /api/cycle-sell/store-listings` — 商城员工查看配置店铺的真实在售商品
- `GET /api/cycle-sell/inventory` — 商城员工查看闲鱼上架库存与多店任务状态
- `GET /api/cycle-sell/categories` — 商城员工查看闲鱼可选类目
- `POST /api/cycle-sell/inventory/{sku_id}/publish` — 提交闲鱼上架或更新任务
- `POST /api/cycle-sell/inventory/batches` — 商城员工按请求号提交批量上架或下架
- `GET /api/cycle-sell/inventory/batches` — 查看本人最近提交的库存上架批次
- `GET /api/cycle-sell/inventory/batches/{request_id}` — 按请求号回查上架批次中每项任务的执行结果
- `POST /api/cycle-sell/inventory/{sku_id}/delist` — 提交闲鱼下架任务
- `POST /api/cycle-sell/inventory/{sku_id}/description` — 提交已有闲鱼挂牌的商品图文编辑任务
- `GET /api/cycle-sell/inventory/images/{image_id}` — 商城员工通过短时签名查看库存图库图片
- `GET /api/cycle-sell/shops` — 查看已同步的闲管家店铺与 ERP 权益
- `POST /api/cycle-sell/shops/sync` — 同步当前自研应用的店铺授权列表
- `POST /api/cycle-sell/shops/{authorize_id}/enable` — 添加有效授权的店铺到本地管理
- `POST /api/cycle-sell/categories/sync` — 从闲管家刷新可发布的闲鱼类目

### 原始导入档案

- `GET /api/import-archives` — 管理员查询原始工作簿档案
- `GET /api/import-archives/{id}/raw-rows` — 管理员逐行查看原始工作簿
- `GET /api/imports/{id}/raw-rows` — 管理员查看批次原始单元格

### 库房管理

- `GET /api/warehouse/skus` — 管理员按 PN 查询好坏件及库位余额
- `POST /api/warehouse/receipts` — 管理员向商城库房批量入库
- `POST /api/warehouse/bind` — 管理员绑定 PN 和两档 SKU，核对原库存并建立期初
- `POST /api/warehouse/commands` — 管理员按库位收货、出库、调拨、盘点或改判
- `GET /api/warehouse/skus/{sku_id}/history` — 管理员核查库存凭证
- `PUT /api/warehouse/skus/{sku_id}/offer` — 管理员设置单档默认售价与首发选图
- `GET /api/xgj/orders` — 管理员核对闲管家订单的库存处理状态
- `POST /api/xgj/orders/{order_no}/retry` — 管理员重新同步待核对订单
- `GET /api/return-handoffs` — 维保返件交接列表
- `GET /api/return-handoffs/{handoff_id}` — 按原单核对交接进度
- `POST /api/return-handoffs/{handoff_id}/receive` — 按实物分次核收至 HOLD
- `POST /api/return-handoffs/{handoff_id}/reject` — 拒收交接单全部余量
- `GET /api/cycle-sell/inventory/images/{image_id}` — 商城员工通过短时签名查看库存图库图片
- `GET /api/pn/{id}` — 读取 PN 详情、图库、候选图与好坏件描述
- `PATCH /api/pn/{id}` — 人工修改 PN 参数和好坏件描述

### 机型备件池

- `GET /api/model-parts/master-catalog` — 读取机型、可选 PN 及逐条适用依据
- `POST /api/model-parts/images` — 批量读取备件主图
- `POST /api/model-parts/export` — 导出整机备件池 Excel

### 登录

- `POST /api/auth/login` — 账号密码登录
- `GET /api/auth/me` — 恢复当前登录状态

### 账号管理

- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话
- `GET /api/users` — 管理员查看账号列表
- `POST /api/users` — 管理员创建账号
- `PATCH /api/users/{id}` — 修改账号显示名、角色、启停状态和采购价授权
- `POST /api/users/{id}/reset-password` — 管理员重置账号密码

### 手机原图

- `GET /api/pn/{id}` — 读取 PN 详情、图库、候选图与好坏件描述

### 混合批量上传

- `GET /api/pn/suggest` — 实时联想商品

### 维修可买

- `GET /api/users` — 管理员查看账号列表
- `GET /api/cycle-sell/settings` — 查看维修入库经办人
- `GET /api/cycle-sell/deliveries` — 查看维修送过来的可买货
- `PUT /api/cycle-sell/settings` — 保存维修入库经办人
- `PUT /api/cycle-sell/price` — 填写可买货的标价

## 响应类型

响应类型定义在 `frontend/src/api/types.ts`，HTTP 客户端在 `frontend/src/api/client.ts`。后端完整契约可在运行服务的 `/api/docs` 和 `/api/openapi.json` 查看。所有请求使用同源会话 cookie；登录之外的写请求同时携带 `X-CSRF-Token`。
