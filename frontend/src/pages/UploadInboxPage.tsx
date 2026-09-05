import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Alert, App, Button, Card, Divider, Empty, Input, InputNumber, Modal, Select, Space, Table, Tabs, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { DeleteOutlined, FileAddOutlined, InboxOutlined, PlusOutlined, ScanOutlined, SaveOutlined } from "@ant-design/icons";
import { listDossiers, listInbox, removeAttachment, resolveInbox, saveInspection, upgradeIdentity, uploadAttachment, uploadZip } from "../api";
import { useQuery } from "../api/useStore";
import {
  CONDITION_GRADES,
  completenessOf,
  FILE_KIND_LABEL,
  type ConditionGrade,
  type Defect,
  type Dossier,
  type DossierStatus,
  type FileKind,
  type InboxItem,
} from "../domain/types";
import { CompletenessTags, IdentityText, PageHeader, StageTag, StatusBadge, Thumb, RepairabilityTag } from "../components/common";

const ACTIVE: DossierStatus[] = ["enrich", "ready", "claimed"];

const DEFECT_CODES: { value: string; label: string }[] = [
  { value: "FUNC", label: "FUNC · 功能缺陷" },
  { value: "COSM", label: "COSM · 外观瑕疵" },
  { value: "OTHER", label: "其他" },
];

const MATCH_METHOD_LABEL: Record<NonNullable<InboxItem["matchMethod"]>, string> = {
  filename: "文件名",
  dirname: "子目录名",
  manual: "手工指派",
};

const INBOX_STATUS_LABEL: Record<InboxItem["status"], string> = {
  pending: "待匹配",
  matched: "已匹配",
  rejected: "已拒绝",
  duplicate: "重复",
};

function dossierLabel(d: Dossier): string {
  return `${d.dossierNo} · ${d.identityKey} · ${d.pnStd || d.pnRaw || "无 PN"}`;
}

function toOptions(list: Dossier[] | undefined): { value: string; label: string }[] {
  return (list ?? []).map((d) => ({ value: d.dossierId, label: dossierLabel(d) }));
}

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

// ---------- Tab a：按件上传（质检报告） ----------

function PdfUploadModal({
  open,
  kind,
  defaultName,
  onCancel,
  onOk,
}: {
  open: boolean;
  kind: FileKind;
  defaultName: string;
  onCancel: () => void;
  onOk: (name: string) => Promise<void>;
}) {
  const [name, setName] = useState(defaultName);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (open) setName(defaultName);
  }, [open, defaultName]);
  return (
    <Modal
      open={open}
      title={`上传${FILE_KIND_LABEL[kind]}（原型：仅填文件名）`}
      onCancel={onCancel}
      okText="上传"
      confirmLoading={busy}
      onOk={async () => {
        setBusy(true);
        try {
          await onOk(name.trim());
        } finally {
          setBusy(false);
        }
      }}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        <span className="muted">真实系统里这里是文件选择框；原型期只记录文件名，同 sha256 的文件会复用 file_id。</span>
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="文件名" />
      </Space>
    </Modal>
  );
}

