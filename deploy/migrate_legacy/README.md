# 旧 PN、图片与数量期初迁移

**本工具已编写供业务方后续执行；云环境没有连接旧生产库，也没有迁移生产数据。** 只读旧库/文件，新库和 OSS 需要显式 `--apply` 才写。默认 dry-run 校验全批次，不写新库、不发 OSS 请求；报告包含总数、每PN图片与期初数量及错误，不带账号、SN、客户名称或密钥。

## 结构来源与范围

只参考分支 `release/shop-prod-candidate` 的 Alembic 表结构：`0001_platform_foundation`、`0005_review_workflow` 中 `catalog_part`、`0008_part_media`、`0009_part_accounts`；上线红线参考旧 `docs/14`、`docs/15` 和 `compose.production.yml`。没有读取或复用旧业务模块与前端页面。

旧库要求版本 `0009_part_accounts`，仅查询 `alembic_version`、`catalog_part`、`merch_part_media_meta`、未删除的 `merch_part_media` 及其 `platform_stored_file`、`dossier_part_account`。不读旧单件档案/导入候选、SN履历、准备包、成交、检测或结算。所有查询处于 PostgreSQL `REPEATABLE READ` + `READ ONLY` 事务，并使用只读账号（见 `readonly-role.sql`）。

- PN 采用新归一规则；多个旧PN归一冲突时整批预检失败，不暗自做别名合并。新建 PN 标为待人工核对，创建好件/坏件两个SKU，并在同一事务首次排入AI研究；迁移非空品牌、分类和描述标记为已有资料，AI只能补空项。重跑不重复排队。旧共享描述放 PN 摘要及两SKU初始描述；已经存在的PN资料不覆盖员工编辑。
- PN 素材只迁移未删除照片，按旧主图优先、位置、上传时间依次追加。文件必须位于只读根目录，禁止绝对路径、目录穿越和符号链接；逐张核对旧SHA256、长度、真实JPEG/PNG/WebP格式、单帧及像素/20MiB上限。报告明确列出原始引用数和同PN内容去重后的唯一图数。
- 正式名 `PN_序号.ext`，序号与显示顺序分离、不复用。迁移执行端一次性完整校验、上传正式图及600px缩略图；不向新应用添加图片中转接口。`source=legacy`、保留原文件名，图库按同PN SHA256去重。已有软删除图不自动恢复，需人工决定。
- 旧数量账只有 `bad`；每个旧账户余额=`file_quantity+manual_delta`，按该账户新增一笔 `opening`。`head`保留为来源合同附记；0余额也留幂等记录，负余额预检失败。**不把旧单件档案和候选数量再叠加**，不新增好件期初。旧历史调整已包含在余额，不重复回放。

## 执行准备

优先在**隔离迁移机器**恢复旧库备份并只读挂载旧文件备份；使用新库连接串连接独立 `it-shop-next` 库。不要给工具提供 it-spareparts 数据库凭据。新库先升级当前 Alembic head，必须有新图库命名字段与库存 `stock_txn`，有效管理员已创建；脚本启动时检查，旧版本直接拒绝。

**预检到全部迁移核对完成期间，新系统AI消费者必须停止。** 初次部署只启动backend、worker和frontend；新PN仍会在创建事务里排研究任务，但先不消费，避免AI在旧照片迁入前抢主图或生成同SHA候选图。不能用“迁移应该更快”替代这一顺序。

