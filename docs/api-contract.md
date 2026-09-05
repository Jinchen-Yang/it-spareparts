# 前端对后端的接口契约（由 frontend/src/api/index.ts 自动生成）

> 每改一次页面就重新生成一次：`cd frontend && npm run api-contract`。这份清单就是「前端反推出来的后端功能」——列出的每个接口都有页面在用；没有页面用的接口不要做。

共 42 个接口，涉及 14 个页面。

## 按接口

| 方法 | 路径 | 用途 | 请求 | 响应 | 备注 | 使用页面 |
| --- | --- | --- | --- | --- | --- | --- |
| GET | `/api/accounts` | 账号列表 | — | User[] | — | 账号中心 |
| GET | `/api/auth/me` | 当前登录用户与权限键 | — | User | — | 全局 |
| POST | `/api/auth/login` | 登录（原型：切换当前用户） | { username, password } | { token, user: User } | — | 登录 |
| PATCH | `/api/accounts/{userId}` | 改角色 / 数据权限键 / 停用 | Partial<User> | User | — | 账号中心 |
| GET | `/api/imports/batches` | 导入批次列表 | — | ImportBatch[]（不含 candidateRows） | — | 导入中心 |
| GET | `/api/imports/batches/{batchId}` | 批次详情：预检报告 + 候选行 | — | ImportBatch | — | 导入中心 |
| POST | `/api/imports/preview` | 上传 Excel，零写入预检：双表头解析、三路信号候选识别、脱敏列 / 空列、差异 | multipart: file, docType, Idempotency-Key | ImportBatch(status=pending, report, candidateRows) | 同 SHA256 已 applied → 直接返回旧批次。子表列的字段码前缀是随机串（入库单 stacyxku…、发货单 sapeljdnhhuqwh…、销售订单 shwcgtgptew90…、返库单 syiijz52vseawt…），不可依赖，必须按中文名前缀「备件明细. / 订单明细.」匹配；列数不能作模板身份判据（真实入库单 155 列、发货单 165、销售订单 171、返库单 121，由用户逐次勾选）。docType=sales_order_pricebook 只抽价格库，不产生候选行。 | 导入中心 |
| POST | `/api/imports/batches/{batchId}/apply` | 应用批次：勾选行建档并进入变卖（一行一件，不拆分） | { selectedRowKeys: string[], selectAllMatching?: {signal?, warehouse?, month?}, Idempotency-Key } | { createdDossierIds: string[], skipped: {key, reason}[] } | 整批事务：任一行失败零写入。幂等键 = (入库单号, 明细 ObjectId)，不用 SN —— 实测 SN 非空 52,112 但唯一只有 51,260，约 850 个 SN 重复出现（同件多次进出）。数量恒为 1（52,117/52,119），qty≠1 的行进异常清单不自动建档。 | 导入中心 |
| GET | `/api/dossiers` | 档案列表（按状态 / 来源 / 品类 / 可维修性 / 有无参考价 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号） | query: status[], q, provenance[], category, repairability[], noPriceRefOnly, weakOnly, claimant, page, pageSize, sort | { items: Dossier[], total, facets: { byStatus, byRepairability, noPriceRef } } | 存量约 2,800 件、每月新增约 500 件 → 服务端 keyset 分页（页长 50，P95 < 500ms），facets 由后端一次算好，前端不做第二次全量请求 | 档案列表、可领清单、我领的、上传与收件箱、打扮工作台 |
| GET | `/api/dossiers/{dossierId}` | 档案详情：时间线、附件、检测、型号、参考价、文案 / 准备包版本、领单、成交 | — | Dossier（项目 / 客户字段按 data_customer 脱敏） | — | 档案详情 |
| POST | `/api/dossiers/{dossierId}/identity` | 补录 SN（身份单向升级，旧键留作别名） | { sn?, selfCode?, evidenceFileId? } | Dossier | 身份键 v0.5 两级，只允许 internal→sn；自贴码只作可扫码别名，与 SN 不一致时置 identity_conflict 交人工（实测 SN == 自贴码 52,111/52,119 = 99.98%）。身份键**不唯一**：约 850 个 SN 在入库单里重复出现（同件多次进出），同 SN 允许多条活动档案，只在详情页提示「同 SN 另有 N 条档案」 | 档案详情、上传与收件箱 |
| POST | `/api/dossiers/{dossierId}/provenance` | 人工改判来源类型 | { provenanceKind, reason } | Dossier | — | 档案详情 |
| POST | `/api/dossiers/{dossierId}/terminate` | 终止档案（退回来源 / 遗失 / 并入，v0.5 三值），领单一并关闭 | { terminalReason, note, mergedIntoId? } | Dossier | 管理员；可撤销回待补全（merged 除外）。v0.5 删除 split「已拆分」：入库数量恒为 1（52,117/52,119），拆分路径命中 0 行 | 档案详情 |
| POST | `/api/dossiers/{dossierId}/reopen` | 撤销终止，回到待补全 | { reason } | Dossier | — | 档案详情 |
| POST | `/api/dossiers/{dossierId}/void` | 作废错建档案（仅待补全且无领单） | { reason } | Dossier | — | 档案详情 |
| PUT | `/api/dossiers/{dossierId}/inspection` | 保存检测记录（结论 / 成色 / 缺陷 / 报告文件） | InspectionRecord | Dossier | 修改已就绪档案的检测结论 → 准备包过期、退回待补全 | 档案详情、上传与收件箱 |
| POST | `/api/dossiers/{dossierId}/attachments` | 单件上传图片 / 视频 / PDF 并指定用途 | multipart: file, kind | Dossier | 同 sha256 复用 file_id 只新建关联 | 档案详情、上传与收件箱 |
| DELETE | `/api/dossiers/{dossierId}/attachments/{fileId}` | 移除附件关联（文件保留） | — | Dossier | 删主图 → 补全项失效自动退回 | 档案详情 |
| POST | `/api/attachments/zip` | zip 批量上传，按文件名 {SN}__序号 / 子目录 SN 自动匹配 | multipart: zip | { matched, pending, duplicate, items: InboxItem[] } | zip 按 sha256 幂等；未命中进收件箱不丢弃 | 上传与收件箱 |
| GET | `/api/attachments/inbox` | 待匹配收件箱（含已匹配 / 重复的历史） | — | InboxItem[] | — | 上传与收件箱 |
| POST | `/api/attachments/inbox/{inboxId}/resolve` | 手工指派到档案或拒绝 | { dossierId?, kind?, reject? } | InboxItem | — | 上传与收件箱 |
| POST | `/api/dossiers/{dossierId}/price-ref/refresh` | 按当前价格库版本重算该档案的参考价快照 | — | Dossier | 价格来源是本地导入的公司销售订单价格库（317 个有效 PN），不调任何外部系统；价格库有新批次时按 PN 去重批量重算 | 档案详情、打扮工作台 |
| POST | `/api/imports/price-book` | 上传销售订单.xlsx 建立 2C 价格库：只抽 PN → 单价 / 含税标志 / 数量 / 订单日期，不建档 | multipart: file, Idempotency-Key | ImportBatch(docType=sales_order_pricebook, report.priceBook) | 复用同一套双表头解析器（815 行 0.68 秒）。客户名列在导入时归一为渠道标签「闲鱼 / 淘宝 / 企业客户」并丢弃姓名 —— 真实客户名就是本公司销售的姓名，绝不入库。实测 317 个 PN 有有效单价，闲鱼 / 淘宝行恒「不含税·税率 0%」，企业客户行恒「含税·13%」，跨口径比较前统一折未税。 | 导入中心 |
| GET | `/api/price-book` | 价格库浏览：按 PN 搜索，可只看无成交记录的 PN | query: pn, onlyMissing, page, pageSize | { items: PriceBookEntry[], total } | — | 导入中心、档案详情、统计 |
| GET | `/api/price-book/coverage` | 价格库覆盖率：候选池命中 / 未命中件数与 Top 未命中 PN | — | PriceBookCoverage | 实测命中 1,536 / 未命中 1,560（49.6%）。PN 归一化（U+2011→-、大小写、固件版本尾串）实测**不提升**覆盖率，未命中是目录缺口不是脏数据。 | 导入中心、统计 |
| POST | `/api/price-book/{pn}/manual` | 给未命中的 PN 人工定一个参考价（带理由与有效期） | { price, reason, validUntil? } | PriceBookEntry | 覆盖候选池 50.4% 无任何内部成交价的件（含 26 张仍在库的 NVIDIA 计算卡，公司内部一次成交价都没有）。成交回填时首次成交价也会写回价格库自我扩充。 | 档案详情、导入中心 |
| POST | `/api/imports/master-dict` | 上传发货单 / 销售订单，只抽 ObjectID → 品牌 / 产品大类 / 产品小类中文名映射，不建档 | multipart: file | { brands, majors, minors, resolvedPool, poolTotal } | 入库单明细只给大类 / 小类 / 品牌的 ObjectID（明细列 .F0000082/83/84/85），不给中文名；发货单与销售订单才有中文名。实测发货单可学出 594 个 PN → 51 品牌 / 16 大类 / 42 小类；候选池行级可映射随匹配口径为 2,199/3,096（PN 精确，71.0%）~ 2,876/3,096（品牌 token 宽松，92.9%），KPI 必须标注口径。发货单学不到新品牌与新小类，仍需甲方再导一份产品档案对象。 | 导入中心、系统设置 |
| POST | `/api/dossiers/{dossierId}/dressing/run` | 生成一版打扮草稿：文案（LLM / 模板）+ 联网补全（带来源 URL）+ 海报 + 报告合并 PDF | { useLlm, webEnrich } | Dossier（新增 CopyVersion 与 KitVersion(draft)） | 异步任务；未配置 key 自动降级为模板；每次重跑新版本 | 打扮工作台、档案详情 |
| POST | `/api/dossiers/{dossierId}/copies` | 人工修改文案 → 新版本（manual），旧版本保留 | { title, description, keywords, basedOnCopyId } | Dossier | — | 打扮工作台 |
| POST | `/api/kits/{kitVersionId}/checklist/{key}` | 勾选 / 取消五项质量勾选之一（徽标，默认不作可领前置） | { checked } | KitVersion | — | 打扮工作台、准备包 |
| PUT | `/api/kits/{kitVersionId}/images` | 调整准备包图片顺序（首图=主图） | { imageFileIds: string[] } | KitVersion | — | 准备包 |
| GET | `/api/kits/{kitVersionId}/bundle` | 下载准备包 zip（copy.txt + images + poster + report.pdf + price_ref.md） | — | 302 → 短期签名下载地址；写下载审计 | — | 准备包 |
| POST | `/api/dossiers/{dossierId}/claims` | 「我来卖」登记领单（允许多人并列，同一人一条有效） | { note? } | Dossier | 不做先到先得锁定；数据库只约束 (dossier, user) 一条有效 | 可领清单、档案详情 |
| POST | `/api/claims/{claimId}/withdraw` | 放弃领单；档案无任何有效领单时回到可领 | { reason? } | Dossier | — | 我领的、档案详情 |
| POST | `/api/claims/{claimId}/transfer` | 转让给同事（单步生效，受让人可再放弃） | { toUserId } | Dossier | — | 我领的、档案详情 |
| POST | `/api/claims/{claimId}/admin-release` | 管理员登记线下结果：释放某人的领单（理由必填，只为留痕） | { reason(≥4 字) } | Dossier | 不是裁决；批量改派见 /api/claims/bulk-reassign | 档案详情 |
| POST | `/api/dossiers/{dossierId}/deal` | 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单 | { soldByUserId, soldPrice(必填,2C 实收价 / 未税), soldAt, buyerNote(不存手机号), channel: xianyu\|taobao\|other, channelAccountText(渠道账号别名 XY-01…/TB-01…), listPrice? } | Dossier（含 Deal） | 闲鱼 / 淘宝渠道恒不含税，回填价即实收价，不要按含税录。渠道账号用别名（XY-01…/TB-01…），账号原名含员工姓名，不入库。成交价同时写回价格库，扩充未命中 PN 的参考。 | 成交回填、我领的、档案详情 |
| POST | `/api/deals/{dealId}/cancel` | 成交撤销（需理由），档案回已领；其余已关闭领单不恢复 | { reason } | Dossier | — | 档案详情 |
| GET | `/api/stats/overview` | 统计视图：在册 / 可领 / 已领 / 已售出、按人、按型号、长期未售 | — | Stats | M1；只展示，不算财务毛利 | 统计 |
| GET | `/api/settings` | 单例业务设置 | — | BusinessSettings | — | 系统设置、导入中心 |
| PUT | `/api/settings` | 修改业务设置（候选判定规则 / 折价率 / 门槛开关 / 补全项 / 运费默认 / AI 开关） | Partial<BusinessSettings> | BusinessSettings | 管理员；每次变更写审计 | 系统设置 |
| GET | `/api/audit` | 审计日志 | query: entity, actor, page | AuditLog[] | — | 系统设置 |

