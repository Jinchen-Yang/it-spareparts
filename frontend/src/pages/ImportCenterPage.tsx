import { useEffect, useMemo, useState } from "react";
import { Alert, App, Button, Card, Empty, Input, Modal, Segmented, Select, Space, Statistic, Table, Tabs, Tag, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { CloudUploadOutlined, InfoCircleOutlined } from "@ant-design/icons";
import { Link, useNavigate } from "react-router-dom";
import { applyBatch, getBatch, listBatches, previewUpload } from "../api";
import { useQuery } from "../api/useStore";
import {
  DOC_TYPE_BUILDS_DOSSIER,
  DOC_TYPE_LABEL,
  IRREPARABLE_KEYWORDS,
  type CandidateRow,
  type CandidateSignal,
  type DocType,
  type ImportBatch,
  type ImportReport,
} from "../domain/types";
import { KV, PageHeader, ProvenanceTag, RepairabilityTag, SignalChips, StageTag, fmtMoney } from "../components/common";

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
  return r.provenanceKind !== null && r.dataStatus === "已生效" && r.signals.length > 0 && r.qty === 1;
}
function fmtNum(n: number): string {
  return n.toLocaleString("zh-CN");
}
/** 高亮库位里命中的关键词 —— 候选池 2,929/3,096 件的唯一命中依据就是这几个字。 */
function HighlightLocation({ v }: { v: string }) {
  const hit = IRREPARABLE_KEYWORDS.find((k) => v.includes(k));
  if (!hit) return <span className="mono">{v || "—"}</span>;
  const i = v.indexOf(hit);
  return (
    <span className="mono">
      {v.slice(0, i)}
      <mark style={{ background: "transparent", color: "var(--c-danger)", fontWeight: 600 }}>{hit}</mark>
      {v.slice(i + hit.length)}
    </span>
  );
}

// ---------- 预检报告 ----------
function Kpi({ n, l, warn, tip }: { n: number; l: string; warn?: boolean; tip?: string }) {
  const body = (
    <div className="kpi">
      <div className="n" style={warn && n > 0 ? { color: "var(--c-danger)" } : undefined}>{fmtNum(n)}</div>
      <div className="l">{l}</div>
    </div>
  );
  return tip ? <Tooltip title={tip}>{body}</Tooltip> : body;
}

