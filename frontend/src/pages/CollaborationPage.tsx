import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Drawer, Empty, Input, Modal, Select, Space, Table, Tag, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { ApiError, confirmCollaborationChanges, getCollaborationHistory, getCollaborationRows, listCollaborationWorkbooks, previewCollaborationChanges, type CellScalar, type CollaborationChange, type CollaborationColumn, type CollaborationHistory, type CollaborationPreview, type CollaborationRow, type CollaborationRows, type CollaborationWorkbook, type PageResult } from "../api";

const show = (value: unknown): string => value === null || value === undefined ? "（空）" : typeof value === "object" ? JSON.stringify(value) : String(value);
const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const cellKey = (id: string, column: number) => `${id}:${column}`;
const statusText = { inventory: "已入库", pending: "待入库", reverted: "已撤销", skipped: "已跳过", non_inventory: "仅台账" };
const batchText: Record<string, string> = { applied: "已入库", previewed: "待确认入库", reverted: "已撤销", rejected: "校验未通过", received: "已接收", linked: "已关联" };
const when = (value: string | null) => value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "—";
type Draft = CollaborationChange & { sheet: string; row: number; label: string; before: unknown };

export default function CollaborationPage() {
  const [params] = useSearchParams();
  // A history navigation to another archive must dispose its drafts and in-flight preview together.
  return <CollaborationEditor key={params.get("archive") || "workbook-list"} />;
}
function CollaborationEditor() {
  const [params, setParams] = useSearchParams();
  const archiveId = params.get("archive");
  const [workbooks, setWorkbooks] = useState<PageResult<CollaborationWorkbook> | null>(null);
  const [rows, setRows] = useState<CollaborationRows | null>(null);
  const [listPage, setListPage] = useState(1), [page, setPage] = useState(1);
  const [sheet, setSheet] = useState<string>();
  const [attempt, setAttempt] = useState(0), [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null), [notice, setNotice] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Map<string, Draft>>(new Map());
  const draftRef = useRef(drafts); draftRef.current = drafts;
  const [baseRevision, setBaseRevision] = useState<number | null>(null);
  const revisionRef = useRef(baseRevision); revisionRef.current = baseRevision;
  const [reason, setReason] = useState("");
  const [editing, setEditing] = useState<{ row: CollaborationRow; column?: number } | null>(null);
  const [preview, setPreview] = useState<CollaborationPreview | null>(null);
  const [busy, setBusy] = useState(false), [conflict, setConflict] = useState(false), [uncertain, setUncertain] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false), [historyPage, setHistoryPage] = useState(1);
  const [history, setHistory] = useState<PageResult<CollaborationHistory> | null>(null), [historyError, setHistoryError] = useState<string | null>(null);
  const mutation = useRef<AbortController>();
  useEffect(() => () => mutation.current?.abort(), []);
  useEffect(() => {
    if (!drafts.size && !uncertain) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn); return () => window.removeEventListener("beforeunload", warn);
  }, [drafts.size, uncertain]);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(null);
    if (archiveId) setRows(null);
    const task = archiveId ? getCollaborationRows(archiveId, page, sheet, controller.signal) : listCollaborationWorkbooks(listPage, controller.signal);
    task.then((data) => {
      if (controller.signal.aborted) return;
      if ("workbook" in data) {
        setRows(data);
        if (draftRef.current.size && revisionRef.current !== data.workbook.revision) setConflict(true);
        if (!draftRef.current.size) setBaseRevision(data.workbook.revision);
      } else setWorkbooks(data);
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "协作表读取失败，请重试。"); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [archiveId, listPage, page, sheet, attempt]);
  useEffect(() => {
    if (!archiveId || !historyOpen) return;
    const controller = new AbortController(); setHistory(null); setHistoryError(null);
    getCollaborationHistory(archiveId, historyPage, controller.signal).then((data) => { if (!controller.signal.aborted) setHistory(data); })
      .catch((failure: unknown) => { if (!controller.signal.aborted) setHistoryError(failure instanceof Error ? failure.message : "记录读取失败。"); });
    return () => controller.abort();
  }, [archiveId, historyOpen, historyPage, attempt]);
  function discard() { setDrafts(new Map()); setReason(""); setPreview(null); setConflict(false); setUncertain(false); setError(null); setEditing(null); setBaseRevision(null); setAttempt((value) => value + 1); }
  function selectWorkbook(id?: string) { setRows(null); setSheet(undefined); setPage(1); setNotice(null); setBaseRevision(null); setParams(id ? { archive: id } : {}); }
  function stage(row: CollaborationRow, values: CollaborationChange[]) {
    const next = new Map(drafts);
    for (const change of values) {
      const cell = row.cells.find((item) => item.column === change.column);
      const key = cellKey(row.id, change.column);
      if (same(change.value, cell?.value)) next.delete(key);
      else next.set(key, { ...change, sheet: row.sheet_name, row: row.row_number, label: rows?.columns.find((item) => item.column === change.column)?.label || `第 ${change.column} 列`, before: cell?.value });
    }
    if (next.size > 500) { setError("每次最多暂存 500 个单元格，请先提交当前修改。"); return; }
    setDrafts(next); setPreview(null); setError(null); setNotice(null); setEditing(null);
  }
  async function createPreview() {
    if (!archiveId || baseRevision === null || !drafts.size || !reason.trim() || busy || conflict) return;
    const controller = new AbortController(); mutation.current = controller; setBusy(true); setError(null); setNotice(null);
    try {
      const data = await previewCollaborationChanges(archiveId, { expected_revision: baseRevision, reason: reason.trim(), changes: [...drafts.values()].map(({ row_id, column, value }) => ({ row_id, column, value })) }, controller.signal);
      if (!controller.signal.aborted) { setPreview(data); setUncertain(false); }
    } catch (failure) {
      if (!controller.signal.aborted) { setError(failure instanceof Error ? failure.message : "预览失败。"); if (failure instanceof ApiError && failure.status === 409) setConflict(true); }
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  async function confirm() {
    if (!preview || preview.archive_id !== archiveId || busy || conflict) return;
    const controller = new AbortController(); mutation.current = controller; setBusy(true); setError(null);
    try {
      const data = await confirmCollaborationChanges(preview.preview_id, controller.signal);
      if (controller.signal.aborted) return;
      if (data.status !== "applied") throw new Error("尚未确认提交结果，请重试同一次确认。");
      setNotice(`已提交 ${data.changes.length} 个单元格修改，当前版本 ${data.applied_revision}。原始工作簿保持不变。`);
      setDrafts(new Map()); setPreview(null); setReason(""); setUncertain(false); setBaseRevision(data.applied_revision); setAttempt((value) => value + 1);
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError(failure instanceof Error ? failure.message : "确认结果尚未核实，请重试同一次确认。");
        if (failure instanceof ApiError && [409, 422].includes(failure.status)) { setConflict(true); setUncertain(false); }
        else setUncertain(true);
      }
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  const locked = busy || !!preview || conflict;
  const currentSheet = sheet || rows?.workbook.sheets[0]?.name;
  return <section className="collaboration-page" aria-labelledby="collaboration-heading">
    <div className="page-header"><div><h1 id="collaboration-heading">Excel 协作表</h1><p className="sub">查看台账与明细原列，批量修正后预览库存影响。原始工作簿独立留存。</p></div><Link to="/import-archives">查看原始档案</Link></div>
    {error && <Alert type="error" showIcon className="form-alert" message={error} />}
    {notice && <Alert type="success" showIcon className="form-alert" message={notice} />}
    {conflict && <Alert type="warning" showIcon className="form-alert" message="当前预览或数据版本已失效，请重新载入后核对修改。" action={<Button disabled={busy} onClick={discard}>清空草稿并重新载入</Button>} />}
    {!archiveId ? <Card><Table<CollaborationWorkbook> rowKey="id" loading={loading} dataSource={workbooks?.items || []} scroll={{ x: 700 }} pagination={{ current: listPage, pageSize: 50, total: workbooks?.total || 0, showSizeChanger: false, onChange: setListPage }} columns={[
      { title: "原始工作簿", dataIndex: "file_name" }, { title: "状态", render: (_, row) => batchText[row.batch_status || row.status] || "已留档" }, { title: "版本", dataIndex: "revision", width: 75 }, { title: "留档时间（北京）", dataIndex: "created_at", render: when }, { title: "操作", render: (_, row) => <Button onClick={() => selectWorkbook(row.id)}>打开协作表</Button> },
    ]} /></Card> : <>
      <div className="collaboration-toolbar"><Button disabled={!!drafts.size || busy || uncertain} onClick={() => selectWorkbook()}>返回工作簿</Button><Select aria-label="协作工作表" value={currentSheet} disabled={locked || loading} onChange={(value) => { setSheet(value); setPage(1); setEditing(null); }} options={rows?.workbook.sheets.map((item) => ({ value: item.name, label: item.name })) || []} /><Button disabled={locked || !!drafts.size} onClick={() => setAttempt((value) => value + 1)}>刷新数据</Button><Button disabled={busy} onClick={() => { setHistoryPage(1); setHistoryOpen(true); }}>修改记录</Button></div>
      {rows && <Card className="collaboration-grid" title={rows.workbook.file_name} extra={<span>版本 {rows.workbook.revision}</span>}>
        <Typography.Paragraph type="secondary">点击单元格或“编辑行”修改。图片和链接来自当前匹配商品，只读展示。</Typography.Paragraph>
        <Table<CollaborationRow> rowKey="id" size="small" loading={loading} dataSource={rows.items} scroll={{ x: 240 + rows.columns.length * 175 }} pagination={{ current: page, pageSize: 50, total: rows.total, showSizeChanger: false, onChange: setPage, disabled: locked }} columns={[
          { title: "原行号", width: 100, fixed: "left", render: (_, row) => <div><strong>{row.row_number}</strong><div><Tag>{statusText[row.inventory_status]}</Tag></div><Button size="small" disabled={locked} onClick={() => setEditing({ row })} aria-label={`编辑第 ${row.row_number} 行`}>编辑行</Button></div> },
          ...rows.columns.map((column) => ({ title: <span>{column.label || "无表头"}<small className="collaboration-column-letter">{column.letter}</small></span>, key: column.column, width: 175, render: (_: unknown, row: CollaborationRow) => {
            const cell = row.cells.find((item) => item.column === column.column), draft = drafts.get(cellKey(row.id, column.column));
            return <button className={`collaboration-cell${draft ? " is-draft" : ""}`} type="button" disabled={locked} title={cell?.overridden ? `原始值：${show(cell.original_value)}` : undefined} aria-label={`编辑第 ${row.row_number} 行 ${column.label || "无表头"} ${column.letter}`} onClick={() => setEditing({ row, column: column.column })}>{show(draft ? draft.value : cell?.value)}{draft && <small>待提交</small>}{!draft && cell?.overridden && <small>已修正</small>}</button>;
          } })),
          { title: "商品图片（只读）", key: "image", width: 160, render: (_, row) => row.matched_pn ? <div className="collaboration-product">{row.matched_pn.thumbnail_url ? <img src={row.matched_pn.thumbnail_url} alt={`${row.matched_pn.pn_display} 缩略图`} loading="lazy" referrerPolicy="no-referrer" /> : <span className="muted">暂无缩略图</span>}<Link to={`/pn/${row.matched_pn.id}`} className="pn-text">{row.matched_pn.pn_display}</Link>{row.matched_pn.image_url && <a href={row.matched_pn.image_url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">打开图片链接</a>}</div> : <span className="muted">未匹配商品</span> },
        ]} />
      </Card>}
      {loading && !rows && <Card loading />}
      <Card title={`待提交修改 · ${drafts.size} 个单元格`} className="collaboration-draft-card">
        {!drafts.size ? <Typography.Paragraph type="secondary">修改先暂存在本页；填写原因并预览后才会提交。</Typography.Paragraph> : <>
          <Typography.Paragraph type="secondary">可切换工作表和分页继续修改。离开页面前请提交或清空草稿。</Typography.Paragraph>
          <ul className="collaboration-drafts">{[...drafts.values()].map((draft) => <li key={cellKey(draft.row_id, draft.column)}><strong>{draft.sheet} · 第 {draft.row} 行 · {draft.label}</strong><span>{show(draft.before)} → {show(draft.value)}</span></li>)}</ul>
          <label htmlFor="collaboration-reason">修改原因</label><Input.TextArea id="collaboration-reason" value={reason} onChange={(event) => setReason(event.target.value)} disabled={locked} maxLength={1000} autoSize={{ minRows: 2, maxRows: 5 }} placeholder="例如：核对标签后修正实收 PN" />
          <Space wrap className="collaboration-draft-actions"><Button type="primary" disabled={!reason.trim() || locked || baseRevision === null} loading={busy && !preview} onClick={() => void createPreview()}>预览修改与库存影响</Button><Button disabled={busy || uncertain} onClick={discard}>清空草稿</Button></Space>
        </>}
      </Card>
    </>}
    <Drawer title={editing ? `编辑 ${editing.row.sheet_name} · 第 ${editing.row.row_number} 行` : "编辑行"} open={!!editing} onClose={() => setEditing(null)} width="min(560px, 100vw)" destroyOnClose>
      {editing && rows && <RowEditor key={`${editing.row.id}:${editing.column ?? "all"}`} row={editing.row} columns={rows.columns} focusColumn={editing.column} drafts={drafts} onSave={(changes) => stage(editing.row, changes)} />}
    </Drawer>
    <Modal title="确认协作表修改" open={!!preview} onCancel={() => { if (!busy && !uncertain) setPreview(null); }} closable={!busy && !uncertain} maskClosable={false} footer={preview ? <Space wrap><Button disabled={busy || uncertain} onClick={() => setPreview(null)}>返回编辑</Button><Button type="primary" disabled={conflict} loading={busy} onClick={() => void confirm()}>{uncertain ? "重试同一次确认" : "确认提交修改"}</Button></Space> : null} width={800}>
      {preview && <><PreviewDetails value={preview} />{uncertain && <Alert type="warning" showIcon message="确认结果尚未核实。请重试同一次确认，系统会按原预览去重处理。" />}{error && <Alert type="error" className="form-alert" message={error} />}{conflict && <Button onClick={discard}>清空草稿并重新载入</Button>}<Typography.Paragraph type="secondary">预览有效期至 {when(preview.expires_at)}（北京）。确认期间请留在本页。</Typography.Paragraph></>}
    </Modal>
    <Modal title="协作表修改记录" open={historyOpen} onCancel={() => setHistoryOpen(false)} footer={null} width={900}>
      {historyError && <Alert type="error" message={historyError} />}
      <Table<CollaborationHistory> rowKey="preview_id" loading={!history && !historyError} dataSource={history?.items || []} scroll={{ x: 650 }} pagination={{ current: historyPage, pageSize: 50, total: history?.total || 0, onChange: setHistoryPage, showSizeChanger: false }} columns={[
        { title: "状态", dataIndex: "status", render: (value: string) => value === "applied" ? "已提交" : "仅预览" }, { title: "原因", dataIndex: "reason" }, { title: "修改", render: (_, value) => `${value.changes.length} 格` }, { title: "操作人", dataIndex: "actor_id" }, { title: "提交时间（北京）", dataIndex: "applied_at", render: when },
      ]} expandable={{ expandedRowRender: (value) => <PreviewDetails value={value} /> }} />
    </Modal>
  </section>;
}

type InputValue = { kind: "text" | "number" | "boolean" | "empty"; text: string };
const inputValue = (value: unknown): InputValue => ({ kind: value === null || value === undefined ? "empty" : typeof value === "number" ? "number" : typeof value === "boolean" ? "boolean" : "text", text: value === null || value === undefined ? "" : show(value) });
function RowEditor({ row, columns, focusColumn, drafts, onSave }: { row: CollaborationRow; columns: CollaborationColumn[]; focusColumn?: number; drafts: Map<string, Draft>; onSave: (changes: CollaborationChange[]) => void }) {
  const [values, setValues] = useState<Record<number, InputValue>>(() => Object.fromEntries(columns.map((column) => { const draft = drafts.get(cellKey(row.id, column.column)); return [column.column, inputValue(draft ? draft.value : row.cells.find((cell) => cell.column === column.column)?.value)]; })));
  const [error, setError] = useState<string | null>(null);
  const touched = useRef(new Set<number>());
  function update(column: number, value: Partial<InputValue>) { touched.current.add(column); setValues((previous) => ({ ...previous, [column]: { ...previous[column], ...value } })); setError(null); }
  function save() {
    const changes: CollaborationChange[] = [];
    for (const column of columns) {
      if (!touched.current.has(column.column)) continue;
      const input = values[column.column]; let value: CellScalar = input.text;
      if (input.kind === "empty") value = null;
      if (input.kind === "number") {
        if (!input.text.trim() || !Number.isFinite(Number(input.text)) || Math.abs(Number(input.text)) > 1e100) { setError(`${column.label} 请输入有效数字，留空请选择“空值”。`); return; }
        value = Number(input.text);
        if (Number.isInteger(value) && !Number.isSafeInteger(value)) { setError(`${column.label} 超出安全整数范围，请将编号按文本填写。`); return; }
      }
      if (input.kind === "boolean") value = input.text === "true";
      changes.push({ row_id: row.id, column: column.column, value });
    }
    onSave(changes);
  }
  return <div className="collaboration-row-editor">
    <Alert type="info" message={row.message || statusText[row.inventory_status]} className="form-alert" />
    {columns.map((column) => { const cell = row.cells.find((item) => item.column === column.column), input = values[column.column], label = `${column.label || "无表头"}（${column.letter}）`; return <div className="collaboration-field" key={column.column}>
      <label htmlFor={`collaboration-cell-${column.column}`}>{label}</label><div className="collaboration-field-input">
        <Select aria-label={`${label} 值类型`} value={input.kind} onChange={(kind) => update(column.column, { kind, ...(kind === "boolean" ? { text: "true" } : {}) })} options={[{ value: "text", label: "文本" }, { value: "number", label: "数字" }, { value: "boolean", label: "是/否" }, { value: "empty", label: "空值" }]} />
        {input.kind === "boolean" ? <Select id={`collaboration-cell-${column.column}`} aria-label={label} value={input.text} onChange={(text) => update(column.column, { text })} options={[{ value: "true", label: "是" }, { value: "false", label: "否" }]} /> : <Input.TextArea id={`collaboration-cell-${column.column}`} aria-label={label} value={input.kind === "empty" ? "" : input.text} autoFocus={focusColumn === column.column} maxLength={20000} autoSize={{ minRows: 1, maxRows: 5 }} onChange={(event) => update(column.column, { text: event.target.value, ...(input.kind === "empty" ? { kind: "text" } : {}) })} />}
      </div><small>原始值：{show(cell?.original_value)}</small>{cell?.formula && <small>原公式：{cell.formula} · 仅保存覆盖值，不执行公式</small>}
    </div>; })}
    {error && <Alert className="form-alert" type="error" message={error} />}
    <Button type="primary" size="large" block onClick={save}>暂存本行修改</Button>
  </div>;
}
function PreviewDetails({ value }: { value: CollaborationPreview }) {
  return <div className="collaboration-preview"><Typography.Paragraph>修改原因：{value.reason}</Typography.Paragraph>
    {value.notices.map((notice, index) => <Alert key={index} className="form-alert" type="info" message={notice} />)}
    <Typography.Title level={5}>字段变化 · {value.changes.length} 个单元格</Typography.Title>
    <Table rowKey={(row) => cellKey(row.row_id, row.column)} size="small" pagination={false} scroll={{ x: 480, y: 280 }} dataSource={value.changes} columns={[{ title: "位置", render: (_, row) => `${row.sheet_name} · ${row.coordinate}` }, { title: "修改前", dataIndex: "before", render: show }, { title: "修改后", dataIndex: "after", render: show }]} />
    <Typography.Title level={5}>库存影响</Typography.Title>
    {value.stock_changes.length ? <Table rowKey={(row) => `${row.pn}:${row.grade}`} size="small" pagination={false} scroll={{ x: 480 }} dataSource={value.stock_changes} columns={[{ title: "PN", dataIndex: "pn" }, { title: "好坏件", dataIndex: "grade", render: (grade: string) => grade === "good" ? "好件" : "坏件" }, { title: "原数量", dataIndex: "quantity_before" }, { title: "变化", dataIndex: "delta", render: (delta: number) => delta > 0 ? `+${delta}` : delta }, { title: "确认后", dataIndex: "quantity_after" }]} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本次不改变库存" />}
  </div>;
}
