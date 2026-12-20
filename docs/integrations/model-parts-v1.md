# 机型备件池双向接口与验收

2026-12-09 起，新版整机池使用 `GET /api/model-parts/master-catalog`，响应包含 `catalog`、`canMaintain` 和 `maintenanceUrl`。itsp 维护机型、PN、部位、适用条件及依据，Shop 提供图库。两个宿主均可选择配置并按实装 PN 估价。选择机型、查看候选及导出主数据均可独立于商城库存运行。

## 机型内自定义分组（2026-12-20）

1. 在 ITSP 选择一款机型，在「备件清单」勾选多个 PN，点击「设置分组」。可新建组、加入本机型已有组或恢复自动分类。点「核对变更」检查 PN 和原分组，再确认保存。每组从首个成员加入时建立，最后一个成员移出后消失。
2. 在 Shop 打开相同机型，刷新清单，在「清单分组」勾选一个或多个组，同时查看所选组的配件。点「全选展示」或取消最后一个勾选可查看全部分组，保留搜索词与部件类别。切换机型会重置分组筛选。刷新或从 Shop 跳转 ITSP 时，每个已选组在地址片段中对应一个独立的 `group` 参数，兼容旧的单组链接。大类来自主档，缺失时用原有分类或「未分类」。原小类仍可独立筛选。「全部机型」按大类汇总，每个 PN 只出现一次。点开档案可逐机型核对归组。自定义分组不改变 PN 主档或选配依据。
3. 核对同一 PN 在其他机型仍保持原组。向另一个机型加入配件时保留目标已有分组，新归属默认自动分类。主档身份合并后若多个原归属组名冲突，清单按自动分类展示，重新设置分组会更新全部相关原归属。
4. 导出当前筛选结果时，包含所选组在全部分页中符合筛选的 PN。也可导出多个机型。备件清单与适用明细追加「大类」「自定义组」，跨机型共享的 PN 在汇总中按分表名标出各自组名。组合估价仍以部位和已确认的适用明细为准。

### 接口及兼容

- ITSP 的维护命令沿用 `POST /api/model-parts/commands`。例如下列命令可将两个归属移到同一组。请求号为 UUID，修订号和归属版本取自当次清单。

```json
{
  "action": "group",
  "requestId": "8cd8a9f6-4c8b-46a9-a85b-0672f50b4fae",
  "expectedRevision": 4,
  "modelId": "1",
  "groupName": "扩展套件",
  "items": [
    {"partId": "15", "expectedMembershipVersion": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
    {"partId": "16", "expectedMembershipVersion": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
  ]
}
```

- `groupName` 必填。组名去除首尾空白后按精确名称归组，长度为 1 至 64 个 Unicode 码点，须含可见字符。禁止控制字符、换行以及 Excel XML 不支持的 U+FFFE 和 U+FFFF。传入 `null` 恢复自动分类。省略组名会返回 422。一批最多 1000 个不同 PN，任一归属失效整批拒绝。
- Shop 仅为工作台及导出请求 `GET /api/integrations/model-parts/v3/catalog?groups=true`。在原有分类字段之外，新增 `parts[].majorCategory` 和可空的 `members[].groupName`。旧 ITSP 忽略该参数时，Shop 沿用原分类和旧工作簿。无参数 v3、v1、v2 均保持原结构。
- 先升级 ITSP 私有库至 `b52c7e1d90a4`（父版本 `a71d23f6e4b8`），确认增强目录与旧目录均可读，再升级 Shop。回退应用时保留新增列和已有分组。存在自定义组时数据库拒绝删列。两端工作台使用同源组件 3.3.0。

### 多人维护和导出

