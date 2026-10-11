# spareparts-shop：IT 备件二手商品图库与库存系统

> 回收回来的件（新华三等厂家回收件、it-spareparts 维保项目返件、退换货等），走不了 2B 的，放到这里按**电商 SKU 的思路**管理：**每个 PN 一套图、一份描述，库存按数量计**，再拿去闲鱼卖。
> 本仓库是 [`it-spareparts`](https://github.com/Jinchen-Yang/it-spareparts) 的**独立姊妹系统**：单独仓库、单独数据库、单独部署，只读引用对方的 PN 主数据和历史价格。

## 现在在哪一步

**2026-10-11 已授权开工，当前为步骤 0：可启动的工程骨架。** 后续按 [Issue #3](https://github.com/Jinchen-Yang/spareparts-shop/issues/3) 逐步实现 PN 图库；每一步单独提 PR，测试支持离线运行。云环境不执行生产部署和域名切换。

| 文档 | 内容 |
|---|---|
| [`docs/10-一期定稿.md`](docs/10-一期定稿.md) | **一期需求定稿**：范围、数据模型、四个上线功能的流程、页面、上线清单、风险 |
| [`docs/11-前后端重构方案.md`](docs/11-前后端重构方案.md) | **怎么做**：目录结构、数据库表、接口、图片链路、智能体、部署、实施顺序 |
| [`docs/09-方案自查与边界情况.md`](docs/09-方案自查与边界情况.md) | **§0 决策记录**：业务方逐轮拍板的结论，是最新口径 |
| [`docs/08-去SN化与PN图库方案.md`](docs/08-去SN化与PN图库方案.md) | 去 SN 化的背景，以及二期（认领、闲管家自动上架）规划 |

`docs/01`～`07` 是**历史文档**（按「一 SN 一档案」设计，或者是过渡稿），只供查背景。`docs/04-真实样表验证报告.md` 里关于氚云导出格式的实测事实仍然有效。

## 一期做什么

- **PN 图库**：图片挂到 PN 下，存阿里云 OSS，列表只加载缩略图。
- **员工不用自己搜 PN**：
  - 手机：拍贴码面，系统识别 PN，员工点选确认后再连拍其他面；
  - 电脑：文件名对得上 PN 的自动归档，对不上的输入 PN 后拖进去。
- **智能体（LangGraph）**：新 PN 自动联网查出是什么产品、生成好件和坏件两份描述；按 PN 自动找图。置信度高于 0.7 的自动生效，其余交给人改；找不到图的标「缺图」。
- **库存**（第二批）：Excel 入库（PN + 数量，或 SN 明细），内容相同的文件拦截，整批可以撤销，盘点改数，显示 it-spareparts 的参考价。

**不做**：检测报告、卖出登记、认领和自动上架（二期，计划通过闲管家开放平台）、货款对账、氚云导入。

## 代码现状

- **线上旧系统**：`https://shop.ybwznt.com` 运行的是按旧模型做的系统，代码在分支 `release/shop-prod-candidate`（草稿 PR #1，不合并）。业务方决定**推倒重来**；旧系统在新系统切换前继续运行，PN 和照片等数据切换时迁移过来（见 `docs/11` §13）。
- 旧 mock 原型已保存在标签 `prototype-v0.5`；`frontend/` 是 React 18 + Vite + Ant Design 5 的新空壳，仅连接真实健康检查。账号、商品和图片功能按后续步骤增加。
- `backend/`：FastAPI + SQLAlchemy 2 + Alembic 骨架，提供存活与数据库就绪检查；PostgreSQL 15 独立数据库，LangGraph 在步骤 6 接入。
- 本地开发配置见 [`deploy/README.md`](deploy/README.md)，配置项见 [`deploy/.env.example`](deploy/.env.example)。新系统 compose 项目及容器均使用 `it-shop-next` 前缀。

## 给协作者

- AI 协作者先读 [`AGENTS.md`](AGENTS.md)（`CLAUDE.md` 引用的就是它）。
- 服务器、部署和生产保护红线见 [`docs/handoff/`](docs/handoff/README.md)。
- 新的业务结论追加到 `docs/09` §0 决策记录。
