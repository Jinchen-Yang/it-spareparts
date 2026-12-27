import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Checkbox, Drawer, Empty, Pagination, Popconfirm, Segmented, Space, Spin, Tag, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { ApiError, lookupPn, type PnSuggestion } from "../api";
import { claimInbox, confirmInbox, deleteInbox, getInbox, listInbox, recognizeInbox, releaseInbox, retryInbox, type InboxConfirm, type InboxItem, type InboxQuery } from "../api/inbox";
import type { MatchedPn } from "../api/uploads";
import type { PnCandidate } from "../api/recognize";
import { useAuth } from "../auth/AuthContext";
import ProductSearch from "../components/ProductSearch";
import { categoryLabel } from "../components/productValues";
import { useQuery } from "@tanstack/react-query";
import { usePageCache } from "../cache/PageCache";
import { useUploadInProgress } from "../uploads/GlobalUploadProvider";
import { shopUrl } from "../deployment";

const statusLabels = { receiving: "服务器接收中", ready: "共享已保存 · 待归类", assigning: "后台归档中", assigned: "已归档", failed: "后台处理失败", deleted: "已移除" };
export const filenamePn = (filename: string) => filename.replace(/\.(jpe?g|png|webp)$/i, "");
const errorText = (error: unknown) => error instanceof Error ? error.message : "操作未完成，请重试。";
function ReadError({ message, retry }: { message: string; retry: () => void }) {
  return <Alert type="error" message={message} style={{ overflowWrap: "anywhere" }} description={<Button style={{ minHeight: 44 }} onClick={retry}>重试读取</Button>} />;
}
function Status({ item }: { item: InboxItem }) {
  return <Tag color={item.status === "assigned" ? "green" : item.status === "failed" ? "red" : "default"}>{item.task_status === "waiting_cloud" ? "等待云服务，后台任务已保留" : statusLabels[item.status]}</Tag>;
}

/** 品类一致性标记：一致/不符/未知都来自服务端比对，缺失时不展示。 */
export function ConsistencyTag({ candidate }: { candidate: PnCandidate }) {
  if (candidate.category_consistency === "consistent") return <Tag color="green">品类一致</Tag>;
  if (candidate.category_consistency === "mismatch") return <Tag color="red">品类不符</Tag>;
  if (candidate.category_consistency === "unknown") return <Tag>品类未知</Tag>;
  return null;
}
export default function InboxPage() {
  return <><div className="page-header"><div><h1>共享图片收件箱</h1><div className="sub">所有员工都可查看已收妥的照片，领取归类；商品资料可交给另一位同事补充。</div></div><Space wrap><Link to="/m/capture">拍照</Link><Link to="/upload">批量上传</Link><Link to="/catalog-tasks">资料待办</Link></Space></div><InboxBoard /></>;
}