function InspectionForm({ d }: { d: Dossier }) {
  const { message, modal } = App.useApp();
  const [conclusion, setConclusion] = useState("");
  const [grade, setGrade] = useState<ConditionGrade | undefined>(undefined);
  const [defects, setDefects] = useState<Defect[]>([]);
  const [saving, setSaving] = useState(false);
  const [pdf, setPdf] = useState<{ kind: FileKind } | null>(null);

  const recordedAt = d.inspection?.recordedAt;
  useEffect(() => {
    setConclusion(d.inspection?.conclusion ?? "");
    setGrade(d.inspection?.conditionGrade);
    setDefects(d.inspection?.defects.map((x) => ({ ...x })) ?? []);
    // 换档案或检测记录被更新时重新预填
  }, [d.dossierId, recordedAt]);

  const reportIds = d.attachments.filter((a) => a.kind === "report_pdf" || a.kind === "description_pdf").map((a) => a.fileId);

  const doSave = async () => {
    if (!conclusion.trim()) {
      message.warning("请填写一句话结论");
      return;
    }
    if (!grade) {
      message.warning("请选择成色");
      return;
    }
    setSaving(true);
    try {
      await saveInspection(d.dossierId, {
        conclusion: conclusion.trim(),
        conditionGrade: grade,
        defects: defects.filter((x) => x.code || x.desc.trim()),
        reportFileIds: reportIds,
      });
      message.success(`${d.dossierNo} 检测记录已保存（报告已传）`);
    } catch (e) {
      message.error(errMsg(e));
    } finally {
      setSaving(false);
    }
  };

  const onSave = () => {
    const changed = !!d.inspection && (d.inspection.conclusion !== conclusion.trim() || d.inspection.conditionGrade !== grade);
    if (changed && d.status !== "enrich") {
      modal.confirm({
        title: "修改检测结论？",
        content: "修改结论会让已就绪的准备包过期并退回待补全（已有领单会保留，标记待重审）。",
        okText: "仍然保存",
        cancelText: "取消",
        onOk: doSave,
      });
    } else void doSave();
  };

  return (
    <Card size="small" title="检测记录" extra={d.inspection ? <span className="muted" style={{ fontSize: 12 }}>已有记录 · {d.inspection.recordedBy} · {d.inspection.recordedAt.slice(0, 16).replace("T", " ")}</span> : <Tag>尚无检测记录</Tag>}>
      <Space direction="vertical" style={{ width: "100%" }} size={10}>
        <div>
          <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>一句话结论</div>
          <Input value={conclusion} onChange={(e) => setConclusion(e.target.value)} placeholder="例：上电自检通过，端口 3 指示灯不亮" maxLength={200} />
        </div>
        <div>
          <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>成色</div>
          <Select<ConditionGrade> value={grade} onChange={setGrade} style={{ width: 200 }} placeholder="选择成色" options={CONDITION_GRADES.map((g) => ({ value: g, label: g }))} />
        </div>
        <div>
          <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>缺陷</div>
          <Space direction="vertical" style={{ width: "100%" }} size={6}>
            {defects.map((x, i) => (
              <Space key={i} style={{ width: "100%" }} align="start">
                <Select
                  value={x.code || undefined}
                  placeholder="类型"
                  style={{ width: 160 }}
                  options={DEFECT_CODES}
                  onChange={(v) => setDefects((arr) => arr.map((y, j) => (j === i ? { ...y, code: v } : y)))}
                />
                <Input
                  value={x.desc}
                  placeholder="缺陷描述"
                  style={{ width: 320 }}
                  onChange={(e) => setDefects((arr) => arr.map((y, j) => (j === i ? { ...y, desc: e.target.value } : y)))}
                />
                <Button type="text" danger icon={<DeleteOutlined />} onClick={() => setDefects((arr) => arr.filter((_, j) => j !== i))} />
              </Space>
            ))}
            <Button size="small" icon={<PlusOutlined />} onClick={() => setDefects((arr) => [...arr, { code: "", desc: "" }])}>
              添加缺陷
            </Button>
          </Space>
        </div>
        <Divider style={{ margin: "4px 0" }} />
        <Space wrap>
          <Button icon={<FileAddOutlined />} onClick={() => setPdf({ kind: "report_pdf" })}>上传检测报告 PDF</Button>
          <Button icon={<FileAddOutlined />} onClick={() => setPdf({ kind: "description_pdf" })}>上传描述 PDF</Button>
          <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={onSave}>
            报告已传 / 保存检测记录
          </Button>
        </Space>
        <span className="muted" style={{ fontSize: 12 }}>
          已关联报告文件 {reportIds.length} 份。保存后「检测」补全项打勾；型号 / 主图 / 文案齐了档案自动变可领。
        </span>
      </Space>
      <PdfUploadModal
        open={!!pdf}
        kind={pdf?.kind ?? "report_pdf"}
        defaultName={`${d.identityKey}__${pdf?.kind === "description_pdf" ? "desc" : "report"}.pdf`}
        onCancel={() => setPdf(null)}
        onOk={async (name) => {
          if (!pdf) return;
          if (!name) {
            message.warning("文件名不能为空");
            return;
          }
          try {
            await uploadAttachment(d.dossierId, pdf.kind, name);
            message.success(`已上传 ${name}`);
            setPdf(null);
          } catch (e) {
            message.error(errMsg(e));
          }
        }}
      />
    </Card>
  );
}