## 按页面

### 账号中心

- `GET /api/accounts` — 账号列表
- `PATCH /api/accounts/{userId}` — 改角色 / 数据权限键 / 停用

### 全局

- `GET /api/auth/me` — 当前登录用户与权限键

### 登录

- `POST /api/auth/login` — 登录（原型：切换当前用户）

### 导入中心

- `GET /api/imports/batches` — 导入批次列表
- `GET /api/imports/batches/{batchId}` — 批次详情：预检报告 + 候选行
- `POST /api/imports/preview` — 上传 Excel，零写入预检：双表头解析、三路信号候选识别、脱敏列 / 空列、差异
- `POST /api/imports/batches/{batchId}/apply` — 应用批次：勾选行建档并进入变卖（一行一件，不拆分）
- `POST /api/imports/price-book` — 上传销售订单.xlsx 建立 2C 价格库：只抽 PN → 单价 / 含税标志 / 数量 / 订单日期，不建档
- `GET /api/price-book` — 价格库浏览：按 PN 搜索，可只看无成交记录的 PN
- `GET /api/price-book/coverage` — 价格库覆盖率：候选池命中 / 未命中件数与 Top 未命中 PN
- `POST /api/price-book/{pn}/manual` — 给未命中的 PN 人工定一个参考价（带理由与有效期）
- `POST /api/imports/master-dict` — 上传发货单 / 销售订单，只抽 ObjectID → 品牌 / 产品大类 / 产品小类中文名映射，不建档
- `GET /api/settings` — 单例业务设置

