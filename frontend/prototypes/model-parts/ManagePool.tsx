import { useEffect, useMemo, useState } from "react";
import type { EditorProps } from "./Editors";
import { Dialog } from "./Editors";
import { statusCode, useSubmission } from "./editorRequests";
import { validGroupName } from "./partGroups";
import { validMembershipVersion, type ManagementAction, type VersionedItem } from "./operations";
import type { Machine, Member } from "./types";

export const managementLabels = {
  group: "设置分组",
  rename: "改池名", archive: "删除池", merge: "合并池", copy: "复制池", split: "拆分池",
  add: "批量加入其他池", move: "批量移动", remove: "批量移出", annotate: "编辑归属",
} as const;
export type ManagementKind = keyof typeof managementLabels;

export function ManagePool({ kind, model, targetId, chosen, state, commit, onSaved, onClose }: EditorProps & {
  kind: ManagementKind; model: Machine; targetId?: string; chosen: Member[];
}) {
  const [opened] = useState(state);
  const revision = opened.revision;
  const [target, setTarget] = useState(targetId ?? "");
  const [name, setName] = useState(kind === "rename" ? model.name : "");
  const [groupChoice, setGroupChoice] = useState("new");
  const [brand, setBrand] = useState(model.brand);
  const [keepSource, setKeepSource] = useState(false);
  const originalNote = chosen[0]?.note ?? "";
  const [note, setNote] = useState(originalNote);
  const [evidence, setEvidence] = useState(chosen[0]?.evidence ?? []);
  const [quantity, setQuantity] = useState(chosen[0]?.quantity?.toString() ?? "");
  const [preview, setPreview] = useState(false);
  const [groupConflict, setGroupConflict] = useState(false);
  const saving = useSubmission();
  const all = state.members.filter(m => m.modelId === model.id);
  const selection = chosen;
  const groupNames = useMemo(() => {
    if (kind !== "group") return [];
    const names = opened.members.flatMap(m => m.modelId === model.id && m.groupName ? [m.groupName] : []);
    return [...new Set(names)].sort((a, b) => a.localeCompare(b, "zh-CN"));
  }, [opened, model.id, kind]);
  const groupName = groupChoice === "new" ? name.trim() : groupChoice === "auto" ? null : groupChoice.slice(4);
  const duplicateName = groupChoice === "new" && groupNames.includes(name.trim());
  const invalidName = groupChoice === "new" && name !== "" && !validGroupName(name);
  const groupChanged = selection.some(m => (m.groupName ?? null) !== groupName);
  const items: VersionedItem[] = selection.map(m => ({ partId: m.partId, expectedMembershipVersion: m.membershipVersion ?? "" }));
  const needsTarget = kind === "add" || kind === "move" || kind === "merge";
  const needsName = kind === "rename" || kind === "copy" || kind === "split";
  const needsItems = !["rename", "archive", "merge"].includes(kind);
  const destination = state.models.find(m => m.id === target && m.id !== model.id);
  const destIds = new Set(state.members.filter(m => m.modelId === target).map(m => m.partId));
  const duplicate = (kind === "merge" ? all : selection).filter(m => destIds.has(m.partId)).length;
  const pendingCount = state.pending.filter(row => row.modelId === model.id).length;
  const selectionChanged = needsItems && state !== opened && (() => {
    const sourceVersions = new Map(all.map(member => [member.partId, member.membershipVersion]));
    const targetVersions = (members: Member[]) => new Map(members.filter(m => m.modelId === target).map(m => [m.partId, m.membershipVersion]));
    const originalTargets = targetVersions(opened.members), currentTargets = targetVersions(state.members);
    return selection.some(m => m.membershipVersion !== sourceVersions.get(m.partId) || needsTarget && (
      originalTargets.has(m.partId) !== currentTargets.has(m.partId) || originalTargets.get(m.partId) !== currentTargets.get(m.partId)));
  })();
  // 主档合并后又撤销时，目录修订号可能不变。已经失效的预览不能随旧归属版本复现。
  useEffect(() => {
    if (kind === "group" && (selectionChanged || state.revision !== revision)) setGroupConflict(true);
  }, [kind, selectionChanged, state.revision, revision]);
  const staleMessage = state.revision !== revision ? "目录已更新，请关闭后重新选择。"
    : selectionChanged || groupConflict ? "所选备件的归属已变化，请关闭后重新选择。" : "";
  const saveMessage = groupConflict && saving.error && !/刷新.*重新选择/.test(saving.error)
    ? saving.error + " 请刷新清单后重新选择。" : saving.error;
  const ready = !selectionChanged && state.revision === revision && (!needsTarget || destination) && (!needsName || name.trim()) &&
    (kind !== "group" || (!groupConflict && groupName !== "" && groupChanged && !duplicateName && !invalidName)) &&
    (!(kind === "copy" || kind === "split") || brand.trim()) && (kind !== "rename" || name.trim() !== model.name) &&
    (!needsItems || (items.length > 0 && items.length <= 1000 && items.every(item => validMembershipVersion(item.expectedMembershipVersion)))) &&
    (kind !== "annotate" || items.length === 1 && (quantity === "" || Number.isSafeInteger(+quantity) && +quantity >= 1 && +quantity <= 2147483647));
  function build(): ManagementAction {
    const modelId = model.id;
    switch (kind) {
      case "group": return { action: kind, modelId, items, groupName };
      case "rename": return { action: kind, modelId, name: name.trim() };
      case "archive": return { action: kind, modelId };
      case "merge": return { action: kind, modelId, targetModelId: target };
      case "copy": return { action: kind, modelId, name: name.trim(), brand: brand.trim(), items };
      case "split": return { action: kind, modelId, name: name.trim(), brand: brand.trim(), items, keepSource };
      case "annotate": return { action: kind, modelId, ...items[0], quantity: quantity === "" ? null : +quantity, ...(note !== originalNote ? { note: note.trim() } : {}), ...(JSON.stringify(evidence) === JSON.stringify(chosen[0]?.evidence) ? {} : { evidence }) };
      default: return { action: "transfer", mode: kind, modelId, ...(needsTarget ? { targetModelId: target } : {}), items };
    }
  }
  return <Dialog title={managementLabels[kind]} subtitle={model.name} onClose={() => { if (!saving.busy) onClose(); }}>
    <form className="ppe-form" onSubmit={e => {
      e.preventDefault(); if (!ready) return;
      if (!preview) { setPreview(true); return; }
      const message = kind === "group"
        ? (groupName ? `已将 ${items.length} 个 PN 加入「${groupName}」` : `已将 ${items.length} 个 PN 恢复为自动分类`)
        : managementLabels[kind] + "已完成";
      void saving.submit(() => commit(build(), revision), result => onSaved(message, result.modelId), cause => {
        if (kind === "group" && statusCode(cause) === 409) setGroupConflict(true);
      });
    }}><div className="ppe-body ppe-fields">
      <fieldset disabled={preview || saving.busy} className="pool-fields">
        {kind === "group" && <>
          <label>目标分组<select value={groupChoice} onChange={e => setGroupChoice(e.target.value)}>
            <option value="new">新建自定义组</option>
            {groupNames.length > 0 && <optgroup label="加入已有组">{groupNames.map(g =>
              <option key={g} value={"use:" + g}>{g}</option>)}</optgroup>}
            <option value="auto">恢复自动分类</option>
          </select></label>
          {groupChoice === "new" && <label>新组名称<input required data-dialog-focus placeholder="例如，扩展套件" value={name} onChange={e => setName(e.target.value)} /></label>}
          {duplicateName && <span role="alert">本机型已有同名组，请在目标分组中选择它。</span>}
          {invalidName && <span role="alert">组名须包含可见字符，限 64 个字符，不能包含换行、控制符或 Excel 不支持的字符。</span>}
          {!groupChanged && <span>所选备件已在此分组中。</span>}
          <small className="ppe-help">只调整当前机型。每个 PN 只能加入一个自定义组，移走最后一项后，空组会自动消失。</small>
        </>}
        {needsTarget && <label>目标池<select required value={target} onChange={e => setTarget(e.target.value)}><option value="">选择目标池</option>
          {state.models.filter(m => m.id !== model.id).map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</select></label>}
        {(kind === "copy" || kind === "split") && <label>品牌<input required value={brand} maxLength={128} onChange={e => setBrand(e.target.value)} /></label>}
        {needsName && <label>新池名称<input required value={name} maxLength={192} onChange={e => setName(e.target.value)} /></label>}
        {kind === "split" && <label className="pool-check"><input type="checkbox" checked={keepSource} onChange={e => setKeepSource(e.target.checked)} />在原池保留所选备件</label>}
        {kind === "annotate" && <><label>整机标准用量<input type="number" min={1} step={1} value={quantity} placeholder="未填写" onChange={e => setQuantity(e.target.value)} /></label>
          {evidence.map((row, index) => <fieldset className="pool-fields" key={index}><legend>适用明细 {index + 1}</legend><small>来源 {row.source || "待补充"} · 原号 {row.rawPns.join("、") || "待补充"}</small>
            <label>安装位置<input maxLength={512} value={row.position} onChange={e => setEvidence(old => old.map((v,i) => i === index ? { ...v, position: e.target.value } : v))} /></label>
            <label>适用配置<input maxLength={512} value={row.condition} onChange={e => setEvidence(old => old.map((v,i) => i === index ? { ...v, condition: e.target.value } : v))} /></label></fieldset>)}
          <label>归属备注<textarea value={note} maxLength={2048} rows={3} onChange={e => setNote(e.target.value)} /></label></>}
      </fieldset>
      {kind === "archive" && <p>「{model.name}」将移入回收站，含 {all.length} 个 PN 和 {pendingCount} 条待核记录。可在回收站恢复。</p>}
      {kind === "merge" && <p>将 {all.length} 个 PN 和 {pendingCount} 条待核记录并入目标池，原池将归档。{destination && `其中 ${duplicate} 个 PN 在两池重复。`}</p>}
      {kind === "copy" && <p>将所选的 {items.length} 个 PN 复制到新池，适用性需在新池核对。</p>}
      {kind === "group" && <GroupSummary state={opened} members={selection} target={preview ? groupName : undefined} />}
      {needsItems && kind !== "copy" && kind !== "group" && <p>本次处理 {items.length} 个 PN。{destination && `目标池已有 ${duplicate} 个。`}</p>}
      {needsItems && items.length > 1000 && <p role="alert">一次最多处理 1,000 条，请缩小选择范围。</p>}
      {staleMessage && !(groupConflict && saveMessage) && <p role="alert">{staleMessage}</p>}
      {saveMessage && <p role="alert">{saveMessage}</p>}
    </div><footer className="ppe-footer">{preview && <button type="button" className="btn" disabled={saving.busy} onClick={() => setPreview(false)}>返回修改</button>}
      <button type="button" className="btn" disabled={saving.busy} onClick={onClose}>取消</button>
      <button type="submit" className={"btn " + (preview && ["archive", "remove", "merge"].includes(kind) ? "danger" : "primary")} disabled={!ready || saving.busy}>{saving.busy ? "正在保存…" : preview ? "确认" + managementLabels[kind] : "核对变更"}</button>
    </footer></form></Dialog>;
}

function GroupSummary({ state, members, target }: { state: EditorProps["state"]; members: Member[]; target?: string | null }) {
  const parts = useMemo(() => new Map(state.parts.map(p => [p.id, p])), [state]);
  return <section className="group-summary">
    <strong>已选 {members.length} 个 PN{target !== undefined && (target ? "，将加入「" + target + "」" : "，将恢复自动分类")}</strong>
    <ul className="pool-list">{members.map(m => {
      const part = parts.get(m.partId);
      return <li key={m.partId}><code>{part?.pn}</code><span>{part?.category}</span>
        <small>{m.groupName ? "原组 · " + m.groupName : "自动分类"}</small>
      </li>;
    })}</ul>
  </section>;
}