- 机型目录共用修订号，维护命令按事务串行执行，普通读者可读取最近一次完整提交。拿到目录锁后重新核对账号、登录版本及维护权限。分组时固定所选 PN，再沿合并关系检查该机型下的原始归属和版本。无关 PN 正在编辑时仍可分组。
- 修改、操作记录和请求回执一起提交。相同账号、相同请求号及同一份参数可取回原回执。更换账号或参数不能复用请求号。网络中断或遇到 423 后，可在原预览上手动重试。前端保留原请求号，不会自动重发。
- 归属或目录版本冲突返回 409，关闭原预览，刷新清单并重新勾选。即使主档合并随后被撤销，已失效的分组预览仍需重选。其他机型的修改也可能推进目录修订号。登录或权限失效时停止提交。
- 写事务中每次等待数据库锁的上限为 1 秒。账号和 PN 主档行繁忙时立即退出本次写事务。锁超时或死锁导致回滚时返回 423，提示稍后重试。若先前请求的响应丢失，423 无法证明先前请求是否已提交。
- Shop 接受完整的旧版 v3 或完整的新分组目录。缺少部分分组字段或收到无效组名时，读取和导出均返回 503。自动分类在增强目录中的 `groupName` 必须显式为 `null`。
- 两端的 `POST /api/model-parts/export` 均核对 `expectedRevision`。筛选结果及已勾选 PN 的新版 `memberKeys` 每项带 `modelId`、`partId`、`membershipVersion`、`groupName`、`majorCategory`、`category`，均取自打开清单时的目录。即使目录版本未变，归属身份、分组或主档分类改变也会返回 409。旧客户端仍可只传机型和 PN 编号。两种格式不可混用。
- 新版导出接口应先于对应前端更新。导出上限为 5 万条明细，两端页面对超过 10 MiB 的请求提示缩小范围或分池导出。工作簿生成时过滤历史文本中 XML 不支持的字符，原始主档保持不变。

下文列出历史客户仍可使用的目录与库存契约。

## 接口与配置

| 调用方 | 服务端接口 | 配置在调用方 | 配置在服务端 |
| --- | --- | --- | --- |
| Shop 后端 | itsp `GET /api/integrations/model-parts/v2/catalog`，兼容 `/v1/catalog` | `MODEL_PARTS_ITSP_CATALOG_URL` 为完整地址，`MODEL_PARTS_ITSP_CATALOG_TOKEN` 为目录只读令牌 | itsp 的 `MODEL_PARTS_CATALOG_TOKEN_SHA256` |
| itsp 后端 | Shop `POST /api/integrations/model-parts/v1/stock` | `MODEL_PARTS_SHOP_STOCK_URL` 为完整地址，`MODEL_PARTS_SHOP_STOCK_TOKEN` 为库存只读令牌 | Shop 的 `MODEL_PARTS_STOCK_TOKEN_SHA256` |
| Shop 浏览器 | Shop `GET /api/model-parts/catalog` | 当前员工会话 | 可选 `MODEL_PARTS_ITSP_WEB_ORIGIN` 指定用户浏览器可访问的 itsp 网站 origin，维护链接使用站内 `/model-parts` |

两个服务调用各用独立的高熵 Bearer 令牌，调用方保存原文，服务端保存 SHA-256 小写十六进制摘要。部署传输使用 HTTPS，本机测试可用回环 HTTP。成功返回 `Cache-Control: no-store`。目录凭据只能读机型关系。库存凭据仅能按身份查询数量。

## 机型目录 v1

itsp 服务端返回 `version: 1`、目录变更号 `revision`、机型数组 `models`、备件数组 `parts`、成员数组 `members` 和待核数组 `pending`。机型、备件和待核身份均使用字符串，备件身份为稳定的正整数 `part_id` 的十进制表示。成员引用机型和备件，保留部位、适用配置、来源和核定过的录入原号。每条成员关系必须带 itsp 签发的 `membershipVersion`（64 位小写十六进制字符串）。Shop 按原值透传。用户在 itsp 移出成员时，页面以 `expectedMembershipVersion` 提交所见版本，供 itsp 核对要移出的归属。目录快照里的 `good`、`bad` 由读端取 Shop 数量后填充。Shop 对主库读取有 5 秒整请求时限，接收未压缩响应上限 16 MiB，未知字段、重复身份、悬空关系或中途失败会返回 503。服务不将一次失败当成机型空清单。