export function InboxBoard({ compact = false }: { compact?: boolean }) {
  const [params, setParams] = useSearchParams();
  const [filter, setFilter] = useState("unassigned"), [mine, setMine] = useState(false), [page, setPage] = useState(1);
  const [notice, setNotice] = useState<string | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [query, setQuery] = useState(""), [target, setTarget] = useState<MatchedPn | null>(null), [busy, setBusy] = useState(false);
  const intents = useRef(new Map<string, InboxConfirm>());
  const alive = useRef(true), mutations = useRef(new AbortController());
  const active = params.get("item"), groupId = params.get("group_id") || undefined;
  useEffect(() => { alive.current = true; mutations.current = new AbortController(); return () => { alive.current = false; mutations.current.abort(); }; }, []);
  const cache = usePageCache();
  const uploading = useUploadInProgress();
  const listQuery: InboxQuery = { group_id: groupId, status: filter as InboxQuery["status"], mine, page, page_size: compact ? 12 : 24 };
  const listing = useQuery({ queryKey: ["inbox", listQuery], queryFn: ({ signal }) => listInbox(listQuery, signal), staleTime: 3_000, refetchOnMount: "always",
    refetchInterval: uploading ? false : compact ? 30_000 : 5_000,
    refetchOnWindowFocus: uploading ? false : "always", refetchOnReconnect: uploading ? false : "always",
  }, cache);
  const data = listing.data, error = listing.error?.message;
  const changed = useCallback(() => { void listing.refetch({ cancelRefetch: false }); }, [listing.refetch]);
  const wasUploading = useRef(uploading);
  useEffect(() => {
    if (wasUploading.current && !uploading) changed();
    wasUploading.current = uploading;
  }, [uploading, changed]);
  const open = (id: string | null) => { const next = new URLSearchParams(params); if (id) next.set("item", id); else next.delete("item"); setParams(next, { replace: true }); };
  const editable = (item: InboxItem) => item.status === "ready";
  async function assignSelected() {
    if (!target || busy) return;
    const pn = { ...target }, selection = [...selected];
    setBusy(true); setNotice(null);
    let accepted = 0; const failed: string[] = [];
    for (const id of selection) {
      if (!alive.current) break;
      const item = data?.items.find((entry) => entry.id === id);
      if (!item && !intents.current.has(id)) { failed.push("有照片不在当前页，请重新选择。"); continue; }
      const input = intents.current.get(id) || { expected_revision: item!.revision, idempotency_key: crypto.randomUUID(), pn_id: pn.id };
      intents.current.set(id, input);
      try {
        await confirmInbox(id, input, mutations.current.signal);
        if (!alive.current) return;
        accepted += 1; intents.current.delete(id); setSelected((ids) => ids.filter((value) => value !== id));
      } catch (reason) {
        if (!alive.current) return;
        if (reason instanceof ApiError && reason.status >= 400 && reason.status < 500) intents.current.delete(id);
        failed.push(`${item?.filename || "照片"}：${errorText(reason)}`);
      }
    }
    if (alive.current) { setBusy(false); changed(); setNotice(`已提交 ${accepted} 张后台归档${failed.length ? `；${failed.join("；")}` : "。可离开页面，结果以服务端状态为准。"}`); }
  }
  return <section className="inbox-board" aria-label="共享图片待办">
    {compact && <div className="inbox-heading"><h2>共享待办</h2><Link to="/inbox">查看全部</Link></div>}
    <div className="inbox-toolbar"><Segmented disabled={busy || !!intents.current.size} aria-label="收件箱筛选" value={filter} options={[{ label: "待归类", value: "unassigned" }, { label: "全部", value: "all" }, { label: "失败", value: "failed" }]} onChange={(value) => { setFilter(String(value)); setPage(1); setSelected([]); }} /><Checkbox disabled={busy || !!intents.current.size} checked={mine} onChange={(event) => { setMine(event.target.checked); setPage(1); setSelected([]); }}>只看我上传</Checkbox><Button onClick={changed}>刷新</Button></div>
    <Typography.Paragraph type="secondary">{groupId ? "本次照片按拍摄／上传顺序查看" : "全部照片按最近接收时间查看"}；每张独立确认。可选多张明确属于同一 PN 的照片一起归档，不会按近似编号自动合组。</Typography.Paragraph>
    {error && <ReadError message={`读取共享待办失败：${error}`} retry={changed} />}
    {notice && <Alert type="info" message={notice} closable onClose={() => setNotice(null)} />}
    {!!selected.length && <Card size="small" className="inbox-bulk"><strong>已选 {selected.length} 张</strong><ProductSearch label="所选照片归属 PN" suggestionLabel="批量归图 PN 建议" value={query} limit={10} onChange={(value) => { if (!busy && !intents.current.size) { setQuery(value); setTarget(null); } }} onSelect={(pn) => { if (!busy && !intents.current.size) { setTarget(pn); setQuery(pn.pn_display); } }} /><Space wrap><Button type="primary" loading={busy} disabled={!target} onClick={() => void assignSelected()}>{intents.current.size ? "重试原次归档" : `确认这 ${selected.length} 张归到所选 PN`}</Button><Button disabled={busy || !!intents.current.size} onClick={() => setSelected([])}>清除选择</Button></Space>{!!intents.current.size && <p>上次结果未确认，重试会沿用原目标；不会改挂到新输入的 PN。</p>}</Card>}
    {!data && !error && <div role="status"><Spin /> 正在读取服务端待办…</div>}
    {data && !data.items.length && <Empty description="暂无符合条件的共享照片" />}
    <ul className="inbox-grid">{data?.items.map((item) => <li key={item.id} className="inbox-card">
      <button type="button" className="inbox-photo" onClick={() => open(item.id)} aria-label={`处理 ${item.filename}`}>{item.thumb_url ? <img src={shopUrl(item.thumb_url)} alt={item.filename} loading="lazy" decoding="async" referrerPolicy="no-referrer" /> : <span>{item.status === "receiving" ? "服务器接收中" : item.processing_stage === "thumbnail" && item.task_status === "failed" ? "缩略图失败，可重试" : "缩略图准备中"}</span>}</button>
      <div className="inbox-card-body"><strong title={item.filename}>{item.filename}</strong><Status item={item} /><small>上传：{item.uploaded_by.username}{item.claimed_by ? ` · 领取：${item.claimed_by.username}` : ""}</small>{item.error_message && <p className="pn-upload-error">{item.error_message}</p>}<Space wrap>{editable(item) && <Checkbox aria-label={`选择 ${item.filename}`} checked={selected.includes(item.id)} disabled={busy || !!intents.current.size} onChange={(event) => setSelected((ids) => event.target.checked ? [...ids, item.id] : ids.filter((id) => id !== item.id))}>同 PN 归档</Checkbox>}<Button onClick={() => open(item.id)}>{item.status === "assigned" ? "查看结果" : "查看／处理"}</Button></Space></div>
    </li>)}</ul>
    {!!data?.total && <Pagination disabled={busy || !!intents.current.size} current={page} pageSize={compact ? 12 : 24} total={data.total} showSizeChanger={false} onChange={(value) => { setPage(value); setSelected([]); }} />}
    <Drawer title="照片归类" open={!!active} width={640} onClose={() => open(null)} destroyOnClose className="inbox-drawer">{active && <InboxReview key={active} id={active} changed={changed} />}</Drawer>
  </section>;
}

