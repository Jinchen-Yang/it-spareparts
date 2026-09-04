import { useEffect, useMemo, useState } from "react";
import { Alert, App, Button, Card, Empty, Input, Modal, Select, Space, Table, Tabs, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { CloudUploadOutlined, InfoCircleOutlined } from "@ant-design/icons";
import { Link, useNavigate } from "react-router-dom";
import { applyBatch, getBatch, listBatches, previewUpload } from "../api";
import { useQuery } from "../api/useStore";
import { DOC_TYPE_LABEL, type CandidateRow, type DocType, type ImportBatch, type ImportReport } from "../domain/types";
import { KV, PageHeader, ProvenanceTag, StageTag } from "../components/common";

const BATCH_STATUS: Record<ImportBatch["status"], { label: string; color: string }> = {
  pending: { label: "待应用", color: "processing" },
  applied: { label: "已应用", color: "success" },
  failed: { label: "失败", color: "error" },
  superseded: { label: "已被取代", color: "default" },
};

const DOC_TYPES = Object.keys(DOC_TYPE_LABEL) as DocType[];

function fmtTime(iso: string): string {
  return iso.slice(0, 16).replace("T", " ");
}
function fmtSize(kb: number): string {
  return kb >= 1024 ? `${(kb / 1024).toFixed(1)} MB` : `${kb} KB`;
}
function rowSelectable(r: CandidateRow): boolean {
  return r.provenanceKind !== null && r.dataStatus === "已生效";
}

// ---------- 预检报告 ----------
function Kpi({ n, l, warn }: { n: number; l: string; warn?: boolean }) {
  return (
    <div className="kpi">
      <div className="n" style={warn && n > 0 ? { color: "var(--c-danger)" } : undefined}>{n}</div>
      <div className="l">{l}</div>
    </div>
  );
}

function ReportPanel({ report }: { report: ImportReport }) {
  const splitTotal = report.splitRows.reduce((s, r) => s + r.qty, 0);
  const rowMismatch = report.rowCountDeclared !== undefined && report.rowCountDeclared !== report.rowsTotal;
  const splitColumns: ColumnsType<ImportReport["splitRows"][number]> = [
    { title: "入库单号", dataIndex: "headNo", render: (v: string) => <span className="mono">{v}</span> },
    { title: "序号", dataIndex: "lineSeq", width: 60 },
    { title: "PN", dataIndex: "pn", render: (v: string) => <span className="mono">{v}</span> },
    { title: "数量", dataIndex: "qty", width: 80, render: (q: number) => <Tag color="orange">拆 {q} 条</Tag> },
  ];
  const enumColumns: ColumnsType<ImportReport["unknownEnums"][number]> = [
    { title: "列", dataIndex: "column" },
    { title: "值", dataIndex: "value", render: (v: string) => <Tag color="red">{v}</Tag> },
    { title: "行数", dataIndex: "count", width: 80 },
  ];
  return (
    <div>
      {rowMismatch && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={`行数核对不一致：文件声明 ${report.rowCountDeclared} 行，实际解析 ${report.rowsTotal} 行`}
          description="疑似导出截断。建议改按入库日期分段导出并填写 export_scope 后重新上传。"
        />
      )}
      {!rowMismatch && report.rowCountDeclared !== undefined && (
        <Alert type="success" showIcon style={{ marginBottom: 12 }} message={`行数核对通过：声明 ${report.rowCountDeclared} 行 = 实际 ${report.rowsTotal} 行`} />
      )}
      <div className="kpi-row">
        <Kpi n={report.rowsTotal} l="总行数" />
        <Kpi n={report.headsTotal} l="单头数" />
        <Kpi n={report.candidates} l="候选行" />
        <Kpi n={report.noSn} l="无 SN" warn />
        <Kpi n={splitTotal} l={`将拆 N 条（${report.splitRows.length} 行）`} />
        <Kpi n={report.pnUnresolved.length} l="PN 未解析" warn />
        <Kpi n={report.unknownEnums.length} l="未知枚举" warn />
      </div>
      <div className="split">
        <Card size="small" title="拆分预览（qty>1 建 N 条弱身份档案）">
          <Table size="small" rowKey={(r) => `${r.headNo}-${r.lineSeq}`} columns={splitColumns} dataSource={report.splitRows} pagination={false} locale={{ emptyText: "无需拆分的行" }} />
        </Card>
        <Card size="small" title="未知枚举（不建档，不静默归类）">
          <Table size="small" rowKey={(r) => `${r.column}-${r.value}`} columns={enumColumns} dataSource={report.unknownEnums} pagination={false} locale={{ emptyText: "无未知枚举" }} />
        </Card>
        <Card size="small" title="PN 未解析（解析不到 it-spareparts 主数据）">
          {report.pnUnresolved.length ? (
            <Space wrap>
              {report.pnUnresolved.map((p) => (
                <Tag key={p} color="red" className="mono">{p}</Tag>
              ))}
            </Space>
          ) : (
            <span className="muted">全部解析成功</span>
          )}
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>未解析的行仍可建档，但档案缺「型号信息」补全项，需人工在档案里手动匹配。</div>
        </Card>
        <Card size="small" title="差异清单（与上一批同范围比较）">
          <KV
            items={[
              ["新增", <Tag color="green">{report.diff.added}</Tag>],
              ["消失（missing_since）", <Tag color={report.diff.missing ? "orange" : "default"}>{report.diff.missing}</Tag>],
              ["原值变化", <Tag color={report.diff.changed ? "gold" : "default"}>{report.diff.changed}</Tag>],
            ]}
          />
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>消失与变化只进差异清单与审计，不删档案、不自动改状态。</div>
        </Card>
      </div>
      <Card size="small" title={`脱敏列（${report.maskedColumns.length} 列不入库，只记列名）`} style={{ marginTop: 16 }}>
        <Space wrap size={4}>
          {report.maskedColumns.map((c) => (
            <Tag key={c}>{c}</Tag>
          ))}
        </Space>
      </Card>
    </div>
  );
}