两个宿主页均读取 `{catalog, canMaintain, maintenanceUrl, stockStatus, stockAsOf}`。Shop 的 `canMaintain` 为 `false`。配置了维护入口的员工可在 itsp 以本人账号打开同一页面。itsp 原生维护权限由 itsp 会话实时决定。

## 机型目录 v2 与适用明细

两个新版页面都请求本站的 `GET /api/model-parts/catalog?v=2`。省略 `v` 时服务端继续提供 v1。Shop 按请求版本切换配置地址末尾的 `/v1/catalog` 或 `/v2/catalog`，保留域名及路径前缀。自定义地址按原值调用，并校验返回版本。库存接口继续使用 v1。

v2 以一条 `members` 记录表示一个机型与一个备件的归属，`parts` 内同一备件只有一份库存。成员带 `modelId`、`partId`、`membershipVersion` 和非空 `evidence` 数组。例如同一备件可以有下面两条适用明细。

```json
[
  {"rawPns":["LAB-P1"],"position":"前槽","condition":"单路","source":"手册 A","status":"confirmed"},
  {"rawPns":["LAB-P1"],"position":"后槽","condition":"双路","source":"手册 B","status":"confirmed"}
]
```

筛选部位、配置、来源或现场原号时，相关条件必须在同一条已确认明细内成立。上述例子搜「前槽 单路」可以查到，搜「前槽 双路」结果为空。机型、规范 PN 和规格仍可一起用。无法从历史依据还原的组合保留原文并标记 `needs_review`，供员工核对。v1 只展示一条完整的已确认明细；没有已确认明细时，归属仍在，资料字段留空。

员工拿到旧现场编号的新资料时，可以再次粘贴原号、部位、配置及依据。主库还没有对应别名的，在「待核对」中选择真实档案并确认。新资料随该机型和该原号保存，已在池内的 PN 只增加适用明细。

批量导入结果的 `added` 统计首次建立的归属，`evidenceAdded` 在为已有归属补充明细时返回，`pending` 和 `skipped` 分别统计待核与跳过。重复提交同一份明细会跳过。新版页面将跳过的行只按 `{"line":7,"ignore":true}` 提交，其余行独立校验。核定待核行时，页面随 `resolve` 命令发送查过的精确候选集合 `expectedCandidateIds`，无匹配也显式传空数组。主库候选变化时，服务器返回 409，页面保留输入，重新读取候选，由员工再次选择并确认。

## 库存批量读取

请求示例

```json
{"partIds":["17","24"]}
```

示例响应

```json
{"items":[{"partId":"17","good":4,"bad":0},{"partId":"24","good":null,"bad":null}],"asOf":"2026-11-26T03:30:00Z"}
```

每批至多 1000 个正整数身份，接受带引号的十进制字符串以保留 64 位精度。请求按首次出现的顺序去重返回，两个等级分别为非负整数或 `null`。Shop 按活动的 `catalog_part_link(source_namespace="itsp", part_id)` 关联有效本地 PN 与好坏 SKU，在一次数据库查询内读取。缺少一个等级只将那个等级标为未知。零库存要求相应 SKU 确实存在且账面数量为 0。已合并、停用或无映射的身份返回未知。

itsp 按 1000 个身份分批读取，8 秒整次时限覆盖全部批次，`stockAsOf` 取各批最早的带时区读取时间。每批必须对齐请求身份，收到超限、重定向、不可解析或不完整响应时，本次目录保留，全部库存置为未知，`stockStatus` 为 `unavailable`、`stockAsOf` 为 `null`。Shop 原生读库存失败时使用相同状态。查询不会写库存流水或备件归属。

## 原生页面与维护

两套应用都在 `/model-parts` 挂载同一个 React 组件。Shop 在「更多」打开，itsp 从「数据中心」的「机型备件池」打开。itsp 要求目录读取权限，增改还要求有效实名账号和备件主数据维护权限。Shop 的「在 itsp 维护」只带选择的机型、查询词、类别和清单页签。itsp 使用自己的登录会话重新判权。

