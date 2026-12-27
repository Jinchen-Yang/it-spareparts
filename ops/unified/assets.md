# 原件与商城图片的离线核对

[备份演练](backup.md)比较恢复前后的数据库和原件卷。本步骤进一步核对业务引用能否找到原件。空目录即使备份和恢复前后一致，也可能缺少已登记的附件。

只在**已获授权、停写且隔离的开发副本**使用。不得连接生产库、真实 OSS、外部平台、远程 Docker 或网络挂载。只使用可信的本地文件，禁止其他进程同时写入。导出的清单含私有相对路径与摘要，按备份标准保管，禁止提交或发送。

## 演练

按备份流程停止所有写入方，包括上传、后台进程、协作桥接和原件清理。数据库容器保持运行。使用同一项目、同一停写时点的 `raw.tar`，或直接指定包含工作簿和各业务子目录的原件目录。有经授权的本地商城图片副本时，预设 `SHOP_OSS_COPY` 为目录或 tar，按对象键布局，例如直接包含 `img/…`。禁止填写网址、桶名或凭据。未提供图片副本时，商城图片引用列为未核实。

```bash
set -eu
umask 077
export TEST_UNIFIED_ISOLATED=1
: "${DRILL_BACKUP:?请指向同一停写批次的隔离备份目录}"
project=${COMPOSE_PROJECT_NAME:-itsp-unified-dev}
cid=$(docker compose --env-file ops/unified/.env -f ops/unified/compose.yml -p "$project" ps -q db)
test -n "$cid"
work=$(mktemp -d)
docker exec -i -e TEST_UNIFIED_ISOLATED=1 "$cid" psql -XqAt -U installer -d itsp_unified \
  -v ON_ERROR_STOP=1 < ops/unified/assets.sql > "$work/references.jsonl"
set -- --raw "$DRILL_BACKUP/raw.tar" --inventory "$work/references.jsonl"
if [ -n "${SHOP_OSS_COPY:-}" ]; then set -- "$@" --oss "$SHOP_OSS_COPY"; fi
rc=0
python3 -B ops/unified/assets.py "$@" > "$work/assets.json" || rc=$?
cat "$work/assets.json"
test "$rc" = 0
```

[导出 SQL](assets.sql) 通过本机 PostgreSQL 15 容器套接字对开发项目专库或带演练标记的副本进行只读快照查询。清单末行包含格式号和引用数，避免把中断或空输出误判为完整。离线脚本仅需 Python 3.11 以上标准库，无数据库驱动和网络调用。它流式读取 tar，不解包，拒绝链接、越界路径、特殊文件和重复文件项。

## 覆盖范围

- `raw` 和 `oss` 分别列出递归文件数、总字节与索引摘要。摘要由排序后的相对路径、大小、文件 SHA-256 计算，涵盖未知子目录。使用同一清单核对恢复前后的两份副本，这两项必须相同。
- `archive` 核对归档和导入清单引用的 `{hash}.xlsx`，含已拒绝导入的原件。批量导入的组合摘要不当作文件名。路径不等于统一挂载路径时列为 `review`，防止已复制的文件仍从旧位置下载。
- `business` 核对本地验收附件、回款凭证等业务文件。另核对回款凭证的 `.yml` 文件。`plan` 核对回款计划原件。`agent` 按 12 位标识配对 `agent_files` 内的元数据与内容。若二者已同时遗失，需与原始卷索引或旧备份比对。主站外部对象单独待核，不混入子公司图片。
- `image`、`inbox` 和 `thumb` 核对未删除商品原图、已接收图片与可用缩略图。处理中图片、未完成的接收和有效未消费上传记作 `pending`，须对账，不触发补传、入库或重放。

## 报告

`counts` 和 `by_kind` 按引用计数，允许多个记录对应同一文件。`verified` 已对上摘要和记录中可用的大小。`present` 只确认配套文件或缩略图存在，原记录缺少独立内容摘要。`issues_sample` 最多列出 50 个异常引用的类别、结果与相对键 SHA-256，供在私有清单中定位。

| 退出码 | 结果 | 处理 |
| --- | --- | --- |
| 0 | 引用核对通过 | 仍需验证业务下载、权限与历史完整性 |
| 1 | `missing` 缺件或 `mismatch` 内容、大小或配对不符 | 补齐后复验 |
| 2 | 环境标记缺失、输入无效或导出中断 | 保持隔离，核对输入后重新导出 |
| 3 | 有 `unverified` 待核，未发现确定的缺件 | 核实对象副本、在途任务、路径或缺失摘要 |

离线测试可执行 `python3 -B ops/unified/tests/test_assets.py`。