function PerItemTab({ dossiers, loading }: { dossiers: Dossier[]; loading: boolean }) {
  const { message, modal } = App.useApp();
  const [selectedId, setSelectedId] = useState<string | undefined>(undefined);
  const [scan, setScan] = useState("");
  const options = useMemo(() => toOptions(dossiers), [dossiers]);
  const d = dossiers.find((x) => x.dossierId === selectedId);

  const onScan = () => {
    const key = scan.trim().toUpperCase();
    if (!key) return;
    const hit = dossiers.find((x) => [x.identityKey, x.snRaw, x.selfCode, x.internalNo, x.dossierNo].some((k) => (k ?? "").toUpperCase() === key));
    if (hit) {
      setSelectedId(hit.dossierId);
      message.success(`已定位 ${hit.dossierNo}`);
      setScan("");
    } else message.warning(`未找到身份键为 ${key} 的活动档案（注意 O/0、I/1 混淆）`);
  };

  const onRemove = (fileId: string, fileName: string, kind: FileKind) => {
    modal.confirm({
      title: `移除附件 ${fileName}？`,
      content: kind === "photo_main" ? "移除主图会让「主图」补全项失效，档案退回待补全。" : "只移除关联，文件本身保留。",
      okText: "移除",
      okButtonProps: { danger: true },
      onOk: async () => {
        if (!d) return;
        try {
          await removeAttachment(d.dossierId, fileId);
          message.success("已移除");
        } catch (e) {
          message.error(errMsg(e));
        }
      },
    });
  };

  return (
    <div className="split">
      <Card size="small" title="选择档案">
        <Space direction="vertical" style={{ width: "100%" }} size={10}>
          <div>
            <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>扫码（SN / 自贴码 / U 码，回车定位）</div>
            <Input prefix={<ScanOutlined />} value={scan} onChange={(e) => setScan(e.target.value)} onPressEnter={onScan} placeholder="扫码枪或手输后回车" allowClear />
          </div>
          <div>
            <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>或从活动档案中选择（档案号 · 身份键 · PN）</div>
            <Select
              showSearch
              allowClear
              loading={loading}
              style={{ width: "100%" }}
              placeholder="搜索档案号 / SN / PN"
              value={selectedId}
              onChange={(v) => setSelectedId(v)}
              options={options}
              optionFilterProp="label"
            />
          </div>
          <span className="muted" style={{ fontSize: 12 }}>
            仓库 / 质检（老周）的动作：扫码打开档案 → 上传检测报告 PDF / 描述 PDF → 选成色、填一句话结论与缺陷 → 点「报告已传」。不决定卖不卖、不决定挂价。
          </span>
        </Space>
      </Card>
      <div>
        {!d ? (
          <Card size="small">
            <Empty description="扫码或选择一个档案" />
          </Card>
        ) : (
          <Space direction="vertical" style={{ width: "100%" }} size={12}>
            <Card
              size="small"
              title={
                <Space>
                  <Link to={`/dossiers/${d.dossierId}`}>{d.dossierNo}</Link>
                  <StatusBadge status={d.status} />
                </Space>
              }
            >
              <Space direction="vertical" size={8} style={{ width: "100%" }}>
                <IdentityText d={d} />
                <div>
                  <span className="muted">PN </span>
                  <span className="mono">{d.pnStd || d.pnRaw || "—"}</span>
                  {d.part && <span className="muted"> · {d.part.brand} {d.part.description}</span>}
                </div>
                <CompletenessTags d={d} />
              </Space>
            </Card>
            <Card size="small" title={`已有附件（${d.attachments.length}）`} extra={<span className="muted" style={{ fontSize: 12 }}>点击缩略图移除</span>}>
              {d.attachments.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无附件" />
              ) : (
                <div className="thumb-grid">
                  {d.attachments.map((a) => (
                    <Thumb key={a.fileId} a={a} onClick={() => onRemove(a.fileId, a.fileName, a.kind)} />
                  ))}
                </div>
              )}
            </Card>
            <InspectionForm d={d} />
          </Space>
        )}
      </div>
    </div>
  );
}

