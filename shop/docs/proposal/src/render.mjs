import puppeteer from 'puppeteer-core';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const [,, htmlPath, pdfPath] = process.argv;
const browser = await puppeteer.launch({
  executablePath: '/opt/pw-browsers/chromium',
  args: ['--no-sandbox', '--disable-setuid-sandbox', '--font-render-hinting=none'],
});
const page = await browser.newPage();
await page.goto('file://' + resolve(htmlPath), { waitUntil: 'networkidle0' });
await page.evaluateHandle('document.fonts.ready');
const footerStyle = 'font-family:"Noto Sans SC",sans-serif;font-size:8.5px;color:#6B7280;width:100%;padding:0 18mm;display:flex;justify-content:space-between;align-items:center;';
await page.pdf({
  path: pdfPath,
  format: 'A4',
  printBackground: true,
  preferCSSPageSize: false,
  margin: { top: '20mm', bottom: '18mm', left: '18mm', right: '18mm' },
  displayHeaderFooter: true,
  headerTemplate: `<div style="${footerStyle}"><span>IT 备件二手变卖系统（spareparts-shop）· 架构与功能方案</span><span>v1.0 · 2026-09-03</span></div>`,
  footerTemplate: `<div style="${footerStyle}"><span>甲方 / 乙方 合同附件 · 仅供本项目使用</span><span>第 <span class="pageNumber"></span> 页 / 共 <span class="totalPages"></span> 页</span></div>`,
});
await browser.close();
console.log('written', pdfPath);