function InboxReview({ id, changed }: { id: string; changed: () => void }) {
  const { user } = useAuth();
  const [item, setItem] = useState<InboxItem | null>(null), [error, setError] = useState<string | null>(null);
  // 读取错误（轮询/重试读取失败）与操作错误（确认/领取/重试等 mutate、手动
  // 查找失败）分开存放：读取成功只清自己的错误，轮询成功不得抹掉 409 等
  // 操作冲突提示；渲染时与 item.error_message 互不遮挡。
  const [pollError, setPollError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null), [busy, setBusy] = useState(false);
  const [query, setQuery] = useState(""), [target, setTarget] = useState<MatchedPn | null>(null), [newPn, setNewPn] = useState<string | null>(null);
  const [defect, setDefect] = useState(false), [intent, setIntent] = useState<InboxConfirm | null>(null);
  const alive = useRef(true), request = useRef<AbortController | null>(null), reads = useRef<AbortController | null>(null), lookup = useRef<AbortController | null>(null);
  const reading = useRef(false), lookupRevision = useRef(0);
  // 识别进行中缩短轮询间隔，完成后回到常规间隔；失败与归档状态不再高频读取。
  const recognizing = !!item && item.processing_stage === "recognize" && ["queued", "running"].includes(item.task_status || "");
  // 识别中的 1s 轮询不能被默认 15s 超时拖成假挂在途：识别中的读取超时收紧到
  // 9s，超时按读取失败走退避；非识别读取保持默认超时。用 ref 取最新值，避免
  // 把识别态放进 load 依赖导致挂载重读 effect 在识别切换时多发一次读取。
  const recognizingRef = useRef(false);
  recognizingRef.current = recognizing;
  // supersede=false 是轮询 tick：上一次读取仍在途时直接让路，绝不 abort 在途
  // 请求（慢网络下 1s 轮询若每次抢断，永远拿不到结果）。显式刷新——挂载首读、
  // 确认/重试等变更后的 reload、错误态“重试”按钮——默认 supersede=true，保持
  // 抢断在途读取的旧语义。返回 true/false/undefined 供轮询判断成功/失败/让路。
  const load = useCallback(async (supersede = true) => {
    if (reading.current && !supersede) return undefined;
    const controller = new AbortController(); reads.current?.abort(); reads.current = controller; reading.current = true;
    try { const value = await getInbox(id, controller.signal, recognizingRef.current ? 9_000 : undefined); if (alive.current && !controller.signal.aborted) { setItem(value); setPollError(null); return true; } return undefined; }
    catch (reason) { if (alive.current && !controller.signal.aborted) { setPollError(errorText(reason)); return false; } return undefined; }
    finally { if (reads.current === controller) { reads.current = null; reading.current = false; } }
  }, [id]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; request.current?.abort(); reads.current?.abort(); lookup.current?.abort(); }; }, []);
  useEffect(() => { void load(); }, [load]);
  const [visible, setVisible] = useState(() => typeof document === "undefined" || document.visibilityState !== "hidden");
  useEffect(() => {
    const onChange = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  // 轮询调度（setTimeout 链）：页面隐藏暂停；回到可见或识别状态切换时立即读
  // 一次再恢复；识别中读取出错指数退避 1s→2s→4s 封顶、成功后复位，非识别
  // 状态（含出错时）固定 4s；tick 只用 load(false) 让路在途读取。
  useEffect(() => {
    if (!visible) return;
    let cancelled = false, timer: ReturnType<typeof setTimeout> | undefined, failures = 0;
    const base = recognizing ? 1000 : 4000;
    const poll = async () => {
      if (cancelled) return;
      const outcome = await load(false);
      if (cancelled) return;
      if (outcome === true) failures = 0; else if (outcome === false) failures = Math.min(failures + 1, 2);
      timer = setTimeout(() => void poll(), Math.min(base * 2 ** failures, 4000));
    };
    void poll();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, [load, recognizing, visible]);
  const unlocked = !!item && item.status === "ready" && !busy && !intent;
  function clearTarget(value: string) { if (intent) return; lookupRevision.current += 1; lookup.current?.abort(); setQuery(value); setTarget(null); setNewPn(null); setError(null); }
  async function manual(raw = query) {
    if (!unlocked || !raw.trim()) return;
    clearTarget(raw); const revision = lookupRevision.current, controller = new AbortController(); lookup.current = controller;
    try { const pn = await lookupPn(raw.trim(), controller.signal); if (alive.current && !controller.signal.aborted && revision === lookupRevision.current) { setTarget(pn); setNewPn(null); } }
    catch (reason) { if (alive.current && !controller.signal.aborted && revision === lookupRevision.current) { if (reason instanceof ApiError && reason.status === 404) { setNewPn(raw.trim()); setNotice("未找到这个 PN；请核对完整编号，再明确点击新建并归档。"); } else setError(errorText(reason)); } }
  }
  function choose(candidate: PnCandidate) {
    if (!unlocked) return;
    if (candidate.pn) { clearTarget(candidate.pn.pn_display); setTarget({ ...candidate.pn }); }
    else void manual(candidate.raw_pn);
  }
  async function mutate(operation: (signal: AbortSignal) => Promise<InboxItem | void>, success: string) {
    if (busy) return;
    const controller = new AbortController(); request.current = controller; setBusy(true); setError(null);
    try { const result = await operation(controller.signal); if (!alive.current || controller.signal.aborted) return; if (result) setItem(result); setNotice(success); changed(); await load(); }
    catch (reason) { if (alive.current && !controller.signal.aborted) { setError(reason instanceof ApiError && reason.status === 409 ? `状态已被其他操作更新：${reason.message}。已重新读取，请核对后再操作。` : errorText(reason)); await load(); } }
    finally { if (alive.current && !controller.signal.aborted) setBusy(false); }
  }
  async function confirm() {
    if (!item || busy || (!intent && (!target && !newPn))) return;
    const payload = intent || { expected_revision: item.revision, idempotency_key: crypto.randomUUID(), ...(target ? { pn_id: target.id } : { new_pn: newPn! }), is_defect: defect };
    setIntent(payload);
    await mutate(async (signal) => {
      try { const result = await confirmInbox(id, payload, signal); if (alive.current) setIntent(null); return result; }
      catch (reason) { if (alive.current && reason instanceof ApiError && reason.status >= 400 && reason.status < 500) { setIntent(null); setTarget(null); setNewPn(null); } throw reason; }
    }, "归档任务已提交，离开页面也会继续。最终结果请看服务端状态。");
  }
  if (!item) return pollError ? <ReadError message={`读取照片状态失败：${pollError}`} retry={() => void load()} /> : <Spin />;
  const candidates = item.candidates || [], known = [...new Map(candidates.filter((candidate) => candidate.pn).map((candidate) => [candidate.pn!.id, candidate])).values()].slice(0, 5), fresh = candidates.filter((candidate) => !candidate.pn);
  const claimed = item.claimed_by && (!item.claim_expires_at || new Date(item.claim_expires_at).getTime() > Date.now());
  const other = claimed && item.claimed_by!.id !== user?.id;
  return <div className="inbox-review">
    {pollError && <ReadError message={`读取照片状态失败：${pollError}`} retry={() => void load()} />}
    <Status item={item} /><Typography.Text strong>{item.filename}</Typography.Text>
    {item.thumb_url && <img className="inbox-review-photo" src={shopUrl(item.thumb_url)} alt={`待归类 ${item.filename}`} referrerPolicy="no-referrer" />}
    {item.url && <a href={shopUrl(item.url)} target="_blank" rel="noreferrer">查看原图</a>}
    <p>上传人：{item.uploaded_by.username}{item.classified_by && ` · 归类人：${item.classified_by.username}`}</p>
    {error && <Alert type="error" message={error} />}{item.error_message && item.error_message !== error && <Alert type="error" message={item.error_message} />}{notice && <Alert type="info" message={notice} />}
    {item.status === "receiving" && <Alert type="info" message="后台正在校验并保存图片；当前还不能宣称共享已保存。可离开页面稍后查看。" />}
    {item.status === "assigning" && <Alert type="info" message="目标已固定，后台归档中，请勿重新创建或改挂。" />}
    {item.status === "assigned" && item.pn_id && <Space><Link to={`/pn/${item.pn_id}`}>查看商品图库</Link><Link to="/catalog-tasks">交接资料待办</Link></Space>}
    {item.task_status === "failed" && item.error_code === "source_missing" && <Alert type="warning" message="原始文件已不可用，请从拍照或批量上传入口重新上传；此条记录保留追溯。" />}
    {item.task_status === "failed" && item.error_code !== "source_missing" && <Button loading={busy} onClick={() => void mutate((signal) => retryInbox(id, item.revision, signal), "已提交后台重试。")}>重试后台处理</Button>}
    {item.status === "ready" && <>
      <Space wrap>{other ? <><span>{item.claimed_by!.username} 正在处理</span><Popconfirm title="确认接管此照片？原同事的提交将检查版本冲突。" onConfirm={() => mutate((signal) => claimInbox(id, item.revision, true, signal), "已接管。") }><Button disabled={busy || !!intent}>明确接管</Button></Popconfirm></> : claimed ? <><Tag color="green">我已领取</Tag><Button disabled={busy || !!intent} onClick={() => void mutate((signal) => releaseInbox(id, item.revision, signal), "已释放领取。")}>释放领取</Button></> : <Button disabled={busy || !!intent} onClick={() => void mutate((signal) => claimInbox(id, item.revision, false, signal), "已领取。")}>领取归类</Button>}</Space>
      <div className="inbox-filename-hint"><strong>文件名建议：{filenamePn(item.filename)}</strong><Button disabled={!unlocked} onClick={() => void manual(filenamePn(item.filename))}>用此编号查找</Button><small>只去最后图片扩展名，编号后缀保留；文件名不自动确定 PN。</small></div>
      <Button disabled={!unlocked} loading={item.processing_stage === "recognize" && ["queued", "running"].includes(item.task_status || "")} onClick={() => void mutate((signal) => recognizeInbox(id, item.revision, signal), "识别已在后台排队，可稍后查看候选。")}>识别图片中的 PN</Button>
      {item.recognition_error && <Alert type="warning" message={item.recognition_error} />}
      {item.recognition_status === "done" && item.recognition_item_category && <p className="inbox-item-category">识别物品：<strong>{item.recognition_item_category}</strong>{typeof item.recognition_category_confidence === "number" && `（置信度 ${Math.round(item.recognition_category_confidence * 100)}%）`}</p>}
      {item.recognition_requested && item.recognition_status === "done" && !candidates.length && <p>未识别出可用 PN，请手动查找；不会自动新建商品。</p>}
      {!!candidates.length && <><h3>可能对应的已有 PN</h3>{known.length ? <ul className="capture-candidates">{known.map((candidate) => <li key={candidate.pn!.id}><Button block disabled={!unlocked} onClick={() => choose(candidate)}><strong>{candidate.pn!.pn_display}</strong><Tag className="capture-candidate-existing">已有资料</Tag><ConsistencyTag candidate={candidate} /><small>{[candidate.pn!.brand, categoryLabel(candidate.pn!.category_major)].filter(Boolean).join(" · ")}</small>{candidate.match_type === "similar" && <small>识别原值 {candidate.raw_pn} · 近似匹配，请核对</small>}{candidate.category_consistency === "mismatch" && <small className="pn-upload-error">识别品类与该商品品类不符，请核对是否库内品类有误</small>}</Button></li>)}</ul> : <p>没有库内候选，可手动查找或确认新 PN。</p>}<h3>可能的新 PN</h3><ul className="capture-candidates">{fresh.map((candidate) => <li key={`new:${candidate.pn_norm}`}><Button block disabled={!unlocked} onClick={() => choose(candidate)}>{candidate.raw_pn}<Tag className="capture-candidate-new">待确认新 PN</Tag></Button></li>)}</ul></>}
      <div className={intent ? "inbox-target is-locked" : "inbox-target"}>
        <ProductSearch label="手动输入或搜索归属 PN" suggestionLabel="共享归图 PN 建议" value={query} limit={10} onChange={(value) => { if (!busy && !intent) clearTarget(value); }} onSelect={(pn: PnSuggestion) => { if (unlocked) { clearTarget(pn.pn_display); setTarget(pn); } }} />
        <Button disabled={!unlocked || !query.trim()} onClick={() => void manual()}>按完整 PN 查找／准备新建</Button>
        {target && <p><Tag color="green">选中已有 PN</Tag><strong>{target.pn_display}</strong> · {[target.brand, categoryLabel(target.category_major)].filter(Boolean).join(" · ")} <Link to={`/pn/${target.id}`} target="_blank" rel="noreferrer">核对商品资料和图库</Link></p>}
        {newPn && <p><Tag className="capture-candidate-new">待明确新建</Tag><strong>{newPn}</strong></p>}
      </div>
      <Checkbox checked={defect} disabled={!unlocked} onChange={(event) => setDefect(event.target.checked)}>这张作为瑕疵图</Checkbox>
      {!!intent && <Alert type="warning" message="上次归档结果尚未确认。重试将使用原请求与原 PN，暂不能改变归属。" />}
      <Button block size="large" type="primary" loading={busy} disabled={!!other || (!intent && (!target && !newPn))} onClick={() => void confirm()}>{intent ? "重试原次归档" : target ? `确认归入 ${target.pn_display}` : newPn ? `明确新建 ${newPn} 并归档` : "先选择或查找 PN"}</Button>
      <Popconfirm title="从共享待办移除此照片？会保留操作记录。" onConfirm={() => mutate((signal) => deleteInbox(id, item.revision, signal), "已移除共享照片。") }><Button danger disabled={!unlocked || !!other}>移除待办</Button></Popconfirm>
    </>}
  </div>;
}
