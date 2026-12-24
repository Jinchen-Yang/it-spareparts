# 生产依赖安全门禁

## 适用范围

后端与前端的生产依赖必须在合并前经过漏洞扫描：

- 后端在已移除可选组件的构建环境运行 `uv export --frozen --no-dev --no-hashes --no-emit-project | .venv/bin/python -I -B scripts/audit_production.py`
- 前端：`npm run audit:prod`

开发依赖不进入生产镜像，按独立维护批次升级；生产依赖的新漏洞必须阻断合并。

## Pillow 临时例外（2026-12-24）

已获用户确认，仅限 [CVE-2026-137940](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)。Excel 图片转换不再使用 ImageMath。构建生产镜像和 CI 临时环境时移除 `PIL.ImageMath` 与 `PIL._imagingmath`，全量测试后再独立核验模块确实不可加载，图像读写仍可用。生产发布时需对最终镜像执行 `python -I -B scripts/pillow_runtime_guard.py --check`。

保留完整的 pip-audit 扫描及告警。以冻结清单比对所有适用包和版本。扫描不完整、存在其他漏洞、未能读取 PyPI、上游已标记可修复版本或 PyPI 已发布高于 13.0.0 的版本，均不能应用例外。官方修复包发布后，升级依赖并重新生成锁文件与 SBOM，同步移除本例外和构建期剔除步骤。

## React Router RSC 例外

`GHSA-qwww-vcr4-c8h2` 只影响 React Router 的实验性 RSC Mode。本项目是浏览器端
`BrowserRouter` SPA，不使用 RSC、React Router 服务端包或服务端 Action。

`frontend/scripts/audit-production.mjs` 只在以下条件同时成立时接受这一条告警：

1. 扫描结果没有其他生产依赖漏洞；
2. 漏洞包仅为 `react-router` 与 `react-router-dom`；
3. 唯一 advisory 为 `GHSA-qwww-vcr4-c8h2`；
4. 运行依赖没有 React Router 的 node/dev/serve 包；
5. 前端源码保留 `BrowserRouter`，且未出现 RSC 或服务端处理 API。

任一条件变化都会使 CI 失败。若项目以后引入 SSR/RSC，必须删除此例外并先升级到
官方修复版本。

## AnyIO 安全下限（v1.36）

发布前审计检出 `anyio 4.13.0` 的两条漏洞：

- [CVE-2026-63374 / 官方公告](https://github.com/agronholm/anyio/security/advisories/GHSA-82r6-8w77-94w6)：国际化域名的 TLS 证书主机名匹配问题。
- [CVE-2026-64847 / 官方公告](https://github.com/agronholm/anyio/security/advisories/GHSA-5p39-cfhj-2xmp)：进程池 worker 的 stderr 管道未排空可能导致阻塞。

两项官方修复版本均为 `4.14.2`。`pyproject.toml` 声明安全下限 `anyio>=4.14.2,<5`，保护 Starlette/httpx 的既有传递依赖；`uv.lock` 与生产镜像使用的 `requirements.lock` 同步锁定 `4.14.2` 及包 hash。其他包版本保持不变，未添加漏洞豁免。更新后的生产依赖审计未检出已知漏洞，兼容性与全量回归以发布 PR 的检查为准。
