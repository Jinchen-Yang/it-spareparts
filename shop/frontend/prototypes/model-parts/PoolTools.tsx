import { useEffect, useMemo, useRef, useState } from "react";
import { Dialog } from "./Editors";
import { errorText, statusCode, useSubmission } from "./editorRequests";
import { membershipSnapshots, useMembershipSelection } from "./useMembershipSelection";
import { downloadExcel } from "./downloadExcel";
import { validGroupName } from "./partGroups";
import type { Catalog, Member, SearchResult } from "./types";
import { validMembershipVersion, type Commit } from "./operations";
import type { ArchivedPool, ExportInput, HistoryEntry, PoolServices } from "./poolServices";

function applicability(member?: Member) {
  const variants = new Map<string, { position: string; condition: string }>();
  for (const { position, condition } of member?.evidence ?? []) {
    variants.set(JSON.stringify([position, condition]), { position, condition });
  }
  return variants;
}

export function ComparePools({ catalog, scope, onClose, transfer }: {
  catalog: Catalog; scope: string; onClose: () => void;
  transfer?: (modelId: string, targetId: string, rows: Member[]) => void;
}) {
  const [left, setLeft] = useState(scope || catalog.models[0]?.id || "");
  const [right, setRight] = useState(catalog.models.find(model => model.id !== left)?.id || "");
  const [filter, setFilter] = useState("all");
  const groups = ["两池共有", "仅左池", "仅右池"];
  const { leftMembers, rightMembers, rows, selectable } = useMemo(() => {
    const leftMembers = new Map(catalog.members.filter(m => m.modelId === left).map(m => [m.partId, m]));
    const rightMembers = new Map(catalog.members.filter(m => m.modelId === right).map(m => [m.partId, m]));
    const bothPoolsExist = left !== right && [left, right].every(id => catalog.models.some(model => model.id === id));
    const rows = catalog.parts.filter(part => leftMembers.has(part.id) || rightMembers.has(part.id)).map(part => {
      const leftValues = applicability(leftMembers.get(part.id));
      const rightValues = applicability(rightMembers.get(part.id));
      const group = !leftMembers.has(part.id) ? "仅右池" : rightMembers.has(part.id) ? "两池共有" : "仅左池";
      const differs = group !== "两池共有" || leftValues.size !== rightValues.size || [...leftValues.keys()].some(key => !rightValues.has(key));
      return { part, group, differs, leftValues, rightValues };
    });
    const diffIds = new Set(rows.filter(row => row.differs).map(row => row.part.id));
    const selectable = bothPoolsExist ? membershipSnapshots([...leftMembers.values(), ...rightMembers.values()], diffIds) : new Map<string, string>();
    return { leftMembers, rightMembers, rows, selectable };
  }, [catalog, left, right]);
  const { checked: picked, toggle, clear, warning } = useMembershipSelection(catalog.revision, selectable);
  const visible = rows.filter(row => filter === "all" || (filter === "diff" ? row.differs : row.group === filter));
  const chosen = visible.filter(row => row.differs && picked.has(row.part.id));
  const fromLeft = chosen.flatMap(row => leftMembers.get(row.part.id) ?? []);
  const fromRight = chosen.flatMap(row => rightMembers.get(row.part.id) ?? []);
  const options = catalog.models.map(model => <option key={model.id} value={model.id}>{model.name}</option>);
  function change(value: string, update: (value: string) => void) { update(value); clear(); }
  return <Dialog title="对比机型池" wide onClose={onClose}>
    <div className="ppe-body ppe-fields"><div className="pool-filters">
      <label>左池<select value={left} onChange={e => change(e.target.value, setLeft)}>{options}</select></label>
      <label>右池<select value={right} onChange={e => change(e.target.value, setRight)}>{options}</select></label>
      <label>显示范围<select value={filter} onChange={e => change(e.target.value, setFilter)}><option value="all">全部</option>
        <option value="diff">仅看差异</option>{groups.map(group => <option key={group}>{group}</option>)}</select></label>
    </div>
    {warning && <p role="status">{warning}</p>}
    {left && right && left !== right ? <>
      <p>{groups.map(group => group + " " + rows.filter(row => row.group === group).length).join(" · ")}</p>
      {transfer && <div className="pool-toolbar"><button className="btn" disabled={!fromLeft.length} onClick={() => transfer(left, right, fromLeft)}>将所选左池差异加入右池</button>
        <button className="btn" disabled={!fromRight.length} onClick={() => transfer(right, left, fromRight)}>将所选右池差异加入左池</button></div>}
      {!visible.length && <p>当前范围没有备件。</p>}
      <ul className="pool-list">{visible.map(({ part, group, differs, leftValues, rightValues }) => <li key={part.id}>
        {transfer && differs && <input type="checkbox" aria-label={"选择差异 " + part.pn} checked={picked.has(part.id)} disabled={!selectable.has(part.id)} onChange={e => toggle([part.id], e.target.checked)} />}
        <code>{part.pn}</code> {part.name}<small>{group}{group === "两池共有" && differs && " · 位置或配置不同"}</small>
        {differs && <dl className="pool-compare-values">{([{ side: "左池", variants: leftValues }, { side: "右池", variants: rightValues }]).map(({ side, variants }) => {
          if (!variants.size) return null;
          return <div key={side}><dt>{side}</dt><dd>{[...variants.entries()].map(([key, value]) =>
            <div key={key}>{value.position || "位置待补"} · {value.condition || "配置待补"}</div>)}</dd></div>;
        })}</dl>}
      </li>)}</ul>
    </> : <p>请选择两个不同的机型池。</p>}</div>
  </Dialog>;
}

