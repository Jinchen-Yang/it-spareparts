import { useEffect, useMemo, useRef, useState } from "react";
import { Dialog, type EditorProps } from "./Editors";
import { previewImport } from "./import";
import { parseImportRows } from "./importRows";
import { key } from "./search";
import { exactPartsByPn, type PoolAction, type Receipt } from "./operations";
import { errorText, matchParts, statusCode, useCandidateLookup, useSubmission } from "./editorRequests";
import type { Catalog, ImportChoices, ImportRow, Part } from "./types";

type ImportAttempt = { action: Extract<PoolAction, { action: "import" }>; revision: number };

const impact: Record<ImportRow["status"], string> = {
  match: "可加入", evidence: "追加明细", duplicate: "重复", ambiguous: "多档匹配", unknown: "未找到档案",
  pending: "已在待核", invalid: "格式有误", ignored: "已跳过",
};

function canPick(row: ImportRow) {
  const approved = row.reviewDecision === undefined || row.reviewDecision === "确认纳入";
  return approved && ["match", "evidence", "unknown", "ambiguous", "ignored"].includes(row.status);
}

export function ImportEditor({ state, modelId, onClose, commit, findCandidates, readWorkbook, examples, onSaved }: EditorProps & { modelId: string }) {
  const [tab, setTab] = useState<"paste" | "search">("paste");
  const [query, setQuery] = useState("");
  const [input, setInput] = useState("");
  const [previewed, setPreviewed] = useState<{ catalog: Catalog; parts: Part[]; matches?: Map<string, Part[]> } | null>(null);
  const revision = previewed?.catalog.revision ?? null;
  const [conflict, setConflict] = useState(false);
  const [unacknowledged, setUnacknowledged] = useState<ImportAttempt | null>(null);
  const [choices, setChoices] = useState<ImportChoices>({});
  const saving = useSubmission();
  const { error, setError } = saving;
  const [previewing, setPreviewing] = useState(false);
  const lookup = useCandidateLookup(findCandidates, query, tab === "search" && revision === null);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const model = state.models.find(item => item.id === modelId);
  const parts = useMemo(() => new Map([...(previewed?.catalog.parts ?? state.parts), ...(previewed?.parts ?? [])].map(part => [part.id, part])), [state.parts, previewed]);
  const options = useMemo(() => findCandidates ? lookup.parts : matchParts(state.parts, query), [findCandidates, lookup.parts, state.parts, query]);
  const memberIds = new Set(state.members.filter((row) => row.modelId === modelId).map((row) => row.partId));
  const selectedPns = new Set(input.split(/\r?\n/u).map((line) => key(line.split("\t")[0])));
  const original = useMemo(() => previewed ? previewImport(previewed.catalog, modelId, input, {}, previewed.matches) : [], [previewed, modelId, input]);
  const rows = useMemo(() => previewed ? previewImport(previewed.catalog, modelId, input, choices, previewed.matches) : [], [previewed, modelId, input, choices]);
  const reviewDraft = useMemo(() => tab === "search" && /核对结果|核对结论/u.test(input)
    && parseImportRows(input).some(row => row.reviewDecision !== undefined), [tab, input]);
  const originalByLine = new Map(original.map((row) => [row.line, row]));
  const added = rows.filter((row) => row.status === "match").length;
  const evidenceAdded = rows.filter(row => row.status === "evidence").length;
  const pending = rows.filter((row) => row.status === "unknown" || row.status === "ambiguous").length;
  const skipped = rows.length - added - evidenceAdded - pending;
  const stale = conflict || (revision !== null && revision !== state.revision);
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const pasteBox = useRef<HTMLTextAreaElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);

  useEffect(() => { if (revision !== null) previewHeading.current?.focus(); }, [revision]);

  const [parsing, setParsing] = useState(false);
  const workbookRequest = useRef<AbortController>();
  useEffect(() => () => workbookRequest.current?.abort(), []);
  async function readFile(file?: File) {
    if (!file || !readWorkbook) return;
    workbookRequest.current?.abort();
    const ctrl = new AbortController(); workbookRequest.current = ctrl;
    setParsing(true); setError("");
    try {
      const reply = await readWorkbook(file, ctrl.signal);
      if (!ctrl.signal.aborted) reviseText(reply.text);
    } catch (cause) { if (!ctrl.signal.aborted) setError(errorText(cause)); }
    finally { if (!ctrl.signal.aborted) setParsing(false); }
  }
  function reviseText(value: string) {
    active.current?.abort(); setPreviewing(false);
    setInput(value); setChoices({}); setError("");
  }
  function choosePart(part: Part, member: boolean) {
    const row = member ? part.pn + "\t" : part.pn;
    reviseText(input ? input + (input.endsWith("\n") ? "" : "\n") + row : row);
    if (member) {
      setTab("paste");
      requestAnimationFrame(() => {
        pasteBox.current?.focus();
        if (pasteBox.current) pasteBox.current.selectionStart = pasteBox.current.value.length;
      });
    }
  }
  async function preview() {
    active.current?.abort();
    const request = new AbortController();
    active.current = request;
    setPreviewing(true); setError("");
    try {
      if (!model) throw new Error("当前机型已不存在，请重新选择机型。");
      // 这里只解析表格列、原号和核对结论。正式入池候选由随后的主库精确查询决定。
      const parsed = parseImportRows(input);
      if (!parsed.length) throw new Error("请先选择备件，或输入至少一个 PN。");
      if (parsed.length > 1000) throw new Error("每批最多 1000 行，请将清单分批预览。");
      let batch: { parts: Part[]; matches?: Map<string, Part[]> } = { parts: [] };
      if (findCandidates) {
        const pns = [...new Set(parsed.filter(row => !row.issue).map(row => row.rawPn))];
        const result = pns.length ? await findCandidates({ pns }, request.signal) : { parts: [], matches: {} };
        if (request.signal.aborted) return;
        batch = { parts: result.parts, matches: exactPartsByPn(pns, result) };
      }
      setPreviewed({ catalog: state, ...batch }); setConflict(false); setChoices({}); setUnacknowledged(null);
    } catch (cause) {
      if (!request.signal.aborted) setError(errorText(cause));
    } finally {
      if (!request.signal.aborted) setPreviewing(false);
    }
  }
  function pick(line: number, value: { partId?: string; ignore?: boolean }) {
    setError(""); setChoices((current) => ({ ...current, [line]: { ...current[line], ...value } }));
  }
  function saved(result: Receipt) {
    if (result.added === undefined || result.pending === undefined || result.skipped === undefined) {
      onSaved("清单已提交。请刷新清单核对处理结果。");
    } else {
      const detail = result.evidenceAdded ? `追加 ${result.evidenceAdded} 条适用明细，` : "";
      onSaved(`已加入 ${result.added} 条，${detail}保存待核 ${result.pending} 条，跳过 ${result.skipped} 条。`);
    }
  }
  function submit(attempt: ImportAttempt) {
    void saving.submit(() => commit(attempt.action, attempt.revision), saved, cause => {
      const status = statusCode(cause);
      if (status === 409) setConflict(true);
      setUnacknowledged(!status || status === 408 || status === 429 || status >= 500 ? attempt : null);
    });
  }
  function save() {
    if (revision !== null && !stale) submit({ action: { action: "import", modelId, text: input, choices, rows }, revision });
  }
  function previous() {
    setPreviewed(null); setError(""); setConflict(false); setUnacknowledged(null);
    requestAnimationFrame(() => (pasteBox.current ?? searchBox.current)?.focus());
  }

  return (
    <Dialog title={revision === null ? "添加备件 PN" : "核对入池清单"} subtitle={model?.name} wide onClose={() => { if (!saving.busy) onClose(); }}>
      <div className="ppe-body">
        {revision === null ? <>
          <div className="ppe-segment" role="group" aria-label="添加方式">
            <button type="button" aria-pressed={tab === "paste"} onClick={() => setTab("paste")}>粘贴清单</button>
            <button type="button" disabled={parsing} aria-pressed={tab === "search"} onClick={() => setTab("search")}>搜索 PN 档案</button>
          </div>
          {tab === "paste" ? <div className="ppe-fields">
            {readWorkbook && <label>从 Excel 读取清单<input type="file" accept=".xlsx" disabled={previewing || saving.busy || parsing} onChange={e => { const file = e.target.files?.[0]; e.target.value = ""; void readFile(file); }} /></label>}
            {parsing && <p role="status">正在读取 Excel…</p>}
            <label>PN 清单<textarea disabled={parsing} ref={pasteBox} data-dialog-focus rows={7} value={input} spellCheck={false} onChange={(e) => reviseText(e.target.value)}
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
                const member = memberIds.has(part.id), chosen = selectedPns.has(key(part.pn));
                const label = chosen ? "已选" : member ? "补充适用明细" : "选择";
                return <li key={part.id}>
                  <span><b className="ppe-pn">{part.pn}</b><span className="ppe-option-name">{part.name}</span></span>
                  <button type="button" className="btn subtle ppe-pick" disabled={chosen || reviewDraft} aria-label={label + " " + part.pn}
                    onClick={() => choosePart(part, member)}>{label}</button>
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
          <div className="ppe-counts" aria-live="polite"><span><b>{added}</b> 条加入</span>{evidenceAdded > 0 && <span><b>{evidenceAdded}</b> 条追加明细</span>}<span><b>{pending}</b> 条待核</span><span><b>{skipped}</b> 条跳过</span></div>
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
                  <label className="ppe-row-check"><input type="checkbox" aria-label={`包含第 ${row.line} 行 ${row.rawPn}`} disabled={!canPick(row) || saving.busy || Boolean(unacknowledged)}
                    checked={canPick(row) && row.status !== "ignored"} onChange={(e) => pick(row.line, { ignore: !e.target.checked })} />
                    <span className="ppe-line-number">第 {row.line} 行</span><strong className="ppe-pn">{row.rawPn || "空编号"}</strong></label>
                  <span className={`ppe-status ppe-${row.status}`}>{impact[row.status]}</span>
                </div>
                <div className="ppe-row-detail">
                  {row.reviewDecision !== undefined &&
                    <span className="ppe-source-decision">源表核对结果 <strong>{row.reviewDecision || "空白"}</strong></span>}
                  {matched && <span className="ppe-matched">{matched.name}{key(matched.pn) !== key(row.rawPn) && ` · ${matched.pn}`}</span>}
                  {row.note && <span className="ppe-help">{row.note}</span>}
                  {provenance && <span className="ppe-evidence">{provenance}</span>}
                  {originalRow.candidateIds.length > 1 && <label className="ppe-resolve">匹配到的档案
                    <select value={choice?.partId || ""} disabled={row.status === "ignored" || saving.busy || Boolean(unacknowledged)} aria-label={`第 ${row.line} 行匹配档案`}
                      onChange={(e) => pick(row.line, { partId: e.target.value || undefined })}>
                      <option value="">保留为待核</option>
                      {originalRow.candidateIds.map((id) => <option key={id} value={id}>{parts.get(id)?.pn} · {parts.get(id)?.name}</option>)}
                    </select>
                  </label>}
                </div>
              </li>;
            })}
          </ol>
          {stale && !unacknowledged && <p className="ppe-error" role="alert">目录或候选资料已有更新，请重新预览。</p>}
        </>}
        {error && <p role="alert" className="ppe-error">{error}</p>}
      </div>
      <footer className="ppe-footer">
        {revision === null ? <>
          <button type="button" className="btn subtle" onClick={onClose}>取消</button>
          <button type="button" className="btn primary" disabled={!input.trim() || previewing || parsing} onClick={preview}>{previewing ? "正在匹配…" : "预览清单"}</button>
        </> : <>
          <button type="button" className="btn subtle" disabled={saving.busy || previewing} onClick={previous}>返回编辑</button>
          {unacknowledged ? <button type="button" className="btn primary" disabled={saving.busy} onClick={() => submit(unacknowledged)}>重试上次提交</button> :
          stale ? <button type="button" className="btn primary" disabled={previewing} onClick={preview}>{previewing ? "正在匹配…" : "重新预览"}</button> :
            <button type="button" className="btn primary" disabled={added + evidenceAdded + pending === 0 || saving.busy} onClick={save}>
              {saving.busy ? "正在保存…" : pending && !added && !evidenceAdded ? "保存待核" : pending ? "确认保存清单" : added ? "确认加入" : "确认追加明细"}
            </button>}
        </>}
      </footer>
    </Dialog>
  );
}
