# 05 · Codex 云环境交接报告（2026-10-11）

> 给在 **Codex 云环境**里接手 spareparts-shop 的 agent。这份文件可以直接作为任务说明使用：先按 §1 把材料拉下来读完，再按 §5 开工。

---

## 0. 一句话

把 spareparts-shop **推倒重来**，做成「**PN 图库 + 库存**」系统：PN（加好坏件）是商品，图片挂在 PN 上，库存按数量计，SN 退到后台。需求已经定稿，实施方案也写好了，你的工作是**照方案写代码**。

---

## 1. 先读这些（按顺序）

> ⚠️ **方案文档在 PR #2 里。PR #2 合并之前，`main` 上没有这些文件，也没有 `AGENTS.md`。**
> - PR #2 已合并：直接用 `main`。
> - PR #2 未合并：Codex 环境的分支要选 `docs/business-logic-review`，或者先执行 `git fetch origin docs/business-logic-review && git checkout docs/business-logic-review`。

| 顺序 | 链接 | 读什么 |
|---|---|---|
| 1 | [AGENTS.md](https://github.com/Jinchen-Yang/spareparts-shop/blob/docs/business-logic-review/AGENTS.md) | 仓库总说明：核心口径、红线、协作约定（Codex 会自动读取仓库根目录的这个文件） |
| 2 | [docs/10-一期定稿.md](https://github.com/Jinchen-Yang/spareparts-shop/blob/docs/business-logic-review/docs/10-一期定稿.md) | **要做什么**：范围、数据模型、流程图、页面、上线清单 |
| 3 | [docs/11-前后端重构方案.md](https://github.com/Jinchen-Yang/spareparts-shop/blob/docs/business-logic-review/docs/11-前后端重构方案.md) | **怎么做**：目录结构、表、接口、图片链路、LangGraph、部署、实施顺序；**§13 与线上旧系统的关系必读** |
| 4 | [docs/09-方案自查与边界情况.md](https://github.com/Jinchen-Yang/spareparts-shop/blob/docs/business-logic-review/docs/09-方案自查与边界情况.md) | **§0 决策记录**：业务方逐条拍板的结论，冲突时以这里为准 |
| 5 | [Issue #3 实施跟踪](https://github.com/Jinchen-Yang/spareparts-shop/issues/3) | 任务清单，做完一步就勾一项 |
| 6 | [PR #2](https://github.com/Jinchen-Yang/spareparts-shop/pull/2) | 方案文档的 PR，可以了解来龙去脉 |
| 7 | [docs/handoff/01、02](https://github.com/Jinchen-Yang/spareparts-shop/tree/docs/business-logic-review/docs/handoff) | 生产服务器的红线（你在云环境里碰不到服务器，但写部署文件时要遵守） |

**不要读的**：[PR #1](https://github.com/Jinchen-Yang/spareparts-shop/pull/1)（分支 `release/shop-prod-candidate`）是线上旧系统的代码，按旧模型「一 SN 一档案」设计。**不要读、也不要复制它的业务代码和数据模型**（`backend/app/modules`、旧前端页面）。只有写数据迁移脚本时，才可以去看它的表结构（`backend/alembic/versions/`）和部署记录（`docs/14`、`docs/15`、`compose.production.yml`）。

`docs/01`～`07` 是历史文档，不用读。

---

## 2. Codex 云环境的特点（以及怎么应对）

| 情况 | 怎么办 |
|---|---|
| 云环境是一次性容器，**碰不到生产服务器**（103.85.167.172） | 你只写代码、写部署文件（`deploy/`），**不做部署、不做切换**。部署和切换由业务方在服务器上执行，或者交给服务器上的 agent |
| **没有真实密钥**（OSS、GLM、DeepSeek） | 所有密钥只从环境变量读，提供 `deploy/.env.example`；测试中 OSS 用假的存储实现，模型用录制好的响应或 stub，**测试必须能离线跑** |
| 默认**只有 setup 阶段能联网**，agent 运行阶段可能断网 | 依赖都在 setup 脚本里装好（见 §3）；不要在测试里请求外网 |
| 云环境里**没有 Docker** | 写好 `docker-compose.yml` 和 Dockerfile，但不在云里验证；本地验证用直接起 PostgreSQL 的方式 |
| 每个任务的结果是一个 **PR** | 每完成 Issue #3 里的一步，就开一个 PR 合到 `main`；**不要直接推 `main`** |

---

## 3. 建议的 setup 脚本（在 Codex 环境设置里配置）

```bash
# Python 后端（backend/ 建好以后才会用到）
pip install uv

# Node 22 前端依赖
cd frontend && npm ci && cd ..

# 测试用的 PostgreSQL
apt-get update && apt-get install -y postgresql
service postgresql start
su postgres -c "psql -c \"CREATE USER shop WITH PASSWORD 'shop' SUPERUSER;\""
su postgres -c "createdb -O shop shop_test"

# backend/ 存在时，预装后端依赖
if [ -f backend/pyproject.toml ]; then (cd backend && uv sync --extra dev); fi
```

测试连接串：`postgresql+psycopg://shop:shop@localhost:5432/shop_test`。

---

## 4. 必须遵守的约束（摘自 AGENTS.md，务必遵守）

1. **业务方说「开工」才能写代码。** 如果这次任务描述里已经写了「开工」，就视为已授权，按 §5 开始。
2. **技术栈**：后端 FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 15 + LangGraph；前端 React 18 + Vite + Ant Design 5（重写，只沿用工程骨架、主题、样式）。
3. **新系统的命名**：compose 项目叫 `it-shop-next`，容器名一律 `it-shop-next-*`；不能和旧系统的 `it-shop-prod-*` 冲突。
4. **契约**：前端用 `endpoint({...})` 登记接口，`cd frontend && npm run api-contract` 生成 `docs/api-contract.md`。
5. **口径有变化时**：先追加到 `docs/09` §0 决策记录，再改代码；同时同步 `AGENTS.md` 的「核心口径」和 `README.md`。
6. **文档和提交信息用中文。**
7. **不向 it-spareparts 写任何数据；不接氚云。**

---

## 5. 开工顺序（与 Issue #3、`docs/11` §11 一致）

每一步一个 PR，PR 描述里写清：做了什么、怎么验证的、Issue #3 里对应哪一项。

| 步骤 | 内容 | 完成标准 |
|---|---|---|
| 0 | 打标签 `prototype-v0.5`；删除旧原型的 `src/pages`、`src/mock`、`src/domain`；搭后端骨架（FastAPI + Alembic + 配置 + 健康检查）；写 `docker-compose.yml`、`deploy/.env.example`；加 CI（GitHub Actions：后端 pytest、前端构建和类型检查） | `uv run pytest` 通过，`npm run build` 通过，CI 绿 |
| 1 | 账号密码登录（argon2）、`users` 表、`pn` 表；商品列表和详情页（先不带图） | 登录后能看到列表；接口有测试 |
| 2 | OSS 直传签名、图片登记、缩略图任务（PostgreSQL 任务队列 + worker）、图集管理（排序、主图、软删除、瑕疵图） | 存储层可以替换成假实现；测试覆盖去重和排序 |
| 3 | 电脑端拖拽上传：文件名匹配 PN（按归一规则，整值相等）、待归类区 | 匹配规则有单元测试 |
| 4 | 手机拍照建档：视觉模型识别 → 候选点选（已有 PN 排前面）→ 新建 PN → 连拍 | 模型调用有适配层，测试用 stub |
| 5 | 手机浏览：打包下载图片、复制描述 | — |
| 6 | LangGraph：补全和抓图，置信度大于 0.7 自动生效（阈值可配），缺图和待修改标记，候选图 | 各节点可以单独测试；记录运行过程 |
| 7 | 部署文件：`deploy/prod.compose.yml`（`it-shop-next`）；旧数据迁移脚本 `deploy/migrate_legacy/`（只读旧库，迁移 PN、照片、数量账期初） | **只写，不执行**；附部署和切换说明，交给业务方 |
| 8 | 第二批：Excel 导入（等业务方给模板）、防重和撤销、盘点、参考价、别名合并、导出 | — |

---

## 6. 需要和业务方确认的事（不要自己拍板）

- 验收用的 HTTPS 地址：临时子域（如 `shop-next.ybwznt.com`），还是直接在切换后的正式域名上验收。
- PR #1 是否打标签 `legacy-prod-0009` 后关闭（业务方自己操作）。
- Excel 导入模板（业务方会提供）。
- 10–20 张真实贴码照，用来测识别准确率（业务方会提供）。

---

## 7. 可以直接粘贴给 Codex 的任务说明

```
你接手 Jinchen-Yang/spareparts-shop。先读 docs/handoff/05-Codex云环境交接报告.md，
再按它 §1 的顺序读 AGENTS.md、docs/10、docs/11（重点 §13）、docs/09 §0 和 Issue #3。
不要读、也不要复制 PR #1（release/shop-prod-candidate）的业务代码。
开工：从 Issue #3 的步骤 0 开始，每完成一步开一个 PR 合到 main，测试必须能离线通过。
遇到 §6 列出的问题先停下来问我，不要自己决定。
```
