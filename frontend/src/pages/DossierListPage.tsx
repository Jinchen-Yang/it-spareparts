import { useMemo, useState } from "react";
import { Button, Input, Segmented, Select, Space, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { Link, useNavigate } from "react-router-dom";
import { listDossiers, type DossierFilter } from "../api";
import { useQuery, useStoreVersion } from "../api/useStore";
import { store } from "../mock/store";
import { DOSSIER_STATUS_LABEL, PROVENANCE_LABEL, type Dossier, type DossierStatus, type ProvenanceKind } from "../domain/types";
import { ClaimantChips, CompletenessTags, IdentityText, PageHeader, ProvenanceTag, StageTag, StatusBadge, fmtMoney } from "../components/common";

const STATUS_ORDER: DossierStatus[] = ["enrich", "ready", "claimed", "sold", "closed", "void"];

export default function DossierListPage() {
  const nav = useNavigate();
  useStoreVersion();
  const [status, setStatus] = useState<"all" | DossierStatus>("all");
  const [q, setQ] = useState("");
  const [prov, setProv] = useState<ProvenanceKind[]>([]);
  const [category, setCategory] = useState<string | undefined>();
  const [weakOnly, setWeakOnly] = useState(false);
  const filter: DossierFilter = { status: status === "all" ? undefined : [status], q, provenance: prov, category, weakOnly };
  const { data, loading } = useQuery(() => listDossiers(filter), [status, q, prov.join(","), category, weakOnly]);
  const all = useQuery(() => listDossiers({}), []);
  const counts = useMemo(() => {
    const c: Record<string, number> = { all: 0 };
    (all.data ?? []).forEach((d) => {
      c.all += 1;
      c[d.status] = (c[d.status] ?? 0) + 1;
    });
    return c;
  }, [all.data]);
  const categories = useMemo(() => [...new Set(store.dossiers.map((d) => d.part?.categoryMajor).filter(Boolean))] as string[], []);

  const columns: ColumnsType<Dossier> = [
    { title: "档案号", dataIndex: "dossierNo", width: 160, render: (v, d) => <Link to={`/dossiers/${d.dossierId}`} className="mono">{v}</Link> },
    { title: "身份", width: 220, render: (_, d) => <IdentityText d={d} /> },
    {
      title: "型号",
      render: (_, d) => (
        <div>
          <div>
            <span className="mono">{d.pnStd}</span> {d.part && <span className="muted">· {d.part.brand}</span>}
          </div>
          <div className="muted" style={{ fontSize: 12 }}>{d.part?.description ?? <Tag color="red">型号未解析</Tag>}</div>
        </div>
      ),
    },
    { title: "来源", width: 150, render: (_, d) => <ProvenanceTag kind={d.provenanceKind} /> },
    { title: "成色", width: 80, render: (_, d) => d.inspection?.conditionGrade ?? <span className="muted">未检</span> },
    { title: "状态", width: 90, render: (_, d) => <StatusBadge status={d.status} /> },
    { title: "补全项", width: 230, render: (_, d) => <CompletenessTags d={d} /> },
    {
      title: "认领",
      width: 200,
      render: (_, d) => (d.status === "sold" ? <Tag color="green">已由 {d.deal?.soldByName} 售出 {fmtMoney(d.deal?.soldPrice)}</Tag> : <ClaimantChips claims={d.claims} size="small" />),
    },
    {
      title: "参考售价",
      width: 100,
      align: "right",
      render: (_, d) => {
        const m = d.priceRef?.metrics.find((x) => x.metric === "ref_sale_price");
        return m?.value ? (
          <Tooltip title="it-spareparts 30 天参考售价（含税），仅参考">
            <span>{fmtMoney(m.value)}</span>
          </Tooltip>
        ) : (
          <span className="muted">无参考</span>
        );
      },
    },
    { title: "入库", dataIndex: "h3InboundDate", width: 100 },
  ];

  return (
    <div className="page">
      <PageHeader
        title="档案列表"
        sub={<>一个物理件一条档案；按状态分组，支持按来源 / 品类 / 弱身份筛选，模糊搜 SN、PN、自贴码、档案号 <StageTag stage="M0" /></>}
        extra={
          <Space>
            <Button onClick={() => nav("/import")}>去导入建档</Button>
            <Button type="primary" onClick={() => nav("/upload")}>上传报告 / 图片</Button>
          </Space>
        }
      />
      <Space style={{ marginBottom: 12 }} wrap>
        <Segmented
          value={status}
          onChange={(v) => setStatus(v as "all" | DossierStatus)}
          options={[{ label: `全部 ${counts.all ?? 0}`, value: "all" }, ...STATUS_ORDER.map((s) => ({ label: `${DOSSIER_STATUS_LABEL[s]} ${counts[s] ?? 0}`, value: s }))]}
        />
        <Input.Search allowClear placeholder="SN / PN / 自贴码 / 档案号" style={{ width: 260 }} onSearch={setQ} onChange={(e) => !e.target.value && setQ("")} />
        <Select mode="multiple" allowClear placeholder="来源类型" style={{ minWidth: 200 }} value={prov} onChange={setProv} options={(Object.keys(PROVENANCE_LABEL) as ProvenanceKind[]).map((k) => ({ value: k, label: PROVENANCE_LABEL[k] }))} />
        <Select allowClear placeholder="品类" style={{ width: 140 }} value={category} onChange={setCategory} options={categories.map((c) => ({ value: c, label: c }))} />
        <Segmented value={weakOnly ? "weak" : "all"} onChange={(v) => setWeakOnly(v === "weak")} options={[{ label: "全部身份", value: "all" }, { label: "仅弱身份件", value: "weak" }]} />
      </Space>
      <Table<Dossier>
        rowKey="dossierId"
        size="small"
        loading={loading}
        dataSource={data ?? []}
        columns={columns}
        pagination={{ pageSize: 20, showTotal: (t) => `共 ${t} 条` }}
        scroll={{ x: 1400 }}
        onRow={(d) => ({ onDoubleClick: () => nav(`/dossiers/${d.dossierId}`) })}
      />
    </div>
  );
}
