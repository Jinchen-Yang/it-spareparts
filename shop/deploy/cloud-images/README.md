# 同地域云端图片处理

本目录只提供部署材料，云环境不执行阿里云部署。业务应用运行 `app.main:app`；本处理端是**独立**的 `app.cloud_worker:app`，不能将其加入业务服务器 compose，否则照片仍会占用业务服务器带宽。

选择与私有 OSS Bucket **同地域**的函数计算自定义容器/HTTP 运行时，使用仓库后端镜像并将启动命令改为：

```sh
uvicorn app.cloud_worker:app --host 0.0.0.0 --port 9000 --no-access-log
```

### 不依赖 ACR 的代码包部署

也可使用 FC `custom.debian11` 自带的 Python 3.12，运行同一个 `app.cloud_worker:app`。
这种方式不需要创建 ACR 实例或配置镜像仓库密码。ACR 个人版不提供 OpenAPI，
也不支持企业版的 `GetAuthorizationToken`；不要通过更换 SDK 或签名反复调用该接口。
依据：[ACR 个人版限制](https://help.aliyun.com/zh/acr/user-guide/create-a-container-registry-personal-edition-instance/)、
[FC 自定义运行时](https://help.aliyun.com/zh/functioncompute/custom-runtime/)。

从仓库根目录构建（在 Linux/amd64 上执行；其他架构须显式指定平台）：

```sh
docker build --platform linux/amd64 --target package \
  -t it-shop-next-cloud-package:RELEASE \
  -f deploy/cloud-images/Dockerfile.package .
container=$(docker create it-shop-next-cloud-package:RELEASE)
docker cp "$container:/output/cloud-images.zip" ./cloud-images.zip
docker rm "$container"
```

构建在 Debian 11 中安装 `backend/uv.lock` 锁定的依赖，包含 OpenCV、完整 Noto CJK 字体和
独立 HTTP 入口。ZIP 不包含环境配置、密钥或数据库。`bootstrap` 使用 FC 的 Python 3.12，
从 `/code/python` 加载依赖。上传的代码包存储在私有桶的独立 `deployments/cloud-images/` 前缀，
不要对该前缀套用图片临时目录的生命周期。

启动必须保留 Python 的 `-S` 参数，跳过平台的 `site-packages`，只通过 `PYTHONPATH`
加载代码包内的锁定依赖。真实联调发现 FC 预装旧版 `pyOpenSSL` 会与包内新版
`cryptography` 冲突，出现 `module 'lib' has no attribute 'GEN_EMAIL'`；不能把启动成功
当成 OSS SDK 可用。构建检查同时导入 `oss2`，上线验证仍必须执行真实读取。

部署工具依赖 `alibabacloud-fc20230330`、`alibabacloud-tea-openapi`、`oss2`。
管理凭据文件仅含 `ALIBABA_CLOUD_ACCESS_KEY_ID` 和 `ALIBABA_CLOUD_ACCESS_KEY_SECRET`；
运行环境文件沿用仓库外的 `next.env`。先不带 `--apply` 查看计划，再显式创建：

```sh
python deploy/cloud-images/deploy_fc.py \
  --credentials-env /private/fc-admin.env --runtime-env /private/next.env \
  --account-id ACCOUNT_ID --package ./cloud-images.zip \
  --receipt ./fc-deployment.json --apply
```

该工具只创建 `it-shop-next-` 前缀的新函数，不覆盖已存在函数。初始配置为 2 vCPU、2 GiB、
330 秒执行超时、单实例并发 2、函数并发上限 2，不设置预留实例。
HTTP 入口只放行 POST；业务 HMAC 鉴权、请求体限制和重放保护由现有处理端执行。
只有 OSS 运行凭据与图片处理配置进入函数，不传入数据库、模型或管理凭据。

使用 `verify_fc.py` 在接入业务应用前验证真实链路：

```sh
python deploy/cloud-images/verify_fc.py \
  --credentials-env /private/fc-admin.env --runtime-env /private/next.env \
  --deployment-receipt ./fc-deployment.json --receipt ./fc-verification.json
```

验证包括无签名拒绝、V4 直传与 CORS、完整解码与 SHA256、不可变复制与重试、缩略图、
识别副本及原图/中文水印 ZIP。仅使用合成图，结束时删除本次测试对象，不写商品或库存。
验证通过后，将回执的 HTTPS 地址填入业务侧 `CLOUD_IMAGES_URL`，备份原环境配置后
只重建新系统 backend/worker；若后端 IP 改变，reload 新系统前端 Nginx，保留入口网络连接。
云函数启用与否不改变迁移窗口内保持 AI agent 停止的要求。

建议初始资源为 2 vCPU、2 GiB，常规图片函数超时至少 65 秒（启用打包后须按下文提高），单实例并发 2、实例数量上限由业务量与账户配额设置。输入上限仍为 20 MiB、4000 万像素；这里不是容量验收结论，须用真实图片测试耗时和内存后调整。HTTP 自定义域名/网关必须使用 HTTPS。`/v1/process` 请求体最大 16 KiB，独立 `/v1/bundle` 最大 256 KiB（最多 100 张图的固定快照）；运行端逐块限制，绝不接收图片二进制。禁止请求日志收集密钥或签名 URL。应用请求整体超时默认 60 秒，云端 55 秒响应超时后后台处理仍占用并发槽直至结束。

## 配置

云端运行时需要：

- `OSS_REGION`：如 `cn-hangzhou`，必须与 Bucket 所在地域一致。
- `OSS_ENDPOINT`：同地域 OSS 的 HTTPS **内网** Endpoint，避免云运行端通过公网搬运图片。
- `OSS_BUCKET`、`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET`：通过密钥管理/环境变量注入，禁止写入仓库。
- `CLOUD_IMAGES_SECRET`：至少 32 字符的随机共享密钥，与业务应用一致。可用 `openssl rand -hex 32` 生成；只通过环境配置传递。

业务应用单独配置公网 HTTPS OSS Endpoint 以生成浏览器直传/读图链接，另设 `CLOUD_IMAGES_URL=https://实际云运行端地址`、相同的 `CLOUD_IMAGES_SECRET`、`CLOUD_IMAGES_TIMEOUT_SECONDS=60`。不能给应用 `localhost` 或业务服务器上的处理端地址。

## 权限与存储边界

Bucket 必须私有且**从未启用版本控制**。OSS `x-oss-forbid-overwrite` 在开启或暂停版本控制的 Bucket 中不能保证禁止覆盖；部署前必须核查，而不是仅把版本控制改为暂停。

RAM 权限限定到专用 Bucket 和必要前缀：云运行端读取 `uploads/`、`img/`；抓图/修补仅写 `uploads/ai/`；复制时写 `img/`；写 `thumb/`、`vision/`，读写 `bundle/` 下载包。不开放整个账户、不照抄 `AliyunOSSFullAccess`。应用只做上传签名、读图签名和 `uploads/` 清理；人员上传表单没有列举、删除、写正式图的权限。CopyObject 需要读源与写目标，HEAD 需要读对象权限。

可审阅的权限模板：[应用签发端](ram-application.json.example)、[云处理端](ram-processor.json.example)。把 `REPLACE_WITH_BUCKET` 替换为专用 Bucket 后分别授予两端使用的 RAM 身份；模板不含列举 Bucket、删除正式原图或管理其他 Bucket 的权限。云端对派生目录也需要 `GetObject`，用于写后 HEAD 校验和幂等重试；`bundle/` 权限供后续打包使用。创建和授予权限由部署方执行，云环境不会修改阿里云账户。

`uploads/`、`vision/`、`bundle/` 建议设置 1 天生命周期；正式 `img/` 和 `thumb/` 不可整目录过期。识别副本不含 EXIF/GPS，模型只拿短时签名 URL。相同原图生成相同副本 key；图库排序和删图不重写正式原图。

应用与云端通过 HMAC-SHA256 签名小 JSON 通信，签名绑定方法、固定路径、请求时间、随机请求 ID 和完整正文摘要。超过 60 秒的请求拒绝；同一请求 ID 与正文重复返回已完成结果，正文冲突拒绝。进程内缓存有数量与时间上限；跨实例依靠唯一对象、固定源 ETag、禁止覆盖及目标 SHA256 校验保证可重试，不把内存缓存当分布式锁。远程来源链接只由下文受限抓取器处理；OSS 对象处理接口不把任意 URL 当图片对象。

当前缩略图和识别副本在同地域云端完整解码生成，业务服务器只收元数据。完整解码与 SHA256 不降级成 ETag/客户端哈希。后续若接 OSS 原生 IMG，必须保持相同格式、方向、透明通道和不可覆盖语义。

## 验收与后续扩展

离线测试使用显式 `FakeCloudImages` 或 HTTP transport 注入，覆盖鉴权、过期、改包、并发限制、重复请求、固定源复制、损坏格式、真实 SHA256 与识别副本。真实 OSS V4/CORS/权限、同地域内网连通性、云端 HTTP 超时和费用需业务方配置账号后验收，离线通过不能替代。

## ZIP 与可选中文水印（步骤 5）

`POST /v1/bundle` 只接收下载任务 ID、包序号、固定原图 key/SHA256/大小/文件名，以及可选水印文字。HMAC 包含独立请求路径，普通图片签名不能拿来请求打包。每包 1–100 张、原图总计不超过 128 MiB；云端读取时再次检查真实 SHA256 与大小，损坏或快照变化整包失败，不静默遗漏图片。云端使用临时文件写 ZIP 并流式上传 OSS，内存仅保留当前图片；使用 `ZIP_STORED` 保留原图字节，避免重复压缩已压缩图片。分包后的实际 ZIP 上限为 128 MiB + 1 MiB 文件头余量。

对象名固定为 `bundle/{bundle_id}/part-{序号}.zip`，元数据记录请求快照指纹与实际文件 SHA256。重复请求先 HEAD 核验，返回已经完成的同一包；改变顺序、图片或水印后禁止覆盖旧目标。禁止覆盖必须配合此前说明的 Bucket 版本控制约束。任务完成后员工直接从 OSS 下载，应用服务器不代理 ZIP 字节。

应用和云端都配置 `CLOUD_BUNDLE_TIMEOUT_SECONDS=300`（允许 30–900 秒）。应用 worker 每 30 秒续数据库任务租约，并把整任务剩余时间作为单包更短的预算；云端处理会在预算前检查并停止。HTTP 客户端使用整次请求超时，不套用普通图片的 60 秒。**函数计算执行超时以及网关/HTTP触发器空闲超时须至少为打包预算 +15 秒**，例如默认至少 315 秒。常规图片仍独立保持原有 55/60 秒限制。单实例仍最多并行 2 个处理，超时或客户端断开后保留执行槽直至工作线程结束，避免后台处理失控。超时后重试可回查已上传的同一结果；不是无限自动重做。

中文水印使用 `CLOUD_BUNDLE_FONT_PATH`，默认 `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc`，镜像已安装 Noto CJK。业务配置 `WATERMARK_TEXT`；留空时不提供水印选项。云端先检查每个字符是否有真实字形，缺字体/缺字即报错，不能输出方框。水印仅加在导出副本右下角，保留 JPEG/PNG/WebP 格式与透明背景，校正方向并删除导出副本的 EXIF。单张水印图仍不得超过 20 MiB，单包处理后内容仍不得超过 128 MiB；膨胀超限需减少所选图片或选原图，不偷偷压坏标签。

测试字体 `backend/tests/fixtures/fonts/ShopTestCJK.otf` 是 Noto CJK 的重命名测试子集，随附完整 OFL；只用于离线验收，不替代生产完整字体。

## 网页发现、抓图和受控水印修补（步骤 6）

`discover_remote_images(source_url)` 在云端读取来源网页，从实际 HTML 的 `og:image`、`twitter:image`、`img src/srcset` 和 `picture/source srcset` 提取最多 20 个候选，保留来源页和图片说明。相对链接按照实际重定向后的页面及首个 `base` 解析；`data:`、HTTP、私网字面 IP 等候选拒绝。响应候选合计限制在 64 KiB 内。模型提到的图片地址不能直接当作「已发现的真实图片」。若来源本身返回图片类型，只产生一个候选，再经正式抓图完整校验。

抓取器只访问公网 HTTPS 的 443 端口，禁止用户信息、控制字符、反斜杠与其他协议。DNS 的全部 A/AAAA 结果均须公网；只要混有内网/环回/链路本地/保留/组播地址就拒绝。TLS 连接固定已校验 IP，并保留原域名作 SNI 和证书验证，避免第二次域名解析造成 DNS 重绑定。最多跟随 3 次重定向，每跳重新校验 DNS 与目标；不转发 Cookie、Authorization、业务会话或模型密钥。拒绝传输压缩，HTTP 头和正文总抓取预算 45 秒，包含独立 socket 截止计时器，慢响应不能靠持续滴流无限续期。DNS 并发与等待也有限额。

HTML 上限 1 MiB；图片仍为 20 MiB/4000 万像素，真实格式只允许静态 JPEG/PNG/WebP，必须完整解码并计算 SHA256，不信扩展名、远端 MIME 或声明大小。来源 URL 绑定唯一 `uploads/ai/` 临时 key；重试读取已经完成且绑定同一来源的对象，不重新取一个可能变化的页面版本。错误和日志不回显 URL 查询串、远端正文或内部网络细节。临时对象继续遵守 1 天生命周期。

`clean_remote_image` 是独立的受控修补步骤：原图必须先保存在正式 `img/`，输入原图 SHA256/大小快照和视觉确认的归一化矩形区域。只接受 `overlay_watermark`；产品型号贴码、产品标识和不确定区域拒绝。最多 5 个互不重叠区域，全部位于图片外缘 20% 内，单区面积不超过 3%、合计不超过 5%（像素取整后再次校验）。覆盖透明像素的区域无法安全修补，直接拒绝。使用 OpenCV 小区域修补、保留外部透明通道，另写 `uploads/ai/` 派生图；原抓图不删除、不覆盖。

这些限制并不能证明修补后一定正确。AI 编排必须先检查图片与 PN 一致、图像质量与水印位置，排除和产品标签重叠的区域；修补后再次用原图和派生图复核。任何缺配置、失败、低置信度或不确定结果均保留候选，不把自动修补输出直接当正式图库。真实图片的识别与修补效果仍待业务方样例验收。

云运行端需要公网出站访问来源网站，仍不使用业务应用服务器下载内容。权限只增加 `uploads/ai/` 写入；不授予删除原图权限。OpenCV 使用 headless 依赖并限制内部计算线程，仍受云端总并发 2 和普通操作 55/60 秒预算约束。抓取或处理超时后以同一任务/对象重试核对已完成结果。
