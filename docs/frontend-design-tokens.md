# 前端设计 token（#68 / 镜像 it-spareparts #408）

决策：无。展示层收口，沿用 PR1 手机导航、筛选与刷新行为。

- `src/tokens.ts` 与 itsp 使用相同完整键结构：`color`（含 `tag` 四组 text/background/border、`status` 的 pending/ai/confirmed/manual/failed）、`space`、`fontSize`、`radius`、`shadow`、`breakpoint`、`layout`。仅额外保留商城 `color.signal` 兼容旧按钮 hover。
- 结构一致，取值不同：商城保留灰白画布与深灰操作色，以及原红/黄/绿状态色；`tag.info` 保留贴码「待确认新 PN」既有蓝色。未使用的 hover、滚动条、强调叠层等键也给出本主题值。
- `COLORS === tokens.color`，`COLORS.shadow` 兼容 `tokens.shadow.card`。AntD 字号保持 13px（fontSize.sm）、圆角 4/6/8。space、fontSize、breakpoint 键与 itsp 一致；不批量替换局部尺寸，也不调整现有 700px 手机断点。
- CSS 使用 `--c-*`，itsp 使用 `--mb-*`；商城保留 `--c-text2/--c-text3` 数字命名。`tokenCssVariables` 映射全部 token，`index.css :root` 是静态副本，`designTokens.test.ts` 逐键校验。`--shadow-elevated` 兼容引用 `--c-shadow-card`。
- `layout.headerHeight=64`；PR1 手机高度为一个 sm 间距的紧凑变体（64−8=56），映射为 `--c-layout-mobile-header-height`。内容横向间距为 22/16px。断点 token 是 AntD 通用尺寸，不替换本次范围外的 S17 手机断点。
- `src/__tests__/colorGuard.test.ts` 随既有 `npm test` 进入 CI：扫描全部 src 的 TS/TSX/CSS（含注释与测试），仅豁免 tokens 和受同源测试约束的 root 变量。`color-baseline.json` 只减不增，减少色值必须收紧配额，新文件默认零；禁止以新增 baseline 条目规避守卫。PriceReference.tsx 保持原样。

S7 将 `pending/ai_filled/confirmed/needs_review` 分别映射到 `status.pending/ai/confirmed/manual`，配时钟/机器人/勾选/编辑图标；状态文字保留，图标对读屏隐藏。S15 上传条直接使用 success；识别已有候选与当前组使用 tag.success，新候选蓝色保持。S16 字体栈移除未加载的 IBM Plex Sans / JetBrains Mono，不引入外链或字体文件；若需真正使用，另议自托管。
