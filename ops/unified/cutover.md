# 首次接管维修投递

[旧库导入](migration.md)须在目标第一次通过 `db-check` **之前**完成。保持两端停写，停掉原投递进程、协作桥接和外部任务。将主站和商城还原到同一停写时点，先核实实物、账面和回执。新空库无需额外输入。

## 为什么要在启动前核对

主站维修实收流程可在发送关闭时生成待投递记录。重新启用投递后，主站 API 自动领取到期记录。商城设置经办人也可以使等待经办人的回执入账。两条路径独立。单独关闭 `SHARED_CYCLE` 无法代替核对。D-0071 维修任务单登记去向的规则不变。

[接管检查](sql/95_cycle_cutover.sql)在迁移、授权和数据库验证之后运行。检查涵盖所有待发送、阻塞和已领取的意图，包括未来才到期的记录，以及未入账且等待经办人的商城回执。以下只读查询供停写副本的安装人员核对，按原有内部数据管理要求保管明细。

```sql
SELECT i.delivery_id AS itsp_delivery_id, i.state, i.part_id, i.wire_unit_id,
       i.condition_bucket, i.qty, i.attempts, i.available_at, i.lease_until,
       d.delivery_id AS shop_delivery_id, d.part_id AS shop_part_id, d.unit_id,
       d.condition_bucket AS shop_bucket, d.qty AS shop_qty, d.stock_applied,
       d.schema_version, d.status, d.block_code
FROM public.maintenance_cycle_sell_intent i
FULL JOIN shop.cycle_sell_delivery d ON d.delivery_id = i.delivery_id
WHERE i.state IN ('pending','blocked','delivering')
   OR (NOT d.stock_applied AND d.block_code = 'missing_operator')
ORDER BY coalesce(i.delivery_id, d.delivery_id);
```

## 如何处理

1. 首次安装存在这些记录时，检查失败并回滚本次登记。日志列出两端未决数量和 `REVIEW_SHA256`。每个投递号两端的记录都计入摘要，包括已完成的对端记录。按投递号核对实物、来源、单位、件况、数量、原商城入账流水和外部仓库结果。已在外部入库但缺本地回执、数量不符、来源不明时，保持停写，先在原业务流程查实并修复，再重做副本。
2. 核实每条未决记录都适合沿用原重试或经办人补办流程后，只为本次启动传入已核对的摘要。不要从日志自动读取后直接放行。命令示例使用 Bash，按受控记录输入完整摘要。

```bash
read -r -p '输入已核对的 REVIEW_SHA256 ' reviewed
# 旧库导入演练使用独立命名的副本。ADMIN_DSN 指向已迁入数据的同一演练目标。
CYCLE_CUTOVER_CONFIRM="$reviewed" psql -X -v ON_ERROR_STOP=1 \
  -d "${ADMIN_DSN:?}" -f ops/unified/sql/95_cycle_cutover.sql
unset reviewed
```

3. 本机 Compose 统一开发栈使用固定库名 `itsp_unified`，与手工导入演练的目标副本分开。开发栈的旧版本升级若遇到存量未决记录，核对该栈自己的摘要后使用 `CYCLE_CUTOVER_CONFIRM="$reviewed" bash ops/unified/stack.sh up`。不要把导入演练的副本挂到开发栈。若数据库或参与核对的记录发生变化，旧摘要无效。该摘要用于识别本次核对的内容，核对人和依据另存入内部迁移记录。
4. 成功后，`unified.cycle_cutover` 保存一次接管的时间、两端数量和摘要。应用无权改动。普通重启、已完成接管的整库恢复和日常重试继续按原流程处理。不得删除登记后强制补迁。要重做首次接管，请使用新的隔离副本。
5. 核对后继续保留旧系统的启用状态和实际经办人，不自动打开任何开关。先核对原单和回执，再检查首笔新增投递与库存。此检查不发送请求、不记账、不改动队列。

演练可运行 `bash ops/unified/tests/cycle_cutover.sh`。它要求本地已有 `postgres:15`、Docker 和 OpenSSL，只创建一个无外网的一次性测试容器，结束时回收。
