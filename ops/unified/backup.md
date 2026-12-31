# 统一开发库备份和隔离恢复

仅在 Linux 本机专用演练栈使用 Python 3.10 以上版本、Docker CLI 和已拉取的 PostgreSQL 15 镜像。源项目须为 `itsp-unified-dev` 或 `itsp-unified-<开发编号>-drill`，使用默认 `db`、`pgdata`、`raw`。程序不会停止服务、清空原卷、覆盖已有目录、修改定时任务或把恢复结果写回源库。

## 先停写

1. 记录当前镜像、代码、原件、配置和密钥版本。恢复容器使用 3 GiB 的内存文件系统上限。宿主机需同时容纳压缩数据库、原件包及原件解包的临时副本。
2. 冻结入口和外部写入，记下在途任务、交付编号、游标及平台未确认结果。停止网关、API、定时调用、协作桥接和所有 worker。主站 API 启动会运行导入、重算、目录通知和维保投递，停商城 worker 仍可能有写入。保留数据库运行。从冻结到备份结束，禁止其他连接、重开服务或修改原件。
3. 下例仅适用于[双向共享开发栈](shared.md)默认组件。若启用协作表须先另停协作进程，并采用原始叠加文件集。不得对同机其他项目执行停止或清理。

```bash
set -euo pipefail
umask 077
export COMPOSE_PROJECT_NAME=itsp-unified-dev
stack=(docker compose --env-file ops/unified/.env -f ops/unified/compose.yml -f ops/unified/shared.yml --profile '*')
"${stack[@]}" stop web shop-worker shop-agent stock-reconcile stock-order-sync stock-listings itsp-api shop-api
"${stack[@]}" ps --services --status running
```

## 备份并立即演练

商城迁移头固定为 `0042_xgj_multi_shop_listings`。恢复演练支持下列四个主站版本。

| 主站迁移头 | 对应功能 |
| --- | --- |
| `c54a04bb4419` | 加速升级前 |
| `b871eb9298d3` | 项目预计算 |
| `8a7ee280df36` | 型号搜索索引 |
| `7ea3da9b041c` | 维修分库派工与参考数量 |

旧清单仍用格式 1。演练按原迁移头还原，逐项比对清单与恢复库，在 `verified-*.json` 的 `heads` 中记录实测结果。遇到迁移头缺失、多头、组合未知或与清单不符时，演练失败。恢复旧库后如要启动本版服务，须先按发布流程迁移到本版目标并通过[生产状态检查](prod/backup.md)。

在仓库根目录执行。父目录须是受限的本机目录，备份目录本身由工具新建。不要将包、清单、环境文件及密钥放入 Git。所有备份和核验记录按敏感资料保管。

```bash
umask 077
: "${PRIVATE_BACKUP_ROOT:?私有目录的绝对路径}"
folder="$PRIVATE_BACKUP_ROOT/unified-$(date -u +%Y%m%dT%H%M%SZ)"
python3 ops/unified/backup.py drill --out "$folder"
```

- 只剩一个运行中的项目数据库、卷和镜像归属正确、两条迁移头与已核准版本匹配时才执行。源库通过 `installer` 检查及 `pg_dump -Fc` 导出。保留整个库及对象属主、权限和触发器。表覆盖 public、shop、unified，包含账号、映射、队列、流水、原始商城归档和两份请求日志。
- 从只读卷生成完整 `raw.tar`，含根目录工作簿、智能体文件、验收资料、回款凭证和原件子目录。只接受普通文件和目录，拒绝链接、路径穿越及重复路径。逐文件 SHA-256 写入 `manifest.json`，该清单含文件名和数量，限内部访问。
- 前后两次数据库快照比对全部业务表的行数、序列的当前值和是否已调用、业务触发器定义和状态、约束状态、属主与应用角色有效权限。该检查不能检测所有行数未变的并发编辑，因此必须停写。库存、金额和人名的逐行业务核对另行进行。
- 恢复使用全新 `--network none` 临时容器和独立临时原件目录。只监听容器内的 Unix 套接字。先在辅助库中通过 00 初始化集群角色，在另一个空库内事务还原。再对目标执行 00 恢复连接授权和搜索路径，比对权限与数据证据，应用 90 后验证原有 `database.sql` 和全量证据。不会带入原数据库登录口令。临时容器均按本次随机标签和完整 ID 核实后清理。
- 仅零退出且出现对应 `verified-*.json` 表示当次演练通过。失败目录不得覆盖或当成成功备份。当可信备份的 `manifest.json`、`database.dump`、`raw.tar` 已完整发布且镜像仍与原镜像一致时可独立复验。复验不会联系源库。

```bash
python3 ops/unified/backup.py restore --out "$folder"
python3 -B ops/unified/tests/test_backup.py
```

## 恢复范围与重新启动

备份摘要用于核对意外损坏。只演练本机自行生成的可信备份。将核验摘要与备份分开保管。业务口令、签名密钥、证书和环境文件通过独立受限渠道保存。商城 OSS 原图、平台、协作表元库和投影库、协作附件卷及外部仓储数据不在核心库备份内，须使用相同冻结窗口的独立副本。通过 [assets.py](assets.py) 核对原件引用，缺失原件或映射时不能宣称完整业务恢复。

演练不主动启动服务。在隔离副本核对人员、角色、原件引用、实际库存和历史任务状态。先核对待发送及结果未知的外部任务，再按原凭据和开关恢复入口。个人悬挂研究任务等待确认绑定，已经成功的交付不可重放。不要将副本中的已撤销人员会话重新接入真实环境。演练副本不能覆盖停写后出现新交易的数据库。