### 档案列表

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 可维修性 / 有无参考价 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）

### 可领清单

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 可维修性 / 有无参考价 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/dossiers/{dossierId}/claims` — 「我来卖」登记领单（允许多人并列，同一人一条有效）

### 我领的

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 可维修性 / 有无参考价 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/claims/{claimId}/withdraw` — 放弃领单；档案无任何有效领单时回到可领
- `POST /api/claims/{claimId}/transfer` — 转让给同事（单步生效，受让人可再放弃）
- `POST /api/dossiers/{dossierId}/deal` — 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单

### 上传与收件箱

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 可维修性 / 有无参考价 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/dossiers/{dossierId}/identity` — 补录 SN（身份单向升级，旧键留作别名）
- `PUT /api/dossiers/{dossierId}/inspection` — 保存检测记录（结论 / 成色 / 缺陷 / 报告文件）
- `POST /api/dossiers/{dossierId}/attachments` — 单件上传图片 / 视频 / PDF 并指定用途
- `POST /api/attachments/zip` — zip 批量上传，按文件名 {SN}__序号 / 子目录 SN 自动匹配
- `GET /api/attachments/inbox` — 待匹配收件箱（含已匹配 / 重复的历史）
- `POST /api/attachments/inbox/{inboxId}/resolve` — 手工指派到档案或拒绝

### 打扮工作台

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 可维修性 / 有无参考价 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/dossiers/{dossierId}/price-ref/refresh` — 按当前价格库版本重算该档案的参考价快照
- `POST /api/dossiers/{dossierId}/dressing/run` — 生成一版打扮草稿：文案（LLM / 模板）+ 联网补全（带来源 URL）+ 海报 + 报告合并 PDF
- `POST /api/dossiers/{dossierId}/copies` — 人工修改文案 → 新版本（manual），旧版本保留
- `POST /api/kits/{kitVersionId}/checklist/{key}` — 勾选 / 取消五项质量勾选之一（徽标，默认不作可领前置）