function validExportField(value: unknown): value is string {
  return typeof value === "string" && Array.from(value).length <= 256;
}

function validExportId(value: unknown): value is string {
  return validExportField(value) && !!value.trim();
}

function exportMemberKeys(catalog: Catalog, members: Member[], filtered: boolean) {
  // 旧目录按勾选 PN 导出时不传 memberKeys，筛选导出只传机型和 PN 编号。
  if (!catalog.members.some(m => "groupName" in m) && !catalog.parts.some(p => "majorCategory" in p)) {
    return filtered ? members.map(({ modelId, partId }) => ({ modelId, partId })) : undefined;
  }
  const parts = new Map(catalog.parts.map(part => [part.id, part]));
  return members.map(({ modelId, partId, membershipVersion, groupName }) => {
    const part = parts.get(partId);
    // 分类按目录原值核对，空串只在展示时回退为其他分类或“未分类”。
    if (!validExportId(modelId) || !validExportId(partId) || !validMembershipVersion(membershipVersion)
      || !validExportField(part?.majorCategory) || !validExportField(part.category)
      || groupName !== null && (typeof groupName !== "string" || groupName !== groupName.trim() || !validGroupName(groupName))) {
      throw new Error("归属或分组信息不完整，请刷新后重新选择。");
    }
    return { modelId, partId, membershipVersion, groupName, majorCategory: part.majorCategory, category: part.category };
  });
}

function changedExportRows(original: SearchResult[], current: SearchResult[]) {
  if (original === current) return false;
  return original.length !== current.length || original.some(({ part, members }, index) => {
    const row = current[index];
    return row.part.id !== part.id || row.part.majorCategory !== part.majorCategory || row.part.category !== part.category
      || row.members.length !== members.length || members.some((member, i) => {
        const now = row.members[i];
        return now.modelId !== member.modelId || now.membershipVersion !== member.membershipVersion || now.groupName !== member.groupName;
      });
  });
}

export function ExportPool({ catalog, scope, visible, pendingIds, selected, exportWorkbook, onClose }: {
  catalog: Catalog; scope: string; visible: SearchResult[]; pendingIds: string[]; selected: string[];
  exportWorkbook: NonNullable<PoolServices["exportWorkbook"]>; onClose: () => void;
}) {
  const [range, setRange] = useState(selected.length ? "selected" : "filtered");
  const [conflict, setConflict] = useState(false);
  const [opened] = useState({ revision: catalog.revision, scope, visible, count: selected.length });
  // 目录刷新时，主档合并和分类变化可能不会推进机型池修订号。
  const stale = opened.scope !== scope || opened.revision !== catalog.revision
    || (range === "selected" || range === "filtered") && changedExportRows(opened.visible, visible)
    || range === "selected" && selected.length !== opened.count;
  const [models, setModels] = useState<string[]>(scope ? [scope] : []);
  const [includeImages, setImages] = useState(false);
  const controller = useRef<AbortController>();
  const saving = useSubmission();
  useEffect(() => () => controller.current?.abort(), [controller]);
  async function download() {
    if (stale || conflict) return;
    const modelIds = range === "multi" ? models : scope ? [scope] : catalog.models.map(m => m.id);
    const input: ExportInput = { modelIds, includeImages, expectedRevision: catalog.revision };
    if (range === "selected" || range === "filtered") {
      const filtered = range === "filtered";
      input.partIds = filtered ? visible.map(row => row.part.id) : selected;
      input.pendingIds = filtered ? pendingIds : [];
      // 勾选按 PN 导出全部相关机型，只有筛选导出才限于实际命中的归属。
      const selectedIds = new Set(selected);
      const members = filtered ? visible.flatMap(row => row.members)
        : catalog.members.filter(m => (!scope || m.modelId === scope) && selectedIds.has(m.partId));
      if (members.length + input.pendingIds.length > 50000) throw new Error("本次导出超过 50000 条明细，请分池导出。");
      const keys = exportMemberKeys(catalog, members, filtered);
      if (keys) input.memberKeys = keys;
    }
    if (new TextEncoder().encode(JSON.stringify(input)).byteLength > 10 * 1024 * 1024) {
      throw new Error("本次导出请求超过 10 MiB，请缩小筛选范围或分池导出。");
    }
    const request = new AbortController(); controller.current = request;
    const blob = await exportWorkbook(input, request.signal);
    if (request.signal.aborted) return;
    downloadExcel(blob, "整机备件池.xlsx");
  }
  return <Dialog title="导出 Excel" onClose={onClose}><form className="ppe-form" onSubmit={e => {
    e.preventDefault();
    void saving.submit(download, onClose, cause => {
      // 文件接口的错误详情可能被浏览器作为 Blob 返回。
      if (statusCode(cause) === 409) setConflict(true);
    });
  }}>
    <div className="ppe-body ppe-fields"><label>导出范围<select value={range} disabled={saving.busy} onChange={e => setRange(e.target.value)}>
      <option value="selected" disabled={!selected.length}>已勾选的 PN（{selected.length}）</option><option value="filtered">当前筛选结果（{visible.length + pendingIds.length}）</option><option value="pool">{scope ? "当前机型池全部记录" : "全部机型池"}</option>
      <option value="multi">勾选多个机型池</option>
    </select></label>{(range === "multi") && <fieldset className="pool-fields"><legend>选择机型</legend>
      {catalog.models.map(m => <div className="pool-filters" key={m.id}><label className="pool-check"><input type="checkbox" checked={models.includes(m.id)} disabled={saving.busy} onChange={e => setModels(e.target.checked ? [...models, m.id] : models.filter(id => id !== m.id))} />{m.name}</label>
      </div>)}</fieldset>}
      <label className="pool-check"><input type="checkbox" checked={includeImages} disabled={saving.busy} onChange={e => setImages(e.target.checked)} />嵌入 PN 缩略图</label>
    {conflict ? <p role="alert">目录或分组已更新，请关闭弹窗，刷新清单后重新选择导出范围。</p>
      : stale ? <p role="alert">{range === "selected" ? "勾选已失效" : "导出范围已变化"}，请重新选择。</p>
      : saving.error && <p role="alert">{saving.error}</p>}</div>
    <footer className="ppe-footer"><button type="button" className="btn" onClick={onClose}>取消</button>
      <button className="btn primary" disabled={saving.busy || stale || conflict || range === "multi" && !models.length || range === "selected" && !selected.length}>{saving.busy ? "正在生成…" : "下载 Excel"}</button>
    </footer></form></Dialog>;
}