// ---------- Tab b：zip 批量上传 ----------

function ZipTab({ inbox, dossiers, loading }: { inbox: InboxItem[]; dossiers: Dossier[]; loading: boolean }) {
  const { message } = App.useApp();
  const [open, setOpen] = useState(false);
  const [zipName, setZipName] = useState("0903拍照.zip");
  const [count, setCount] = useState<number>(24);
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<{ zipName: string; matched: number; pending: number; duplicate: number } | null>(null);

  const byId = useMemo(() => new Map(dossiers.map((d) => [d.dossierId, d])), [dossiers]);
  const history = useMemo(() => inbox.filter((it) => it.status === "matched" || it.status === "duplicate"), [inbox]);

  const columns: ColumnsType<InboxItem> = [
    { title: "文件名", dataIndex: "fileName", render: (v: string) => <span className="mono">{v}</span> },
    { title: "zip", dataIndex: "zipName", render: (v: string) => <span className="muted">{v}</span> },
    { title: "解析 SN", dataIndex: "parsedSn", render: (v: string | null) => (v ? <span className="mono">{v}</span> : <span className="muted">—</span>) },
    { title: "序号", dataIndex: "parsedSeq", width: 60, render: (v: number | null) => (v === null ? "—" : String(v).padStart(2, "0")) },
    { title: "用途", dataIndex: "parsedKind", render: (v: FileKind) => FILE_KIND_LABEL[v] },
    { title: "匹配方式", dataIndex: "matchMethod", render: (v: InboxItem["matchMethod"]) => (v ? MATCH_METHOD_LABEL[v] : "—") },
    { title: "置信度", dataIndex: "confidence", width: 80, render: (v: number) => `${Math.round(v * 100)}%` },
    {
      title: "状态",
      dataIndex: "status",
      width: 90,
      render: (v: InboxItem["status"], r) => (
        <Tag color={v === "matched" ? "success" : "default"} title={r.reason}>
          {INBOX_STATUS_LABEL[v]}
        </Tag>
      ),
    },
    {
      title: "匹配档案",
      dataIndex: "matchedDossierId",
      render: (v: string | undefined) => {
        if (!v) return <span className="muted">—</span>;
        const d = byId.get(v);
        return <Link to={`/dossiers/${v}`}>{d ? d.dossierNo : v}</Link>;
      },
    },
  ];

  return (
    <Space direction="vertical" style={{ width: "100%" }} size={12}>
      <div className="dropzone">
        <InboxOutlined style={{ fontSize: 28 }} />
        <div style={{ marginTop: 6, fontWeight: 500, color: "var(--c-text)" }}>把整包拍照 zip 拖到这里（原型：用下方按钮模拟）</div>
        <div style={{ marginTop: 10 }}>
          <Button type="primary" onClick={() => setOpen(true)}>模拟上传 zip</Button>
        </div>
      </div>
      <Alert
        type="info"
        showIcon
        message="命名规则（按文件名 → 子目录名 → 收件箱手工指派的优先级匹配）"
        description={
          <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.8 }}>
            <li>
              图片 / 视频：<span className="mono">{"{SN}__序号[__kind].jpg"}</span>，如 <span className="mono">S4O1B2C3D4E__01.jpg</span>；kind 缺省细节图，序号 01 默认主图。
            </li>
            <li>
              PDF：<span className="mono">{"{SN}__report.pdf"}</span>（检测报告）、<span className="mono">{"{SN}__desc.pdf"}</span>（描述 PDF）。
            </li>
            <li>
              无 SN 的件：<span className="mono">SC_{"{自贴码}"}__…</span> 或 <span className="mono">U-YYYYMM-NNNN__…</span>（内部件号）。
            </li>
            <li>也可以按 SN 建子目录，目录名即 SN；SN 段去空格、转大写，不去连字符。</li>
            <li>匹配不上的文件进「待匹配收件箱」不丢弃；同内容文件（sha256 相同）记为重复只新建关联；O/0、I/1 混淆只提示不自动改。</li>
          </ul>
        }
      />
      {report && (
        <Card size="small" title={`匹配报告 · ${report.zipName}`}>
          <div className="kpi-row" style={{ marginBottom: 0 }}>
            <div className="kpi">
              <div className="n">{report.matched}</div>
              <div className="l">命中（已挂到档案）</div>
            </div>
            <div className="kpi">
              <div className="n" style={{ color: report.pending ? "var(--c-warning)" : undefined }}>{report.pending}</div>
              <div className="l">待匹配（进收件箱）</div>
            </div>
            <div className="kpi">
              <div className="n">{report.duplicate}</div>
              <div className="l">重复（只新建关联）</div>
            </div>
          </div>
        </Card>
      )}
      <Card size="small" title="本次 / 历史上传记录" extra={<span className="muted" style={{ fontSize: 12 }}>已匹配与重复项；待匹配见右侧标签页</span>}>
        <Table<InboxItem> size="small" rowKey="inboxId" loading={loading} columns={columns} dataSource={history} pagination={{ pageSize: 10, showSizeChanger: false }} />
      </Card>
      <Modal
        open={open}
        title="模拟上传 zip"
        okText="上传"
        confirmLoading={busy}
        onCancel={() => setOpen(false)}
        onOk={async () => {
          const name = zipName.trim();
          if (!name) {
            message.warning("请填写 zip 文件名");
            return;
          }
          setBusy(true);
          try {
            const r = await uploadZip(name, count);
            setReport({ zipName: name, ...r });
            setOpen(false);
            message.success(`${name}：命中 ${r.matched}，待匹配 ${r.pending}，重复 ${r.duplicate}`);
          } catch (e) {
            message.error(errMsg(e));
          } finally {
            setBusy(false);
          }
        }}
      >
        <Space direction="vertical" style={{ width: "100%" }}>
          <div>
            <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>zip 文件名</div>
            <Input value={zipName} onChange={(e) => setZipName(e.target.value)} />
          </div>
          <div>
            <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>包内文件数</div>
            <InputNumber min={1} max={500} value={count} onChange={(v) => setCount(v ?? 1)} style={{ width: 160 }} />
          </div>
          <span className="muted" style={{ fontSize: 12 }}>原型按固定规律生成命中 / 待匹配项，用来演示匹配报告与收件箱流转。</span>
        </Space>
      </Modal>
    </Space>
  );
}

