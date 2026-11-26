import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { previewImport } from "./domain";
import { exactPartsByPn, type Commit, type Examples, type FindCandidates } from "./operations";
import { errorText, useCandidateLookup, useSubmission } from "./editorRequests";
import type { Catalog, ImportChoices, ImportRow, Part, Pending } from "./types.ts";

export interface EditorProps {
  state: Catalog;
  onClose: () => void;
  commit: Commit;
  findCandidates?: FindCandidates;
  examples?: Examples;
  onSaved: (message: string, modelId?: string) => void;
}

interface DialogProps {
  title: string;
  subtitle?: string;
  wide?: boolean;
  className?: string;
  children: ReactNode;
  onClose: () => void;
}

export function Dialog({ title, subtitle, wide, className = "", children, onClose }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const tree = dialog.getRootNode();
    const trigger = tree instanceof ShadowRoot ? tree.activeElement : document.activeElement;
    dialog.showModal();
    const focusTarget = dialog.querySelector<HTMLElement>("[data-dialog-focus]");
    focusTarget?.focus({ preventScroll: true });
    return () => {
      dialog.close();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog ref={ref} aria-labelledby={titleId} aria-describedby={subtitle ? descriptionId : undefined}
      className={`ppe-dialog ${wide ? "ppe-wide" : ""} ${className}`}
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => {
        if (event.target !== event.currentTarget) return;
        const bounds = event.currentTarget.getBoundingClientRect();
        if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) onClose();
      }}>
      <header className="ppe-dialog-head">
        <div><h2 id={titleId}>{title}</h2>{subtitle && <p id={descriptionId}>{subtitle}</p>}</div>
        <button type="button" className="ppe-x" aria-label="关闭弹窗" onClick={onClose}>×</button>
      </header>
      {children}
    </dialog>
  );
}

export function ModelEditor({ state, onClose, commit, onSaved }: EditorProps) {
  const [brand, setBrand] = useState("");
  const [name, setName] = useState("");
  const [aliases, setAliases] = useState("");
  const [revision, setRevision] = useState(state.revision);
  const saving = useSubmission();
  function submit(event: FormEvent) {
    event.preventDefault();
    if (state.revision !== revision) return;
    const input = { brand: brand.trim(), name: name.trim(), aliases: aliases.split(/[、，,；;\n]+/u).map(alias => alias.trim()).filter(Boolean) };
    void saving.submit(() => commit({ action: "create", ...input }, revision),
      receipt => onSaved("已新建机型 " + input.name, receipt.modelId));
  }
  return (
    <Dialog title="新建机型" onClose={() => { if (!saving.busy) onClose(); }}>
      <form onSubmit={submit} className="ppe-form">
        <div className="ppe-body ppe-fields">
          <label>品牌<input data-dialog-focus required value={brand} onChange={(e) => setBrand(e.target.value)} placeholder="例如 华三" /></label>
          <label>正式型号<input required value={name} onChange={(e) => setName(e.target.value)} placeholder="例如 H3C UniServer R6900 G3" /></label>
          <label>搜索别名 <small>选填</small><textarea value={aliases} rows={2} onChange={(e) => setAliases(e.target.value)} placeholder="例如 华三 6900G3，R6900 G3" />
            <span className="ppe-help">多个名称可用逗号或换行分隔。</span></label>
          {revision !== state.revision && <p className="ppe-error">目录资料已有更新。 <button type="button" className="ppe-text-action" onClick={() => setRevision(state.revision)}>核对最新目录后继续</button></p>}
          {saving.error && <p role="alert" className="ppe-error">{saving.error}</p>}
        </div>
        <footer className="ppe-footer"><button type="button" className="btn subtle" disabled={saving.busy} onClick={onClose}>取消</button><button className="btn primary" disabled={saving.busy || revision !== state.revision} type="submit">{saving.busy ? "正在保存…" : "创建机型"}</button></footer>
      </form>
    </Dialog>
  );
}

function normalize(text: string) {
  return text.normalize("NFKC").toUpperCase().trim();
}

