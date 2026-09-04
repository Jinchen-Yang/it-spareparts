import type { ReactNode } from "react";
import { Avatar, Badge, Card, Space, Tag, Tooltip, Typography } from "antd";
import { CheckCircleFilled, CloseCircleOutlined, LockOutlined, WarningFilled } from "@ant-design/icons";
import {
  CLAIM_STATUS_LABEL,
  completenessOf,
  DOSSIER_STATUS_COLOR,
  DOSSIER_STATUS_LABEL,
  FILE_KIND_LABEL,
  IDENTITY_LABEL,
  PROVENANCE_LABEL,
  type Attachment,
  type Claim,
  type Dossier,
  type DossierStatus,
  type PriceRefSnapshot,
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
  const color = kind === "site_return_bad" ? "volcano" : kind === "site_return_problem" ? "gold" : kind === "exchange_return" ? "purple" : kind === "sales_return" ? "cyan" : "default";
  return <Tag color={color}>{PROVENANCE_LABEL[kind]}</Tag>;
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
  if (!ref) {
    return (
      <Card size="small" title="挂价参考（it-spareparts 2B 口径）">
        <Typography.Text type="secondary">无参考：该型号未解析到主数据或尚未拉取快照</Typography.Text>
      </Card>
    );
  }
  const shown = compact ? ref.metrics.slice(0, 4) : ref.metrics;
  return (
    <Card size="small" title="挂价参考（it-spareparts 2B 口径）" extra={<span className="muted" style={{ fontSize: 12 }}>拉取 {ref.fetchedAt.slice(0, 16).replace("T", " ")}</span>}>
      {shown.map((m) => {
        const isCost = m.metric.includes("cost") || m.metric.includes("purchase");
        const restricted = m.visibility === "restricted" || (isCost && !canSeeCost);
        const val = restricted ? (
          <span className="muted"><LockOutlined /> 受限</span>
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
                {m.basis === "inc_tax" ? "含税" : m.basis === "ex_tax" ? "未税" : "混税"}
                {m.windowDays ? ` · ${m.windowDays} 天` : ""}
                {m.sampleCount ? ` · ${m.sampleCount} 笔` : ""}
                {m.scope ? ` · ${m.scope}` : ""}
              </span>
            </span>
            <span className="v">{val}</span>
          </div>
        );
      })}
      {!compact && (
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          最近成交 {ref.dataFreshnessSales ?? "无近期成交"} · 最近采购 {ref.dataFreshnessPurchase ?? "无"}。参考价来自公司 2B 口径，不等于 2C 挂价；挂多少由去卖的人决定。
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