function ReportPanel({ report, docType }: { report: ImportReport; docType: DocType }) {
  const rowMismatch = report.rowCountDeclared !== undefined && report.rowCountDeclared !== report.rowsTotal;
  const enumColumns: ColumnsType<ImportReport["unknownEnums"][number]> = [
    { title: "列", dataIndex: "column" },
    { title: "值", dataIndex: "value", render: (v: string) => <Tag color="red">{v}</Tag> },
    { title: "行数", dataIndex: "count", width: 80 },
  ];
  const abnormalQtyColumns: ColumnsType<ImportReport["abnormalQtyRows"][number]> = [
    { title: "入库单号", dataIndex: "headNo", render: (v: string) => <span className="mono">{v}</span> },
    { title: "序号", dataIndex: "lineSeq", width: 60 },
    { title: "PN", dataIndex: "pn", render: (v: string) => <span className="mono">{v}</span> },
    { title: "数量", dataIndex: "qty", width: 80, render: (q: number) => <Tag color="red">{q}</Tag> },
  ];

  // ——— 销售订单价格库批次：完全不同的一张报告 ———
  if (docType === "sales_order_pricebook") {
    const pb = report.priceBook;
    return (
      <div>
        <Alert
          type="success"
          showIcon
          style={{ marginBottom: 12 }}
          message="价格库批次：只抽价格，不建档"
          description="公司自己的销售订单就是一座 2C 成交价库。导入时客户名列被归一为渠道标签（闲鱼 / 淘宝 / 企业客户）后丢弃姓名 —— 真实客户名恰好就是本公司销售的姓名，绝不入库。"
        />
        <div className="kpi-row">
          <Kpi n={report.rowsTotal} l="订单明细行" />
          <Kpi n={report.headsTotal} l="订单头" />
          <Kpi n={pb?.pnWithPrice ?? 0} l="有有效单价的 PN" />
          <Kpi n={pb?.exTaxRows ?? 0} l="有效单价行中的不含税行（税率 0%）" tip="口径：进入价格库的有效单价行 756（PN 非空 ∧ 单价>0）中的不含税行；全部 815 明细行口径为 761。闲鱼 / 淘宝渠道恒不含税，挂牌价即实收价" />
          <Kpi n={pb?.incTaxRows ?? 0} l="有效单价行中的含税行（13%）" tip="口径同上（756 行分母）；全部 815 明细行口径为 54。企业客户行，跨口径比较时需 ÷1.13 折未税" />
          <Kpi n={pb?.coverage.hit ?? 0} l="候选池命中" />
          <Kpi n={pb?.coverage.miss ?? 0} l="候选池未命中" warn />
        </div>
        <div className="split">
          <Card size="small" title="覆盖率">
            <Space size={32} wrap>
              <Statistic title="候选池 3,096 件的命中率" value={49.6} suffix="%" precision={1} />
              <Statistic title="无任何内部成交价可参考" value={pb?.coverage.miss ?? 0} suffix=" 件" />
            </Space>
            <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
              实测：PN 归一化（U+2011→连字符、大小写、剥固件版本尾串）三种强度下命中率都是 49.6%，**归一化不提升覆盖率** ——
              未命中是「这个型号还没在闲鱼卖过」的目录缺口，不是脏数据问题，只能靠人工定价或外部行情解决。
            </div>
          </Card>
          <Card size="small" title="脱敏列（不入库，只记列名）">
            <Space wrap size={4}>{report.maskedColumns.map((c) => <Tag key={c}>{c}</Tag>)}</Space>
          </Card>
        </div>
      </div>
    );
  }

  // ——— 入库单 / 返库单批次 ———
  const monthCols: ColumnsType<{ month: string; count: number }> = [
    { title: "入库月", dataIndex: "month", render: (v: string) => <span className="mono">{v}</span> },
    { title: "候选件数", dataIndex: "count", align: "right", render: (v: number) => fmtNum(v) },
    {
      title: "",
      width: 110,
      render: (_, r) => <Button size="small" disabled>按该月应用（{r.count}）</Button>,
    },
  ];
  const statusCols: ColumnsType<ImportReport["excludedByStatus"][number]> = [
    { title: "数据状态", dataIndex: "status", render: (v: string) => <Tag color="default">{v}</Tag> },
    { title: "单头数", dataIndex: "heads", align: "right", width: 90 },
  ];
  return (
    <div>
      {rowMismatch ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={`行数核对不一致：文件声明 ${fmtNum(report.rowCountDeclared!)} 行，实际解析 ${fmtNum(report.rowsTotal)} 行`}
          description="导出列由用户逐次勾选，先与氚云列表页核对单头数，再核对明细合计。"
        />
      ) : (
        <Alert
          type="success"
          showIcon
          style={{ marginBottom: 12 }}
          message={`行数核对通过：明细 ${fmtNum(report.rowsTotal)} 行 / 单头 ${fmtNum(report.headsTotal)} 张`}
          description="氚云列表页的计数是单头数（本批 2,938 张），导出的是明细行数（52,119 行），两个数不一样是正常的，验收时按两条分别核对。"
        />
      )}
      {report.needPhotoCount > 0 && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={`本文件不含任何图片、附件与检测报告：${fmtNum(report.needPhotoCount)} 件候选全部需要人工拍照与检测录入`}
          description="四张真实导出共 66,511 行明细里（52,119 + 13,520 + 815 + 57），图片/附件与测试报告列 100% 为空（非空值只有字符串「0」）。批量上传与自动匹配是唯一入口，不是备用方案。"
        />
      )}
      <div className="kpi-row">
        <Kpi n={report.rowsTotal} l="明细行" />
        <Kpi n={report.headsTotal} l="单头" />
        <Kpi n={report.candidates} l={`候选件（${fmtNum(report.candidateHeads)} 张单）`} />
        <Kpi n={report.noPriceRef} l="无参考价" warn tip="PN 在价格库里一笔成交都没有，真实占候选池 50.4%" />
        <Kpi n={report.noSn} l="无 SN" warn />
        <Kpi n={report.dupSnRows} l="SN 重复行" warn tip="同件多次进出；建档幂等键用 (入库单号, 明细 ObjectId)，不用 SN" />
        <Kpi n={report.suspectSnRows} l="疑似占位 SN" warn tip="12345 / 11111 / 长度 < 8，默认不勾选" />
        <Kpi n={report.abnormalQtyRows.length} l="数量≠1 异常行" warn tip="实测 52,119 行数量恒为 1，此项预期为 0" />
        <Kpi n={report.unknownEnums.length} l="未知枚举" warn />
      </div>
      <div className="split">
        <Card size="small" title="候选按入库月分布（存量可分批应用）">
          <Table
            size="small"
            rowKey="month"
            columns={monthCols}
            dataSource={report.candidatesByMonth ?? []}
            pagination={false}
            locale={{ emptyText: "无候选" }}
          />
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
            首次导入是一次性的存量迁移（3,096 件），之后是约 500 件 / 月的增量；两种场景的操作方式不同，存量建议按月分批应用。
          </div>
        </Card>
        <Card size="small" title="因数据状态被排除（只认「已生效」）">
          <Table size="small" rowKey="status" columns={statusCols} dataSource={report.excludedByStatus} pagination={false} locale={{ emptyText: "无排除" }} />
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
            坏件类单据在氚云被撤销重录是常态（坏件子集非「已生效」占 12.6%，全量只有 1.4%）。这里必须列出单号，否则仓库会问「我明明录了 8 张 H100 为什么系统里没有」。
          </div>
        </Card>
        <Card size="small" title="数量≠1 异常行（不自动拆分）">
          <Table size="small" rowKey={(r) => `${r.headNo}-${r.lineSeq}`} columns={abnormalQtyColumns} dataSource={report.abnormalQtyRows} pagination={false} locale={{ emptyText: "无异常行：全部一行一件（实测 52,117/52,119 数量为 1）" }} />
        </Card>
        <Card size="small" title="PN 需人工核对（脏值 / 未解析）">
          {report.pnUnresolved.length ? (
            <Space wrap>
              {report.pnUnresolved.map((x) => (
                <Tag key={x} color="red" className="mono">{x}</Tag>
              ))}
            </Space>
          ) : (
            <span className="muted">全部解析成功</span>
          )}
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
            这些行仍可建档，但档案缺「型号信息」补全项，且参考价不可信（中文品名当 PN、PN 串固件版本、U+2011 非断字连字符、大小写混排双 PN）。
          </div>
        </Card>
        <Card size="small" title="未知枚举（不建档，不静默归类）">
          <Table size="small" rowKey={(r) => `${r.column}-${r.value}`} columns={enumColumns} dataSource={report.unknownEnums} pagination={false} locale={{ emptyText: "无未知枚举：入库类别三类全已知" }} />
        </Card>
        <Card size="small" title="差异清单（与上一批同范围比较）">
          <KV
            items={[
              ["新增", <Tag color="green">{fmtNum(report.diff.added)}</Tag>],
              ["消失（missing_since）", <Tag color={report.diff.missing ? "orange" : "default"}>{report.diff.missing}</Tag>],
              ["原值变化", <Tag color={report.diff.changed ? "gold" : "default"}>{report.diff.changed}</Tag>],
            ]}
          />
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>比较键是明细 ObjectId（填充率 100% 且唯一）。消失与变化只进差异清单与审计，不删档案、不自动改状态。</div>
        </Card>
      </div>
      <div className="split" style={{ marginTop: 16 }}>
        <Card size="small" title={`脱敏列（${report.maskedColumns.length} 列不入库，只记列名）`}>
          <Space wrap size={4}>
            {report.maskedColumns.map((c) => (
              <Tag key={c}>{c}</Tag>
            ))}
          </Space>
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>人员 / 客户 / 电话 / 收货地址 / 快递 / 绩效 / 财务列一律脱敏。注意「供应商」不是供应商，是客户维保项目名，同样进黑名单。</div>
        </Card>
        <Card size="small" title={`空列（${report.blankColumns.length} 项，氚云导出就拿不到）`}>
          <Space direction="vertical" size={4} style={{ width: "100%" }}>
            {report.blankColumns.map((c) => (
              <Tag key={c} color="orange" style={{ whiteSpace: "normal", height: "auto", padding: "2px 8px" }}>{c}</Tag>
            ))}
          </Space>
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
            这些不是被系统丢掉的，是源头就没有 —— 与上面的「脱敏列」性质完全不同，不要混为一谈。
          </div>
        </Card>
      </div>
    </div>
  );
}

