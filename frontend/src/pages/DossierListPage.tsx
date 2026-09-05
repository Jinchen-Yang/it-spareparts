import { useMemo, useState } from "react";
import { Button, Input, Segmented, Select, Space, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { Link, useNavigate } from "react-router-dom";
import { listDossiers, type DossierFilter } from "../api";
import { useQuery, useStoreVersion } from "../api/useStore";
import { store } from "../mock/store";
import {
  DOSSIER_STATUS_LABEL,
  PROVENANCE_LABEL,
  REPAIRABILITY_LABEL,
  repairabilityFromLocation,
  type Dossier,
  type DossierStatus,
  type ProvenanceKind,
  type Repairability,
} from "../domain/types";
import { ClaimantChips, CompletenessTags, IdentityText, PageHeader, ProvenanceTag, RepairabilityTag, StageTag, StatusBadge, fmtMoney } from "../components/common";

const STATUS_ORDER: DossierStatus[] = ["enrich", "ready", "claimed", "sold", "closed", "void"];

export default function DossierListPage() {
  const nav = useNavigate();
  useStoreVersion();
  const [status, setStatus] = useState<"all" | DossierStatus>("all");
  const [q, setQ] = useState("");
  const [prov, setProv] = useState<ProvenanceKind[]>([]);
  const [category, setCategory] = useState<string | undefined>();
  const [weakOnly, setWeakOnly] = useState(false);
  const [repair, setRepair] = useState<Repairability[]>([]);
  const [noPriceRefOnly, setNoPriceRefOnly] = useState(false);
  const filter: DossierFilter = { status: status === "all" ? undefined : [status], q, provenance: prov, category, repairability: repair, noPriceRefOnly, weakOnly };
  const { data, loading } = useQuery(() => listDossiers(filter), [status, q, prov.join(","), category, repair.join(","), noPriceRefOnly, weakOnly]);
  // facets 由后端一次算好（GET /api/dossiers 的 response.facets），前端不再发第二次全量请求
  const counts = useMemo(() => {
    const c: Record<string, number> = { all: 0 };
    store.dossiers.forEach((d) => {
      c.all += 1;
      c[d.status] = (c[d.status] ?? 0) + 1;
    });
    return c;
  }, []);
  const noPriceRefCount = useMemo(() => store.dossiers.filter((d) => d.priceRef?.matched === false).length, []);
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
    { title: "来源", width: 130, render: (_, d) => <ProvenanceTag kind={d.provenanceKind} /> },
    {
      title: "仓库 / 库位",
      width: 190,
      render: (_, d) => (
        <div>
          <div style={{ fontSize: 12 }}>{d.h3Warehouse || <span className="muted">—</span>}</div>
          <Space size={4}>
            <span className="mono" style={{ fontSize: 12 }}>{d.h3Location || "—"}</span>
            <RepairabilityTag location={d.h3Location} size="small" />
          </Space>
        </div>
      ),
    },
    { title: "成色", width: 80, render: (_, d) => d.inspection?.conditionGrade ?? <span className="muted">未检</span> },
    { title: "状态", width: 90, render: (_, d) => <StatusBadge status={d.status} /> },
    { title: "补全项", width: 230, render: (_, d) => <CompletenessTags d={d} /> },
    {
      title: "认领",
      width: 200,
      render: (_, d) => (d.status === "sold" ? <Tag color="green">已由 {d.deal?.soldByName} 售出 {fmtMoney(d.deal?.soldPrice)}</Tag> : <ClaimantChips claims={d.claims} size="small" />),
    },
    {
      title: "参考成交价",
      width: 110,
      align: "right",
      render: (_, d) => {
        if (!d.priceRef) return <span className="muted">未算</span>;
        if (!d.priceRef.matched) {
          return (
            <Tooltip title="该 PN 在公司销售订单价格库里一笔成交都没有。候选池 3,096 件里有 1,560 件（50.4%）是这个状态，需要人工定价。">
              <span style={{ color: "var(--c-danger)" }}>未命中价格库</span>
            </Tooltip>
          );
        }
        const m = d.priceRef.metrics.find((x) => x.metric === "ref_sale_price");
        return (
          <Tooltip title={`公司销售订单价格库同 PN 成交中位价（未税，${m?.scope ?? ""}）；参考价本身已是 2C 成交价，不要再打一次渠道折`}>
            <span>{fmtMoney(m?.value ?? null)}</span>
          </Tooltip>
        );
      },
    },
    { title: "入库", dataIndex: "h3InboundDate", width: 100 },
  ];

  return (
    <div className="page">
      <PageHeader
        title="档案列表"
        sub={<>一个物理件一条档案；按状态分组，支持按来源 / 品类 / 可维修性 / 有无参考价筛选，模糊搜 SN、PN、自贴码、档案号 <StageTag stage="M0" /></>}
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
        <Select allowClear placeholder="产品大类" style={{ width: 200 }} value={category} onChange={setCategory} options={categories.map((c) => ({ value: c, label: c }))} />
        <Select
          mode="multiple"
          allowClear
          placeholder="可维修性（按库位派生）"
          style={{ minWidth: 200 }}
          value={repair}
          onChange={setRepair}
          options={(Object.keys(REPAIRABILITY_LABEL) as Repairability[]).map((k) => ({
            value: k,
            label: `${REPAIRABILITY_LABEL[k]}（${store.dossiers.filter((d) => repairabilityFromLocation(d.h3Location) === k).length}）`,
          }))}
        />
        <Segmented
          value={noPriceRefOnly ? "miss" : "all"}
          onChange={(v) => setNoPriceRefOnly(v === "miss")}
          options={[{ label: "全部参考价", value: "all" }, { label: `仅看无参考价 ${noPriceRefCount}`, value: "miss" }]}
        />
        <Segmented value={weakOnly ? "weak" : "all"} onChange={(v) => setWeakOnly(v === "weak")} options={[{ label: "全部身份", value: "all" }, { label: "仅弱身份件", value: "weak" }]} />
      </Space>
      <Table<Dossier>
        rowKey="dossierId"
        size="small"
        loading={loading}
        dataSource={data ?? []}
        columns={columns}
        pagination={{ pageSize: 20, showTotal: (t) => `共 ${t} 条（服务端 keyset 分页，页长 50；存量约 2,800 件、月增约 500 件）` }}
        scroll={{ x: 1700 }}
        onRow={(d) => ({ onDoubleClick: () => nav(`/dossiers/${d.dossierId}`) })}
      />
    </div>
  );
}