// ---------- 候选行勾选 ----------
function CandidatePanel({ batch, selectedKeys, onChange, onApply, applying }: { batch: ImportBatch; selectedKeys: string[]; onChange: (keys: string[]) => void; onApply: () => void; applying: boolean }) {
  const applied = batch.status === "applied";
  const rows = batch.candidateRows;
  const selectedRows = rows.filter((r) => selectedKeys.includes(r.key));
  const dossierCount = selectedRows.reduce((s, r) => s + r.qty, 0);
  const columns: ColumnsType<CandidateRow> = [
    { title: "入库单号", dataIndex: "headNo", width: 160, render: (v: string) => <span className="mono">{v}</span> },
    { title: "序号", dataIndex: "lineSeq", width: 56 },
    { title: "入库日期", dataIndex: "inboundDate", width: 100 },
    { title: "入库类别", dataIndex: "inboundCategory", width: 110 },
    { title: "数据状态", dataIndex: "dataStatus", width: 80, render: (v: string) => (v === "已生效" ? v : <Tag color="default">{v}</Tag>) },
    { title: "测试结果", dataIndex: "testResult", width: 80 },
    { title: "故障现象", dataIndex: "faultDesc", ellipsis: true, render: (v: string) => v || <span className="muted">—</span> },
    {
      title: "PN",
      dataIndex: "pn",
      width: 170,
      render: (v: string, r) => (
        <Space size={4}>
          <span className="mono">{v}</span>
          {!r.pnResolved && <Tag color="red" style={{ marginRight: 0 }}>未解析</Tag>}
        </Space>
      ),
    },
    { title: "自贴码", dataIndex: "selfCode", width: 140, render: (v: string) => (v ? <span className="mono">{v}</span> : <span className="muted">—</span>) },
    { title: "SN", dataIndex: "sn", width: 150, render: (v: string) => (v ? <span className="mono">{v}</span> : <span className="muted">无 SN</span>) },
    { title: "数量", dataIndex: "qty", width: 90, render: (q: number) => (q > 1 ? <Tag color="orange">拆 {q} 条</Tag> : q) },
    {
      title: "来源类型",
      dataIndex: "provenanceKind",
      width: 170,
      render: (k: CandidateRow["provenanceKind"]) => (k ? <ProvenanceTag kind={k} /> : <Tag color="red">未知枚举</Tag>),
    },
    { title: "候选理由", dataIndex: "candidateReason", ellipsis: true, render: (v: string) => <span className="muted">{v}</span> },
  ];
  return (
    <div>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="默认勾选口述四类来源：坏件 / 有问题的货 / 换货 / 退货；采购入库坏品默认不勾（应退供应商）。"
        description="灰色不可勾的行：来源类型是未知枚举，或数据状态不是「已生效」。应用后勾选行即建档并进入变卖，档案状态为「待补全」；qty>1 的行按数量拆成 N 条弱身份档案（U 码），实物到手后补录 SN 升级身份。"
      />
      <Table<CandidateRow>
        size="small"
        rowKey="key"
        columns={columns}
        dataSource={rows}
        scroll={{ x: 1500 }}
        pagination={{ pageSize: 20, showSizeChanger: false, showTotal: (t) => `共 ${t} 行` }}
        rowSelection={{
          selectedRowKeys: selectedKeys,
          onChange: (keys) => onChange(keys.map(String)),
          getCheckboxProps: (r) => ({ disabled: applied || !rowSelectable(r) }),
        }}
      />
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 12, flexWrap: "wrap", gap: 8 }}>
        <span className="muted">
          已勾选 {selectedRows.length} / {rows.filter(rowSelectable).length} 可选行
        </span>
        {applied ? (
          <Space>
            <Button type="primary" disabled>已应用，建档 {batch.createdDossierIds.length} 条</Button>
            <Link to="/dossiers">查看档案</Link>
          </Space>
        ) : (
          <Button type="primary" loading={applying} disabled={!selectedRows.length} onClick={onApply}>
            应用并建档（{selectedRows.length} 行 → 将生成 {dossierCount} 条档案）
          </Button>
        )}
      </div>
    </div>
  );
}

