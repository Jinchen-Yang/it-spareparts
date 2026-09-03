# 前端对后端的接口契约（由 frontend/src/api/index.ts 自动生成）

> 每改一次页面就重新生成一次：`cd frontend && npm run api-contract`。这份清单就是「前端反推出来的后端功能」——列出的每个接口都有页面在用；没有页面用的接口不要做。

共 37 个接口，涉及 14 个页面。

## 按接口

| 方法 | 路径 | 用途 | 请求 | 响应 | 备注 | 使用页面 |
| --- | --- | --- | --- | --- | --- | --- |
| GET | `/api/accounts` | 账号列表 | — | User[] | — | 账号中心 |
| GET | `/api/auth/me` | 当前登录用户与权限键 | — | User | — | 全局 |
| POST | `/api/auth/login` | 登录（原型：切换当前用户） | { username, password } | { token, user: User } | — | 登录 |
| PATCH | `/api/accounts/{userId}` | 改角色 / 数据权限键 / 停用 | Partial<User> | User | — | 账号中心 |
| GET | `/api/imports/batches` | 导入批次列表 | — | ImportBatch[]（不含 candidateRows） | — | 导入中心 |
| GET | `/api/imports/batches/{batchId}` | 批次详情：预检报告 + 候选行 | — | ImportBatch | — | 导入中心 |
| POST | `/api/imports/preview` | 上传 Excel，零写入预检：双表头解析、白名单候选识别、脱敏列、差异 | multipart: file, docType, Idempotency-Key | ImportBatch(status=pending, report, candidateRows) | 同 SHA256 已 applied → 直接返回旧批次；49 列窄表拒绝 | 导入中心 |
| POST | `/api/imports/batches/{batchId}/apply` | 应用批次：勾选行建档并进入变卖（qty=N 建 N 条弱身份档案） | { selectedRowKeys: string[], Idempotency-Key } | { createdDossierIds: string[], skipped: {key, reason}[] } | 整批事务：任一行失败零写入；同 (source_line, split_index) 防重 | 导入中心 |
| GET | `/api/dossiers` | 档案列表（按状态 / 来源 / 品类 / 弱身份 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号） | query: status[], q, provenance[], category, weakOnly, claimant, page, pageSize | { items: Dossier[], total } | — | 档案列表、可领清单、我领的、上传与收件箱、打扮工作台 |
| GET | `/api/dossiers/{dossierId}` | 档案详情：时间线、附件、检测、型号、参考价、文案 / 准备包版本、领单、成交 | — | Dossier（项目 / 客户字段按 data_customer 脱敏） | — | 档案详情 |
| POST | `/api/dossiers/{dossierId}/identity` | 补录 SN / 自贴码（身份单向升级，旧键留作别名） | { sn?, selfCode?, evidenceFileId? } | Dossier | 只允许 internal→self_code→sn；活动档案身份键唯一 | 档案详情、上传与收件箱 |
| POST | `/api/dossiers/{dossierId}/provenance` | 人工改判来源类型 | { provenanceKind, reason } | Dossier | — | 档案详情 |
| POST | `/api/dossiers/{dossierId}/terminate` | 终止档案（退回来源 / 遗失 / 并入 / 拆分），领单一并关闭 | { terminalReason, note, mergedIntoId? } | Dossier | 管理员；可撤销回待补全（merged 除外） | 档案详情 |
| POST | `/api/dossiers/{dossierId}/reopen` | 撤销终止，回到待补全 | { reason } | Dossier | — | 档案详情 |
| POST | `/api/dossiers/{dossierId}/void` | 作废错建档案（仅待补全且无领单） | { reason } | Dossier | — | 档案详情 |
| PUT | `/api/dossiers/{dossierId}/inspection` | 保存检测记录（结论 / 成色 / 缺陷 / 报告文件） | InspectionRecord | Dossier | 修改已就绪档案的检测结论 → 准备包过期、退回待补全 | 档案详情、上传与收件箱 |
| POST | `/api/dossiers/{dossierId}/attachments` | 单件上传图片 / 视频 / PDF 并指定用途 | multipart: file, kind | Dossier | 同 sha256 复用 file_id 只新建关联 | 档案详情、上传与收件箱 |
| DELETE | `/api/dossiers/{dossierId}/attachments/{fileId}` | 移除附件关联（文件保留） | — | Dossier | 删主图 → 补全项失效自动退回 | 档案详情 |
| POST | `/api/attachments/zip` | zip 批量上传，按文件名 {SN}__序号 / 子目录 SN 自动匹配 | multipart: zip | { matched, pending, duplicate, items: InboxItem[] } | zip 按 sha256 幂等；未命中进收件箱不丢弃 | 上传与收件箱 |
| GET | `/api/attachments/inbox` | 待匹配收件箱（含已匹配 / 重复的历史） | — | InboxItem[] | — | 上传与收件箱 |
| POST | `/api/attachments/inbox/{inboxId}/resolve` | 手工指派到档案或拒绝 | { dossierId?, kind?, reject? } | InboxItem | — | 上传与收件箱 |
| POST | `/api/dossiers/{dossierId}/price-ref/refresh` | 人工刷新该型号参考价快照（调 it-spareparts 只读接口） | — | Dossier | 夜间任务按 PN 去重批量刷新；失败保留旧快照并标过期 | 档案详情、打扮工作台 |
| POST | `/api/dossiers/{dossierId}/dressing/run` | 生成一版打扮草稿：文案（LLM / 模板）+ 联网补全（带来源 URL）+ 海报 + 报告合并 PDF | { useLlm, webEnrich } | Dossier（新增 CopyVersion 与 KitVersion(draft)） | 异步任务；未配置 key 自动降级为模板；每次重跑新版本 | 打扮工作台、档案详情 |
| POST | `/api/dossiers/{dossierId}/copies` | 人工修改文案 → 新版本（manual），旧版本保留 | { title, description, keywords, basedOnCopyId } | Dossier | — | 打扮工作台 |
| POST | `/api/kits/{kitVersionId}/checklist/{key}` | 勾选 / 取消五项质量勾选之一（徽标，默认不作可领前置） | { checked } | KitVersion | — | 打扮工作台、准备包 |
| PUT | `/api/kits/{kitVersionId}/images` | 调整准备包图片顺序（首图=主图） | { imageFileIds: string[] } | KitVersion | — | 准备包 |
| GET | `/api/kits/{kitVersionId}/bundle` | 下载准备包 zip（copy.txt + images + poster + report.pdf + price_ref.md） | — | 302 → 短期签名下载地址；写下载审计 | — | 准备包 |
| POST | `/api/dossiers/{dossierId}/claims` | 「我来卖」登记领单（允许多人并列，同一人一条有效） | { note? } | Dossier | 不做先到先得锁定；数据库只约束 (dossier, user) 一条有效 | 可领清单、档案详情 |
| POST | `/api/claims/{claimId}/withdraw` | 放弃领单；档案无任何有效领单时回到可领 | { reason? } | Dossier | — | 我领的、档案详情 |
| POST | `/api/claims/{claimId}/transfer` | 转让给同事（单步生效，受让人可再放弃） | { toUserId } | Dossier | — | 我领的、档案详情 |
| POST | `/api/claims/{claimId}/admin-release` | 管理员登记线下结果：释放某人的领单（理由必填，只为留痕） | { reason(≥4 字) } | Dossier | 不是裁决；批量改派见 /api/claims/bulk-reassign | 档案详情 |
| POST | `/api/dossiers/{dossierId}/deal` | 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单 | { soldByUserId, soldPrice(必填,含税), soldAt, buyerNote(不存手机号), channel, channelAccountText?, listPrice? } | Dossier（含 Deal） | 弱身份件只强提示不拒绝 | 成交回填、我领的、档案详情 |
| POST | `/api/deals/{dealId}/cancel` | 成交撤销（需理由），档案回已领；其余已关闭领单不恢复 | { reason } | Dossier | — | 档案详情 |
| GET | `/api/stats/overview` | 统计视图：在册 / 可领 / 已领 / 已售出、按人、按型号、长期未售 | — | Stats | M1；只展示，不算财务毛利 | 统计 |
| GET | `/api/settings` | 单例业务设置 | — | BusinessSettings | — | 系统设置、导入中心 |
| PUT | `/api/settings` | 修改业务设置（白名单 / 门槛开关 / 补全项 / 运费默认 / AI 开关） | Partial<BusinessSettings> | BusinessSettings | 管理员；每次变更写审计 | 系统设置 |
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
- `POST /api/imports/preview` — 上传 Excel，零写入预检：双表头解析、白名单候选识别、脱敏列、差异
- `POST /api/imports/batches/{batchId}/apply` — 应用批次：勾选行建档并进入变卖（qty=N 建 N 条弱身份档案）
- `GET /api/settings` — 单例业务设置

