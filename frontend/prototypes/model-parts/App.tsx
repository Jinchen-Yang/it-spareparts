import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApartmentOutlined, AppstoreOutlined, CheckCircleOutlined, CloseOutlined, DatabaseOutlined,
  FileSearchOutlined, FolderOpenOutlined, HddOutlined, PlusOutlined, QuestionCircleOutlined, SearchOutlined,
} from "@ant-design/icons";
import { Dialog, ImportEditor, ModelEditor, PendingEditor } from "./Editors";
import { searchCatalog } from "./domain.ts";
import { EmptyResults, PartDetail, PendingList, ResultTable, shortModel } from "./Results";
import { useCatalog } from "./store";
import type { Catalog, Machine, SearchFilters } from "./types.ts";

type Overlay = { kind: "new" | "pick" | "help" } | { kind: "import" | "review" | "detail"; id: string };
const stockLabels: Record<SearchFilters["stock"], string> = {
  all: "全部库存", good: "有好件", bad: "有坏件", zero: "零库存", unknown: "库存未知",
};

function initialView(catalog: Catalog) {
  const url = new URLSearchParams(window.location.hash.slice(1));
  const target = url.get("model") ?? "r6900-g3";
  const stock = url.get("stock") ?? "all";
  return {
    modelId: catalog.models.some(model => model.id === target) ? target : "",
    q: url.get("q") ?? "", category: url.get("category") ?? "",
    stock: Object.hasOwn(stockLabels, stock) ? stock as SearchFilters["stock"] : "all" as const,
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

export default function App() {
  const { catalog, commit, warning, persistent, dismissWarning } = useCatalog();
  const [view, setView] = useState(() => initialView(catalog));
  const [pendingQ, setPendingQ] = useState("");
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
  const pendingTerms = pendingQ.normalize("NFKC").toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  const pendingResults = pending.filter(row => {
    const model = catalog.models.find(m => m.id === row.modelId);
    const fields = [row.rawPn, row.position, row.condition, row.source, model?.name, model?.brand, ...(model?.aliases ?? [])].join(" ").normalize("NFKC").toLocaleLowerCase();
    return pendingTerms.every(term => fields.includes(term));
  });
  const detail = overlay?.kind === "detail" ? catalog.parts.find(p => p.id === overlay.id) : undefined;
  const review = overlay?.kind === "review" ? catalog.pending.find(p => p.id === overlay.id) : undefined;
  function update(params: Partial<typeof view>) { setView(old => ({ ...old, ...params })); }
  function switchModel(id: string, clean = false) {
    update(clean ? { modelId: id, q: "", category: "", stock: "all", tab: "members" } : { modelId: id });
    setPendingQ(""); setOverlay(null);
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
  useEffect(() => {
    const hash = new URLSearchParams({ model: scope || "all" });
    if (view.q) hash.set("q", view.q);
    if (view.category) hash.set("category", view.category);
    if (view.stock !== "all") hash.set("stock", view.stock);
    if (view.tab !== "members") hash.set("view", view.tab);
    try { window.history.replaceState(null, "", "#" + hash.toString()); } catch { /* 离线浏览器可关闭历史写入。 */ }
  }, [scope, view.q, view.category, view.stock, view.tab]);
  const hasFilters = Boolean(view.q || view.category || view.stock !== "all");
  const editorProps = { state: catalog, onClose: () => setOverlay(null), onCommit: commit, onSaved: saved };
  return <div className="model-workbench">
    <header className="masthead"><div className="masthead-inner">
      <div className="brand"><span className="brand-logo" aria-hidden="true">PN</span><strong>备件图库</strong><span className="brand-divider" /><span className="section-brand">机型目录</span></div>
      <div className="top-actions"><span className="demo-marker"><i />示例数据 · {persistent ? "本机保存" : "本次会话"}</span>
        <button className="icon-button" aria-label="原型使用说明" title="原型使用说明" onClick={() => setOverlay({ kind: "help" })}><QuestionCircleOutlined aria-hidden="true" /></button></div>
    </div></header>
    <main className="workspace">
      <section className="page-heading"><div><h1>机型备件池</h1><p>按整机整理备件，按 PN 反查适用机型。</p></div>
        <button className="btn new-model" onClick={() => setOverlay({ kind: "new" })}><PlusOutlined aria-hidden="true" />新建机型</button></section>
      {warning && <div className="store-warning" role="status">{warning}<button className="bare" onClick={dismissWarning}>关闭提示</button></div>}
      <div className="workspace-grid">
        <Directory models={catalog.models} members={catalog.members} selected={scope} select={switchModel} />
        <section className="catalog-panel" aria-label="机型备件工作区">
          <header className="model-heading"><span className="model-symbol" aria-hidden="true">{selected ? <HddOutlined aria-hidden="true" /> : <ApartmentOutlined aria-hidden="true" />}</span>
            <div className="model-heading-text"><h2>{selected?.name || "全部机型"}</h2>
              <p>{selected ? [selected.brand, ...selected.aliases.slice(0, 3)].filter(Boolean).join(" · ") : "跨机型查询，按 PN 合并显示结果"}</p></div>
            <button className="btn primary add-member" onClick={add}><PlusOutlined aria-hidden="true" />添加备件</button></header>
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
                <details className="example-menu"><summary>查询示例</summary><div>
                  <button onClick={e => { update({ modelId: "", q: "华三6900G3 电源1600W", category: "", stock: "good" }); e.currentTarget.closest("details")?.removeAttribute("open"); }}>
                    <strong>机型、部件、规格和库存</strong><span>华三6900G3 电源1600W · 有好件</span></button>
                  <button onClick={e => { update({ modelId: "", q: "DEMO-P1600-A | DEMO-FAN-A", category: "", stock: "all" }); e.currentTarget.closest("details")?.removeAttribute("open"); }}>
                    <strong>同时查两个 PN，任一命中</strong><span>DEMO-P1600-A | DEMO-FAN-A</span></button>
                </div></details>
              </div>
            </section>
            <div className="results-meta" aria-live="polite"><span><b>{results.length}</b> 个备件 PN</span><small>{hasFilters ? "符合当前查询条件" : "含零库存备件"}</small></div>
            {results.length ? <ResultTable rows={results} catalog={catalog} modelId={scope} queried={Boolean(view.q.trim())} open={p => setOverlay({ kind: "detail", id: p.id })} />
              : <EmptyResults title={hasFilters ? "没有符合条件的备件" : "这个机型还没有已确认的备件"}>
                {hasFilters ? <button className="btn" onClick={resetQuery}>清除查询条件</button> : <button className="btn" onClick={add}>添加第一条备件</button>}</EmptyResults>}
          </> : <>
            <div className="query-tools pending-tools"><SearchBox query={pendingQ} setQuery={setPendingQ} label="搜索待核对原号" placeholder="搜索待核原号、机型或来源" />
              <p>保留原始编号，核对档案后再计入机型清单。</p></div>
            <div className="results-meta" aria-live="polite"><span><b>{pendingResults.length}</b> 条待核记录</span></div>
            {pendingResults.length ? <PendingList rows={pendingResults} catalog={catalog} onReview={row => setOverlay({ kind: "review", id: row.id })} />
              : <EmptyResults title={pendingQ ? "没有符合条件的待核记录" : "当前范围没有待核记录"} />}
          </>}
        </section>
      </div>
    </main>
    {overlay?.kind === "new" && <ModelEditor {...editorProps} />}
    {overlay?.kind === "import" && <ImportEditor {...editorProps} modelId={overlay.id} />}
    {overlay?.kind === "review" && review && <PendingEditor {...editorProps} row={review} />}
    {overlay?.kind === "detail" && detail && <PartDetail part={detail} catalog={catalog} result={results.find(r => r.part.id === detail.id)}
      onClose={editorProps.onClose} onModel={id => switchModel(id, true)} onCommit={commit} onMessage={setNotice} />}
    {overlay?.kind === "pick" && <Dialog title="选择要添加备件的机型" onClose={editorProps.onClose}>
      <div className="help-body"><label className="pick-target">目标机型<select value={target} onChange={e => setTarget(e.target.value)}>
        {catalog.models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</select></label>
        <button className="btn primary" onClick={() => setOverlay({ kind: "import", id: target })}>继续添加</button></div></Dialog>}
    {overlay?.kind === "help" && <Dialog title="使用机型备件池原型" onClose={editorProps.onClose}>
      <div className="help-body"><h3><SearchOutlined aria-hidden="true" /> 组合查询</h3><p>一个搜索框可混输机型别名、PN、部件、规格、安装位置或来源。组内各词同时满足，用竖线 | 分开两组即可查任一组。库存条件作用于每组。</p>
        <h3><ApartmentOutlined aria-hidden="true" /> 机型归属</h3><p>为机型添加已核实的 PN。打开备件档案可以查看全部归属、配置和依据；未找到档案的原号保留在「待核对」。</p>
        <h3><DatabaseOutlined aria-hidden="true" /> 演示数据</h3><p>这里的料号、机型归属及数量用于演示。修改保存在当前浏览器；生产库存和闲管家不参与本次操作。</p></div></Dialog>}
    {notice && <div className="toast" role="status"><CheckCircleOutlined aria-hidden="true" />{notice}<button aria-label="关闭操作提示" className="bare" onClick={() => setNotice("")}><CloseOutlined aria-hidden="true" /></button></div>}
  </div>;
}
