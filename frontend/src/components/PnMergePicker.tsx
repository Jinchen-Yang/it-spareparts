import { useState } from "react";
import { Button, Card, Typography } from "antd";
import type { PnSuggestion } from "../api";
import ProductSearch from "./ProductSearch";

export default function PnMergePicker({ label, value, excludeId, disabled, onChange }: { label: string; value: PnSuggestion | null; excludeId?: string; disabled: boolean; onChange: (pn: PnSuggestion | null) => void }) {
  const [query, setQuery] = useState("");
  return <Card title={label} className="merge-picker">
    {value ? <><Typography.Title level={3} className="section-title pn-text">{value.pn_display}</Typography.Title><p>{value.brand || "品牌待填"}</p><p>好件 {value.skus.find((sku) => sku.grade === "good")?.qty_on_hand ?? 0} 件 · 坏件 {value.skus.find((sku) => sku.grade === "bad")?.qty_on_hand ?? 0} 件</p><Button disabled={disabled} onClick={() => { setQuery(""); onChange(null); }}>重新选择{label}</Button></> : <>
      <ProductSearch label={`搜索${label}`} suggestionLabel={`${label}搜索建议`} value={query} onChange={setQuery} onSelect={onChange} limit={10} excludeId={excludeId} disabled={disabled} />
      <Typography.Paragraph type="secondary">输入即显示前 10 个候选；请点击或用方向键和回车确认 PN，选择后仍需预览合并。</Typography.Paragraph>
    </>}
  </Card>;
}
