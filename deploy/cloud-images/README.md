# 同地域云端图片处理

本目录只提供部署材料，云环境不执行阿里云部署。业务应用运行 `app.main:app`；本处理端是**独立**的 `app.cloud_worker:app`，不能将其加入业务服务器 compose，否则照片仍会占用业务服务器带宽。

选择与私有 OSS Bucket **同地域**的函数计算自定义容器/HTTP 运行时，使用仓库后端镜像并将启动命令改为：

```sh
uvicorn app.cloud_worker:app --host 0.0.0.0 --port 9000 --no-access-log
```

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

RAM 权限限定到专用 Bucket 和必要前缀：云运行端读取 `uploads/`、`img/`；复制时写 `img/`；写 `thumb/`、`vision/`，读写 `bundle/` 下载包。不开放整个账户、不照抄 `AliyunOSSFullAccess`。应用只做上传签名、读图签名和 `uploads/` 清理；人员上传表单没有列举、删除、写正式图的权限。CopyObject 需要读源与写目标，HEAD 需要读对象权限。

可审阅的权限模板：[应用签发端](ram-application.json.example)、[云处理端](ram-processor.json.example)。把 `REPLACE_WITH_BUCKET` 替换为专用 Bucket 后分别授予两端使用的 RAM 身份；模板不含列举 Bucket、删除正式原图或管理其他 Bucket 的权限。云端对派生目录也需要 `GetObject`，用于写后 HEAD 校验和幂等重试；`bundle/` 权限供后续打包使用。创建和授予权限由部署方执行，云环境不会修改阿里云账户。

`uploads/`、`vision/`、`bundle/` 建议设置 1 天生命周期；正式 `img/` 和 `thumb/` 不可整目录过期。识别副本不含 EXIF/GPS，模型只拿短时签名 URL。相同原图生成相同副本 key；图库排序和删图不重写正式原图。

应用与云端通过 HMAC-SHA256 签名小 JSON 通信，签名绑定方法、固定路径、请求时间、随机请求 ID 和完整正文摘要。超过 60 秒的请求拒绝；同一请求 ID 与正文重复返回已完成结果，正文冲突拒绝。进程内缓存有数量与时间上限；跨实例依靠唯一对象、固定源 ETag、禁止覆盖及目标 SHA256 校验保证可重试，不把内存缓存当分布式锁。接口不接收任意 URL，因此这阶段没有远程抓图 SSRF 入口。

当前缩略图和识别副本在同地域云端完整解码生成，业务服务器只收元数据。完整解码与 SHA256 不降级成 ETag/客户端哈希。后续若接 OSS 原生 IMG，必须保持相同格式、方向、透明通道和不可覆盖语义。

## 验收与后续扩展

离线测试使用显式 `FakeCloudImages` 或 HTTP transport 注入，覆盖鉴权、过期、改包、并发限制、重复请求、固定源复制、损坏格式、真实 SHA256 与识别副本。真实 OSS V4/CORS/权限、同地域内网连通性、云端 HTTP 超时和费用需业务方配置账号后验收，离线通过不能替代。

## ZIP 与可选中文水印（步骤 5）

`POST /v1/bundle` 只接收下载任务 ID、包序号、固定原图 key/SHA256/大小/文件名，以及可选水印文字。HMAC 包含独立请求路径，普通图片签名不能拿来请求打包。每包 1–100 张、原图总计不超过 128 MiB；云端读取时再次检查真实 SHA256 与大小，损坏或快照变化整包失败，不静默遗漏图片。云端使用临时文件写 ZIP 并流式上传 OSS，内存仅保留当前图片；使用 `ZIP_STORED` 保留原图字节，避免重复压缩已压缩图片。分包后的实际 ZIP 上限为 128 MiB + 1 MiB 文件头余量。

对象名固定为 `bundle/{bundle_id}/part-{序号}.zip`，元数据记录请求快照指纹与实际文件 SHA256。重复请求先 HEAD 核验，返回已经完成的同一包；改变顺序、图片或水印后禁止覆盖旧目标。禁止覆盖必须配合此前说明的 Bucket 版本控制约束。任务完成后员工直接从 OSS 下载，应用服务器不代理 ZIP 字节。

应用和云端都配置 `CLOUD_BUNDLE_TIMEOUT_SECONDS=300`（允许 30–900 秒）。应用 worker 每 30 秒续数据库任务租约，并把整任务剩余时间作为单包更短的预算；云端处理会在预算前检查并停止。HTTP 客户端使用整次请求超时，不套用普通图片的 60 秒。**函数计算执行超时以及网关/HTTP触发器空闲超时须至少为打包预算 +15 秒**，例如默认至少 315 秒。常规图片仍独立保持原有 55/60 秒限制。单实例仍最多并行 2 个处理，超时或客户端断开后保留执行槽直至工作线程结束，避免后台处理失控。超时后重试可回查已上传的同一结果；不是无限自动重做。

中文水印使用 `CLOUD_BUNDLE_FONT_PATH`，默认 `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc`，镜像已安装 Noto CJK。业务配置 `WATERMARK_TEXT`；留空时不提供水印选项。云端先检查每个字符是否有真实字形，缺字体/缺字即报错，不能输出方框。水印仅加在导出副本右下角，保留 JPEG/PNG/WebP 格式与透明背景，校正方向并删除导出副本的 EXIF。单张水印图仍不得超过 20 MiB，单包处理后内容仍不得超过 128 MiB；膨胀超限需减少所选图片或选原图，不偷偷压坏标签。

测试字体 `backend/tests/fixtures/fonts/ShopTestCJK.otf` 是 Noto CJK 的重命名测试子集，随附完整 OFL；只用于离线验收，不替代生产完整字体。

后续联网抓图须额外防止私网/元数据地址、DNS 重绑定与重定向绕过，不能直接开放任意 URL 下载。未接这些操作前接口会明确拒绝，不能把预留扩展当成功实现。