function matchParts(parts: Part[], query: string) {
  const terms = normalize(query).split(/\s+/u).filter(Boolean);
  return parts.filter((part) => {
    const text = normalize([part.pn, ...part.aliases, part.name, part.category, ...part.specs].join(" "));
    return terms.every((term) => text.includes(term));
  });
}

const impact: Record<ImportRow["status"], string> = {
  match: "可加入", duplicate: "重复", ambiguous: "多档匹配", unknown: "未找到档案",
  pending: "已在待核", invalid: "格式有误", ignored: "已跳过",
};

function canPick(row: ImportRow) {
  const approved = row.reviewDecision === undefined || row.reviewDecision === "确认纳入";
  return approved && ["match", "unknown", "ambiguous", "ignored"].includes(row.status);
}

export function ImportEditor({ state, modelId, onClose, commit, findCandidates, examples, onSaved }: EditorProps & { modelId: string }) {
  const [tab, setTab] = useState<"paste" | "search">("paste");
  const [query, setQuery] = useState("");
  const [input, setInput] = useState("");
  const [revision, setRevision] = useState<number | null>(null);
  const [choices, setChoices] = useState<ImportChoices>({});
  const saving = useSubmission();
  const { error, setError } = saving;
  const [previewing, setPreviewing] = useState(false);
  const [batch, setBatch] = useState<{ parts: Part[]; matches: Map<string, Part[]> } | null>(null);
  const lookup = useCandidateLookup(findCandidates, query, tab === "search" && revision === null);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const model = state.models.find(item => item.id === modelId);
  const parts = useMemo(() => new Map([...state.parts, ...(batch?.parts ?? [])].map(part => [part.id, part])), [state.parts, batch]);
  const options = useMemo(() => findCandidates ? lookup.parts : matchParts(state.parts, query), [findCandidates, lookup.parts, state.parts, query]);
  const memberIds = new Set(state.members.filter((row) => row.modelId === modelId).map((row) => row.partId));
  const selectedPns = new Set(input.split(/\r?\n/u).map((line) => normalize(line.split("\t")[0])));
  const original = useMemo(() => revision === null ? [] : previewImport(state, modelId, input, {}, batch?.matches), [revision, state, modelId, input, batch]);
  const rows = useMemo(() => revision === null ? [] : previewImport(state, modelId, input, choices, batch?.matches), [revision, state, modelId, input, choices, batch]);
  const reviewDraft = useMemo(() => tab === "search" && /核对结果|核对结论/u.test(input) && model
    ? previewImport(state, modelId, input).some((row) => row.reviewDecision !== undefined) : false, [tab, input, model, state, modelId]);
  const originalByLine = new Map(original.map((row) => [row.line, row]));
  const added = rows.filter((row) => row.status === "match").length;
  const pending = rows.filter((row) => row.status === "unknown" || row.status === "ambiguous").length;
  const skipped = rows.length - added - pending;
  const stale = revision !== null && revision !== state.revision;
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const pasteBox = useRef<HTMLTextAreaElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);

  useEffect(() => { if (revision !== null) previewHeading.current?.focus(); }, [revision]);

  function reviseText(value: string) {
    active.current?.abort(); setPreviewing(false);
    setInput(value); setChoices({}); setError("");
  }
  async function preview() {
    active.current?.abort();
    const request = new AbortController();
    active.current = request;
    setPreviewing(true); setError("");
    try {
      if (!model) throw new Error("当前机型已不存在，请重新选择机型。");
      // 这里只解析表格列、原号和核对结论。正式入池候选由随后的主库精确查询决定。
      const parsed = previewImport({ ...state, parts: [] }, modelId, input);
      if (!parsed.length) throw new Error("请先选择备件，或输入至少一个 PN。");
      if (findCandidates) {
        if (parsed.length > 1000) throw new Error("每批最多 1000 行，请将清单分批预览。");
        const pns = [...new Set(parsed.filter(row => !["ignored", "invalid"].includes(row.status)).map(row => row.rawPn))];
        const result = pns.length ? await findCandidates({ pns }, request.signal) : { parts: [], matches: {} };
        if (request.signal.aborted) return;
        setBatch({ parts: result.parts, matches: exactPartsByPn(pns, result) });
      }
      setRevision(state.revision);
    } catch (cause) {
      if (!request.signal.aborted) setError(errorText(cause));
    } finally {
      if (!request.signal.aborted) setPreviewing(false);
    }
  }
  function pick(line: number, value: { partId?: string; ignore?: boolean }) {
    setError(""); setChoices((current) => ({ ...current, [line]: { ...current[line], ...value } }));
  }
  function save() {
    if (revision === null || stale) return;
    void saving.submit(() => commit({ action: "import", modelId, text: input, choices, rows }, revision), result => {
      if (result.added === undefined || result.pending === undefined || result.skipped === undefined) {
        onSaved("清单已提交。请刷新清单核对处理结果。");
      } else onSaved(`已加入 ${result.added} 条，保存待核 ${result.pending} 条，跳过 ${result.skipped} 条。`);
    });
  }
  function previous() {
    setRevision(null); setError("");
    requestAnimationFrame(() => (pasteBox.current ?? searchBox.current)?.focus());
  }

  return (
    <Dialog title={revision === null ? "添加备件 PN" : "核对入池清单"} subtitle={model?.name} wide onClose={() => { if (!saving.busy) onClose(); }}>
      <div className="ppe-body">
        {revision === null ? <>
          <div className="ppe-segment" role="group" aria-label="添加方式">
            <button type="button" aria-pressed={tab === "paste"} onClick={() => setTab("paste")}>粘贴清单</button>
            <button type="button" aria-pressed={tab === "search"} onClick={() => setTab("search")}>搜索 PN 档案</button>
          </div>
          {tab === "paste" ? <div className="ppe-fields">
            <label>PN 清单<textarea ref={pasteBox} data-dialog-focus rows={7} value={input} spellCheck={false} onChange={(e) => reviseText(e.target.value)}
              placeholder={"每行一个 PN，或直接粘贴 Excel 四列\nPN　部位　适用配置　来源"} /></label>
            <p className="ppe-input-tip">可直接粘贴 Excel 单元格。带「核对结果」列时，仅「确认纳入」的行参与匹配。</p>
            {examples && !input.trim() && <div className="ppe-input-examples">
              <button className="ppe-text-action" type="button" onClick={() => { reviseText(examples.paste); pasteBox.current?.focus(); }}>填入示例</button>
              <button className="ppe-text-action" type="button" onClick={() => { reviseText(examples.sheet); pasteBox.current?.focus(); }}>填入核对表示例</button>
            </div>}
          </div> : <div className="ppe-fields">
            {reviewDraft && <p className="ppe-sheet-hint">当前清单带有核对结论。请先预览这张表，手选的备件可以另开一批。</p>}
            <label>搜索备件档案<input ref={searchBox} type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="输入 PN、别名或部件名称" /></label>
            <ul className="ppe-picker" aria-label="可选择的 PN 档案">
              {options.map((part) => {
                const member = memberIds.has(part.id), chosen = selectedPns.has(normalize(part.pn));
                return <li key={part.id}>
                  <span><b className="ppe-pn">{part.pn}</b><span className="ppe-option-name">{part.name}</span></span>
                  <button type="button" className="btn subtle ppe-pick" disabled={member || chosen || reviewDraft} aria-label={`${member ? "已在池中" : chosen ? "已选" : "选择"} ${part.pn}`}
                    onClick={() => reviseText(input ? `${input}${input.endsWith("\n") ? "" : "\n"}${part.pn}` : part.pn)}>{member ? "已在池中" : chosen ? "已选" : "选择"}</button>
                </li>;
              })}
              {lookup.busy && <li className="ppe-noresult" role="status">正在查询备件档案…</li>}
              {lookup.error && <li className="ppe-noresult" role="alert">{lookup.error} <button type="button" className="ppe-text-action" onClick={lookup.retry}>重试查询</button></li>}
              {!options.length && !lookup.busy && !lookup.error && <li className="ppe-noresult">{findCandidates && !query.trim() ? "输入 PN、别名或部件名称查找档案。" : "没有匹配档案，可将原始编号粘贴到清单，保存为待核。"}</li>}
            </ul>
            {!!input.trim() && <button className="ppe-text-action" type="button" onClick={() => setTab("paste")}>查看已选清单</button>}
          </div>}
        </> : <>
          <h3 className="ppe-section-title" ref={previewHeading} tabIndex={-1}>导入预览</h3>
          <div className="ppe-counts" aria-live="polite"><span><b>{added}</b> 条加入</span><span><b>{pending}</b> 条待核</span><span><b>{skipped}</b> 条跳过</span></div>
          {rows.some((row) => row.reviewDecision !== undefined) &&
            <p className="ppe-sheet-hint">已读取源表核对结果。如需改变结论，请先核实并修改源表，再粘贴预览。</p>}
          <ol className="ppe-preview" aria-label="逐行匹配结果">
            {rows.map((row) => {
              const originalRow = originalByLine.get(row.line) ?? row;
              const choice = choices[row.line];
              const matched = row.partId ? parts.get(row.partId) : undefined;
              const provenance = [row.position, row.condition, row.source].filter(Boolean).join(" · ");
              return <li key={row.line}>
                <div className="ppe-preview-main">
                  <label className="ppe-row-check"><input type="checkbox" aria-label={`包含第 ${row.line} 行 ${row.rawPn}`} disabled={!canPick(row)}
                    checked={canPick(row) && row.status !== "ignored"} onChange={(e) => pick(row.line, { ignore: !e.target.checked })} />
                    <span className="ppe-line-number">第 {row.line} 行</span><strong className="ppe-pn">{row.rawPn || "空编号"}</strong></label>
                  <span className={`ppe-status ppe-${row.status}`}>{impact[row.status]}</span>
                </div>
                <div className="ppe-row-detail">
                  {row.reviewDecision !== undefined &&
                    <span className="ppe-source-decision">源表核对结果 <strong>{row.reviewDecision || "空白"}</strong></span>}
                  {matched && <span className="ppe-matched">{matched.name}{normalize(matched.pn) !== normalize(row.rawPn) && ` · ${matched.pn}`}</span>}
                  {row.note && <span className="ppe-help">{row.note}</span>}
                  {provenance && <span className="ppe-evidence">{provenance}</span>}
                  {originalRow.candidateIds.length > 1 && <label className="ppe-resolve">匹配到的档案
                    <select value={choice?.partId || ""} disabled={row.status === "ignored"} aria-label={`第 ${row.line} 行匹配档案`}
                      onChange={(e) => pick(row.line, { partId: e.target.value || undefined })}>
                      <option value="">保留为待核</option>
                      {originalRow.candidateIds.map((id) => <option key={id} value={id}>{parts.get(id)?.pn} · {parts.get(id)?.name}</option>)}
                    </select>
                  </label>}
                </div>
              </li>;
            })}
          </ol>
          {stale && <p className="ppe-error" role="alert">目录资料已有更新，请重新预览。</p>}
        </>}
        {error && <p role="alert" className="ppe-error">{error}</p>}
      </div>
      <footer className="ppe-footer">
        {revision === null ? <>
          <button type="button" className="btn subtle" onClick={onClose}>取消</button>
          <button type="button" className="btn primary" disabled={!input.trim() || previewing} onClick={preview}>{previewing ? "正在匹配…" : "预览清单"}</button>
        </> : <>
          <button type="button" className="btn subtle" disabled={saving.busy || previewing} onClick={previous}>返回编辑</button>
          {stale ? <button type="button" className="btn primary" disabled={previewing} onClick={preview}>{previewing ? "正在匹配…" : "重新预览"}</button> :
            <button type="button" className="btn primary" disabled={added + pending === 0 || saving.busy} onClick={save}>
              {saving.busy ? "正在保存…" : pending && !added ? "保存待核" : pending ? "确认保存清单" : "确认加入"}
            </button>}
        </>}
      </footer>
    </Dialog>
  );
}

