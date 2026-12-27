import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApartmentOutlined, AppstoreOutlined, CheckCircleOutlined, CloseOutlined,
  FileSearchOutlined, FolderOpenOutlined, HddOutlined, PlusOutlined, SearchOutlined,
} from "@ant-design/icons";
import type { ReactNode } from "react";
import type { Commit, Examples, FindCandidates } from "./operations";
import { Dialog, ModelEditor, PendingEditor } from "./Editors";
import { ImportEditor } from "./ImportEditor";
import { searchCatalog } from "./domain.ts";
import { groupPage, groupParts, type PartGroup } from "./partGroups";
import { EmptyResults, PartDetail, PendingList, ResultTable, shortModel } from "./Results";
import type { Catalog, Machine } from "./types.ts";

import { ManagePool, managementLabels, type ManagementKind } from "./ManagePool";
import { membershipSnapshots, useMembershipSelection } from "./useMembershipSelection";
import { PoolGuide } from "./PoolGuide";
import { Composition } from "./Composition.tsx";
import { ComparePools, ExportPool, PoolRecords } from "./PoolTools";
import type { PoolServices } from "./poolServices";
import type { Member } from "./types";

type Overlay = { kind: "manage"; operation: ManagementKind; members: Member[]; targetId?: string; fromId?: string } | {kind: "guide" | "compose" | "compare" | "export" | "archives" | "history"} | { kind: "new" | "pick" } | { kind: "import" | "review" | "detail"; id: string };

function initialView(catalog: Catalog, defaultModel = "") {
  const url = new URLSearchParams(window.location.hash.slice(1));
  const target = url.get("model") ?? defaultModel;
  return {
    modelId: catalog.models.some(model => model.id === target) ? target : "",
    q: url.get("q") ?? "", pendingQ: url.get("pendingQ") ?? "", category: url.get("category") ?? "",
    groupKeys: new Set(url.getAll("group").filter(Boolean)),
    tab: url.get("view") === "pending" ? "pending" as const : "members" as const,
  };
}

function GroupFilter({ groups, selected, change }: {
  groups: PartGroup[]; selected: Set<string>; change: (keys: Set<string>) => void;
}) {
  const options = new Map(groups.map(g => [g.key, { name: g.name, custom: g.custom, count: g.rows.length }]));
  // 叠加搜索或类别条件后，即使某个已选组暂时没有结果，仍可单独取消它。
  for (const key of selected) {
    if (!options.has(key)) options.set(key, { name: key.replace(/^(auto|custom):/, ""), custom: key.startsWith("custom:"), count: 0 });
  }
  if (!options.size) return null;
  return <div className="group-filter" role="group" aria-label="清单分组">
    <div className="group-filter-title"><span>清单分组</span>
      <button type="button" aria-pressed={!selected.size} onClick={() => { if (selected.size) change(new Set()); }}>全选展示</button>
    </div>
    <div className="group-options">
      {Array.from(options, ([key, option]) => <label key={key} className={selected.has(key) ? "selected" : ""}>
        <input type="checkbox" checked={selected.has(key)} onChange={event => {
          const next = new Set(selected);
          if (event.target.checked) next.add(key); else next.delete(key);
          change(next);
        }} />
        <span>{option.custom && <small>自定义</small>}{option.name}</span><b>{option.count}</b>
      </label>)}
    </div>
  </div>;
}

