# CI PostgreSQL 生命周期

本 helper 绕过 CI service 强制联网拉取，**不表示共享 DockerHub 网络已恢复**。
仅使用已缓存的固定 PG15 digest；缺失或身份不符硬失败，由镜像 owner 恢复来源。
不执行 pull/load/tag，不修改 daemon、代理或 runner。

每个 repo / runner / run / attempt / shard 拥有独立容器和匿名卷，动态端口仅绑定
127.0.0.1。`start` 验证健康与数据库身份后输出端口；`verify-env` 在 pytest 前验证
两个数据库 URL 非空、相同且对应本实例，缺失不能退化为 fixture skip。

回执保存在 `RUNNER_TEMP` 父目录的 `.shop-ci-postgres-ledger` 专属 repo 目录，
不随 job 清空 `_temp` 丢失。目录与回执分别为 0700 / 0600；持久 owner 绑定 repo、
runner 名称、主机、UID 和物理 runner 路径。回执包含创建前 intent、nonce、完整 CID、
精确名称、全部 owner labels、固定镜像及核验过的匿名卷身份，不接受任意回执路径。

正常 job 用 `cleanup`，即使 pytest 失败也由 `if: always()` 执行；pytest 失败仍使 job
失败，cleanup 自身失败同样不能被吞掉。清理只允许完整身份一致的 CID，使用
`docker rm -f --volumes`，并分别确认该 CID 与记录的卷明确不存在。卷残留、检查超时、
权限错误或不完整 intent 均失败并保留回执；不会独立强删卷或按前缀批删。

若 runner 失联或被强杀，恢复其运行后，由 owner 在**原 repo / runner / UID** 的可信
环境内，使用原 `RUNNER_TEMP` 路径及明确旧 run 身份执行：

```sh
python3 .github/scripts/ci_postgres.py recover --run RUN_ID --attempt ATTEMPT --shard SHARD
```

该入口只读取指定旧 tuple 的持久回执，不枚举其他任务，不处理并行活跃 run。
RUNNER_TEMP 可以已清空；持久 ledger 丢失、归属冲突或不确定残留须交 owner 调查，
不得用前缀清理弥补证据不足。保留成功/失败回执供对账。

标准库行为契约由独立 5 分钟 job 执行，并纳入原后端汇总成功门禁。真实 PG 演练仅在
jinchen-dev 显式设置 `SHOP_CI_PG_DRILL=1` 运行；仅创建自己的资源，逐一核对后清理。
应用测试保留三个分片、离线 pytest、锁定依赖和前端检查。每个分片的时间上限与发布分支一致，为 70 分钟。
