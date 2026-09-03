# 给甲方的方案与报价

- `spareparts-shop-方案与报价-v1.0.pdf` —— 合同附件：架构、功能设计（按模块）、分期与验收、报价（¥50,000，含 M0+M1）、甲方配合事项、待确认口径。
- `src/` —— 生成源文件：`proposal.html`（正文与样式）、`diagrams/*.mmd`（mermaid 图源）、`render.mjs`（Chromium 出 PDF）。

重新生成：
```bash
cd src/diagrams && npx -y @mermaid-js/mermaid-cli@11 -c mermaid.json -b transparent -i position.mmd -o position.svg   # state.mmd 同理
cd .. && python3 -c "import re,pathlib;h=pathlib.Path('proposal.html').read_text();print(re.sub(r'\{\{SVG:(\w+)\}\}',lambda m:pathlib.Path(f'diagrams/{m.group(1)}.svg').read_text(),h))" > proposal.built.html
npm i puppeteer-core && node render.mjs proposal.built.html ../spareparts-shop-方案与报价-v1.0.pdf
```
需要系统安装 Noto Sans SC 字体；`render.mjs` 里的 Chromium 路径按本机修改。