function Directory({ models, members, selected, select }: {
  models: Machine[]; members: Catalog["members"]; selected: string; select: (value: string) => void;
}) {
  const counts = new Map<string, number>();
  for (const m of members) counts.set(m.modelId, (counts.get(m.modelId) ?? 0) + 1);
  return <aside className="directory" aria-label="机型目录">
    <div className="directory-title"><strong>机型目录</strong><span>{models.length} 款</span></div>
    <button className={"directory-all" + (selected === "" ? " selected" : "")} aria-current={selected === "" ? "true" : undefined} onClick={() => select("")}>
      <AppstoreOutlined aria-hidden="true" /> <span>全部机型</span></button>
    <div className="model-list">{models.map(m => <button key={m.id} className={"model-item" + (m.id === selected ? " selected" : "")}
      aria-current={m.id === selected ? "true" : undefined} title={m.name} onClick={() => select(m.id)}>
      <HddOutlined aria-hidden="true" /><span><strong>{shortModel(m)}</strong><small>{m.brand}</small></span><b>{counts.get(m.id) ?? 0}</b>
    </button>)}</div>
    <label className="mobile-model">机型范围<select aria-label="机型范围" value={selected} onChange={e => select(e.target.value)}>
      <option value="">全部机型</option>{models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}
    </select></label>
  </aside>;
}

function SearchBox({ query, setQuery, placeholder, label }: {
  query: string; setQuery: (value: string) => void; placeholder: string; label: string;
}) {
  const [draft, setDraft] = useState(query);
  const composing = useRef(false);
  useEffect(() => { if (!composing.current) setDraft(query); }, [query]);
  return <div className="search-box"><SearchOutlined aria-hidden="true" />
    <input type="text" autoComplete="off" spellCheck={false} aria-label={label} placeholder={placeholder} value={draft} maxLength={250}
      onCompositionStart={() => { composing.current = true; }}
      onCompositionEnd={e => { composing.current = false; setQuery(e.currentTarget.value); }}
      onChange={e => { setDraft(e.target.value); if (!composing.current) setQuery(e.target.value); }} />
    {draft && <button type="button" aria-label={"清空" + label} className="clear-input" onClick={() => { setDraft(""); setQuery(""); }}><CloseOutlined aria-hidden="true" /></button>}
  </div>;
}

interface WorkbenchProps {
  catalog: Catalog;
  services?: PoolServices;
  commit: Commit;
  canMaintain: boolean;
  requireMembershipVersion?: boolean;
  findCandidates?: FindCandidates;
  maintenanceUrl?: string | null;
  examples?: Examples;
  header?: ReactNode;
  noticeBar?: ReactNode;
  toolbar?: ReactNode;
}

function maintenanceLink(base: string | null | undefined, context: URLSearchParams) {
  if (!base) return undefined;
  try {
    const target = new URL(base, window.location.href);
    if (!["https:", "http:"].includes(target.protocol) || target.username || target.password) return undefined;
    target.search = "";
    target.hash = context.toString();
    return target.href;
  } catch { return undefined; }
}

