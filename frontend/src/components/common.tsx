import type { ReactNode } from "react";
import { Alert, Avatar, Badge, Card, Space, Tag, Tooltip, Typography } from "antd";
import { CheckCircleFilled, CloseCircleOutlined, LockOutlined, WarningFilled } from "@ant-design/icons";
import {
  CLAIM_STATUS_LABEL,
  completenessOf,
  DOSSIER_STATUS_COLOR,
  DOSSIER_STATUS_LABEL,
  FILE_KIND_LABEL,
  IDENTITY_LABEL,
  PROVENANCE_LABEL,
  PROVENANCE_COLOR,
  PRICE_BASIS_LABEL,
  REPAIRABILITY_LABEL,
  REPAIRABILITY_COLOR,
  SIGNAL_LABEL,
  SIGNAL_COLOR,
  repairabilityFromLocation,
  repairabilityReason,
  type Attachment,
  type CandidateSignal,
  type Claim,
  type Dossier,
  type DossierStatus,
  type PriceRefSnapshot,
  type Repairability,
} from "../domain/types";
import { COLORS } from "../theme";

export function PageHeader({ title, sub, extra }: { title: string; sub?: ReactNode; extra?: ReactNode }) {
  return (
    <div className="page-header">
      <div>
        <h1>{title}</h1>
        {sub && <div className="sub">{sub}</div>}
      </div>
      {extra && <div>{extra}</div>}
    </div>
  );
}

export function StageTag({ stage }: { stage: "M0" | "M1" | "M2" }) {
  const color = stage === "M0" ? "blue" : stage === "M1" ? "orange" : "default";
  return <Tag color={color} style={{ marginLeft: 6, fontSize: 11 }}>{stage === "M2" ? "M2 可选" : stage}</Tag>;
}

export function StatusBadge({ status }: { status: DossierStatus }) {
  return <Badge status={DOSSIER_STATUS_COLOR[status] as "default" | "processing" | "warning" | "success" | "error"} text={DOSSIER_STATUS_LABEL[status]} />;
}

export function ProvenanceTag({ kind }: { kind: Dossier["provenanceKind"] }) {
  return <Tag color={PROVENANCE_COLOR[kind]}>{PROVENANCE_LABEL[kind]}</Tag>;
}

/**
 * 处置信号：可维修性由库位名派生（不是测试结果 —— 候选池里 94.6% 的件测试结果仍写「成品」）。
 * 传 location 即可，Tag 的 tooltip 会说明命中了库位里的哪个关键词。
 */
export function RepairabilityTag({ location, size }: { location: string | null | undefined; size?: "small" }) {
  const r: Repairability = repairabilityFromLocation(location);
  return (
    <Tooltip title={repairabilityReason(location)}>
      <Tag color={REPAIRABILITY_COLOR[r]} style={{ marginRight: 0, fontSize: size === "small" ? 11 : undefined }}>
        {REPAIRABILITY_LABEL[r]}
      </Tag>
    </Tooltip>
  );
}

/** 候选三路信号 chips：A 测试结果 / B 仓库 / C 库位。候选池 3,096 件里 2,929 件只靠 C 命中。 */
export function SignalChips({ signals }: { signals: CandidateSignal[] }) {
  if (!signals.length) return <span className="muted">未命中</span>;
  return (
    <Space size={2} wrap>
      {signals.map((s) => (
        <Tag key={s} color={SIGNAL_COLOR[s]} style={{ marginRight: 0, fontSize: 11 }}>{SIGNAL_LABEL[s]}</Tag>
      ))}
    </Space>
  );
}

export function IdentityText({ d }: { d: Dossier }) {
  const weak = d.identityKind === "internal";
  return (
    <Space size={4}>
      <Tag color={weak ? "red" : d.identityKind === "sn" ? "green" : "geekblue"} style={{ marginRight: 0 }}>{IDENTITY_LABEL[d.identityKind]}</Tag>
      <span className="mono">{d.identityKey}</span>
      {weak && (
        <Tooltip title="无 SN / 自贴码，建议实物到手后补录再挂出">
          <WarningFilled style={{ color: COLORS.danger }} />
        </Tooltip>
      )}
    </Space>
  );
}

export function CompletenessTags({ d }: { d: Dossier }) {
  const c = completenessOf(d);
  const items: [keyof typeof c, string][] = [["part", "型号"], ["mainImage", "主图"], ["inspection", "检测"], ["copy", "文案"]];
  return (
    <Space size={4} wrap>
      {items.map(([k, label]) => (
        <Tag key={k} icon={c[k] ? <CheckCircleFilled /> : <CloseCircleOutlined />} color={c[k] ? "success" : "default"} style={{ marginRight: 0 }}>
          {label}
        </Tag>
      ))}
    </Space>
  );
}

export function ClaimantChips({ claims, size = "default" }: { claims: Claim[]; size?: "small" | "default" }) {
  const active = claims.filter((c) => c.status === "active");
  if (!active.length) return <span className="muted">无人认领</span>;
  return (
    <Space size={4} wrap>
      <span className="muted" style={{ fontSize: size === "small" ? 12 : 13 }}>已被</span>
      {active.map((c) => (
        <Tooltip key={c.claimId} title={`${c.claimantName} · ${new Date(c.claimedAt).toLocaleString("zh-CN")}${c.note ? " · " + c.note : ""}${c.claimedVia !== "self" ? " · " + (c.claimedVia === "transfer" ? "转让而来" : "管理员登记") : ""}`}>
          <Tag color="orange" style={{ marginRight: 0 }}>
            <Avatar size={16} style={{ background: COLORS.warning, marginRight: 4, fontSize: 10 }}>{c.claimantName[0]}</Avatar>
            {c.claimantName}
          </Tag>
        </Tooltip>
      ))}
      <span className="muted" style={{ fontSize: size === "small" ? 12 : 13 }}>领取{active.length > 1 ? "，请线下商量谁去卖" : ""}</span>
    </Space>
  );
}

