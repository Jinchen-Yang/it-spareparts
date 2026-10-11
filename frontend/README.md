# PN 图库 + 库存：前端

React 18、Vite、Ant Design 5。旧 mock 原型已保存在 `prototype-v0.5` 标签。当前已完成步骤 1：账号密码登录、PN 商品列表和详情、新建 PN、人工修改简介/参数及好坏件描述、管理员账号管理。图片上传与库存操作按后续步骤接入。

## 本地运行

需要 Node.js 22。先按仓库根目录 README 启动后端，默认地址为 `http://127.0.0.1:28081`，再运行：

```bash
npm ci
npm run dev
```

打开 `http://127.0.0.1:28080`。浏览器通过同源 `/api` 请求后端，由 Vite 代理。可通过 `VITE_PORT` 和 `VITE_API_PROXY_TARGET` 调整开发端口和代理目标。端口使用 20000–29999 的空闲端口。首个管理员按后端 README 的命令创建，前端没有默认账号或演示数据。

`npm run preview` 预览构建产物，也使用上述 `/api` 代理。容器中的 nginx 将 `/api/` 代理到 `backend:8000`，不需要把后端地址写入前端产物。健康检查只表示进程存活，数据库就绪状态由后端 `/api/ready` 单独检查。

## 验证

```bash
npm run typecheck
npm test
npm run build
npm run api-contract
```

测试通过替换 `fetch` 覆盖登录、新建 PN、参数与好坏件描述编辑、管理员创建账号/重置密码、CSRF、401 清屏和退出失败后重试，完全离线运行。页面不加载外部字体或演示数据。

## 会话与数据

服务端通过 HttpOnly cookie 保存登录会话；前端只在内存中保留当前用户和 CSRF 令牌，不写入 localStorage 或 sessionStorage。所有请求禁止缓存，登录之外的写请求带 `X-CSRF-Token`。收到 401 后立即卸载业务页并返回登录页。退出失败时先隐藏页面数据，明确提示退出尚未完成，并允许重试。

商品列表包含零库存 PN，支持关键词、大类、补全状态和缺图筛选，筛选与页码保存在 URL 中。详情页按北京时间显示日期；好件与坏件分别编辑描述。参数以名称/值表单编辑，已有对象、数组和布尔值只读保留，已有数字编辑后仍按数字保存。

## 接口契约

页面接口统一在 `src/api/index.ts` 用 `endpoint({...})` 登记，再执行 `npm run api-contract` 更新 `docs/api-contract.md`。生成脚本不发起网络请求。仅登记已经接入页面的接口，避免把计划中的功能当作可用能力。