### 档案列表

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 弱身份 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）

### 可领清单

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 弱身份 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/dossiers/{dossierId}/claims` — 「我来卖」登记领单（允许多人并列，同一人一条有效）

### 我领的

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 弱身份 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/claims/{claimId}/withdraw` — 放弃领单；档案无任何有效领单时回到可领
- `POST /api/claims/{claimId}/transfer` — 转让给同事（单步生效，受让人可再放弃）
- `POST /api/dossiers/{dossierId}/deal` — 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单

### 上传与收件箱

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 弱身份 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/dossiers/{dossierId}/identity` — 补录 SN / 自贴码（身份单向升级，旧键留作别名）
- `PUT /api/dossiers/{dossierId}/inspection` — 保存检测记录（结论 / 成色 / 缺陷 / 报告文件）
- `POST /api/dossiers/{dossierId}/attachments` — 单件上传图片 / 视频 / PDF 并指定用途
- `POST /api/attachments/zip` — zip 批量上传，按文件名 {SN}__序号 / 子目录 SN 自动匹配
- `GET /api/attachments/inbox` — 待匹配收件箱（含已匹配 / 重复的历史）
- `POST /api/attachments/inbox/{inboxId}/resolve` — 手工指派到档案或拒绝

### 打扮工作台

- `GET /api/dossiers` — 档案列表（按状态 / 来源 / 品类 / 弱身份 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）
- `POST /api/dossiers/{dossierId}/price-ref/refresh` — 人工刷新该型号参考价快照（调 it-spareparts 只读接口）
- `POST /api/dossiers/{dossierId}/dressing/run` — 生成一版打扮草稿：文案（LLM / 模板）+ 联网补全（带来源 URL）+ 海报 + 报告合并 PDF
- `POST /api/dossiers/{dossierId}/copies` — 人工修改文案 → 新版本（manual），旧版本保留
- `POST /api/kits/{kitVersionId}/checklist/{key}` — 勾选 / 取消五项质量勾选之一（徽标，默认不作可领前置）

### 档案详情

- `GET /api/dossiers/{dossierId}` — 档案详情：时间线、附件、检测、型号、参考价、文案 / 准备包版本、领单、成交
- `POST /api/dossiers/{dossierId}/identity` — 补录 SN / 自贴码（身份单向升级，旧键留作别名）
- `POST /api/dossiers/{dossierId}/provenance` — 人工改判来源类型
- `POST /api/dossiers/{dossierId}/terminate` — 终止档案（退回来源 / 遗失 / 并入 / 拆分），领单一并关闭
- `POST /api/dossiers/{dossierId}/reopen` — 撤销终止，回到待补全
- `POST /api/dossiers/{dossierId}/void` — 作废错建档案（仅待补全且无领单）
- `PUT /api/dossiers/{dossierId}/inspection` — 保存检测记录（结论 / 成色 / 缺陷 / 报告文件）
- `POST /api/dossiers/{dossierId}/attachments` — 单件上传图片 / 视频 / PDF 并指定用途
- `DELETE /api/dossiers/{dossierId}/attachments/{fileId}` — 移除附件关联（文件保留）
- `POST /api/dossiers/{dossierId}/price-ref/refresh` — 人工刷新该型号参考价快照（调 it-spareparts 只读接口）
- `POST /api/dossiers/{dossierId}/dressing/run` — 生成一版打扮草稿：文案（LLM / 模板）+ 联网补全（带来源 URL）+ 海报 + 报告合并 PDF
- `POST /api/dossiers/{dossierId}/claims` — 「我来卖」登记领单（允许多人并列，同一人一条有效）
- `POST /api/claims/{claimId}/withdraw` — 放弃领单；档案无任何有效领单时回到可领
- `POST /api/claims/{claimId}/transfer` — 转让给同事（单步生效，受让人可再放弃）
- `POST /api/claims/{claimId}/admin-release` — 管理员登记线下结果：释放某人的领单（理由必填，只为留痕）
- `POST /api/dossiers/{dossierId}/deal` — 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单
- `POST /api/deals/{dealId}/cancel` — 成交撤销（需理由），档案回已领；其余已关闭领单不恢复

### 准备包

- `POST /api/kits/{kitVersionId}/checklist/{key}` — 勾选 / 取消五项质量勾选之一（徽标，默认不作可领前置）
- `PUT /api/kits/{kitVersionId}/images` — 调整准备包图片顺序（首图=主图）
- `GET /api/kits/{kitVersionId}/bundle` — 下载准备包 zip（copy.txt + images + poster + report.pdf + price_ref.md）

### 成交回填

- `POST /api/dossiers/{dossierId}/deal` — 成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单

### 统计

- `GET /api/stats/overview` — 统计视图：在册 / 可领 / 已领 / 已售出、按人、按型号、长期未售

### 系统设置

- `GET /api/settings` — 单例业务设置
- `PUT /api/settings` — 修改业务设置（白名单 / 门槛开关 / 补全项 / 运费默认 / AI 开关）
- `GET /api/audit` — 审计日志

## 实体类型

字段级定义见 `frontend/src/domain/types.ts`（与 `docs/02-电商系统结构草案.md` §2 对应）。后端响应按该文件的接口形状返回即可，前端不需要改页面。
