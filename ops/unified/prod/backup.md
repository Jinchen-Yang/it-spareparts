# 生产日备与隔离演练

## 生产机的日常检查

从部署方指定的安装根目录运行。随发布一起安装同版的 `bin/`、`release/` 和 `rollback/`，按[发布手册](../../../docs/releases/2026-12-29-unified-production.md)保留状态与挂载权限。需要 Linux、Python 3.10+ 和支持多个 `--env-file` 的 Docker Compose v2。Compose 项目为 `itsp-unified-prod`，使用受保护的 `env/.env`、`state/release.env` 和 `compose.prod.yml`。只使用本机 Docker。

```bash
bash bin/status.sh
bash bin/logs.sh --backup
bash bin/logs.sh --rollback
bash bin/logs.sh itsp-api
```

状态检查先复用发布校验，再独立读取迁移头和接管登记数。本候选仅接受主站 `7ea3da9b041c`、商城 `0042_xgj_multi_shop_listings` 各一行和一条接管登记。缺失、多头、旧头或超前均返回非零。服务校验失败、数据库不可用或最新日备包不完整也返回非零。无日备包时显示 `none`。任务状态反映启动许可，实际进程与任务进度另按发布手册检查。

查看指定服务、部署、回滚或备份日志时，工具仅显示允许的请求指标、级别和步骤。未识别的文本会遮盖。无参数跟随服务日志，`--deploy` 跟随部署日志。

## 数据库日备

```bash
bash bin/daily-backup.sh
```

日备只覆盖统一 PostgreSQL 数据库。发版前还要独立保存同一停写时点的 raw 原件、OSS、协作表数据、镜像和配置，保留密钥版本记录。定时任务需由运维按实际安装路径配置。

日备与发布、回滚共用 `state` 目录互斥锁，锁冲突立即失败。即使锁已释放，存在 `state/release.pending.json` 或 `state/rollback.pending.json` 时也拒绝日备。按对应的[发布恢复](../../../docs/releases/2026-12-29-unified-production.md#失败处理)或[旧栈恢复](rollback.md#失败与恢复)处理，确认状态一致后补跑日备。不得删除中断文件绕过检查。

每次在私有临时目录导出 `itsp_unified.dump`，用 `pg_restore --list` 检查目录并复验 `MANIFEST.sha256`，完成后原子改名到 `backups/daily-YYYYMMDDTHHMMSSZ/`。仅保留最近 14 个完整校验通过的日备，跳过未完成、损坏、含额外文件、链接、未来时间和切换备份。`apply` 在迁移前单独保存 `backups/pre-migration/daily-…/`，不参加日备轮换。处理失败时检查 `logs/backup.log`，`published` 后发生保留策略错误时新备份已就绪，`complete` 代表当次任务全部完成。日备目录和摘要只保存在受限位置。

## 在隔离机验证恢复

将可信日备目录副本放到隔离 Linux 主机，保持原目录名和文件名。目录权限 0700、文件权限 0600，属主为当前用户。准备本地 PG15 镜像、可容纳恢复数据的内存（临时 PG 数据卷上限 3 GiB），使用本版源代码和本机 Docker Unix socket。从仓库根目录运行，将隔离副本的完整目录路径赋给 `BACKUP_DIR`。

```bash
python3 -B ops/unified/restore_daily.py "$BACKUP_DIR"
```

工具检查摘要后，在独立无网络容器内预置角色、单事务恢复、核对授权、触发器、迁移头及接管登记，退出时销毁本次临时容器。支持具备默认成员函数的[四种迁移组合](../backup.md)。旧备份按原版本恢复。缺少该函数的旧库需按备份时版本另行核对身份契约。

仅退出码为零且最后一行含 `database_rehearsed=true` 才表示本次独立恢复成功。将末行 JSON 和原备份摘要一同归档到受控记录中，存放于日备目录之外。日备缺少源库逐表计数，演练核对的是授权前后的一致性。上线前仍需按业务清单复核原数据、未结任务与原件。
