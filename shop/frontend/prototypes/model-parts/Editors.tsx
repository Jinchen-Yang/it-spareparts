import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { PoolServices } from "./poolServices";
import type { FormEvent, ReactNode } from "react";
import { exactLocalParts } from "./import";
import type { Commit, Examples, FindCandidates } from "./operations";
import { matchParts, statusCode, useCandidateLookup, useSubmission } from "./editorRequests";
import type { Catalog, Pending } from "./types.ts";

export interface EditorProps {
  state: Catalog;
  onClose: () => void;
  commit: Commit;
  findCandidates?: FindCandidates;
  readWorkbook?: PoolServices["readWorkbook"];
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

export function PendingEditor({ state, row, onClose, commit, findCandidates, onSaved }: EditorProps & { row: Pending }) {
  const [partId, setPartId] = useState("");
  const [source, setSource] = useState(row.source);
  const [query, setQuery] = useState("");
  const [revision, setRevision] = useState(state.revision);
  const saving = useSubmission();
  // 主库当前候选为空时，可以按核对依据检索其他档案。离线原型在本机目录按同一 PN 查找。
  const exact = useCandidateLookup(findCandidates, "", true, row.rawPn);
  const localCandidates = useMemo(() => findCandidates ? [] : exactLocalParts(state.parts, row.rawPn), [findCandidates, state.parts, row.rawPn]);
  const exactCandidates = findCandidates ? exact.parts : localCandidates;
  const restricted = exactCandidates.length ? exactCandidates : undefined;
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
    const expectedCandidateIds = exactCandidates.map(part => part.id);
    void saving.submit(() => commit({ action: "resolve", pendingId: row.id, partId, source: source.trim(), expectedCandidateIds }, revision),
      () => onSaved(`已确认 ${row.rawPn} 的机型归属。`), cause => {
        if (statusCode(cause) === 409) {
          setPartId("");
          exact.retry(); search.retry();
        }
      });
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
          {revision !== state.revision && <p className="ppe-error">目录资料已有更新。 <button type="button" className="ppe-text-action" onClick={() => { setPartId(""); exact.retry(); setRevision(state.revision); }}>核对最新候选后继续</button></p>}
          {saving.error && <p role="alert" className="ppe-error">{saving.error}</p>}
        </div>
        <footer className="ppe-footer"><button type="button" className="btn subtle" disabled={saving.busy} onClick={onClose}>保留待核</button>
          <button type="submit" disabled={!options.some(part => part.id === partId) || !source.trim() || saving.busy || revision !== state.revision} className="btn primary">{saving.busy ? "正在保存…" : "确认归属"}</button></footer>
      </form>
    </Dialog>
  );
}