export default function Workbench({ catalog, services, commit, canMaintain, requireMembershipVersion = false, findCandidates, maintenanceUrl, examples, header, noticeBar, toolbar }: WorkbenchProps) {
  const [view, setView] = useState(() => initialView(catalog, examples?.defaultModel));
  const [page, setPage] = useState(0);
  const [overlay, setOverlay] = useState<Overlay | null>(null);
  const [target, setTarget] = useState("");
  const [notice, setNotice] = useState("");
  const selected = catalog.models.find(m => m.id === view.modelId);
  const scope = selected?.id ?? "";
  const enhanced = catalog.version === 3;
  const groups = useMemo(() => {
    const rows = searchCatalog(catalog, { q: view.q, modelId: scope, category: view.category });
    return groupParts(rows, scope, Boolean(view.q.trim()));
  }, [catalog, view.q, scope, view.category]);
  const visibleGroups = useMemo(() => view.groupKeys.size ? groups.filter(g => view.groupKeys.has(g.key)) : groups, [groups, view.groupKeys]);
  const results = useMemo(() => visibleGroups.flatMap(g => g.rows), [visibleGroups]);
  const members = useMemo(() => catalog.members.filter(m => !scope || m.modelId === scope), [catalog.members, scope]);
  const canGroup = enhanced && canMaintain && Boolean(scope) && members.every(m => m.groupName !== undefined);
  const selectable = useMemo(() => membershipSnapshots(members, new Set(results.map(row => row.part.id))), [members, results]);
  const { checked: checkedIds, toggle, clear, warning: selectionWarning } = useMembershipSelection(catalog.revision, selectable);
  const pnCount = new Set(members.map(m => m.partId)).size;
  const categories = useMemo(() => {
    const ids = new Set(members.map(m => m.partId));
    const values = new Set(catalog.parts.filter(p => ids.has(p.id)).map(p => p.category));
    if (view.category) values.add(view.category);
    return [...values].filter(Boolean).sort((a, b) => a.localeCompare(b, "zh-CN"));
  }, [members, catalog.parts, view.category]);
  const pending = catalog.pending.filter(p => !scope || p.modelId === scope);
  const pendingTerms = view.pendingQ.normalize("NFKC").toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  const pendingResults = pending.filter(row => {
    const model = catalog.models.find(m => m.id === row.modelId);
    const fields = [row.rawPn, row.position, row.condition, row.source, model?.name, model?.brand, ...(model?.aliases ?? [])].join(" ").normalize("NFKC").toLocaleLowerCase();
    return pendingTerms.every(term => fields.includes(term));
  });
  const visibleCount = view.tab === "members" ? results.length : pendingResults.length;
  const pageSize = 50;
  const pages = Math.max(1, Math.ceil(visibleCount / pageSize));
  const currentPage = Math.min(page, pages - 1);
  const offset = currentPage * pageSize;
  const pageGroups = groupPage(visibleGroups, offset, pageSize);
  const selectablePageIds = pageGroups.flatMap(g => g.rows.map(row => row.part.id)).filter(id => selectable.has(id));
  function manage(operation: ManagementKind) {
    setOverlay({ kind: "manage", operation, members: members.filter(m => checkedIds.has(m.partId)) });
  }
  const managedModel = overlay?.kind === "manage" && overlay.fromId ? catalog.models.find(m => m.id === overlay.fromId) : selected;
  // 权限撤销、机型被归档或服务回退时丢弃旧操作，避免其恢复后自动重开并沿用旧勾选。
  useEffect(() => {
    if (overlay?.kind === "manage" && (!enhanced || !canMaintain || !managedModel || (overlay.operation === "group" && !canGroup))) {
      clear();
      setOverlay(null);
    }
  }, [overlay, enhanced, canMaintain, managedModel, canGroup, clear]);
  const detail = overlay?.kind === "detail" ? catalog.parts.find(p => p.id === overlay.id) : undefined;
  const review = overlay?.kind === "review" ? catalog.pending.find(p => p.id === overlay.id) : undefined;
  function update(params: Partial<typeof view>) { clear(); setPage(0); setView(old => ({ ...old, ...params })); }
  function switchModel(id: string, clean = false) {
    update({ modelId: id, pendingQ: "", groupKeys: new Set(), ...(clean ? { q: "", category: "", tab: "members" as const } : {}) });
    setOverlay(null);
  }
  function saved(message: string, modelId?: string) {
    if (modelId) switchModel(modelId, true);
    else setOverlay(null);
    setNotice(message);
  }
  function add() {
    if (scope) setOverlay({ kind: "import", id: scope });
    else if (catalog.models.length) { setTarget(catalog.models[0].id); setOverlay({ kind: "pick" }); }
    else setOverlay({ kind: "new" });
  }
  function resetQuery() { update({ q: "", category: "", groupKeys: new Set() }); }
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), 6500);
    return () => window.clearTimeout(timer);
  }, [notice]);
  const context = new URLSearchParams({ model: view.modelId || "all" });
  if (view.q) context.set("q", view.q);
  if (view.pendingQ) context.set("pendingQ", view.pendingQ);
  if (view.category) context.set("category", view.category);
  for (const key of view.groupKeys) context.append("group", key);
  if (view.tab !== "members") context.set("view", view.tab);
  const locationHash = "#" + context.toString();
  useEffect(() => {
    try { window.history.replaceState(window.history.state, "", locationHash); } catch { /* 浏览器可限制历史写入。 */ }
  }, [locationHash]);
  useEffect(() => {
    // 地址栏粘贴同一路径的分组链接或前进、后退时，宿主页不会重新挂载。
    const path = window.location.pathname;
    function followLink() {
      if (window.location.pathname !== path || window.location.hash === locationHash) return;
      if (overlay) {
        // 保持正在编辑或导出的机型和范围，避免把未完成的操作切换到另一机型。
        window.history.replaceState(window.history.state, "", locationHash);
        return;
      }
      clear();
      setPage(0);
      setView(initialView(catalog, examples?.defaultModel));
    }
    window.addEventListener("hashchange", followLink);
    return () => window.removeEventListener("hashchange", followLink);
  }, [catalog, clear, examples?.defaultModel, locationHash, overlay]);
  const maintenanceHref = !canMaintain && maintenanceLink(maintenanceUrl, context);
  const hasFilters = Boolean(view.q || view.category || view.groupKeys.size);
  const editorProps = { state: catalog, onClose: () => setOverlay(null), commit, onSaved: saved, findCandidates, readWorkbook: services?.readWorkbook, examples };
  return <div className="model-workbench">
    {header}
    <main className="workspace">
      <section className="page-heading"><div><h1>机型备件池</h1><p>查看机型的安装部位与可选 PN，组合配置并估算参考价。</p></div>
        <div className="pool-actions">{toolbar}
          {enhanced && services?.guideImages && <button type="button" className="btn" onClick={() => setOverlay({ kind: "guide" })}>使用指南</button>}
          {enhanced && catalog.models.length > 0 && <button className="btn" onClick={() => setOverlay({ kind: "compose" })}>组合与估价</button>}
          {enhanced && catalog.models.length > 1 && <button className="btn" onClick={() => setOverlay({ kind: "compare" })}>对比池</button>}
          {enhanced && canMaintain && services?.archives && <button className="btn" onClick={() => setOverlay({ kind: "archives" })}>回收站</button>}
          {enhanced && canMaintain && services?.history && <button className="btn" onClick={() => setOverlay({ kind: "history" })}>操作记录</button>}
          {enhanced && services?.exportWorkbook && <button className="btn" onClick={() => setOverlay({ kind: "export" })}>{checkedIds.size ? `导出已选 ${checkedIds.size} 项` : "导出 Excel"}</button>}
          {canMaintain && <button className="btn new-model" onClick={() => setOverlay({ kind: "new" })}><PlusOutlined aria-hidden="true" />新建机型</button>}
          {maintenanceHref && <a className="btn" href={maintenanceHref} referrerPolicy="no-referrer">在 itsp 维护</a>}
        </div></section>
      {noticeBar}
      {selectionWarning && <p role="status">{selectionWarning}</p>}
      <div className="workspace-grid">
        <Directory models={catalog.models} members={catalog.members} selected={scope} select={switchModel} />
        <section className="catalog-panel" aria-label="机型备件工作区">
          <header className="model-heading"><span className="model-symbol" aria-hidden="true">{selected ? <HddOutlined aria-hidden="true" /> : <ApartmentOutlined aria-hidden="true" />}</span>
            <div className="model-heading-text"><h2>{selected?.name || "全部机型"}</h2>
              <p>{selected ? [selected.brand, ...selected.aliases.slice(0, 3)].filter(Boolean).join(" · ") : "跨机型查询，按 PN 合并显示结果"}</p></div>
            {canMaintain && <button className="btn primary add-member" onClick={add}><PlusOutlined aria-hidden="true" />添加备件</button>}</header>
          {enhanced && canMaintain && selected && <details className="pool-manage" key={selected.id}><summary>管理池</summary><div className="pool-toolbar" aria-label="管理当前机型池">{(["rename", "merge", "archive"] as const).map(kind => <button type="button" key={kind} className="btn" disabled={kind === "merge" && catalog.models.length < 2} onClick={() => manage(kind)}>{managementLabels[kind]}</button>)}</div></details>}
          <div className="view-tabs" aria-label="清单视图"><button aria-pressed={view.tab === "members"} onClick={() => update({ tab: "members" })}>
            <FolderOpenOutlined aria-hidden="true" />备件清单 <span>{pnCount}</span></button>
            <button aria-pressed={view.tab === "pending"} onClick={() => update({ tab: "pending" })}>
              <FileSearchOutlined aria-hidden="true" />待核对 <span>{pending.length}</span></button></div>
          {view.tab === "members" ? <>
            <section className="query-tools" aria-label="融合查询">
              <SearchBox query={view.q} setQuery={q => update({ q })} label="融合查询" placeholder="搜索机型、PN、分组、部件、规格或来源" />
              <GroupFilter groups={groups} selected={view.groupKeys} change={groupKeys => update({ groupKeys })} />
              <div className="filter-row">
                <label>部件类别<select value={view.category} onChange={e => update({ category: e.target.value })}>
                  <option value="">全部类别</option>{categories.map(c => <option key={c}>{c}</option>)}</select></label>
                {hasFilters && <button className="bare small" onClick={resetQuery}>清除条件</button>}
                {examples && <details className="example-menu"><summary>查询示例</summary><div>
                  {examples.queries.map(example => <button key={example.title} onClick={e => {
                    update({ modelId: "", q: example.q, category: "", groupKeys: new Set() });
                    e.currentTarget.closest("details")?.removeAttribute("open");
                  }}><strong>{example.title}</strong><span>{example.caption}</span></button>)}
                </div></details>}
              </div>
            </section>
            <div className="results-meta" aria-live="polite"><span><b>{results.length}</b> 个备件 PN · <b>{visibleGroups.length}</b> 组</span><small>{hasFilters ? "符合当前查询条件" : !scope ? "选择机型可查看自定义组" : ""}</small></div>
            {enhanced && results.length > 0 && <div className="pool-toolbar" aria-label="选择备件">
              <label className="pool-check"><input type="checkbox" disabled={!selectablePageIds.length} checked={selectablePageIds.length > 0 && selectablePageIds.every(id => checkedIds.has(id))}
                onChange={e => toggle(selectablePageIds, e.target.checked)} />选本页</label>
              <button className="bare small" disabled={!selectable.size} onClick={() => toggle([...selectable.keys()], true)}>选全部筛选结果</button>
              {canGroup && <button className="btn group-trigger" disabled={!checkedIds.size} onClick={() => manage("group")}>
                <FolderOpenOutlined aria-hidden="true" />设置分组</button>}
              {canGroup && !checkedIds.size && <small className="list-secondary">勾选不同类别的配件即可建组</small>}
              {checkedIds.size > 0 && <><strong>已选 {checkedIds.size} 个 PN</strong><button className="bare small" onClick={clear}>清空选择</button>
                {canMaintain && scope && (["add", "move", "remove", "copy", "split", "annotate"] as const).map(kind => <button className="btn" key={kind} disabled={kind === "annotate" && checkedIds.size !== 1 || (kind === "add" || kind === "move") && catalog.models.length < 2} onClick={() => manage(kind)}>{managementLabels[kind]}</button>)}
              </>}
            </div>}
            {results.length ? <ResultTable groups={pageGroups} edit={enhanced && canMaintain && scope ? row => setOverlay({ kind: "manage", operation: "annotate", members: members.filter(member => member.partId === row.part.id) }) : undefined} checked={enhanced ? checkedIds : undefined} selectable={selectable} toggle={(id, add) => toggle([id], add)} images={services?.images} catalog={catalog} modelId={scope} queried={Boolean(view.q.trim())} open={p => setOverlay({ kind: "detail", id: p.id })} />
              : <EmptyResults title={hasFilters ? "没有符合条件的备件" : scope ? "这个机型还没有已确认的备件" : "还没有已确认的机型备件"}>
                {hasFilters ? <button className="btn" onClick={resetQuery}>清除查询条件</button> : canMaintain && <button className="btn" onClick={add}>添加第一条备件</button>}</EmptyResults>}
          </> : <>
            <div className="query-tools pending-tools"><SearchBox query={view.pendingQ} setQuery={pendingQ => update({ pendingQ })} label="搜索待核对原号" placeholder="搜索待核原号、机型或来源" />
              <p>保留原始编号，核对档案后再计入机型清单。</p></div>
            <div className="results-meta" aria-live="polite"><span><b>{pendingResults.length}</b> 条待核记录</span></div>
            {pendingResults.length ? <PendingList rows={pendingResults.slice(offset, offset + pageSize)} catalog={catalog} onReview={canMaintain ? row => setOverlay({ kind: "review", id: row.id }) : undefined} />
              : <EmptyResults title={view.pendingQ ? "没有符合条件的待核记录" : "当前范围没有待核记录"} />}
          </>}
          {pages > 1 && <nav aria-label="清单分页" className="pool-pagination">
            <span>第 {offset + 1}–{Math.min(offset + pageSize, visibleCount)} 条，共 {visibleCount} 条</span>
            <button className="btn" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一页</button>
            <button className="btn" disabled={currentPage + 1 >= pages} onClick={() => setPage(currentPage + 1)}>下一页</button>
          </nav>}
        </section>
      </div>
    </main>
    {enhanced && services?.guideImages && overlay?.kind === "guide" && <PoolGuide images={services.guideImages} canMaintain={canMaintain} onClose={editorProps.onClose} />}
    {enhanced && managedModel && canMaintain && overlay?.kind === "manage" && <ManagePool {...editorProps} model={managedModel} targetId={overlay.targetId} kind={overlay.operation} chosen={overlay.members} />}
    {enhanced && overlay?.kind === "compose" && <Composition catalog={catalog} scope={scope} exportWorkbook={services?.exportWorkbook} onClose={editorProps.onClose} />}
    {enhanced && overlay?.kind === "compare" && <ComparePools catalog={catalog} scope={scope} transfer={canMaintain ? (fromId, targetId, rows) => setOverlay({ kind: "manage", operation: "add", fromId, targetId, members: rows }) : undefined} onClose={editorProps.onClose} />}
    {enhanced && services?.exportWorkbook && overlay?.kind === "export" && <ExportPool catalog={catalog} scope={scope} exportWorkbook={services.exportWorkbook} visible={view.tab === "members" ? results : []} pendingIds={view.tab === "pending" ? pendingResults.map(r => r.id) : []} selected={[...checkedIds]} onClose={editorProps.onClose} />}
    {enhanced && canMaintain && services && (overlay?.kind === "archives" || overlay?.kind === "history") && <PoolRecords kind={overlay.kind} catalog={catalog} services={services} commit={commit} onClose={editorProps.onClose} saved={saved} />}
    {canMaintain && overlay?.kind === "new" && <ModelEditor {...editorProps} />}
    {canMaintain && overlay?.kind === "import" && <ImportEditor {...editorProps} modelId={overlay.id} />}
    {canMaintain && overlay?.kind === "review" && review && <PendingEditor {...editorProps} row={review} />}
    {overlay?.kind === "detail" && detail && <PartDetail part={detail} catalog={catalog} result={results.find(r => r.part.id === detail.id)}
      onClose={editorProps.onClose} onModel={id => switchModel(id, true)} commit={canMaintain ? commit : undefined} requireMembershipVersion={requireMembershipVersion} onMessage={setNotice} />}
    {canMaintain && overlay?.kind === "pick" && <Dialog title="选择要添加备件的机型" onClose={editorProps.onClose}>
      <div className="help-body"><label className="pick-target">目标机型<select value={target} onChange={e => setTarget(e.target.value)}>
        {catalog.models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</select></label>
        <button className="btn primary" onClick={() => setOverlay({ kind: "import", id: target })}>继续添加</button></div></Dialog>}
    {notice && <div className="toast" role="status"><CheckCircleOutlined aria-hidden="true" />{notice}<button aria-label="关闭操作提示" className="bare" onClick={() => setNotice("")}><CloseOutlined aria-hidden="true" /></button></div>}
  </div>;
}
