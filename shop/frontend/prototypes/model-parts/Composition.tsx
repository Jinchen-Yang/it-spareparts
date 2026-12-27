import { useEffect, useMemo, useRef, useState } from "react";
import { Dialog } from "./Editors";
import { componentPositions, money, unitPriceCents } from "./composition";
import { downloadExcel } from "./downloadExcel";
import { useSubmission } from "./editorRequests";
import type { Catalog } from "./types";
import type { CompositionLine, PoolServices } from "./poolServices";

type DraftLine = { key: string; quantity: string; price: string };
type Props = { catalog: Catalog; scope: string; exportWorkbook?: PoolServices["exportWorkbook"]; onClose: () => void };

export function Composition({ catalog, scope, exportWorkbook, onClose }: Props) {
  const [modelId, setModel] = useState(scope);
  const [draft, setDraft] = useState(new Map<string, DraftLine>());
  const [revision, setRevision] = useState(catalog.revision);
  const [includeImages, setImages] = useState(false);
  const request = useRef<AbortController>();
  const saving = useSubmission();
  useEffect(() => () => request.current?.abort(), []);
  const model = catalog.models.find(item => item.id === modelId);
  const positions = useMemo(() => componentPositions(catalog, modelId), [catalog, modelId]);
  const stale = draft.size > 0 && revision !== catalog.revision;
  const lines: CompositionLine[] = [];
  let known = 0n;
  let invalid = false;
  let incomplete = 0;
  function setLine(position: string, next?: DraftLine) {
    if (!draft.size) setRevision(catalog.revision);
    setDraft(previous => {
      const result = new Map(previous);
      if (next) result.set(position, next); else result.delete(position);
      return result;
    });
  }
  function reset(id: string) {
    setModel(id); setDraft(new Map()); setRevision(catalog.revision); saving.setError("");
  }
  const rows = positions.map(({ position, options }) => {
    const entry = draft.get(position);
    const candidate = options.find(item => item.key === entry?.key);
    const qty = entry && /^\d{1,7}$/.test(entry.quantity) ? Number(entry.quantity) : null;
    const validQuantity = qty !== null && qty >= 1 && qty <= 1000000;
    const price = unitPriceCents(entry?.price ?? "");
    const subtotal = validQuantity && price !== null ? BigInt(qty) * BigInt(price) : null;
    if (entry && candidate) {
      if (!validQuantity || (entry.price !== "" && price === null)) invalid = true;
      if (subtotal === null) incomplete++; else known += subtotal;
      if (validQuantity) lines.push({ partId: candidate.part.id, position, condition: candidate.condition, quantity: qty, unitPriceCents: price });
    }
    return <fieldset className="composition-position" key={position} disabled={saving.busy || stale}><legend>{position}</legend>
      <label>可选 PN<select aria-label={position + " 可选 PN"} value={entry?.key ?? ""} onChange={e => {
        const pick = options.find(item => item.key === e.target.value);
        setLine(position, pick ? { key: pick.key, quantity: String(pick.quantity ?? ""), price: "" } : undefined);
      }}><option value="">本次未选</option>{options.map(item => <option key={item.key} value={item.key}>{item.part.pn} · {item.part.name} · {item.condition || "适用配置未注明"}</option>)}</select></label>
      {entry && candidate && <><p className="list-secondary">适用配置：{candidate.condition || "未注明"} · 依据：{candidate.sources.join("、") || "未注明"}</p>
        <div className="composition-values"><label>用量<input aria-label={position + " 用量"} type="text" inputMode="numeric" value={entry.quantity} maxLength={7} placeholder="待填写" onChange={e => setLine(position,{ ...entry, quantity: e.target.value })} /></label>
        <label>参考单价（元）<input aria-label={position + " 参考单价（元）"} type="text" inputMode="decimal" maxLength={11} value={entry.price} placeholder="待询价" onChange={e => setLine(position,{ ...entry, price: e.target.value })} /></label>
        <span>小计 <strong>{subtotal === null ? "待核实" : money(subtotal)}</strong></span></div>
        {!validQuantity && <p className="list-secondary">请填写 1 至 1,000,000 的整数用量。</p>}
        {entry.price !== "" && price === null && <p className="error-text">单价支持 0 至 99,999,999.99 元，最多两位小数。</p>}</>}
    </fieldset>;
  });
  const selected = draft.size;
  async function download() {
    if (!exportWorkbook || !model || !selected || invalid || stale || lines.length !== selected) return;
    const controller = new AbortController(); request.current = controller;
    const blob = await exportWorkbook({ modelIds: [model.id], composition: lines, expectedRevision: catalog.revision, includeImages }, controller.signal);
    if (!controller.signal.aborted) downloadExcel(blob, "整机配置估价.xlsx");
  }
  return <Dialog title="整机组合与估价" wide onClose={onClose}><div className="ppe-body ppe-fields">
    <label>机型<select value={model?.id ?? ""} disabled={saving.busy} onChange={e => reset(e.target.value)}><option value="">选择机型</option>{catalog.models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</select></label>
    {model && <><p>按本次配置选择各部位的 PN，并核对适用条件。每个部位可留空；参考价仅计算所选部件。</p>
      {!positions.length && <p>暂时没有已确认安装部位的备件。可在机型归属中核对并补充部位。</p>}{rows}</>}
    {stale && <p role="alert">目录已更新，请重新核对本次组合。 <button type="button" className="btn" onClick={() => reset(modelId)}>重新选择</button></p>}
    {model && selected > 0 && !stale && <div className="composition-totals" aria-live="polite"><span>已选 {selected} 个部位，共 {positions.length} 个有依据的部位</span>
      {incomplete > 0 ? <><strong>所选配置参考价：待核实</strong><span>已知小计 {money(known)}，还有 {incomplete} 项待补用量或单价。</span></> : <strong>所选配置参考价 {money(known)}</strong>}</div>}
    {exportWorkbook && selected > 0 && <label className="pool-check"><input type="checkbox" checked={includeImages} disabled={saving.busy} onChange={e => setImages(e.target.checked)} />嵌入 PN 缩略图</label>}
    {saving.error && <p role="alert">{saving.error}</p>}
  </div><footer className="ppe-footer"><button className="btn" onClick={onClose}>关闭</button>
    {exportWorkbook && <button className="btn primary" disabled={saving.busy || stale || invalid || !model || !selected || lines.length !== selected} onClick={() => void saving.submit(download, () => {})}>{saving.busy ? "正在导出…" : "导出组合 Excel"}</button>}
  </footer></Dialog>;
}
