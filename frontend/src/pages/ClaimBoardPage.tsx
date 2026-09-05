import { useMemo, useState } from "react";
import { App, Button, Card, Input, Modal, Segmented, Select, Space, Tag, Tooltip, Typography } from "antd";
import { CheckCircleFilled, ShoppingOutlined } from "@ant-design/icons";
import { Link, useNavigate } from "react-router-dom";
import { claimDossier, listDossiers } from "../api";
import { useCurrentUser, useQuery } from "../api/useStore";
import type { Dossier } from "../domain/types";
import { ClaimantChips, IdentityText, PageHeader, ProvenanceTag, StageTag, fmtMoney, RepairabilityTag } from "../components/common";
import { COLORS } from "../theme";

function refPrice(d: Dossier): number | null {
  return d.priceRef?.metrics.find((m) => m.metric === "ref_sale_price")?.value ?? null;
}

export default function ClaimBoardPage() {
  const { message } = App.useApp();
  const nav = useNavigate();
  const user = useCurrentUser();
  const [scope, setScope] = useState<"ready" | "claimed" | "both">("both");
  const [q, setQ] = useState("");
  const [category, setCategory] = useState<string | undefined>();
  const [band, setBand] = useState<string | undefined>();
  const [claiming, setClaiming] = useState<Dossier | null>(null);
  const [note, setNote] = useState("");
  const { data, loading } = useQuery(() => listDossiers({ status: scope === "both" ? ["ready", "claimed"] : [scope], q, category }), [scope, q, category]);

  const items = useMemo(() => {
    let list = data ?? [];
    if (band) {
      list = list.filter((d) => {
        const p = refPrice(d) ?? 0;
        return band === "lt500" ? p < 500 : band === "500-2000" ? p >= 500 && p < 2000 : p >= 2000;
      });
    }
    return list;
  }, [data, band]);
  const categories = useMemo(() => [...new Set((data ?? []).map((d) => d.part?.categoryMajor).filter(Boolean))] as string[], [data]);
  const sameModelCount = useMemo(() => {
    const m = new Map<string, number>();
    (data ?? []).forEach((d) => m.set(d.pnStd, (m.get(d.pnStd) ?? 0) + 1));
    return m;
  }, [data]);

  const doClaim = async () => {
    if (!claiming) return;
    try {
      await claimDossier(claiming.dossierId, note || undefined);
      message.success(`已登记：你认领了 ${claiming.dossierNo}`);
      setClaiming(null);
      setNote("");
    } catch (e) {
      message.error((e as Error).message);
    }
  };

  return (
    <div className="page">
      <PageHeader
        title="可领清单"
        sub={<>补全项齐的件会出现在这里。点「我来卖」即登记认领；允许多人并列认领，谁去卖线下商量，系统不裁决。<StageTag stage="M0" /></>}
        extra={<Typography.Text type="secondary">当前身份：{user.name}（{user.title}）</Typography.Text>}
      />
      <Space style={{ marginBottom: 14 }} wrap>
        <Segmented value={scope} onChange={(v) => setScope(v as typeof scope)} options={[{ label: "可领 + 已领", value: "both" }, { label: "只看无人认领", value: "ready" }, { label: "只看已有人认领", value: "claimed" }]} />
        <Input.Search allowClear placeholder="型号 / 品牌 / SN" style={{ width: 240 }} onSearch={setQ} onChange={(e) => !e.target.value && setQ("")} />
        <Select allowClear placeholder="品类" style={{ width: 130 }} value={category} onChange={setCategory} options={categories.map((c) => ({ value: c, label: c }))} />
        <Select allowClear placeholder="参考价位" style={{ width: 140 }} value={band} onChange={setBand} options={[{ value: "lt500", label: "500 以下" }, { value: "500-2000", label: "500 – 2000" }, { value: "gt2000", label: "2000 以上" }]} />
      </Space>
      {!loading && !items.length && (
        <Card>
          <Typography.Text type="secondary">没有符合条件的可领件。</Typography.Text>
        </Card>
      )}
      <div className="card-grid">
        {items.map((d) => {
          const mine = d.claims.some((c) => c.status === "active" && c.claimantUserId === user.userId);
          const main = d.attachments.find((a) => a.kind === "photo_main");
          const p = refPrice(d);
          const same = sameModelCount.get(d.pnStd) ?? 1;
          return (
            <Card
              key={d.dossierId}
              size="small"
              hoverable
              styles={{ body: { padding: 12 } }}
              cover={
                <div style={{ height: 120, background: main?.swatch ?? "var(--c-inset)", borderRadius: "12px 12px 0 0", position: "relative" }}>
                  <div style={{ position: "absolute", left: 10, top: 8 }}>
                    <Space size={4}>
                      <ProvenanceTag kind={d.provenanceKind} />
                      <RepairabilityTag location={d.h3Location} size="small" />
                    </Space>
                  </div>
                  {same > 1 && (
                    <Tag style={{ position: "absolute", right: 8, top: 8 }} color="blue">
                      同款在册 {same} 件
                    </Tag>
                  )}
                  {d.inspection && <Tag style={{ position: "absolute", left: 10, bottom: 8 }}>{d.inspection.conditionGrade}</Tag>}
                </div>
              }
            >
              <div style={{ fontWeight: 600, marginBottom: 2 }}>
                <Link to={`/dossiers/${d.dossierId}`}>
                  {d.part?.brand} {d.pnStd}
                </Link>
              </div>
              <div className="muted" style={{ fontSize: 12, minHeight: 34 }}>{d.part?.description}</div>
              <div style={{ margin: "6px 0" }}>
                <IdentityText d={d} />
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", margin: "4px 0" }}>
                <span className="muted" style={{ fontSize: 12 }}>参考成交价</span>
                <Tooltip title="公司销售订单价格库同 PN 成交中位价（未税）。按行数 89.3%、按金额 98.9% 来自闲鱼 / 淘宝 2C 成交；参考不等于挂价，也不要再打一次渠道折">
                  <span style={{ fontWeight: 600, color: COLORS.accentStrong }}>{fmtMoney(p)}</span>
                </Tooltip>
              </div>
              <div style={{ minHeight: 26, margin: "4px 0 8px" }}>
                <ClaimantChips claims={d.claims} size="small" />
              </div>
              <Space>
                {mine ? (
                  <Button size="small" icon={<CheckCircleFilled style={{ color: COLORS.success }} />} onClick={() => nav("/mine")}>
                    我已认领
                  </Button>
                ) : (
                  <Button size="small" type="primary" icon={<ShoppingOutlined />} onClick={() => setClaiming(d)} disabled={user.role === "viewer"}>
                    我来卖
                  </Button>
                )}
                <Button size="small" onClick={() => nav(`/dossiers/${d.dossierId}/kit`)}>
                  看准备包
                </Button>
              </Space>
            </Card>
          );
        })}
      </div>
      <Modal open={!!claiming} title={`认领 ${claiming?.dossierNo ?? ""}`} onOk={doClaim} onCancel={() => setClaiming(null)} okText="登记认领" cancelText="取消">
        <p>登记后件会显示「已被 {user.name} 领取」，其他人仍然可以并列认领；谁最终去卖由你们线下商量，系统不排先后。</p>
        {claiming && claiming.claims.some((c) => c.status === "active") && (
          <p style={{ color: COLORS.warning }}>
            这件已经有人认领：{claiming.claims.filter((c) => c.status === "active").map((c) => c.claimantName).join("、")}。
          </p>
        )}
        <Input.TextArea rows={2} placeholder="留言（可选）：比如「有客户在找这个型号」" value={note} onChange={(e) => setNote(e.target.value)} />
      </Modal>
    </div>
  );
}