export function PendingEditor({ state, row, onClose, commit, findCandidates, onSaved }: EditorProps & { row: Pending }) {
  const [partId, setPartId] = useState("");
  const [source, setSource] = useState(row.source);
  const [query, setQuery] = useState("");
  const [revision, setRevision] = useState(state.revision);
  const saving = useSubmission();
  const ambiguous = row.reason === "ambiguous";
  // 主库当前候选为空时，可以按核对依据检索其他档案。离线原型使用演示记录的候选。
  const exact = useCandidateLookup(findCandidates, "", true, row.rawPn);
  const historic = useMemo(() => state.parts.filter(part => row.candidateIds.includes(part.id)), [state.parts, row.candidateIds]);
  const restricted = findCandidates ? (exact.parts.length ? exact.parts : undefined) : ambiguous ? historic : undefined;
  const allowSearch = Boolean(findCandidates && !exact.busy && !exact.error && !restricted);
  const search = useCandidateLookup(findCandidates, query, allowSearch);
  const busy = exact.busy || search.busy;
  const lookupError = exact.error || search.error;
  const options = useMemo(() => {
    if (busy || lookupError) return [];
    if (restricted) return matchParts(restricted, query);
    return findCandidates ? search.parts : matchParts(state.parts, query);
  }, [restricted, busy, lookupError, findCandidates, search.parts, state.parts, query]);
  const listId = useId();
  function confirm(event: FormEvent) {
    event.preventDefault();
    if (!options.some(part => part.id === partId) || !source.trim() || revision !== state.revision) return;
    void saving.submit(() => commit({ action: "resolve", pendingId: row.id, partId, source: source.trim() }, revision),
      () => onSaved(`已确认 ${row.rawPn} 的机型归属。`));
  }
  const model = state.models.find((item) => item.id === row.modelId);
  return (
    <Dialog title="核对备件归属" subtitle={model?.name} onClose={() => { if (!saving.busy) onClose(); }}>
      <form onSubmit={confirm} className="ppe-form">
        <div className="ppe-body ppe-fields">
          <dl className="ppe-pending-meta"><div><dt>原始编号</dt><dd className="ppe-pn">{row.rawPn}</dd></div>
            {row.position && <div><dt>部位</dt><dd>{row.position}</dd></div>}
            {row.condition && <div><dt>适用配置</dt><dd>{row.condition}</dd></div>}
          </dl>
          <label>筛选可选档案<input type="search" value={query} onChange={(e) => { setQuery(e.target.value); setPartId(""); }} placeholder="搜索 PN 或部件名称" data-dialog-focus /></label>
          <label htmlFor={listId}>归属 PN<select id={listId} required value={partId} onChange={(e) => setPartId(e.target.value)}>
            <option value="">请选择档案</option>
            {options.map((part) => <option key={part.id} value={part.id}>{part.pn} · {part.name}</option>)}
          </select>
            {busy && <span className="ppe-help" role="status">正在查询备件档案…</span>}
            {lookupError && <span className="ppe-error" role="alert">{lookupError} <button type="button" className="ppe-text-action" onClick={exact.error ? exact.retry : search.retry}>重试查询</button></span>}
            {!options.length && !busy && !lookupError && <span className="ppe-help">{allowSearch && !query.trim() ? "请输入编号或部件名称查找对应的档案。" : "没有匹配档案，可以保留原始待核行。"}</span>}
          </label>
          <label>核对依据<input required value={source} onChange={(e) => setSource(e.target.value)} placeholder="填写备件表的版本、页码或拆机记录" /></label>
          {revision !== state.revision && <p className="ppe-error">目录资料已有更新。 <button type="button" className="ppe-text-action" onClick={() => { setPartId(""); setRevision(state.revision); }}>核对最新候选后继续</button></p>}
          {saving.error && <p role="alert" className="ppe-error">{saving.error}</p>}
        </div>
        <footer className="ppe-footer"><button type="button" className="btn subtle" disabled={saving.busy} onClick={onClose}>保留待核</button>
          <button type="submit" disabled={!options.some(part => part.id === partId) || !source.trim() || saving.busy || revision !== state.revision} className="btn primary">{saving.busy ? "正在保存…" : "确认归属"}</button></footer>
      </form>
    </Dialog>
  );
}
