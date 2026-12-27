> ## ⚠️ v1.0 已失效 —— 重出 v1.1 前不要作为报价依据
>
> `spareparts-shop-方案与报价-v1.0.pdf` 基于 **2026-09-05 之前的假设**。甲方于 2026-09 提供的四张氚云真实导出
> （入库单 52,119 明细行 / 发货单 13,520 / 销售订单 815 / 退货返库单 57）已把其中四项核心假设**逐条推翻**，
> 详见 `docs/04-真实样表验证报告.md`：
>
> | v1.0 里的说法 | 真实数据 | 出处 |
> |---|---|---|
> | 来源白名单默认勾选「口述四类」，含「采购入库 / 换购或维修入库 / 旧库退返」 | 入库类别只有三个真实取值；那四类白名单规则跑全量各命中 **0 行**。判据是**库位**不是类别 | 04 §4.1 / §4.2 |
> | qty>1 的行拆成 N 条弱身份档案 | 入库数量恒为 1（52,117/52,119），拆分路径命中 **0 行** | 04 §4.5 |
> | 三级身份键（SN → 自贴码 → 内部件号） | SN == 自贴码 **52,111/52,119 = 99.98%**，自贴码整整一级删除，降为两级 | 04 §4.6 |
> | 参考价来自 it-spareparts 只读接口（2B 口径） | 所谓「2B 售价库」其实是**闲鱼 2C 已成交价库**；纯 2B 的 20 个 PN 只覆盖候选池 1.5%。M0 **不接** it-spareparts | 04 §7 |
>
> 04 §8.5 判定：改动触及 `src/proposal.html` 的 14 章中的 **11 章**，**必须重出 PDF，v1.0 → v1.1**。
> `grep` 仍可在 `proposal.html` 中查到「采购入库」×2、「白名单」×9、「自贴码」×7、「it-spareparts」×40 —— 这些正是被推翻的内容。
> 重出前 `src/diagrams/position.mmd` 也必须改（已改：`ISP -. 只读：售价/采购成本参考 .-> SHOP` 已替换为
> `H3 -. 销售订单导出：2C 成交价库 .-> SHOP`），因此需先重跑 mermaid-cli 生成 `position.svg`。
>
> 报价金额本身（**¥50,000，含 M0+M1**）经 04 §8.2 复核后**建议维持**，要改的是验收数字与付款条件，不是总价。

# 给甲方的方案与报价

- `spareparts-shop-方案与报价-v1.0.pdf` —— **（已失效，见上方声明）** 合同附件：架构、功能设计（按模块）、分期与验收、报价（¥50,000，含 M0+M1）、甲方配合事项、待确认口径。
- `src/` —— 生成源文件：`proposal.html`（正文与样式）、`diagrams/*.mmd`（mermaid 图源）、`render.mjs`（Chromium 出 PDF）。

重新生成：
```bash
cd src/diagrams && npx -y @mermaid-js/mermaid-cli@11 -c mermaid.json -b transparent -i position.mmd -o position.svg   # state.mmd 同理
cd .. && python3 -c "import re,pathlib;h=pathlib.Path('proposal.html').read_text();print(re.sub(r'\{\{SVG:(\w+)\}\}',lambda m:pathlib.Path(f'diagrams/{m.group(1)}.svg').read_text(),h))" > proposal.built.html
npm i puppeteer-core && node render.mjs proposal.built.html ../spareparts-shop-方案与报价-v1.1.pdf   # 重出时改 v1.1，保留 v1.0 供甲方对照
```
需要系统安装 Noto Sans SC 字体；`render.mjs` 里的 Chromium 路径按本机修改。