itsp 的 `POST /api/model-parts/candidates` 按搜索词选档，或按粘贴的原号批量取核对候选。精确查询的 `matches` 按统一宽窄、去除两端空白、转小写后的每个输入原号给出当前匹配的档案 ID 数组。空数组表示当前没有匹配。员工可以为待核的现场原号选择已存在的档案并填写依据。

`POST /api/model-parts/commands` 接受新建机型、确认清单、核定待核行及移出归属。命令携带预览时的版本号和 UUID 请求号，同一身份重试同一命令可取回原回执。服务端确认当前有效的 PN 对应关系，事务提交审计及归属。过期预览返回冲突，要求重看后确认。

共享组件源码在 Shop 的 `frontend/prototypes/model-parts`。Shop 直接编译源码，itsp 使用同源构建的本地 npm 包和锁文件。发布下一版组件时，先递增 `pack.mjs` 里的包版本。在 Shop 的 `frontend` 下执行 `node prototypes/model-parts/pack.mjs <itsp 的 frontend/vendor 目录>`，再从 itsp 的 `frontend` 安装新版本的 tarball 并一起提交包和锁文件。两个前端各自构建，页面读取各自的同源 API。

## 候选验收

1. 在 itsp 用具有型号查询和备件主数据维护权限的实名账号新建一个机型，添加已有 PN，经预览后保存。
2. 用独立浏览器登录 Shop 员工账号。在「更多 → 机型备件池」刷新并搜索同一 PN，对照机型、部位、依据和好坏件数量。
3. 在 Shop 选择机型、输入查询词，再打开「在 itsp 维护」。itsp 登录到有权账号后返回刚才的机型和查询。只读账号可以查看归属。
4. 把同一 PN 加入另一个机型，跨机型搜索只显示一行 PN。移出其中一项，另一机型和库存仍可查。分别使用明确零库存和无商城映射的 PN 核对状态。

首次接入在 itsp 上使用 `d76c5d2b9e04` 建立归属，Shop 复用目录映射与 SKU。更新 v2 时先备份 itsp，暂停机型维护写入，升级到适用明细迁移 `e27a94d6b318` 和双版本后端。确认对外 v1、v2 均返回约定版本后，更新 Shop 后端，最后更新两端页面并恢复维护。回退页面时保留新库和双版本后端。数据库降级会核对每条明细能否重建，遇到有损降级会中止事务。生产发布另行安排。

### 2026-11-26 隔离联调记录

在两个独立 PostgreSQL 库，以不同账号从各自的菜单进入页面。维护员在 H3C UniServer R6900 G3 预览并加入测试网卡，Shop 员工刷新后查到了同一 PN、安装位置、归属依据及好件 0／坏件 1。移出网卡后，Shop 同步查不到这条归属。两款机型共用的示例电源各自仍能反查到两个机型，两端显示好件 4、坏件 1。

浏览器复验覆盖 Shop 320 像素和 itsp 390 像素宽度，分别验证零库存、未映射库存和带筛选跳转维护。itsp 迁移在隔离库升降往返，迁移后 ORM 检查通过。清单和库存均为验收样例；用户点按和生产发布另行记录。

### 2026-11-30 适用明细联调

在原测试库的备份上升级、降级并再次升级，G3 和 G5 原有的 6 条归属均按采纳回执恢复了原编号、部位、配置及来源。另用缺少回执的旧资料验证了保留原文待核。随后在双端隔离测试站升级，分别登录并核对 v1 和 v2 目录及好坏库存。

维护员在 itsp 为「H3C R6900 G3（配置组合验收）」录入合成电源 `DEMO-P1600-A`，首批跳过一条已标暂缓的 513 字部位，第二次录入为同一 PN 补充一条明细。两端均能查到「前槽 单路」和「后槽 双路」，交叉组合返回空，均显示好件 4、坏件 1。

在维护员打开待核行后更新测试主库的精确匹配，保持机型目录版本不变。第一次确认收到 409，已填的查询和依据仍在，重新选档后保存成功。测试别名移除后，Shop 仍可按含空格的现场原号及其已确认配置反查。手机视口在 Shop 320 像素、itsp 390 像素各复查一次。