export function ClaimStatusTag({ claim }: { claim: Claim }) {
  const color = claim.status === "active" ? "orange" : claim.status === "closed_by_sale" ? "green" : "default";
  return <Tag color={color}>{CLAIM_STATUS_LABEL[claim.status]}</Tag>;
}

export function Thumb({ a, onClick }: { a: Attachment; onClick?: () => void }) {
  const isDoc = a.kind.endsWith("pdf") || a.kind === "report_bundle" || a.kind === "kit_bundle";
  return (
    <Tooltip title={`${a.fileName} · ${a.sizeKb} KB · ${a.uploadedBy}`}>
      <div className="thumb" style={{ background: isDoc ? "var(--c-inset)" : a.swatch, color: isDoc ? COLORS.text2 : "#fff", cursor: onClick ? "pointer" : "default" }} onClick={onClick}>
        {isDoc ? "PDF" : ""}
        <span className="k">{FILE_KIND_LABEL[a.kind]}</span>
      </div>
    </Tooltip>
  );
}

export function fmtMoney(v: number | null | undefined): string {
  if (v === null || v === undefined) return "无参考";
  return "¥" + v.toLocaleString("zh-CN");
}

export function PriceRefCard({ ref, canSeeCost, compact }: { ref?: PriceRefSnapshot; canSeeCost: boolean; compact?: boolean }) {
  const title = "挂价参考（公司销售订单价格库 · 2C 成交口径）";
  if (!ref) {
    return (
      <Card size="small" title={title}>
        <Typography.Text type="secondary">无参考：该型号未解析到主数据，或尚未按当前价格库版本重算</Typography.Text>
      </Card>
    );
  }
  const shown = compact ? ref.metrics.slice(0, 4) : ref.metrics;
  return (
    <Card
      size="small"
      title={title}
      extra={<span className="muted" style={{ fontSize: 12 }}>价格库批次 {ref.priceBookBatchId} · 重算 {ref.fetchedAt.slice(0, 16).replace("T", " ")}</span>}
    >
      {!ref.matched && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 8 }}
          message="该 PN 在价格库里一笔成交都没有"
          description="候选池 3,096 件里有 1,560 件（50.4%）是这个状态。请人工定一个参考价并写清依据，或先按「待试挂」处理；首次成交价会写回价格库。"
        />
      )}
      {ref.matched && ref.matchQuality === "suspect" && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 8 }}
          message="PN 疑似非标准件号，参考价不可信"
          description="源表把中文品名 / 多个件号连写当成了 PN，同一个 PN 下可能混着整件与配件（例如「散热器」既是整卡的散热片也是独立件），价格按 PN 聚合会串味。请人工核对后再挂价。"
        />
      )}
      {shown.map((m) => {
        const isCost = m.metric.includes("cost") || m.metric.includes("purchase");
        const restricted = m.visibility === "restricted" || (isCost && !canSeeCost);
        const val = restricted ? (
          <span className="muted"><LockOutlined /> 受限</span>
        ) : m.visibility === "no_price_ref" ? (
          <span style={{ color: "var(--c-danger)" }}>未命中价格库</span>
        ) : m.visibility === "not_in_pool" ? (
          <span className="muted">未入池</span>
        ) : m.visibility === "unset" ? (
          <span className="muted">未设</span>
        ) : m.value === null ? (
          <span className="muted">无参考</span>
        ) : (
          fmtMoney(m.value)
        );
        return (
          <div className="ref-metric" key={m.metric}>
            <span>
              {m.label}
              <span className="muted" style={{ fontSize: 11, marginLeft: 6 }}>
                {PRICE_BASIS_LABEL[m.basis]}
                {m.taxRate !== undefined ? `（税率 ${m.taxRate}%）` : ""}
                {m.scope ? ` · ${m.scope}` : ""}
                {m.windowDays ? ` · 近 ${m.windowDays} 天` : ""}
                {m.sampleCount ? ` · n=${m.sampleCount}` : ""}
              </span>
            </span>
            <span className="v">{val}</span>
          </div>
        );
      })}
      {!compact && (
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          最近成交 {ref.dataFreshnessSales ?? "无成交记录"}。参考价来自本公司自己的销售订单：按行数 89.3%（728/815）、按金额 98.9% 本身就是闲鱼 / 淘宝 2C 成交价（未税、实收），
          所以**不要再乘一次 2C 折价**；成色折价另算。挂多少由去卖的人决定。
        </div>
      )}
    </Card>
  );
}

export function KV({ items }: { items: [string, ReactNode][] }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: "4px 12px", fontSize: 13 }}>
      {items.map(([k, v]) => (
        <div key={k} style={{ display: "contents" }}>
          <span className="muted">{k}</span>
          <span>{v}</span>
        </div>
      ))}
    </div>
  );
}