// ---------- 页面 ----------
export default function ImportCenterPage() {
  const { message, modal } = App.useApp();
  const navigate = useNavigate();
  const [docType, setDocType] = useState<DocType>("rkd_inbound");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [fileName, setFileName] = useState("入库单-列表导出-20260903.xlsx");
  const [previewing, setPreviewing] = useState(false);
  const [selectedBatchId, setSelectedBatchId] = useState<string | null>(null);
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);
  const [applying, setApplying] = useState(false);

  const batches = useQuery(() => listBatches(), []);
  const batch = useQuery<ImportBatch | undefined>(() => (selectedBatchId ? getBatch(selectedBatchId) : Promise.resolve(undefined)), [selectedBatchId]);

  // 批次切换 / 状态变化后，把默认勾选（selected=true）同步进选择框
  const loadedBatchId = batch.data?.batchId;
  const loadedStatus = batch.data?.status;
  useEffect(() => {
    const b = batch.data;
    if (!b) {
      setSelectedKeys([]);
      return;
    }
    setSelectedKeys(b.candidateRows.filter((r) => r.selected && (b.status === "applied" || rowSelectable(r))).map((r) => r.key));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadedBatchId, loadedStatus]);

  const batchColumns = useMemo<ColumnsType<ImportBatch>>(
    () => [
      { title: "批次号", dataIndex: "batchId", width: 100, render: (v: string) => <span className="mono">{v}</span> },
      { title: "来源类型", dataIndex: "docType", width: 170, render: (v: DocType) => DOC_TYPE_LABEL[v] },
      { title: "文件名", dataIndex: "fileName", ellipsis: true },
      { title: "大小", dataIndex: "sizeKb", width: 90, render: (v: number) => fmtSize(v) },
      { title: "上传人", dataIndex: "uploadedBy", width: 80 },
      { title: "时间", dataIndex: "createdAt", width: 140, render: (v: string) => fmtTime(v) },
      { title: "状态", dataIndex: "status", width: 90, render: (s: ImportBatch["status"]) => <Tag color={BATCH_STATUS[s].color}>{BATCH_STATUS[s].label}</Tag> },
      { title: "候选数", width: 80, render: (_, b) => b.report.candidates },
      {
        title: "建档数",
        width: 130,
        render: (_, b) =>
          b.status === "applied" ? (
            <Space size={4}>
              <span>{b.createdDossierIds.length}</span>
              <Link to="/dossiers" onClick={(e) => e.stopPropagation()}>查看档案</Link>
            </Space>
          ) : (
            <span className="muted">—</span>
          ),
      },
    ],
    [],
  );

  async function doPreview() {
    const name = fileName.trim();
    if (!name) {
      message.warning("请输入文件名");
      return;
    }
    setPreviewing(true);
    try {
      const b = await previewUpload({ fileName: name, docType, sizeKb: 48000 });
      setUploadOpen(false);
      setSelectedBatchId(b.batchId);
      message.success(`预检完成：${b.report.candidates} 行候选，批次 ${b.batchId}`);
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setPreviewing(false);
    }
  }

  function doApply() {
    const b = batch.data;
    if (!b) return;
    const rows = b.candidateRows.filter((r) => selectedKeys.includes(r.key));
    const total = rows.reduce((s, r) => s + r.qty, 0);
    modal.confirm({
      title: "应用批次并建档？",
      content: `将对 ${rows.length} 行建档，生成 ${total} 条档案并直接进入变卖（状态：待补全）。整批事务，任一行失败零写入。`,
      okText: "应用并建档",
      cancelText: "取消",
      onOk: async () => {
        setApplying(true);
        try {
          const res = await applyBatch(b.batchId, selectedKeys);
          message.success(`已建档 ${res.created.length} 条`);
          modal.confirm({
            title: `建档完成：${res.created.length} 条档案已进入「待补全」`,
            content: "接下来由拍照建档员上传图片、仓库上传检测报告，补全后自动进入「可领」。",
            okText: "查看档案列表",
            cancelText: "留在导入中心",
            onOk: () => navigate("/dossiers"),
          });
        } catch (e) {
          message.error((e as Error).message);
        } finally {
          setApplying(false);
        }
      },
    });
  }

  const current = batch.data;

  return (
    <div className="page">
      <PageHeader
        title="导入中心"
        sub={
          <span>
            数据管理员：上传氚云列表导出 / 人工整理表 → 预检报告 → 勾选候选 → 应用即建档、即进入变卖
            <StageTag stage="M0" />
          </span>
        }
      />

      <div className="split" style={{ marginBottom: 16 }}>
        <div className="dropzone">
          <CloudUploadOutlined style={{ fontSize: 32, color: "var(--c-accent)" }} />
          <div style={{ margin: "8px 0 14px", fontSize: 14 }}>把 Excel 拖到这里，或选择文件（原型：输入文件名模拟）</div>
          <Space wrap>
            <Select<DocType> value={docType} onChange={setDocType} style={{ width: 220 }} options={DOC_TYPES.map((k) => ({ value: k, label: DOC_TYPE_LABEL[k] }))} />
            <Button type="primary" icon={<CloudUploadOutlined />} onClick={() => setUploadOpen(true)}>
              选择文件并预检
            </Button>
          </Space>
        </div>
        <Card size="small" title={<span><InfoCircleOutlined style={{ marginRight: 6 }} />导入做什么、不做什么</span>}>
          <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13, lineHeight: 1.8 }}>
            <li>导入只做「来源快照 + 候选识别」，预检零写入；<b>勾选并应用</b>才建档，应用即进入变卖（档案状态「待补全」）。</li>
            <li>同一文件（SHA256 相同）重传直接返回旧批次结果，不产生新批次；同范围新批次应用后旧批次标「已被取代」。</li>
            <li>退货返库单只接受 120 列宽表；<b>49 列窄表无稳定 ID，直接拒绝</b>，永不建档。</li>
            <li>人员 / 客户 / 供应商 / 账户 / 快递 / 附件列一律脱敏不入库，只记列名；项目名称按数据权限脱敏，不进准备包。</li>
            <li>qty&gt;1 的行建档时拆成 N 条弱身份档案（U 码），实物到手后补录 SN 升级身份，不是再拆分。</li>
          </ul>
        </Card>
      </div>

      <Card size="small" title="批次列表" style={{ marginBottom: 16 }} extra={<span className="muted" style={{ fontSize: 12 }}>点击行查看预检报告与候选行</span>}>
        {batches.error && <Alert type="error" showIcon message={batches.error} style={{ marginBottom: 8 }} />}
        <Table<ImportBatch>
          size="small"
          rowKey="batchId"
          loading={batches.loading && !batches.data}
          columns={batchColumns}
          dataSource={batches.data ?? []}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          onRow={(b) => ({ onClick: () => setSelectedBatchId(b.batchId), style: { cursor: "pointer" } })}
          rowClassName={(b) => (b.batchId === selectedBatchId ? "ant-table-row-selected" : "")}
        />
      </Card>

      {!selectedBatchId ? (
        <Card size="small">
          <Empty description="在上方批次列表点一行，或上传新文件进行预检" image={Empty.PRESENTED_IMAGE_SIMPLE} />
        </Card>
      ) : batch.error ? (
        <Alert type="error" showIcon message={batch.error} />
      ) : (
        <Card
          size="small"
          loading={batch.loading && !current}
          title={
            current ? (
              <Space size={8} wrap>
                <span className="mono">{current.batchId}</span>
                <span>{current.fileName}</span>
                <Tag color={BATCH_STATUS[current.status].color}>{BATCH_STATUS[current.status].label}</Tag>
                <span className="muted" style={{ fontSize: 12 }}>
                  {DOC_TYPE_LABEL[current.docType]} · {fmtSize(current.sizeKb)} · {current.uploadedBy} · {fmtTime(current.createdAt)}
                  {current.appliedAt ? ` · 应用于 ${fmtTime(current.appliedAt)}` : ""}
                </span>
              </Space>
            ) : (
              "批次详情"
            )
          }
          extra={
            current ? (
              <Space size={8}>
                <span className="muted mono" style={{ fontSize: 11 }}>sha256 {current.fileHash.slice(0, 12)}…</span>
                {current.status === "applied" && (
                  <Typography.Text>
                    已建档 {current.createdDossierIds.length} 条 · <Link to="/dossiers">查看档案</Link>
                  </Typography.Text>
                )}
              </Space>
            ) : undefined
          }
        >
          {current && (
            <Tabs
              defaultActiveKey="report"
              items={[
                { key: "report", label: "预检报告", children: <ReportPanel report={current.report} /> },
                {
                  key: "rows",
                  label: `候选行勾选（${current.candidateRows.length}）`,
                  children: <CandidatePanel batch={current} selectedKeys={selectedKeys} onChange={setSelectedKeys} onApply={doApply} applying={applying} />,
                },
              ]}
            />
          )}
        </Card>
      )}

      <Modal
        title="选择文件并预检"
        open={uploadOpen}
        onCancel={() => setUploadOpen(false)}
        onOk={doPreview}
        okText="上传并预检"
        cancelText="取消"
        confirmLoading={previewing}
      >
        <div style={{ marginBottom: 8 }} className="muted">
          原型没有真实文件选择器：输入文件名即模拟上传一个 48000 KB 的 Excel，来源类型为「{DOC_TYPE_LABEL[docType]}」。
        </div>
        <Input value={fileName} onChange={(e) => setFileName(e.target.value)} onPressEnter={doPreview} placeholder="例如 入库单-列表导出-20260903.xlsx" />
      </Modal>
    </div>
  );
}
