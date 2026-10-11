import { useEffect, useState } from "react";
import { Alert, Button, Card, Descriptions, Select, Table, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { getArchiveRawRows, getImportRawRows, listImportArchives, type ImportArchive, type PageResult, type RawImportCell, type RawImportRow, type RawImportRows } from "../api";
import { displayValue } from "../components/productValues";

const statusLabels: Record<string, string> = { received: "已接收", previewed: "已生成预览", rejected: "业务校验未通过", archived: "已归档", parsed: "已读取", accepted: "已接收", linked: "已关联批次" };

export default function ImportArchivesPage() {
  const [params, setParams] = useSearchParams();
  const archiveId = params.get("archive"), batchId = params.get("batch");
  const [archives, setArchives] = useState<PageResult<ImportArchive> | null>(null);
  const [rows, setRows] = useState<RawImportRows | null>(null);
  const [page, setPage] = useState(1);
  const [sheet, setSheet] = useState<string>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [attempt, setAttempt] = useState(0);
  const selected = archiveId || batchId;
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(undefined); setRows(null); setArchives(null);
    const task = batchId ? getImportRawRows(batchId, page, sheet, controller.signal) : archiveId ? getArchiveRawRows(archiveId, page, sheet, controller.signal) : listImportArchives(page, controller.signal);
    task.then((result) => { if (!controller.signal.aborted) { if ("archive" in result) setRows(result); else setArchives(result); } })
      .catch((reason: unknown) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "档案读取失败"); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [archiveId, batchId, page, sheet, attempt]);
  function selectArchive(id?: string) { setSheet(undefined); setPage(1); setParams(id ? { archive: id } : {}); }
  return <section aria-labelledby="archive-heading">
    <Link to="/imports" className="back-link">返回库存导入</Link>
    <div className="page-header"><div><h1 id="archive-heading">原始工作簿档案</h1><p className="sub">保留各工作表原始单元格、公式与格式，供管理员追溯导入。</p></div><Button onClick={() => setAttempt((value) => value + 1)}>刷新档案</Button></div>
    {error && <Alert className="form-alert" type="error" showIcon message={error} />}
    {selected && <Button className="form-alert" onClick={() => selectArchive()}>全部档案</Button>}
    {!selected && <Card><Table<ImportArchive> rowKey="id" dataSource={archives?.items || []} loading={loading} pagination={{ current: page, pageSize: 20, total: archives?.total || 0, onChange: setPage, showSizeChanger: false }} scroll={{ x: 700 }} columns={[
      { title: "文件", dataIndex: "file_name" }, { title: "状态", dataIndex: "status", render: (value: string) => statusLabels[value] || value }, { title: "校验报告", dataIndex: "error", render: (value) => value || "—" },
      { title: "时间（北京）", dataIndex: "created_at", render: (value) => new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) },
      { title: "查看", render: (_, row) => <Button onClick={() => selectArchive(row.id)}>原始单元格</Button> },
    ]} /></Card>}
    {rows && <Card title={rows.archive.file_name}>
      <Descriptions column={1} size="small" items={[
        { key: "sha", label: "文件 SHA256", children: <Typography.Text copyable>{rows.archive.file_sha256}</Typography.Text> },
        { key: "status", label: "档案状态", children: statusLabels[rows.archive.status] || rows.archive.status },
        ...(rows.archive.error ? [{ key: "error", label: "校验报告", children: rows.archive.error }] : []),
      ]} />
      <Select aria-label="原始工作表" className="archive-sheet-filter" allowClear placeholder="全部工作表" value={sheet} onChange={(value) => { setSheet(value); setPage(1); }} options={rows.archive.sheets.map((item) => { const name = typeof item === "string" ? item : item.name; return { value: name, label: name }; })} />
      <Table<RawImportRow> rowKey={(row) => `${row.sheet_name}:${row.row_number}`} loading={loading} dataSource={rows.items} pagination={{ current: page, pageSize: 20, total: rows.total, onChange: setPage, showSizeChanger: false }} columns={[
        { title: "工作表", dataIndex: "sheet_name", width: 160 }, { title: "原行号", dataIndex: "row_number", width: 90 }, { title: "有值单元格", render: (_, row) => `${row.cells.length} 个（展开查看）` },
      ]} expandable={{ expandedRowRender: (row) => <Table<RawImportCell> rowKey="coordinate" size="small" pagination={false} dataSource={row.cells} scroll={{ x: 1000 }} columns={[
        { title: "坐标", dataIndex: "coordinate" }, { title: "表头", dataIndex: "header", render: (value) => value || "无表头" },
        { title: "原始值", dataIndex: "value", render: displayValue }, { title: "类型", dataIndex: "data_type" }, { title: "数字格式", dataIndex: "number_format" },
        { title: "公式", dataIndex: "formula", render: (value) => value || "—" }, { title: "公式缓存值", dataIndex: "cached_value", render: displayValue },
      ]} /> }} />
    </Card>}
  </section>;
}