如果新系统agent已经运行，先由业务方执行下面命令，仅停止 `it-shop-next-agent`，等待退出后再迁移；不停止旧系统、it-spareparts或其他现有服务：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next stop --timeout 180 agent
# 对已创建的容器核查，应输出 false 0；进程未退出不得迁移。
docker inspect --format '{{.State.Running}} {{.State.Pid}}' it-shop-next-agent
```

队列记录保留，不取消同事务入队语义。若之前已有AI运行结果，停止进程不会撤销它们；先按预检冲突核对图库和候选图，再执行apply。具体启动顺序见 [生产交付说明](../PRODUCTION.md)。

`LEGACY_DATABASE_URL`（旧库只读账号）、`DATABASE_URL`（新库）、OSS公网Endpoint/region/bucket/迁移专用RAM凭据只经环境变量提供。不要把连接串写在命令行；迁移读者不需要模型或云处理器密钥。OSS迁移角色只需目标bucket的 `img/*`、`thumb/*` PutObject/GetObject（HEAD），没有DeleteObject和其他bucket权限。Bucket应从未启用版本控制，才能保证禁止覆盖。

旧 `storage_provider` 的实际值需通过 dry-run/备份清单确认后明确填写 `--legacy-provider`；不凭部署文字猜字符串。该参数只允许工具读取已核对的本地文件根目录，不提供HTTP或任意URL拉取。

```bash
# 在仓库根目录；先在私有执行环境中配置上述环境变量。
# PYTHONPATH 使用本次审核版本的 backend；不加载旧应用模块。
PYTHONPATH=backend backend/.venv/bin/python -m deploy.migrate_legacy \
  --source-id legacy-prod-0009-snapshot \
  --actor-id <新系统管理员UUID> \
  --files-root <只读旧文件根目录> \
  --legacy-provider <旧文件记录实际provider> \
  --report <私有目录>/migration-dry-run.json
```

不要将尖括号占位符原样执行。业务方核对 PN 数、引用/唯一图片数、坏件期初总数、报告 `per_pn` 的每PN旧账后，冻结旧系统写入并重新备份/预检。同一快照的 `source-id` 不得改名来绕过幂等记录。审核干跑报告的 `source_fingerprint` 后：

```bash
PYTHONPATH=backend backend/.venv/bin/python -m deploy.migrate_legacy \
  --source-id legacy-prod-0009-snapshot \
  --actor-id <新系统管理员UUID> \
  --files-root <只读旧文件根目录> \
  --legacy-provider <旧文件记录实际provider> \
  --report <私有目录>/migration-apply.json \
  --expected-source-fingerprint <已审核快照SHA256> --apply
```

## 幂等、失败与核对

新库审计保存来源快照及每条来源记录的指纹。相同 `source-id` 的内容变化直接拒绝；旧账户通过唯一 `external_reference=legacy:<source-id>:account:<旧账户UUID>` 保证重复执行不增加数量。上传前在短事务记录 `processing` 图片和固定序号，OSS写入在事务外；成功后再发布图集并增加版本。网络失败可能留下待完成图片/OSS对象，重跑复用相同对象和号码，禁止覆盖并用长度、可信迁移工具写入的SHA256元数据核对；不会删除已有图片“回滚”。

迁移是可恢复的逐项提交，不承诺数据库和OSS跨系统整批原子性。中断时旧库不变，新库可能已有部分结果；保留报告、修复原因，使用**同一冻结快照、同一source-id**重跑。整个失败修复及重跑期间继续保持新系统agent停止，不能提前启动AI消费者。不要手工删审计或期初流水后重跑，也不要从运行中的旧库做增量追加；要增量迁移需另行设计差量核对。

dry-run 还会检查新库的快照指纹、已应用账户、缺失SKU、被删除或候选图片冲突及数量上限。目标PN已经合并或正被合并保留时明确拒绝，不自动猜测主PN映射；每次锁定PN准备或发布图片时再次检查，防止预检后发生合并。期初遵守“来源advisory锁→PN→SKU”的库存锁序。成功报告会再次核对来源图片引用条数、账户数及写入期初总量。库存可能已有新系统其他合法流水，所以报告核对本次opening，而不是要求当前库存恒等于旧数。切换前业务方仍需按PN抽查主图/描述/坏件数量并保存两边数据库备份。预检没有任何生产写入授权含义，生产执行与入口切换仍由业务方在现场进行。


只有**全部旧PN、照片、数量期初都已迁移成功，并完成报告与实物账核对**，才由业务方显式恢复新系统AI消费者：

```bash
docker compose --env-file /root/IT-shop/private/next.env -f deploy/prod.compose.yml -p it-shop-next up -d --no-deps agent
```

这一步消费此前排队的补全任务，不替代迁移成功校验；迁移失败时不要执行。
