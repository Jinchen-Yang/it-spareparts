# spareparts-shop — repo guide for agents

**IT 备件二手变卖系统**（闲鱼为主）。它是 `Jinchen-Yang/it-spareparts` 的**独立姊妹系统**：单独仓库、单独数据库、
单独部署；只通过明确的只读接口/导出文件与 it-spareparts 交换数据，绝不合并进去。

## 当前阶段

**前端原型期，尚无后端。** `frontend/` 是可运行的 React 原型（内存 mock 数据），用来和业务方一起
通过改页面反推后端功能；`docs/api-contract.md` 由 `frontend/src/api/index.ts` 自动生成，是前端对后端的
全部要求。改页面时同步维护 `endpoint({...})` 登记，然后 `cd frontend && npm run api-contract`。
在业务方明确说"按这个契约开始做后端"之前，不要在本仓库生成后端代码。前端约定见 `frontend/README.md`。

服务器环境、工作流红线、项目状态快照与接手指引见 [`docs/handoff/`](docs/handoff/README.md)（新机器/新 AI 接手先读）；零基础业务导览（术语表）在 [`docs/onboarding/index.html`](docs/onboarding/index.html)。

## 必读文档（按顺序）

1. `docs/01-业务建模.md` — 业务版图、术语表、角色、端到端主流程、单件档案状态机、领单规则、系统边界
2. `docs/02-电商系统结构草案.md` — 模块清单、实体草案、输入合同、挂价参考、上架准备包流水线、分期计划
3. `docs/03-待裁决问题.md` — 需要业务方拍板的问题（P0/P1/P2），含默认假设

`docs/research/` 下是调研原始记录（it-spareparts 代码库读书笔记、氚云与闲鱼平台约束），只作依据，不是口径。

## 不可逾越的业务边界（来自业务方口述）

- 氚云是事实系统，it-spareparts 是后事实展示板；本系统的输入是氚云导出的 Excel + 人工上传的实拍图/检测报告，**不接氚云 API**（当前无 API）。
- 物品颗粒度到**每一个 SN**（单件档案）。
- 闲鱼**没有开放 API**：上架、成交、卖给谁都是**人工**操作，系统只做建档、信息补全、上架准备包、领单与状态跟踪。
- **领单冲突不由系统裁决**：多人想领同一件时人工决定；系统只保证"谁领了、别人看得见"。
- 挂价参考来自 it-spareparts 中该 PN 的销售/采购价格口径，**参考 ≠ 定价**。

## 术语

使用 `docs/01-业务建模.md` 术语表里的写法；与 it-spareparts 的 `CONTEXT.md` 共用的术语（坏件、返件类、稳定项目、双口径、缺失成本参考……）保持一致，不要发明同义词。