const actionNames: Record<string, string> = { create: "新建", import: "导入", resolve: "核对", remove: "移出", rename: "改名", archive: "删除", restore: "恢复", transfer: "批量调整", merge: "合并", copy: "复制", split: "拆分", annotate: "编辑归属", group: "设置分组" };
export function PoolRecords({ kind, services, catalog, onClose, commit, saved }: { kind: "archives" | "history"; services: PoolServices; catalog: Catalog; onClose: () => void; commit: Commit; saved: (message: string, id?: string) => void }) {
  const [data, setData] = useState<{ archived?: ArchivedPool[]; history?: HistoryEntry[] }>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [restore, setRestore] = useState<{ id: string; revision: number }>();
  const saving = useSubmission();
  useEffect(() => {
    const controller = new AbortController(); setError(""); setData(undefined);
    async function read() {
      if (kind === "archives" && services.archives) return { archived: (await services.archives(controller.signal)).items };
      if (kind === "history" && services.history) return { history: (await services.history(controller.signal)).items };
      throw new Error("当前账号无法读取记录。");
    }
    void read().then(value => { if (!controller.signal.aborted) setData(value); }).catch(e => { if (!controller.signal.aborted) setError(errorText(e)); });
    return () => controller.abort();
  }, [kind, services, attempt]);
  return <Dialog title={kind === "archives" ? "池回收站" : "操作记录"} onClose={() => { if (!saving.busy) onClose(); }}><div className="ppe-body">
    {error ? <p role="alert">{error} <button className="btn" onClick={() => setAttempt(n => n + 1)}>重试</button></p> : !data ? <p role="status">正在加载…</p> : null}
    {data?.archived && (!data.archived.length ? <p>回收站为空。</p> : <ul className="pool-list">{data.archived.map(m => <li key={m.id}>{m.name} <small>{m.brand}</small>
      {restore?.id === m.id ? <button className="btn" disabled={saving.busy || restore.revision !== catalog.revision} onClick={() => void saving.submit(() => commit({ action: "restore", modelId: m.id }, restore.revision), () => saved("已恢复 " + m.name, m.id))}>确认恢复</button> : <button className="btn" disabled={saving.busy} onClick={() => setRestore({ id: m.id, revision: catalog.revision })}>恢复</button>}</li>)}</ul>)}
    {data?.history && (!data.history.length ? <p>暂无操作记录。</p> : <ul className="pool-list">{data.history.map(row => <li key={row.id}><strong>{actionNames[row.action] || row.action}</strong> {row.actor}
      {row.modelId && <span>{catalog.models.find(m => m.id === row.modelId)?.name || "池 #" + row.modelId}</span>}
      {row.targetModelId && <span>→ {catalog.models.find(m => m.id === row.targetModelId)?.name || "池 #" + row.targetModelId}</span>}
      {row.partIds?.length ? <span>{row.partIds.map(id => catalog.parts.find(p => p.id === id)?.pn || "#" + id).join("、")}</span> : null}<small>{new Date(row.createdAt).toLocaleString("zh-CN")}</small></li>)}</ul>)}
    {saving.error && <p role="alert">{saving.error}</p>}
  </div></Dialog>;
}
