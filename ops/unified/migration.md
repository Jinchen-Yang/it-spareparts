# 商城存量导入演练

[migrate_shop.py](migrate_shop.py) 只在 PostgreSQL 15 的本机停写副本之间执行。主站以原 `public` 副本为底，工具只写目标的 `shop`。原商城 `public`、目标主站、统一身份和返件表保持原样。该工具不创建人员绑定，不复制 OSS 文件，不启动任务，也不发布。

## 准备副本

1. 在隔离环境还原两份原库，切断外部平台和后台任务。两个副本都升级到各自最终迁移头。源商城与目标商城当前均为 `0042_xgj_multi_shop_listings`。迁移头改变后先复核新增表、种子和序列，再调整脚本。
2. 按[建库说明](database.md)在空目标执行 00。还原主站副本时将主站业务对象映射到 `itsp_owner`，保留 `public.pg_trgm`。确认主站已到 head，再用统一模式对空的 `shop` 完成商城迁移。目标仅可有商城版本行和 0019 预置的 `catalog_queue_state(id=1, claims=0)`。导入验收后再继续执行 10、可选的 20、90 及数据库权限检查。
3. 目标使用可切换为 `shop_owner` 的安装账号。源用有权读取全部业务表和序列的只读账号。两个连接须为 UTF8 的 PG15 本机库，库名不同，分别包含独立的 `test`、`dev`、`sandbox`、`drill` 或 `rehearsal` 标记，用下划线或短横线分隔。禁止生产地址、端口转发和仍有写入的副本。使用回环地址或本机 Unix socket，容器可在容器内连接。密码通过受保护的本机凭据文件提供，报告按内部资料保管。

**先导入并复验商城存量，再进行首次 `db-check`。** 导入期间保持停写，不要并行启动 `stack.sh up`。按[首次接管手册](cutover.md)一次核对主站和商城的历史维修投递队列，通过后才开放服务。即使商城仍为空，目标库一旦已有 `unified.cycle_cutover`，`preflight` 和 `apply` 都会拒绝补迁，`verify` 仍可只读复验。若顺序错误，请重新准备未接管的副本，保留原登记。

## 执行和证据

在仓库根目录用 Bash 运行，使用商城后端已安装的 psycopg 3。示例库名只用于演练。命令失败即停止，先确认副本、访问控制和错误原因。

```bash
set -eu
umask 077
export SHOP_SOURCE_DSN='postgresql://reader@127.0.0.1/shop_test_src'
export UNIFIED_TARGET_DSN='postgresql://postgres@127.0.0.1/unified_test_dst'
shop_import() {
  uv run --project shop/backend python ops/unified/migrate_shop.py "$@"
}
shop_import preflight > preflight.json
```

核对预检中的源和目标库、迁移头、表清单、逐表行数和摘要，以及预计重启的序列值。确认副本已经停写且目标可用于演练后使用本次预检的 `confirmation`。

```bash
token=$(python -c 'import json; print(json.load(open("preflight.json"))["confirmation"])')
shop_import apply --confirm "$token" > applied.json
shop_import verify > verified.json
```

三份报告的 `confirmation` 应相同。它绑定两个库的名称、OID 和端口、商城结构摘要、59 张业务表的数据证据及源序列状态。应用与复验报告还包含独立回读的 `verified_target`，可逐项核对结构摘要、表行数、内容摘要和序列下一值。预检与复验均只读。应用阶段重做预检，目标表加排他锁，有争用立即失败。脚本不接受合并或覆盖已有业务行。重复核验用 `verify`，不重放 `apply`。

- 源侧固定只读可重复读快照。商城版本表只比对版本，业务表按主键排序，流式传输 PostgreSQL 二进制 COPY，完整包含 NULL、JSONB、归档原件和旧队列。对每张目标表独立回读，校验行数和 SHA-256。摘要不暴露行内容。密码散列、会话、平台授权及原件仍属于受保护的副本数据，禁止在连接真实平台的环境启动演练副本。
- 单一目标事务内只替换无业务内容的初始队列行。暂时停用用户触发器，避免库存守卫阻止历史写入、缓存重算或重复投递。外键临时延迟以容纳循环引用，全部写完后立即验证并恢复原定义。唯一约束和 CHECK 持续生效。两端结构要求一致，拒绝未验证约束、失效索引和未启用触发器。
- 每条归属到商城列的递增序列，取源库下一值与现存最大 ID 加一的较大值。事务内执行 `ALTER SEQUENCE ... RESTART`，避免失败后留下序列改动。复验不会消费序列。源序列没有快照隔离，工具会在结束前再次检查水位。仍需人工保证源副本全程静止。
- 写入阶段发现差异即回滚。若连接在提交时中断，先运行只读复验判断结果，禁止盲目清表重试。复验应在启动任一服务前完成。交付前另核对原件存储、外部任务待处理状态和人工绑定，确认原商城凭据不会恢复独立入口。

## 最小合成样本

仅在新建、无业务数据的**演示源库**中，以准备样本的账号执行下列 SQL。不要在还原的业务副本执行。之后改用只读账号连接源库。样例包含晚于审计表导入的用户外键、库房触发器保护的原回执、非零队列状态及显式大于序列水位的 ID。

```sql
BEGIN;
SET LOCAL search_path TO public;
INSERT INTO users(id,username,password_hash,display_name,role,active,created_at)
VALUES ('00000000-0000-4000-8000-000000000001','sample','!','样本','user',false,now());
INSERT INTO audit_log(id,actor_id,action,entity,entity_id,detail,created_at)
SELECT gen_random_uuid(),id,'sample','user',id,'{"amount":null}',now()
FROM users WHERE username='sample';
SET LOCAL shop.inventree='on';
INSERT INTO warehouse_receipt(request_id,actor,payload_hash,created_at)
VALUES (gen_random_uuid(),'sample',repeat('0',64),now());
INSERT INTO nocodb_projection_dirty(id,kind,entity_id) VALUES (42,'pn',gen_random_uuid());
UPDATE catalog_queue_state SET claims=3 WHERE id=1;
COMMIT;
```

离线保护测试默认不连库。真实样本测试只在上述样本和空目标就绪后、首次导入前运行。它先强制核验失败，检查回滚后能以同一份预检成功导入，随后复验并确认重复导入被拒绝。测试会消耗这个空目标，和前面的手动导入流程二选一。

```bash
uv run --project shop/backend python -m unittest discover -s ops/unified/tests -p test_migrate_shop.py
RUN_SHOP_IMPORT_SAMPLE=1 uv run --project shop/backend python -m unittest discover -s ops/unified/tests -p test_migrate_shop.py
```
