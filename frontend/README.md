# PN 图库 + 库存：前端

React 18、Vite、Ant Design 5。旧 mock 原型已保存在 `prototype-v0.5` 标签；当前是步骤 0 的基础框架，仅显示建设中提示和真实后端连接状态。账号、商品、图片和库存功能按后续步骤接入。

## 本地运行

需要 Node.js 22。先按仓库根目录 README 启动后端，默认地址为 `http://127.0.0.1:28081`，再运行：

```bash
npm ci
npm run dev
```

打开 `http://127.0.0.1:28080`。浏览器通过同源 `/api/health` 请求后端；Vite 将 `/api` 代理到后端。可通过 `VITE_PORT` 和 `VITE_API_PROXY_TARGET` 调整开发端口和代理目标。端口使用 20000–29999 的空闲端口。

`npm run preview` 预览构建产物，也使用上述 `/api` 代理。容器中的 nginx 将 `/api/` 代理到 `backend:8000`，不需要把后端地址写入前端产物。健康检查只表示进程存活，数据库就绪状态由后端 `/api/ready` 单独检查。

## 验证

```bash
npm run typecheck
npm test
npm run build
npm run api-contract
```

测试通过替换 `fetch` 覆盖健康响应、失败后重试和异常响应，完全离线运行。页面不加载外部字体或演示数据。

## 接口契约

页面接口统一在 `src/api/index.ts` 用 `endpoint({...})` 登记，再执行 `npm run api-contract` 更新 `docs/api-contract.md`。生成脚本不发起网络请求。仅登记已经接入页面的接口，避免把计划中的功能当作可用能力。