### 档案详情

- `GET /api/dossiers/{dossierId}` — 档案详情：时间线、附件、检测、型号、参考价、文案 / 准备包版本、领单、成交
- `POST /api/dossiers/{dossierId}/identity` — 补录 SN（身份单向升级，旧键留作别名）
- `POST /api/dossiers/{dossierId}/provenance` — 人工改判来源类型
- `POST /api/dossiers/{dossierId}/terminate` — 终止档案（退回来源 / 遗失 / 并入，v0.5 三值），领单一并关闭
- `POST /api/dossiers/{dossierId}/reopen` — 撤销终止，回到待补全
- `POST /api/dossiers/{dossierId}/void` — 作废错建档案（仅待补全且无领单）
- `PUT /api/dossiers/{dossierId}/inspection` — 保存检测记录（结论 / 成色 / 缺陷 / 报告文件）
- `POST /api/dossiers/{dossierId}/attachments` — 单件上传图片 / 视频 / PDF 并指定用途
- `DELETE /api/dossiers/{dossierId}/attachments/{fileId}` — 移除附件关联（文件保留）
- `POST /api/dossiers/{dossierId}/price-ref/refresh` — 按当前价格库版本重算该档案的参考价快照
- `GET /api/price-book` — 价格库浏览：按 PN 搜索，可只看无成交记录的 PN
- `POST /api/price-book/{pn}/manual` — 给未命中的 PN 人工定一个参考价（带理由与有效期）
- `POST /api/dossiers/{dossierId}/dressing/run` — 生成一版打扮草稿：文案（LLM / 模板）+ 联网补全（带来源 URL）+ 海报 + 报告合并 PDF
- `POST /api/dossiers/{dossierId}/claims` — 「我来卖」登记领单（允许多人并列，同一人一条有效）
- `POST /api/claims/{claimId}/withdraw` — 放弃领单；档案无任何有效领单时回到可领
- `POST /api/claims/{claimId}/transfer` — 转让给同事（单步生效，受让人可再放弃）
- `POST /api/claims/{claimId}/admin-release` — 管理员登记线下结果：释放某人的领单（理由必填，只为留痕）
- `POST /api/dossiers/{dossierId}/deal` — 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单
- `POST /api/deals/{dealId}/cancel` — 成交撤销（需理由），档案回已领；其余已关闭领单不恢复