// ---------- Tab c：待匹配收件箱 ----------

function PendingRowActions({ item, options }: { item: InboxItem; options: { value: string; label: string }[] }) {
  const { message, modal } = App.useApp();
  const [target, setTarget] = useState<string | undefined>(undefined);
  const [busy, setBusy] = useState(false);

  const assign = async () => {
    if (!target) {
      message.warning("请先选择要指派到的档案");
      return;
    }
    setBusy(true);
    try {
      await resolveInbox(item.inboxId, { dossierId: target });
      message.success(`${item.fileName} 已指派`);
    } catch (e) {
      message.error(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const reject = () => {
    modal.confirm({
      title: `拒绝 ${item.fileName}？`,
      content: "文件保留在收件箱历史，不再提示匹配。",
      okText: "拒绝",
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await resolveInbox(item.inboxId, { reject: true });
          message.success("已拒绝");
        } catch (e) {
          message.error(errMsg(e));
        }
      },
    });
  };
  return (
    <Space>
      <Select showSearch allowClear size="small" style={{ width: 300 }} placeholder="选档案（档案号 / SN / PN）" value={target} onChange={setTarget} options={options} optionFilterProp="label" />
      <Button size="small" type="primary" loading={busy} onClick={assign}>指派</Button>
      <Button size="small" danger onClick={reject}>拒绝</Button>
    </Space>
  );
}

function PendingTab({ inbox, dossiers, loading }: { inbox: InboxItem[]; dossiers: Dossier[]; loading: boolean }) {
  const pending = useMemo(() => inbox.filter((it) => it.status === "pending"), [inbox]);
  const options = useMemo(() => toOptions(dossiers), [dossiers]);
  const columns: ColumnsType<InboxItem> = [
    { title: "文件名", dataIndex: "fileName", render: (v: string) => <span className="mono">{v}</span> },
    { title: "zip", dataIndex: "zipName", render: (v: string) => <span className="muted">{v}</span> },
    { title: "解析出的 SN", dataIndex: "parsedSn", render: (v: string | null) => (v ? <span className="mono">{v}</span> : <span className="muted">（无）</span>) },
    { title: "用途", dataIndex: "parsedKind", width: 90, render: (v: FileKind) => FILE_KIND_LABEL[v] },
    { title: "原因", dataIndex: "reason", render: (v: string | undefined) => <span style={{ color: "var(--c-warning)" }}>{v ?? "—"}</span> },
    { title: "操作", key: "ops", width: 460, render: (_, r) => <PendingRowActions item={r} options={options} /> },
  ];
  return (
    <Space direction="vertical" style={{ width: "100%" }} size={12}>
      <Alert
        type={pending.length ? "warning" : "success"}
        showIcon
        message={pending.length ? `待处理 ${pending.length} 项` : "收件箱已清空"}
        description="没匹配上的文件不会丢；由拍照建档员按 SN / 自贴码手工指派到档案（指派后按有无主图自动定为主图或细节图），确认不是本批的可以拒绝。"
      />
      <Table<InboxItem> size="small" rowKey="inboxId" loading={loading} columns={columns} dataSource={pending} pagination={false} />
    </Space>
  );
}

// ---------- 补录 SN（弱身份件） ----------

function WeakIdentityRow({ d }: { d: Dossier }) {
  const { message } = App.useApp();
  const [sn, setSn] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    const v = sn.trim();
    if (!v) {
      message.warning("请输入 SN");
      return;
    }
    setBusy(true);
    try {
      const r = await upgradeIdentity(d.dossierId, { sn: v });
      message.success(`${r.dossierNo} 身份已升级为 SN ${r.identityKey}，旧内部件号 ${d.identityKey} 保留为别名`);
      setSn("");
    } catch (e) {
      message.error(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Space>
      <Input size="small" style={{ width: 220 }} placeholder="实物标签上的 SN" value={sn} onChange={(e) => setSn(e.target.value)} onPressEnter={submit} />
      <Button size="small" type="primary" loading={busy} onClick={submit}>补录并升级</Button>
    </Space>
  );
}

function WeakIdentityBlock({ dossiers, loading }: { dossiers: Dossier[]; loading: boolean }) {
  const columns: ColumnsType<Dossier> = [
    { title: "档案号", dataIndex: "dossierNo", width: 140, render: (v: string, r) => <Link to={`/dossiers/${r.dossierId}`}>{v}</Link> },
    { title: "当前身份", key: "identity", render: (_, r) => <IdentityText d={r} /> },
    { title: "PN", dataIndex: "pnStd", render: (v: string, r) => <span className="mono">{v || r.pnRaw || "—"}</span> },
    { title: "仓库 / 库位", key: "loc", width: 200, render: (_, r) => <Space size={4}><span className="mono" style={{ fontSize: 12 }}>{r.h3Warehouse} · {r.h3Location}</span><RepairabilityTag location={r.h3Location} size="small" /></Space> },
    { title: "状态", dataIndex: "status", width: 90, render: (v: DossierStatus) => <StatusBadge status={v} /> },
    { title: "补录 SN", key: "sn", width: 360, render: (_, r) => <WeakIdentityRow d={r} /> },
  ];
  return (
    <Card size="small" title={`补录 SN（弱身份件 ${dossiers.length}）`} extra={<span className="muted" style={{ fontSize: 12 }}>身份只升不降：内部件号 → 自贴码 → SN；旧内部件号保留为别名</span>}>
      <Typography.Paragraph className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
        导入时 qty&gt;1 拆出的 N 条档案用 U 码占位，实物到手后逐件补录真实 SN。活动档案身份键唯一，重复会被拒绝。
      </Typography.Paragraph>
      <Table<Dossier> size="small" rowKey="dossierId" loading={loading} columns={columns} dataSource={dossiers} pagination={dossiers.length > 8 ? { pageSize: 8, showSizeChanger: false } : false} />
    </Card>
  );
}

// ---------- 页面 ----------

export default function UploadInboxPage() {
  const active = useQuery(() => listDossiers({ status: ACTIVE }), []);
  const weak = useQuery(() => listDossiers({ weakOnly: true, status: ACTIVE }), []);
  const inbox = useQuery(() => listInbox(), []);

  const dossiers = active.data ?? [];
  const inboxItems = inbox.data ?? [];
  const kpi = useMemo(() => {
    const enrich = dossiers.filter((d) => d.status === "enrich").length;
    const noMain = dossiers.filter((d) => !completenessOf(d).mainImage).length;
    const noInspection = dossiers.filter((d) => !completenessOf(d).inspection).length;
    const pending = inboxItems.filter((it) => it.status === "pending").length;
    return { enrich, noMain, noInspection, pending };
  }, [dossiers, inboxItems]);

  const error = active.error ?? inbox.error ?? weak.error;

  return (
    <div className="page">
      <PageHeader
        title="上传与收件箱"
        sub={
          <>
            仓库 / 质检按件传检测报告；拍照建档员整包传图、清收件箱、给弱身份件补录 SN
            <StageTag stage="M0" />
          </>
        }
      />
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}
      <div className="kpi-row">
        <div className="kpi">
          <div className="n">{kpi.enrich}</div>
          <div className="l">待补全档案</div>
        </div>
        <div className="kpi">
          <div className="n">{kpi.noMain}</div>
          <div className="l">缺主图（活动档案）</div>
        </div>
        <div className="kpi">
          <div className="n">{kpi.noInspection}</div>
          <div className="l">缺检测记录（活动档案）</div>
        </div>
        <div className="kpi">
          <div className="n" style={{ color: kpi.pending ? "var(--c-warning)" : undefined }}>{kpi.pending}</div>
          <div className="l">收件箱待匹配</div>
        </div>
      </div>
      <Card size="small" style={{ marginBottom: 16 }}>
        <Tabs
          defaultActiveKey="single"
          items={[
            { key: "single", label: "按件上传（质检报告）", children: <PerItemTab dossiers={dossiers} loading={active.loading} /> },
            { key: "zip", label: "zip 批量上传（拍照）", children: <ZipTab inbox={inboxItems} dossiers={dossiers} loading={inbox.loading} /> },
            {
              key: "inbox",
              label: (
                <span>
                  待匹配收件箱{kpi.pending ? <Tag color="warning" style={{ marginLeft: 6 }}>{kpi.pending}</Tag> : null}
                </span>
              ),
              children: <PendingTab inbox={inboxItems} dossiers={dossiers} loading={inbox.loading} />,
            },
          ]}
        />
      </Card>
      <WeakIdentityBlock dossiers={weak.data ?? []} loading={weak.loading} />
    </div>
  );
}
