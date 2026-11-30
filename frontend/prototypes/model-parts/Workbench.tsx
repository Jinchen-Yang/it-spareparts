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
import { EmptyResults, PartDetail, PendingList, ResultTable, shortModel } from "./Results";
import type { Catalog, Machine, SearchFilters } from "./types.ts";

type Overlay = { kind: "new" | "pick" } | { kind: "import" | "review" | "detail"; id: string };
const stockLabels: Record<SearchFilters["stock"], string> = {
  all: "全部库存", good: "有好件", bad: "有坏件", zero: "零库存", unknown: "库存未知",
};

function initialView(catalog: Catalog, defaultModel = "") {
  const url = new URLSearchParams(window.location.hash.slice(1));
  const target = url.get("model") ?? defaultModel;
  const stock = url.get("stock") ?? "all";
  return {
    modelId: catalog.models.some(model => model.id === target) ? target : "",
    q: url.get("q") ?? "", pendingQ: url.get("pendingQ") ?? "", category: url.get("category") ?? "",
    stock: Object.prototype.hasOwnProperty.call(stockLabels, stock) ? stock as SearchFilters["stock"] : "all" as const,
    tab: url.get("view") === "pending" ? "pending" as const : "members" as const,
  };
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

export default function Workbench({ catalog, commit, canMaintain, requireMembershipVersion = false, findCandidates, maintenanceUrl, examples, header, noticeBar, toolbar }: WorkbenchProps) {
  const [view, setView] = useState(() => initialView(catalog, examples?.defaultModel));
  const [page, setPage] = useState(0);
  const [overlay, setOverlay] = useState<Overlay | null>(null);
  const [target, setTarget] = useState("");
  const [notice, setNotice] = useState("");
  const selected = catalog.models.find(m => m.id === view.modelId);
  const scope = selected?.id ?? "";
  const filters = { q: view.q, modelId: scope, stock: view.stock, category: view.category };
  const results = useMemo(() => searchCatalog(catalog, filters), [catalog, view.q, scope, view.stock, view.category]);
  const members = catalog.members.filter(m => !scope || m.modelId === scope);
  const pnCount = new Set(members.map(m => m.partId)).size;
  const categories = Array.from(new Set(catalog.parts.map(p => p.category))).filter(Boolean).sort((a, b) => a.localeCompare(b, "zh-CN"));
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
  const detail = overlay?.kind === "detail" ? catalog.parts.find(p => p.id === overlay.id) : undefined;
  const review = overlay?.kind === "review" ? catalog.pending.find(p => p.id === overlay.id) : undefined;
  function update(params: Partial<typeof view>) { setPage(0); setView(old => ({ ...old, ...params })); }
  function switchModel(id: string, clean = false) {
    update(clean ? { modelId: id, q: "", pendingQ: "", category: "", stock: "all", tab: "members" } : { modelId: id, pendingQ: "" });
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
  function resetQuery() { update({ q: "", category: "", stock: "all" }); }
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), 6500);
    return () => window.clearTimeout(timer);
  }, [notice]);
  const context = new URLSearchParams({ model: view.modelId || "all" });
  if (view.q) context.set("q", view.q);
  if (view.pendingQ) context.set("pendingQ", view.pendingQ);
  if (view.category) context.set("category", view.category);
  if (view.stock !== "all") context.set("stock", view.stock);
  if (view.tab !== "members") context.set("view", view.tab);
  const locationHash = "#" + context.toString();
  useEffect(() => {
    try { window.history.replaceState(window.history.state, "", locationHash); } catch { /* 浏览器可限制历史写入。 */ }
  }, [locationHash]);
  const maintenanceHref = !canMaintain && maintenanceLink(maintenanceUrl, context);
  const hasFilters = Boolean(view.q || view.category || view.stock !== "all");
  const editorProps = { state: catalog, onClose: () => setOverlay(null), commit, onSaved: saved, findCandidates, examples };
  return <div className="model-workbench">
    {header}
    <main className="workspace">
      <section className="page-heading"><div><h1>机型备件池</h1><p>按整机整理备件，按 PN 反查适用机型。</p></div>
        <div className="pool-actions">{toolbar}
          {canMaintain && <button className="btn new-model" onClick={() => setOverlay({ kind: "new" })}><PlusOutlined aria-hidden="true" />新建机型</button>}
          {maintenanceHref && <a className="btn" href={maintenanceHref} referrerPolicy="no-referrer">在 itsp 维护</a>}
        </div></section>
      {noticeBar}
      <div className="workspace-grid">
        <Directory models={catalog.models} members={catalog.members} selected={scope} select={switchModel} />
        <section className="catalog-panel" aria-label="机型备件工作区">
          <header className="model-heading"><span className="model-symbol" aria-hidden="true">{selected ? <HddOutlined aria-hidden="true" /> : <ApartmentOutlined aria-hidden="true" />}</span>
            <div className="model-heading-text"><h2>{selected?.name || "全部机型"}</h2>
              <p>{selected ? [selected.brand, ...selected.aliases.slice(0, 3)].filter(Boolean).join(" · ") : "跨机型查询，按 PN 合并显示结果"}</p></div>
            {canMaintain && <button className="btn primary add-member" onClick={add}><PlusOutlined aria-hidden="true" />添加备件</button>}</header>
          <div className="view-tabs" aria-label="清单视图"><button aria-pressed={view.tab === "members"} onClick={() => update({ tab: "members" })}>
            <FolderOpenOutlined aria-hidden="true" />备件清单 <span>{pnCount}</span></button>
            <button aria-pressed={view.tab === "pending"} onClick={() => update({ tab: "pending" })}>
              <FileSearchOutlined aria-hidden="true" />待核对 <span>{pending.length}</span></button></div>
          {view.tab === "members" ? <>
            <section className="query-tools" aria-label="融合查询">
              <SearchBox query={view.q} setQuery={q => update({ q })} label="融合查询" placeholder="搜索机型、PN、部件、规格或来源" />
              <div className="filter-row">
                <label>部件类别<select value={view.category} onChange={e => update({ category: e.target.value })}>
                  <option value="">全部类别</option>{categories.map(c => <option key={c}>{c}</option>)}</select></label>
                <label>库存条件<select value={view.stock} onChange={e => update({ stock: e.target.value as SearchFilters["stock"] })}>
                  {Object.entries(stockLabels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
                {hasFilters && <button className="bare small" onClick={resetQuery}>清除条件</button>}
                {examples && <details className="example-menu"><summary>查询示例</summary><div>
                  {examples.queries.map(example => <button key={example.title} onClick={e => {
                    update({ modelId: "", q: example.q, category: "", stock: example.stock });
                    e.currentTarget.closest("details")?.removeAttribute("open");
                  }}><strong>{example.title}</strong><span>{example.caption}</span></button>)}
                </div></details>}
              </div>
            </section>
            <div className="results-meta" aria-live="polite"><span><b>{results.length}</b> 个备件 PN</span><small>{hasFilters ? "符合当前查询条件" : "含零库存备件"}</small></div>
            {results.length ? <ResultTable rows={results.slice(offset, offset + pageSize)} catalog={catalog} modelId={scope} queried={Boolean(view.q.trim())} open={p => setOverlay({ kind: "detail", id: p.id })} />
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