// ---------- 候选行勾选 ----------
function CandidatePanel({ batch, selectedKeys, onChange, onApply, applying }: { batch: ImportBatch; selectedKeys: string[]; onChange: (keys: string[]) => void; onApply: () => void; applying: boolean }) {
  const applied = batch.status === "applied";
  const [group, setGroup] = useState<"flat" | "byHead">("flat");
  const [signalFilter, setSignalFilter] = useState<CandidateSignal | "all">("all");
  const rows = useMemo(
    () => (signalFilter === "all" ? batch.candidateRows : batch.candidateRows.filter((r) => r.signals.includes(signalFilter))),
    [batch.candidateRows, signalFilter],
  );
  const selectedRows = rows.filter((r) => selectedKeys.includes(r.key));
  const selectableRows = batch.candidateRows.filter(rowSelectable);

  const columns: ColumnsType<CandidateRow> = [
    { title: "入库单号", dataIndex: "headNo", width: 160, fixed: "left", render: (v: string) => <span className="mono">{v}</span> },
    { title: "序号", dataIndex: "lineSeq", width: 56 },
    { title: "入库日期", dataIndex: "inboundDate", width: 100 },
    { title: "入库类别", dataIndex: "inboundCategory", width: 110, render: (_: string, r) => (r.provenanceKind ? <ProvenanceTag kind={r.provenanceKind} /> : <Tag color="red">未知枚举</Tag>) },
    { title: "数据状态", dataIndex: "dataStatus", width: 82, render: (v: string) => (v === "已生效" ? v : <Tag color="default">{v}</Tag>) },
    { title: "测试结果", dataIndex: "testResult", width: 80, render: (v: string) => (v === "成品" ? <span className="muted">{v}</span> : <Tag color="red">{v}</Tag>) },
    { title: "仓库", dataIndex: "warehouse", width: 110, render: (v: string) => v || <span className="muted">—</span> },
    { title: "库位", dataIndex: "locationRaw", width: 130, render: (v: string) => <HighlightLocation v={v} /> },
    { title: "信号", dataIndex: "signals", width: 150, render: (v: CandidateSignal[]) => <SignalChips signals={v} /> },
    { title: "可维修性", width: 90, render: (_, r) => <RepairabilityTag location={r.locationRaw} size="small" /> },
    {
      title: "PN",
      dataIndex: "pn",
      width: 210,
      render: (v: string, r) => (
        <Space size={4} wrap>
          <span className="mono">{v}</span>
          {!r.pnResolved && <Tag color="red" style={{ marginRight: 0 }}>脏值待核</Tag>}
        </Space>
      ),
    },
    { title: "品牌", dataIndex: "brandName", width: 130, render: (v: string | null) => v ?? <span className="muted">仅有 ObjectID</span> },
    {
      title: "SN / 自贴码",
      dataIndex: "sn",
      width: 170,
      render: (v: string, r) => (
        <Space size={4}>
          <span className="mono">{v || "无 SN"}</span>
          {r.snSuspect && (
            <Tooltip title="疑似占位 SN（长度 < 8 或纯重复数字），会把多个物理件并成一条档案">
              <Tag color="red" style={{ marginRight: 0 }}>可疑</Tag>
            </Tooltip>
          )}
        </Space>
      ),
    },
    {
      title: "参考价",
      dataIndex: "priceRefMedian",
      width: 100,
      align: "right",
      render: (v: number | null) => (v === null ? <span style={{ color: "var(--c-danger)" }}>未命中</span> : fmtMoney(v)),
    },
    { title: "候选理由", dataIndex: "candidateReason", width: 340, render: (v: string) => <span className="muted">{v}</span> },
  ];

  const table = (
    <Table<CandidateRow>
      size="small"
      rowKey="key"
      columns={columns}
      dataSource={rows}
      scroll={{ x: 2000 }}
      pagination={{ pageSize: 20, showSizeChanger: false, showTotal: (t) => `共 ${t} 行（服务端分页；3,096 行的真实批次靠按规则批量勾选，不靠逐行点）` }}
      rowSelection={{
        selectedRowKeys: selectedKeys,
        onChange: (keys) => onChange(keys.map(String)),
        getCheckboxProps: (r) => ({ disabled: applied || !rowSelectable(r) }),
      }}
    />
  );

  const heads = useMemo(() => {
    const m = new Map<string, CandidateRow[]>();
    rows.forEach((r) => m.set(r.headNo, [...(m.get(r.headNo) ?? []), r]));
    return [...m.entries()].sort((a, b) => (a[0] < b[0] ? 1 : -1));
  }, [rows]);

  return (
    <div>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="候选 = 数据状态「已生效」且三路信号任一命中：测试结果∈{坏品,废品} ∪ 仓库∈{坏品仓,废品仓} ∪ 库位含「不可维修 / 尸体 / 坏件 / 报废」"
        description={
          <>
            实测 2026-03~09 全量 52,119 行：A 测试结果命中 191、B 仓库命中 186（完全被 A 覆盖）、
            <b>C 库位命中 2,943 行（全集口径）—— 其中 2,930 行测试结果仍写「成品」</b>；落到候选池（已生效）后有 2,929/3,096 件只靠 C 命中，占 94.6%。所以「库位」这一列才是这张表最该看的一列。
            灰色不可勾的行：三路信号均未命中、数据状态不是「已生效」，或数量≠1。应用后勾选行即建档并进入变卖（状态「待补全」）；
            建档幂等键是 (入库单号, 明细 ObjectId)，不是 SN。
          </>
        }
      />
      <Space style={{ marginBottom: 12 }} wrap>
        <Segmented
          value={group}
          onChange={(v) => setGroup(v as "flat" | "byHead")}
          options={[{ label: "平铺", value: "flat" }, { label: "按入库单折叠", value: "byHead" }]}
        />
        <Segmented
          value={signalFilter}
          onChange={(v) => setSignalFilter(v as CandidateSignal | "all")}
          options={[
            { label: `全部 ${batch.candidateRows.length}`, value: "all" },
            { label: `库位 ${batch.candidateRows.filter((r) => r.signals.includes("location")).length}`, value: "location" },
            { label: `仓库 ${batch.candidateRows.filter((r) => r.signals.includes("warehouse")).length}`, value: "warehouse" },
            { label: `测试结果 ${batch.candidateRows.filter((r) => r.signals.includes("test")).length}`, value: "test" },
          ]}
        />
        <Button
          size="small"
          disabled={applied}
          onClick={() => onChange(selectableRows.filter((r) => (signalFilter === "all" ? true : r.signals.includes(signalFilter))).map((r) => r.key))}
        >
          按当前规则全选（跨页）
        </Button>
        <Button size="small" disabled={applied} onClick={() => onChange([])}>全不选</Button>
        <span className="muted" style={{ fontSize: 12 }}>真实批次 3,096 行分布在 364 张单上，最大一张单 202 行 —— 逐行勾是不可交付的。</span>
      </Space>

      {group === "flat" ? (
        table
      ) : (
        <Tabs
          size="small"
          tabPosition="left"
          style={{ minHeight: 320 }}
          items={heads.map(([headNo, rs]) => ({
            key: headNo,
            label: (
              <span className="mono" style={{ fontSize: 12 }}>
                {headNo} <Tag style={{ marginLeft: 4 }}>{rs.length}</Tag>
              </span>
            ),
            children: (
              <Table<CandidateRow>
                size="small"
                rowKey="key"
                columns={columns.filter((c) => c.title !== "入库单号")}
                dataSource={rs}
                scroll={{ x: 1800 }}
                pagination={false}
                rowSelection={{
                  selectedRowKeys: selectedKeys,
                  onChange: (keys) => onChange(keys.map(String)),
                  getCheckboxProps: (r) => ({ disabled: applied || !rowSelectable(r) }),
                }}
              />
            ),
          }))}
        />
      )}

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 12, flexWrap: "wrap", gap: 8 }}>
        <span className="muted">
          已勾选 {selectedRows.length} / {selectableRows.length} 可选行
        </span>
        {applied ? (
          <Space>
            <Button type="primary" disabled>已应用，建档 {batch.createdDossierIds.length} 条</Button>
            <Link to="/dossiers">查看档案</Link>
          </Space>
        ) : (
          <Button type="primary" loading={applying} disabled={!selectedRows.length} onClick={onApply}>
            应用并建档（{selectedRows.length} 行 → {selectedRows.length} 条档案，一行一件）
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
  const [fileName, setFileName] = useState("入库单-20260905.xlsx");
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
      {
        title: "候选数",
        width: 110,
        render: (_, b) =>
          DOC_TYPE_BUILDS_DOSSIER[b.docType] ? fmtNum(b.report.candidates) : <Tooltip title="价格库批次只抽价格，不建档"><span className="muted">不建档</span></Tooltip>,
      },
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
      const b = await previewUpload({ fileName: name, docType, sizeKb: docType === "sales_order_pricebook" ? 742 : 29696 });
      setUploadOpen(false);
      setSelectedBatchId(b.batchId);
      message.success(
        DOC_TYPE_BUILDS_DOSSIER[docType]
          ? `预检完成：${fmtNum(b.report.candidates)} 件候选，批次 ${b.batchId}`
          : `价格库导入完成：${b.report.priceBook?.pnWithPrice ?? 0} 个 PN，批次 ${b.batchId}`,
      );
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
    modal.confirm({
      title: "应用批次并建档？",
      content: `将对 ${rows.length} 行建档，一行一件生成 ${rows.length} 条档案并直接进入变卖（状态：待补全）。整批事务，任一行失败零写入；幂等键为 (入库单号, 明细 ObjectId)。`,
      okText: "应用并建档",
      cancelText: "取消",
      onOk: async () => {
        setApplying(true);
        try {
          const res = await applyBatch(b.batchId, selectedKeys);
          message.success(`已建档 ${res.created.length} 条${res.skipped.length ? `，跳过异常行 ${res.skipped.length} 条` : ""}`);
          modal.confirm({
            title: `建档完成：${res.created.length} 条档案已进入「待补全」`,
            content: "氚云导出不含任何图片与检测报告，这些件的主图与检测记录 100% 需要人工补：由拍照建档员上传图片、仓库上传检测报告，补全后自动进入「可领」。",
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
            数据管理员：上传氚云入库单 / 返库单 → 预检报告 → 勾选候选 → 应用即建档；销售订单单独导入，只建价格库不建档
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
            <li><b>列数不作模板判据</b>：真实导出列由用户逐次勾选（入库单 155 列 / 发货单 165 / 销售订单 171 / 返库单 121），只校验必需列是否齐全。</li>
            <li>子表列的字段码前缀是随机串，<b>按中文名前缀「备件明细. / 订单明细.」匹配</b>；返库单存在同名两列「备件明细.入库库位」，用 F 短码消歧。</li>
            <li>人员 / 客户 / 电话 / 收货地址 / 快递 / 绩效 / 财务列一律脱敏不入库，只记列名；「供应商」其实是客户维保项目名，同样进黑名单。</li>
            <li><b>一行一件，系统不拆分</b>：实测 52,117/52,119 行数量为 1，数量≠1 的行进异常清单等人工确认。</li>
            <li>销售订单单独走「价格库」通道：只抽 PN → 单价 / 含税标志 / 数量 / 日期，客户名归一为渠道标签后丢弃姓名。</li>
            <li>发货单单独走「主数据字典」通道：入库单明细只给品牌 / 大类 / 小类的 ObjectID、不给中文名，靠发货单学映射；同样不建档。</li>
            <li><b>人工整理表 M0 不交付</b>：真实链路里不存在人工整理表；若要用，必须自带人工维护的稳定「明细ID」列，缺列只能预检、不能应用。</li>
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
                { key: "report", label: "预检报告", children: <ReportPanel report={current.report} docType={current.docType} /> },
                ...(DOC_TYPE_BUILDS_DOSSIER[current.docType]
                  ? [
                      {
                        key: "rows",
                        label: `候选行勾选（${current.candidateRows.length}）`,
                        children: <CandidatePanel batch={current} selectedKeys={selectedKeys} onChange={setSelectedKeys} onApply={doApply} applying={applying} />,
                      },
                    ]
                  : []),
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
          原型没有真实文件选择器：输入文件名即模拟上传一个 Excel，来源类型为「{DOC_TYPE_LABEL[docType]}」
          {DOC_TYPE_BUILDS_DOSSIER[docType] ? "（会产生候选行）" : "（只建价格库，不建档）"}。
        </div>
        <Input value={fileName} onChange={(e) => setFileName(e.target.value)} onPressEnter={doPreview} placeholder="例如 入库单.xlsx / 销售订单.xlsx" />
      </Modal>
    </div>
  );
}
