# spareparts-shop 前端（原型期）

> ⚠️ **旧原型（2026-10-11 起）**：本目录是按「一 SN 一档案」设计的旧原型，和现行方案（PN 是商品、SN 退到后台）不符。开工后会按 [`docs/11-前后端重构方案.md`](../docs/11-前后端重构方案.md) §9 整体重写，重写前打标签 `prototype-v0.5`。

Vite + React 18 + TypeScript + Ant Design 5，与 it-spareparts 同栈同主题。**当前没有后端**：所有数据来自 `src/mock`（内存样例，刷新即重置），页面上的每个动作都通过 `src/api/index.ts` 里登记了契约的函数完成。

```bash
npm install
npm run dev            # http://localhost:5174
npm run build          # tsc + vite build → dist/
VITE_SINGLEFILE=1 npx vite build --outDir dist-single   # 打成一个 HTML，可直接发给业务方双击打开
npm run api-contract   # 把 src/api/index.ts 的契约汇总成 ../docs/api-contract.md
```

## 从前端反推后端的工作方式

1. 页面改动 → 需要的数据 / 动作变化 → 改 `src/api/index.ts` 里对应函数的 `endpoint({...})` 登记（方法、路径、请求 / 响应形状、备注、所在页面）。
2. `npm run api-contract` 重新生成 `docs/api-contract.md`。这份清单就是后端要做的全部接口；没有页面用的接口不做。
3. 后端就绪后：删除 `src/mock`，把 `src/api/index.ts` 里每个函数的实现换成 `fetch`，契约与页面不变。

## 目录

```
src/
├── domain/types.ts        实体类型 + 中文标签（对应 docs/02 §2 实体草案）
├── mock/data.ts           样例数据生成（30 件服务器备件，假 SN，确定性随机）
├── mock/store.ts          内存 store + 订阅
├── api/index.ts           API 契约层（endpoint 登记 + mock 实现）
├── api/useStore.ts        useQuery / useCurrentUser
├── components/common.tsx  状态徽标、身份、补全项、认领人、参考价卡片等
├── nav.tsx                导航单一真值源（M2 项置灰不挂页面）
├── AppShell.tsx           顶栏（切换演示身份）+ 侧栏
└── pages/                 11 个页面
```

## 页面与岗位

| 页面 | 路由 | 谁用 |
|---|---|---|
| 可领清单 | `/ready` | 销售 / 内部人员：「我来卖」 |
| 我领的 | `/mine` | 领单人：复制准备包、已售出、转让、放弃 |
| 档案列表 / 详情 | `/dossiers`, `/dossiers/:id` | 所有人 |
| 导入中心 | `/import` | 数据管理员 |
| 上传与收件箱 | `/upload` | 仓库 / 质检、拍照建档员 |
| 打扮工作台 | `/dressing`, `/dossiers/:id/dressing` | 任一操作员审阅 |
| 准备包粘贴视图 | `/dossiers/:id/kit` | 领单人去闲鱼发布时 |
| 统计（M1） | `/stats` | 老板 / 管理员 |
| 系统设置 / 账号中心 | `/settings`, `/accounts` | 管理员 |

顶栏可切换"以谁的身份查看"，用来演示不同岗位看到的东西（成本脱敏、管理员动作等）。
