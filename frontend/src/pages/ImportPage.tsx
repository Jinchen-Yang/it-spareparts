import { useLocalStock, useWarehouseRole } from "../auth/AuthContext";
import { Link } from "react-router-dom";
import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Collapse, Form, Input, Modal, Space, Steps, Table, Tag, Typography } from "antd";
import { confirmImport, exportInventory, getImport, getImportConfiguration, listImports, previewImport, revertImport, type ExportKind, type ImportBatch, type ImportConfiguration, type ImportSummary, type PageResult } from "../api";
import SkippedImportRows from "../components/SkippedImportRows";

const statuses = { previewed: "待确认", applied: "已入库", reverted: "已撤销" };
const date = (value: string) => new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
const message = (reason: unknown) => reason instanceof Error ? reason.message : "操作未完成，请重试";
const batchStatus = (batch: ImportBatch) => batch.status === "previewed" && batch.rows === 0 ? "无有效行" : statuses[batch.status];
const counts = (batch: ImportBatch) => `非空明细 ${batch.total_rows ?? batch.rows} 行 · 可入库 ${batch.rows} 件 · 跳过 ${batch.skipped_count ?? 0} 行`;

export default function ImportPage({ admin = false }: { admin?: boolean }) {
  const local = useLocalStock();
  const role = useWarehouseRole();
  const warehouse = local ? null : role;
  const [config, setConfig] = useState<ImportConfiguration | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);
  const [batches, setBatches] = useState<PageResult<ImportBatch> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState(1);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selected, setSelected] = useState<ImportBatch | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [reverting, setReverting] = useState(false);
  const [exporting, setExporting] = useState<ExportKind | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const upload = useRef<AbortController | null>(null);
  const exportRequest = useRef<AbortController | null>(null);
  const mutation = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;
  const operation = useRef(0);
  const [form] = Form.useForm<{ reason: string }>();

  useEffect(() => {
    const controller = new AbortController(); setConfigError(null);
    getImportConfiguration(controller.signal).then((value) => { if (!controller.signal.aborted) setConfig(value); }).catch((reason: unknown) => { if (!controller.signal.aborted) { setConfig(null); setConfigError(message(reason)); } });
    return () => controller.abort();
  }, [attempt]);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(null); setBatches(null);
    listImports(page, controller.signal).then((value) => { if (!controller.signal.aborted) setBatches(value); }).catch((reason: unknown) => { if (!controller.signal.aborted) setError(message(reason)); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [page, attempt]);
  useEffect(() => {
    if (!selectedId) return;
    const controller = new AbortController(); setSelected(null); setDetailError(null); setDetailLoading(true); setReverting(false);
    getImport(selectedId, controller.signal).then((value) => { if (!controller.signal.aborted) setSelected(value); }).catch((reason: unknown) => { if (!controller.signal.aborted) setDetailError(message(reason)); }).finally(() => { if (!controller.signal.aborted) setDetailLoading(false); });
    return () => controller.abort();
  }, [selectedId, attempt]);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; operation.current += 1; upload.current?.abort(); exportRequest.current?.abort(); mutation.current?.abort(); }; }, []);

  async function preview(file: File) {
    if (!config?.configured || busy || upload.current || mutation.current) return;
    setNotice(null);
    if (!/\.xlsx$/i.test(file.name)) { setNotice("仅支持 .xlsx 文件；.xls 文件请先另存为 .xlsx 后再上传。"); return; }
    if (!file.size || file.size > config.max_file_bytes) { setNotice(`文件不能为空，且不能超过 ${Math.floor(config.max_file_bytes / 1024 / 1024)} MiB。`); return; }
    const controller = new AbortController(); upload.current = controller; setBusy(true);
    try { const result = await previewImport(file, controller.signal); if (!controller.signal.aborted) { setPage(1); setAttempt((value) => value + 1); setSelectedId(result.id); } }
    catch (reason) { if (!controller.signal.aborted) setNotice(message(reason)); }
    finally { if (!controller.signal.aborted && mounted.current) setBusy(false); if (upload.current === controller) upload.current = null; }
  }
  async function apply(reason?: string) {
    if (!selected || busy || mutation.current || upload.current) return;
    if (reason === undefined && selected.rows === 0) return;
    const batchId = selected.id, current = ++operation.current;
    const controller = new AbortController(); mutation.current = controller;
    const active = () => mounted.current && !controller.signal.aborted && operation.current === current && selectedIdRef.current === batchId;
    setBusy(true); setDetailError(null);
    try { const result = reason === undefined ? await confirmImport(batchId, controller.signal) : await revertImport(batchId, reason.trim(), controller.signal); if (!active()) return; setSelected(result); setReverting(false); setAttempt((value) => value + 1); setNotice(result.status === "applied" ? "整批入库已完成。" : "整批入库已撤销。"); }
    catch (error) { if (active()) setDetailError(message(error)); }
    finally { if (active()) setBusy(false); if (mutation.current === controller) mutation.current = null; }
  }
  async function download(kind: ExportKind) {
    if (exporting || exportRequest.current) return;
    const controller = new AbortController(); exportRequest.current = controller;
    setExporting(kind); setNotice(null);
    try { const blob = await exportInventory(kind, controller.signal); if (controller.signal.aborted || !mounted.current || exportRequest.current !== controller) return; const url = URL.createObjectURL(blob); const anchor = document.createElement("a"); anchor.href = url; anchor.download = `${kind}.csv`; document.body.append(anchor); anchor.click(); anchor.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 60_000); }
    catch (reason) { if (!controller.signal.aborted && mounted.current) setNotice(message(reason)); }
    finally { if (!controller.signal.aborted && mounted.current) setExporting(null); if (exportRequest.current === controller) exportRequest.current = null; }
  }
  const importStep = selected?.status === "applied" ? 2 : selected?.status === "previewed" ? 1 : 0;
  const stepNames = ["选择文件", "核对预览", "确认入库"];
  return <section className="stack" aria-labelledby="inventory-heading">
    <div className="page-header"><div><h1 id="inventory-heading">{warehouse ? "导入记录与导出" : "库存导入与导出"}</h1>{!warehouse && <p className="sub">按实收 PN 汇总数量，下单 PN 保留作辅助查找，一行实物明细入库一件。</p>}</div><Space>{admin && <Link to="/import-archives">原始工作簿档案</Link>}<Button onClick={() => setAttempt((value) => value + 1)} disabled={busy}>刷新</Button></Space></div>
    {notice && <Alert message={notice} type="info" showIcon closable onClose={() => setNotice(null)} />}
    {local && <Alert type="info" showIcon message="这里只能导入未由库房接管的 PN。混合批次会整批停止，请把已接管的 PN 放到库房批量入库。" action={admin && <Link to="/warehouse">库房管理</Link>} />}
    {warehouse ? <Alert type="info" showIcon message="已启用独立库房，原入库批次仅供核对。导出数量为商城最近一次同步的在手数。" action={admin && <Link to="/warehouse">库房管理</Link>} /> : <Card title="Excel 导入"><div className="stack">
      <div role="group" aria-label={`库存导入流程：${stepNames[importStep]}${selected?.status === "applied" ? "（已完成）" : ""}`}><Steps size="small" current={importStep} status={selected?.status === "applied" ? "finish" : "process"} items={stepNames.map((title) => ({ title }))} /></div>
      {configError && <Alert message={configError} type="error" showIcon action={<Button onClick={() => setAttempt((value) => value + 1)}>重试</Button>} />}
      {config && <Alert message={config.configured ? "已支持项目回收台账（.xlsx），可先上传预览。" : "等待 Excel 样例"} description={config.message} type={config.configured ? "success" : "info"} showIcon />}
      <input ref={input} type="file" accept=".xlsx" aria-label="选择库存 Excel 文件" style={{ display: "none" }} onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ""; if (file) void preview(file); }} />
      <Button type="primary" disabled={!config?.configured || busy} loading={busy && !selectedId} onClick={() => input.current?.click()}>选择 Excel 并预览</Button>
      <Collapse items={[{ key: "rules", label: "导入规则与注意事项", children: <div className="stack"><Typography.Paragraph>读取「备件明细」工作表，每条实物明细计 1 件，按 PN 归集（实收 PN 优先，空缺时暂用下单 PN），并按「好/坏」列拆分。SN 空白不影响计数；「台账」工作表的汇总数量不参与计数。</Typography.Paragraph>
      <Typography.Paragraph>缺少 PN 或好坏件的行自动跳过，正常行继续生成预览；可查看跳过行号和原因。文件格式或其余明细内容不合法时，会指出问题并停止本次预览；可读取工作簿的原始资料和错误仍保留在管理员档案中。</Typography.Paragraph>
      <Typography.Paragraph>预览列出每个 PN 的好件、坏件增加数量，确认后才入库。相同文件不能重复导入；已入库的批次可填写原因整批撤销。</Typography.Paragraph></div> }]} />
    </div></Card>}
    <Card title="数据导出"><div className="stack"><Space wrap>{([["stock", "库存数量"], ["products", "商品资料"], ["pending-pn", "待填与待修改 PN"]] as [ExportKind, string][]).map(([kind, label]) => <Button key={kind} disabled={exporting !== null} loading={exporting === kind} onClick={() => void download(kind)}>导出{label}</Button>)}</Space><Typography.Paragraph type="secondary">商品资料包含临时有效的主图链接；过期后请重新导出。</Typography.Paragraph></div></Card>
    <Card title="导入批次（北京时间）"><div className="stack">
      {error && <Alert message={error} type="error" showIcon action={<Button onClick={() => setAttempt((value) => value + 1)}>重试</Button>} />}
      <Table<ImportBatch> rowKey="id" loading={loading} dataSource={batches?.items || []} scroll={{ x: 700 }} pagination={{ current: page, pageSize: 20, total: batches?.total || 0, onChange: setPage, showSizeChanger: false }} locale={{ emptyText: "暂无导入批次" }} columns={[
        { title: "文件", dataIndex: "file_name" }, { title: "明细数量", render: (_, batch) => counts(batch) },
        { title: "状态", dataIndex: "status", render: (status: ImportBatch["status"], batch) => <Tag color={status === "applied" ? "green" : status === "reverted" ? "default" : "orange"}>{batchStatus(batch)}</Tag> },
        { title: "创建时间", dataIndex: "created_at", render: date }, { title: "操作", render: (_, batch) => <Button disabled={busy} onClick={() => setSelectedId(batch.id)}>查看批次</Button> },
      ]} />
    </div></Card>
    <Modal title="导入批次" open={selectedId !== null} width={1000} loading={detailLoading} footer={null} closable={!busy} maskClosable={!busy} keyboard={!busy} onCancel={() => { if (busy) return; setSelectedId(null); setSelected(null); setReverting(false); }} destroyOnHidden>
      {detailError && <Alert className="form-alert" message={detailError} type="error" showIcon action={!selected && <Button onClick={() => setAttempt((value) => value + 1)}>重试</Button>} />}
      {selected && <><Typography.Paragraph><strong>{selected.file_name}</strong> · {batchStatus(selected)}</Typography.Paragraph>
        <Typography.Paragraph>{counts(selected)}</Typography.Paragraph>{admin && <Typography.Paragraph><Link to={`/import-archives?batch=${encodeURIComponent(selected.id)}`}>查看本批原始工作簿</Link></Typography.Paragraph>}{selected.receipt_backfilled_at && <Alert className="form-alert" type="info" message="本批已按实收 PN 修正归属，原始汇总保留在下方。" />}
        {!warehouse && selected.rows === 0 && <Alert className="form-alert" type="warning" showIcon message="没有可入库明细" description="本批明细全部跳过，未增加库存。请按下面的行号补齐 PN 和好坏件后重新上传。" />}
        {!warehouse && (selected.skipped_count ?? 0) > 0 && selected.rows > 0 && <Alert className="form-alert" type="warning" showIcon message={selected.status === "previewed" ? "缺少 PN 或好坏件的行已跳过，其余明细可正常入库。" : "本批已跳过缺少 PN 或好坏件的行。"} description="补录时只上传此前跳过且已补齐的明细，避免将原正常行重复入账。" />}
        {selected.rows > 0 && <ImportSummaryTable rows={selected.summary} />}
        {selected.original_summary && <details className="form-alert"><summary>查看修正前的原始汇总</summary><ImportSummaryTable rows={selected.original_summary} /></details>}
        {(selected.skipped_count ?? 0) > 0 && <SkippedImportRows key={selected.id} batchId={selected.id} total={selected.skipped_count} />}
        {!warehouse && selected.status === "previewed" && <>{selected.rows > 0 && <Typography.Paragraph>请核对以上归集结果。确认后仅本批有效明细入库，各 PN 的库存增加对应数量。</Typography.Paragraph>}<Button type="primary" disabled={selected.rows === 0} loading={busy} onClick={() => void apply()}>确认整批入库</Button></>}
        {!warehouse && selected.status === "applied" && !reverting && <Button danger disabled={busy} onClick={() => { form.resetFields(); setReverting(true); }}>撤销整批入库</Button>}
        {!warehouse && selected.status === "applied" && reverting && <Form form={form} layout="vertical" onFinish={(values) => void apply(values.reason)} disabled={busy}><Alert className="form-alert" type="warning" message="撤销会扣回本批全部数量。任一商品库存不足时，整批均不会变动。" showIcon /><Form.Item name="reason" label="撤销原因" rules={[{ required: true, whitespace: true, message: "请填写撤销原因" }]}><Input.TextArea rows={3} maxLength={1000} /></Form.Item><Space><Button onClick={() => setReverting(false)}>取消</Button><Button danger type="primary" htmlType="submit" loading={busy}>确认整批撤销</Button></Space></Form>}
        {selected.status === "reverted" && <Alert type="info" showIcon message="本批已撤销。同内容文件仍保留防重记录，不能再次导入。" />}
      </>}
    </Modal>
  </section>;
}

function ImportSummaryTable({ rows }: { rows: ImportSummary[] }) {
  return <Table<ImportSummary> rowKey={(row) => `${row.pn}:${row.grade}`} size="small" dataSource={rows} pagination={{ pageSize: 20, hideOnSinglePage: true }} scroll={{ x: 760 }} columns={[
    { title: "实收 / 归档 PN", dataIndex: "pn" },
    { title: "商品描述", dataIndex: "description", render: (value) => value || "待补充" },
    { title: "下单 PN", dataIndex: "ordered_pns", render: (value: string[] | undefined) => value?.join("、") || "—" },
    { title: "好坏件", dataIndex: "grade", render: (grade: string) => grade === "good" ? "好件" : "坏件" },
    { title: "本批数量", dataIndex: "quantity", render: (value: number) => `+${value}` },
    { title: "需核对", render: (_, row) => <>{!!row.missing_received_count && <div>实收 PN 未填写：{row.missing_received_count} 件</div>}{row.conflicts?.map((value) => <div key={value}>{value}</div>)}</> },
  ]} />;
}