### 统计

- `GET /api/price-book` — 价格库浏览：按 PN 搜索，可只看无成交记录的 PN
- `GET /api/price-book/coverage` — 价格库覆盖率：候选池命中 / 未命中件数与 Top 未命中 PN
- `GET /api/stats/overview` — 统计视图：在册 / 可领 / 已领 / 已售出、按人、按型号、长期未售

### 系统设置

- `POST /api/imports/master-dict` — 上传发货单 / 销售订单，只抽 ObjectID → 品牌 / 产品大类 / 产品小类中文名映射，不建档
- `GET /api/settings` — 单例业务设置
- `PUT /api/settings` — 修改业务设置（候选判定规则 / 折价率 / 门槛开关 / 补全项 / 运费默认 / AI 开关）
- `GET /api/audit` — 审计日志

### 准备包

- `POST /api/kits/{kitVersionId}/checklist/{key}` — 勾选 / 取消五项质量勾选之一（徽标，默认不作可领前置）
- `PUT /api/kits/{kitVersionId}/images` — 调整准备包图片顺序（首图=主图）
- `GET /api/kits/{kitVersionId}/bundle` — 下载准备包 zip（copy.txt + images + poster + report.pdf + price_ref.md）

### 成交回填

- `POST /api/dossiers/{dossierId}/deal` — 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单

## 实体类型

字段级定义见 `frontend/src/domain/types.ts`（与 `docs/02-电商系统结构草案.md` §2 对应）。后端响应按该文件的接口形状返回即可，前端不需要改页面。
