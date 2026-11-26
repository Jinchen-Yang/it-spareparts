import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { applyImport, createModel, previewImport, resolvePending } from "./domain.ts";
import type { Catalog, ImportChoices, ImportRow, Part, Pending } from "./types.ts";
import "./editors.css";

export interface EditorProps {
  state: Catalog;
  onClose: () => void;
  onCommit: (operation: (latest: Catalog) => Catalog) => void;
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
    const trigger = document.activeElement;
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

function message(error: unknown) {
  return error instanceof Error ? error.message : "保存未完成，请保留当前内容并重试。";
}

export function ModelEditor({ onClose, onCommit, onSaved }: EditorProps) {
  const [brand, setBrand] = useState("");
  const [name, setName] = useState("");
  const [aliases, setAliases] = useState("");
  const [error, setError] = useState("");
  function submit(event: FormEvent) {
    event.preventDefault();
    try {
      let id = "";
      const input = { brand: brand.trim(), name: name.trim(), aliases: aliases.split(/[、，,；;\n]+/u).map((alias) => alias.trim()).filter(Boolean) };
      onCommit((latest) => {
        const result = createModel(latest, input);
        id = result.modelId;
        return result.state;
      });
      onSaved(`已新建机型 ${input.name}`, id);
    } catch (cause) { setError(message(cause)); }
  }
  return (
    <Dialog title="新建机型" onClose={onClose}>
      <form onSubmit={submit} className="ppe-form">
        <div className="ppe-body ppe-fields">
          <label>品牌<input data-dialog-focus required value={brand} onChange={(e) => setBrand(e.target.value)} placeholder="例如 华三" /></label>
          <label>正式型号<input required value={name} onChange={(e) => setName(e.target.value)} placeholder="例如 H3C UniServer R6900 G3" /></label>
          <label>搜索别名 <small>选填</small><textarea value={aliases} rows={2} onChange={(e) => setAliases(e.target.value)} placeholder="例如 华三 6900G3，R6900 G3" />
            <span className="ppe-help">多个名称可用逗号或换行分隔。</span></label>
          {error && <p role="alert" className="ppe-error">{error}</p>}
        </div>
        <footer className="ppe-footer"><button type="button" className="btn subtle" onClick={onClose}>取消</button><button className="btn primary" type="submit">创建机型</button></footer>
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

function exampleInput() {
  return [
    "PN\t部位\t适用配置\t来源",
    "DEMO-SAS-12G\t存储控制器\t12G SAS\t演示备件表 V1",
    "DEMO-P1600-A\t电源仓\t1600W\t演示备件表 V1",
    "DEMO-DUAL\t扩展槽\t\t演示备件表 V1",
    "DEMO-NEW-01\t前部组件\t\t演示盘点记录",
  ].join("\n");
}

function reviewSheetExample() {
  return [
    "备件 PN\t商城描述（首行）\t核对结果\t适用配置或位置\t核对依据与版本",
    "DEMO-SAS-12G\tSAS 外置扩展卡\t确认纳入\t外接磁盘柜\t演示备件表 V2",
    "DEMO-FAN-C\t低功耗风扇模块\t待核对\t标准散热配置\t演示备件表 V2",
    "DEMO-CABLE-01\t存储背板信号线\t排除\t前部组件\t演示备件表 V2",
  ].join("\n");
}

const impact: Record<ImportRow["status"], string> = {
  match: "可加入", duplicate: "重复", ambiguous: "多档匹配", unknown: "未找到档案",
  pending: "已在待核", invalid: "格式有误", ignored: "已跳过",
};

function canPick(row: ImportRow) {
  const approved = row.reviewDecision === undefined || row.reviewDecision === "确认纳入";
  return approved && ["match", "unknown", "ambiguous", "ignored"].includes(row.status);
}

export function ImportEditor({ state, modelId, onClose, onCommit, onSaved }: EditorProps & { modelId: string }) {
  const [tab, setTab] = useState<"paste" | "search">("paste");
  const [query, setQuery] = useState("");
  const [input, setInput] = useState("");
  const [revision, setRevision] = useState<number | null>(null);
  const [choices, setChoices] = useState<ImportChoices>({});
  const [error, setError] = useState("");
  const model = state.models.find((item) => item.id === modelId);
  const parts = useMemo(() => new Map(state.parts.map((part) => [part.id, part])), [state.parts]);
  const options = useMemo(() => matchParts(state.parts, query), [state.parts, query]);
  const memberIds = new Set(state.members.filter((row) => row.modelId === modelId).map((row) => row.partId));
  const selectedPns = new Set(input.split(/\r?\n/u).map((line) => normalize(line.split("\t")[0])));
  const original = useMemo(() => revision === null ? [] : previewImport(state, modelId, input), [revision, state, modelId, input]);
  const rows = useMemo(() => revision === null ? [] : previewImport(state, modelId, input, choices), [revision, state, modelId, input, choices]);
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
    setInput(value); setChoices({}); setError("");
  }
  function preview() {
    try {
      if (!model) throw new Error("当前机型已不存在，请重新选择机型。");
      const parsed = previewImport(state, modelId, input, choices);
      if (!parsed.length) throw new Error("请先选择备件，或输入至少一个 PN。");
      setError(""); setRevision(state.revision);
    } catch (cause) { setError(message(cause)); }
  }
  function pick(line: number, value: { partId?: string; ignore?: boolean }) {
    setError(""); setChoices((current) => ({ ...current, [line]: { ...current[line], ...value } }));
  }
  function save() {
    try {
      let receipt = "";
      onCommit((latest) => {
        if (latest.revision !== revision) throw new Error("目录资料刚刚有更新，请重新预览本批清单。");
        const result = applyImport(latest, modelId, input, choices);
        receipt = `已加入 ${result.added} 条，保存待核 ${result.pending} 条，跳过 ${result.skipped} 条。`;
        return result.state;
      });
      onSaved(receipt);
    } catch (cause) { setError(message(cause)); }
  }
  function previous() {
    setRevision(null); setError("");
    requestAnimationFrame(() => (pasteBox.current ?? searchBox.current)?.focus());
  }

  return (
    <Dialog title={revision === null ? "添加备件 PN" : "核对入池清单"} subtitle={model?.name} wide onClose={onClose}>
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
            {!input.trim() && <div className="ppe-input-examples">
              <button className="ppe-text-action" type="button" onClick={() => { reviseText(exampleInput()); pasteBox.current?.focus(); }}>填入示例</button>
              <button className="ppe-text-action" type="button" onClick={() => { reviseText(reviewSheetExample()); pasteBox.current?.focus(); }}>填入核对表示例</button>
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
              {!options.length && <li className="ppe-noresult">没有匹配档案，可将原始编号粘贴到清单，保存为待核。</li>}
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
          <button type="button" className="btn primary" disabled={!input.trim()} onClick={preview}>预览清单</button>
        </> : <>
          <button type="button" className="btn subtle" onClick={previous}>返回编辑</button>
          {stale ? <button type="button" className="btn primary" onClick={preview}>重新预览</button> :
            <button type="button" className="btn primary" disabled={added + pending === 0} onClick={save}>
              {pending && !added ? "保存待核" : pending ? "确认保存清单" : "确认加入"}
            </button>}
        </>}
      </footer>
    </Dialog>
  );
}

export function PendingEditor({ state, row, onClose, onCommit, onSaved }: EditorProps & { row: Pending }) {
  const [partId, setPartId] = useState("");
  const [source, setSource] = useState(row.source);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const options = useMemo(() => {
    const eligible = row.reason === "ambiguous" ? state.parts.filter((part) => row.candidateIds.includes(part.id)) : state.parts;
    return matchParts(eligible, query);
  }, [state.parts, row, query]);
  const listId = useId();
  function confirm(event: FormEvent) {
    event.preventDefault();
    try {
      if (!partId || !source.trim()) throw new Error("请选定归属 PN，并填写可以回查的来源。");
      onCommit((latest) => resolvePending(latest, row.id, partId, source.trim()));
      onSaved(`已确认 ${row.rawPn} 的机型归属。`);
    } catch (cause) { setError(message(cause)); }
  }
  const model = state.models.find((item) => item.id === row.modelId);
  return (
    <Dialog title="核对备件归属" subtitle={model?.name} onClose={onClose}>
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
            {!options.length && <span className="ppe-help">没有匹配档案，可以保留原始待核行。</span>}
          </label>
          <label>核对依据<input required value={source} onChange={(e) => setSource(e.target.value)} placeholder="填写备件表的版本、页码或拆机记录" /></label>
          {error && <p role="alert" className="ppe-error">{error}</p>}
        </div>
        <footer className="ppe-footer"><button type="button" className="btn subtle" onClick={onClose}>保留待核</button>
          <button type="submit" disabled={!partId || !source.trim()} className="btn primary">确认归属</button></footer>
      </form>
    </Dialog>
  );
}
