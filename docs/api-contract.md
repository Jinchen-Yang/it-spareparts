# 前端对后端的接口契约（由 frontend/src/api/index.ts 自动生成）

> 页面接口有变更时执行：`cd frontend && npm run api-contract`。这里只列当前前端已接入的接口；后端基础设施接口和后续步骤的计划接口不在本清单中。

共 11 个接口，涉及 4 个页面。

## 按接口

| 方法 | 路径 | 用途 | 请求 | 响应 | 备注 | 使用页面 |
| --- | --- | --- | --- | --- | --- | --- |
| POST | `/api/auth/login` | 账号密码登录 | { username, password } | Session { user, csrf_token } | 服务端设置 HttpOnly 会话 cookie；密码和令牌不写入浏览器持久存储。 | 登录 |
| GET | `/api/auth/me` | 恢复当前登录状态 | — | Session { user, csrf_token } | 401 时清除前端用户数据和 CSRF 令牌，返回登录页。 | 登录、商品列表、PN 详情、账号管理 |
| POST | `/api/auth/logout` | 注销当前会话 | — | 204，无响应体 | 写请求携带 X-CSRF-Token；服务端清除会话 cookie。 | 商品列表、PN 详情、账号管理 |
| GET | `/api/pn` | 查询 PN 商品列表 | query: q, category, missing_image, fill_status, page, page_size | PageResult&lt;Pn&gt; | category 为大类；默认包含零库存 PN。 | 商品列表 |
| GET | `/api/pn/{id}` | 读取 PN 详情与好坏件描述 | — | Pn，含两个 SKU | — | PN 详情 |
| POST | `/api/pn` | 确认新建 PN | { pn_display } | 201，Pn | 归一后精确去重；新建状态为待填，好坏件各一份零库存 SKU。 | 商品列表 |
| PATCH | `/api/pn/{id}` | 人工修改 PN 参数和好坏件描述 | PnUpdate { brand?, category_major?, category_minor?, summary?, specs?, skus?: [{ grade, title, description }] } | Pn | 修改后补全状态为已确认；不在此调整库存。 | PN 详情 |
| GET | `/api/users` | 管理员查看账号列表 | query: page, page_size（默认 20，上限 100） | PageResult&lt;User&gt; | — | 账号管理 |
| POST | `/api/users` | 管理员创建账号 | { username, password, display_name, role } | 201，User | 账号去首尾空白后长度 3–64；密码 8–128；显示名 1–100。 | 账号管理 |
| PATCH | `/api/users/{id}` | 修改账号显示名、角色和启停状态 | { display_name?, role?, active? } | User | 仅管理员；后端保护最后一个有效管理员。 | 账号管理 |
| POST | `/api/users/{id}/reset-password` | 管理员重置账号密码 | { password } | 204，无响应体 | 重置后撤销该账号已有会话，需要重新登录。 | 账号管理 |

## 按页面

### 登录

- `POST /api/auth/login` — 账号密码登录
- `GET /api/auth/me` — 恢复当前登录状态

### 商品列表

- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话
- `GET /api/pn` — 查询 PN 商品列表
- `POST /api/pn` — 确认新建 PN

### PN 详情

- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话
- `GET /api/pn/{id}` — 读取 PN 详情与好坏件描述
- `PATCH /api/pn/{id}` — 人工修改 PN 参数和好坏件描述

### 账号管理

- `GET /api/auth/me` — 恢复当前登录状态
- `POST /api/auth/logout` — 注销当前会话
- `GET /api/users` — 管理员查看账号列表
- `POST /api/users` — 管理员创建账号
- `PATCH /api/users/{id}` — 修改账号显示名、角色和启停状态
- `POST /api/users/{id}/reset-password` — 管理员重置账号密码

## 响应类型

响应类型定义在 `frontend/src/api/types.ts`，HTTP 客户端在 `frontend/src/api/client.ts`。后端完整契约可在运行服务的 `/api/docs` 和 `/api/openapi.json` 查看。所有请求使用同源会话 cookie；登录之外的写请求同时携带 `X-CSRF-Token`。
