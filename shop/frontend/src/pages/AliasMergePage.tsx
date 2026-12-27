import { useWarehouseRole } from "../auth/AuthContext";
import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Checkbox, Empty, Pagination, Progress, Space, Tag, Typography } from "antd";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, getPn, type PageResult, type PnSuggestion } from "../api";
import { cancelAliasMerge, createAliasMerge, getAliasMerge, listAliasMerges, previewAliasMerge, retryAliasMerge, type AliasMerge, type MergePreview } from "../api/aliases";
import PnMergePicker from "../components/PnMergePicker";

const labels = { queued: "等待处理", running: "正在复制图片", failed: "合并未完成", applied: "合并已完成", cancelled: "已取消" };
const date = (value: string) => new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "short", timeZone: "Asia/Shanghai", hour12: false }).format(new Date(value));
function requestKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16)); bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function Preview({ value }: { value: MergePreview }) {
  return <Card title="确认合并内容" className="merge-preview">
    <Typography.Paragraph><strong>{value.source.pn}</strong> 将作为 <strong>{value.target.pn}</strong> 的别名；以后查找来源 PN 会进入主 PN。合并完成后不能在本页撤销。</Typography.Paragraph>
    <div className="merge-table-scroll"><table className="merge-table"><caption>库存按好坏件分别相加</caption><thead><tr><th>项目</th><th>来源：{value.source.pn}</th><th>主 PN：{value.target.pn}</th><th>合并后</th></tr></thead><tbody>{(["good", "bad"] as const).map((grade) => <tr key={grade}><th>{grade === "good" ? "好件" : "坏件"}</th><td>{value.source.skus.find((sku) => sku.grade === grade)?.qty_on_hand ?? 0}</td><td>{value.target.skus.find((sku) => sku.grade === grade)?.qty_on_hand ?? 0}</td><td><strong>{value.quantities[grade] ?? 0} 件</strong></td></tr>)}</tbody></table></div>
    <Alert type="info" showIcon message="商品资料保留主 PN 的当前内容" description="来源 PN 的品牌、简介、好坏件标题和描述不会覆盖主 PN。请先核对下方差异；需要保留的文字可先编辑到主 PN，再重新预览。" />
    <details className="merge-copy-diff"><summary>查看两边商品资料</summary><div className="merge-table-scroll"><table className="merge-table"><thead><tr><th>资料</th><th>来源 PN</th><th>主 PN（保留）</th></tr></thead><tbody><tr><th>品牌</th><td>{value.source.brand || "未填写"}</td><td>{value.target.brand || "未填写"}</td></tr><tr><th>简介</th><td>{value.source.summary || "未填写"}</td><td>{value.target.summary || "未填写"}</td></tr>{(["good", "bad"] as const).flatMap((grade) => (["title", "description"] as const).map((field) => <tr key={`${grade}-${field}`}><th>{grade === "good" ? "好件" : "坏件"}{field === "title" ? "标题" : "描述"}</th><td>{value.source.skus.find((sku) => sku.grade === grade)?.[field] || "未填写"}</td><td>{value.target.skus.find((sku) => sku.grade === grade)?.[field] || "未填写"}</td></tr>))}</tbody></table></div></details>
    <Typography.Title level={3} className="section-title">图库处理</Typography.Title>
    <Typography.Paragraph>主 PN 已有图片保持顺序，新图片追加并按主 PN 重新命名。同图仅保留一份；任一边标记为瑕疵图时保留瑕疵标记，主 PN 已删除的图片不会恢复。</Typography.Paragraph>
    {value.images.length ? <ul className="merge-image-plan">{value.images.map((image) => <li key={image.source_image_id}><strong>{image.filename}</strong><Space wrap><Tag>{image.action === "copy" ? "复制后追加" : image.action === "deduplicate" ? "已有同图，合并为一份" : "保持主 PN 删除状态"}</Tag><Tag>{image.result_status === "gallery" ? "图集" : image.result_status === "candidate" ? "候选区" : "已删除"}</Tag>{image.is_defect && <Tag color="orange">瑕疵图</Tag>}</Space></li>)}</ul> : <Typography.Paragraph type="secondary">来源 PN 没有需要迁移的图集或候选图片。</Typography.Paragraph>}
  </Card>;
}

export default function AliasMergePage() {
  const warehouse = useWarehouseRole();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const jobId = params.get("job");
  const sourceId = params.get("source");
  const [source, setSource] = useState<PnSuggestion | null>(null);
  const [target, setTarget] = useState<PnSuggestion | null>(null);
  const [preview, setPreview] = useState<MergePreview | null>(null);
  const [accepted, setAccepted] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [job, setJob] = useState<AliasMerge | null>(null);
  const [jobLoading, setJobLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reservedJob, setReservedJob] = useState<string | null>(null);
  const [history, setHistory] = useState<PageResult<AliasMerge> | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyPage, setHistoryPage] = useState(1);
  const [historyVersion, setHistoryVersion] = useState(0);
  const [pollVersion, setPollVersion] = useState(0);
  const [pollStopped, setPollStopped] = useState(false);
  const key = useRef<string | null>(null);
  const actionRequest = useRef<AbortController | null>(null);
  const jobRequest = useRef<AbortController | null>(null);
  const active = job?.status === "queued" || job?.status === "running";

  const fail = useCallback((reason: unknown) => {
    setError(reason instanceof Error ? reason.message : "操作未完成，请重试。");
    if (reason instanceof ApiError && reason.status === 401) { setSource(null); setTarget(null); setPreview(null); setJob(null); setHistory(null); key.current = null; }
    const detail = reason instanceof ApiError ? reason.detail : null;
    setReservedJob(detail && typeof detail === "object" && "merge_id" in detail && typeof detail.merge_id === "string" ? detail.merge_id : null);
  }, []);
  const applyJob = useCallback((result: AliasMerge) => {
    setJob(result);
    if (result.status === "applied") navigate(`/pn/${encodeURIComponent(result.target_pn_id)}`, { replace: true });
  }, [navigate]);
  const loadJob = useCallback(async () => {
    if (!jobId) return false;
    jobRequest.current?.abort(); const request = new AbortController(); jobRequest.current = request;
    setError(null);
    try { const result = await getAliasMerge(jobId, request.signal); if (request.signal.aborted) return false; applyJob(result); return true; }
    catch (reason) { if (!request.signal.aborted) { fail(reason); setPollStopped(true); } return false; }
    finally { if (!request.signal.aborted) setJobLoading(false); }
  }, [jobId, applyJob, fail]);
  useEffect(() => {
    setJob(null); setPreview(null); setAccepted(false); setUncertain(false); setError(null); setReservedJob(null); setBusy(null); key.current = null;
    actionRequest.current?.abort();
    if (jobId) { setJobLoading(true); void loadJob(); }
    return () => { jobRequest.current?.abort(); actionRequest.current?.abort(); };
  }, [jobId, loadJob]);
  useEffect(() => {
    actionRequest.current?.abort(); setSource(null); setPreview(null); setAccepted(false); setUncertain(false); key.current = null;
    if (!sourceId || jobId) { setBusy(null); return; }
    const request = new AbortController(); setBusy("source"); setError(null);
    void getPn(sourceId, request.signal).then((value) => { if (!request.signal.aborted) setSource(value); }).catch((reason) => { if (!request.signal.aborted) fail(reason); }).finally(() => { if (!request.signal.aborted) setBusy(null); });
    return () => request.abort();
  }, [sourceId, jobId, fail]);
  useEffect(() => {
    const request = new AbortController(); setHistoryError(null);
    void listAliasMerges(historyPage, request.signal).then((value) => { if (!request.signal.aborted) setHistory(value); }).catch((reason) => { if (!request.signal.aborted) { setHistoryError(reason instanceof Error ? reason.message : "读取任务失败"); if (reason instanceof ApiError && reason.status === 401) fail(reason); } });
    return () => request.abort();
  }, [historyPage, historyVersion, fail]);
  useEffect(() => {
    if (!active || !jobId || busy) return;
    let disposed = false, count = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => { clearTimeout(timer); if (disposed || document.hidden) return; if (count >= 24) { setPollStopped(true); return; } timer = setTimeout(async () => { count += 1; if (await loadJob()) schedule(); }, 5_000); };
    setPollStopped(false); schedule(); document.addEventListener("visibilitychange", schedule);
    return () => { disposed = true; clearTimeout(timer); document.removeEventListener("visibilitychange", schedule); };
  }, [active, jobId, busy, loadJob, pollVersion]);

  function choose(side: "source" | "target", value: PnSuggestion | null) {
    actionRequest.current?.abort(); key.current = null; setPreview(null); setAccepted(false); setUncertain(false); setError(null); setReservedJob(null);
    (side === "source" ? setSource : setTarget)(value);
  }
  async function makePreview() {
    if (!source || !target || source.id === target.id || busy || uncertain) return;
    const request = new AbortController(); actionRequest.current = request;
    setBusy("preview"); setError(null); setReservedJob(null); setPreview(null); setAccepted(false); key.current = null;
    try { const value = await previewAliasMerge({ source_pn_id: source.id, target_pn_id: target.id }, request.signal); if (!request.signal.aborted) { setPreview(value); key.current = requestKey(); } }
    catch (reason) { if (!request.signal.aborted) fail(reason); }
    finally { if (!request.signal.aborted) setBusy(null); }
  }
  async function confirm() {
    if (!preview || !accepted || busy || !key.current) return;
    if (preview.source.pn_id !== source?.id || preview.target.pn_id !== target?.id) { setPreview(null); setAccepted(false); key.current = null; setError("选择的 PN 已变化，请重新预览并确认。"); return; }
    const request = new AbortController(); actionRequest.current = request;
    setBusy("create"); setError(null); setReservedJob(null);
    try {
      const value = await createAliasMerge({ source_pn_id: preview.source.pn_id, target_pn_id: preview.target.pn_id, version_token: preview.version_token, idempotency_key: key.current }, request.signal);
      if (request.signal.aborted) return;
      setUncertain(false); applyJob(value); setHistoryVersion((value) => value + 1);
      if (value.status !== "applied") setParams({ job: value.id }, { replace: true });
    } catch (reason) {
      if (request.signal.aborted) return;
      fail(reason);
      if (reason instanceof ApiError && reason.status === 409) { setPreview(null); setAccepted(false); key.current = null; setUncertain(false); }
      else if (reason instanceof ApiError && (reason.status === 0 || reason.status >= 500)) setUncertain(true);
    } finally { if (!request.signal.aborted) setBusy(null); }
  }
  async function changeJob(action: "retry" | "cancel") {
    if (!job || busy) return;
    jobRequest.current?.abort(); const request = new AbortController(); actionRequest.current = request;
    setBusy(action); setError(null);
    try { const value = await (action === "retry" ? retryAliasMerge : cancelAliasMerge)(job.id, request.signal); if (!request.signal.aborted) { applyJob(value); setHistoryVersion((value) => value + 1); setPollVersion((value) => value + 1); } }
    catch (reason) { if (!request.signal.aborted) { fail(reason); if (reason instanceof ApiError && reason.status === 409) void loadJob(); } }
    finally { if (!request.signal.aborted) setBusy(null); }
  }

  return <section aria-labelledby="alias-heading"><Link className="back-link" to="/pn">返回商品列表</Link><div className="page-header"><div><h1 id="alias-heading">PN 别名合并</h1><p className="sub">确认两个 PN 是同一型号后，将数量与图片归到一个主 PN。</p></div></div>
    {error && <Alert className="form-alert" type="error" showIcon message={error} />}{reservedJob && <Button onClick={() => setParams({ job: reservedJob })}>查看占用中的合并任务</Button>}
    {jobId ? <Card title="合并任务" loading={jobLoading} className="merge-job">
      {job ? <><Space wrap><Tag color={job.status === "failed" ? "red" : active ? "processing" : "default"}>{labels[job.status]}</Tag><span>{date(job.created_at)}（北京时间）</span></Space>
        <Typography.Paragraph className="merge-progress-label"><strong>{job.source_pn || "来源 PN"}</strong> → <strong>{job.target_pn || "主 PN"}</strong></Typography.Paragraph><Typography.Paragraph>已复制 {job.copied} / {job.total} 张图片{job.total === 0 && active ? "，等待发布数量与别名" : ""}</Typography.Paragraph>{job.total > 0 && <Progress percent={Math.min(100, Math.round(job.copied / job.total * 100))} status={job.status === "failed" ? "exception" : active ? "active" : "normal"} />}
        {active && <Typography.Paragraph type="secondary">图片复制完成后，后台一次性合并数量与图库。两边 PN 暂时不能修改。{pollStopped ? "自动刷新已暂停，可手动查看进度。" : "本页会短时自动刷新。"}</Typography.Paragraph>}
        {job.status === "failed" && <Alert className="form-alert" type="warning" message={job.itsp_written ? "主数据已合并，只能重试；不能取消。" : "合并尚未记账，可从已有进度继续，或取消以解除两边 PN 的预留。"} description={job.error_code === "lease_expired" ? "后台处理超时，请重试。" : "图片复制或发布未完成，请重试；持续失败时联系管理员查看后台记录。"} />}
        {job.status === "cancelled" && <Alert className="form-alert" type="info" message="合并已取消，数量未合并，两边 PN 可以继续编辑。" />}
        <Space wrap><Button disabled={!!busy} onClick={() => { setPollVersion((value) => value + 1); void loadJob(); }}>刷新任务</Button>{!warehouse && job.status === "failed" && <Button type="primary" loading={busy === "retry"} disabled={!!busy} onClick={() => void changeJob("retry")}>继续合并</Button>}{!warehouse && (active || job.status === "failed") && <Button danger loading={busy === "cancel"} disabled={!!busy || job.itsp_written} onClick={() => void changeJob("cancel")}>取消合并并解除预留</Button>}{job.itsp_written && <Typography.Text type="secondary">主数据已合并，只能重试，不能取消</Typography.Text>}<Link to={`/pn/${job.target_pn_id}`}>查看主 PN</Link></Space>
      </> : <Typography.Paragraph>未读取到任务，请刷新重试。<Button onClick={() => void loadJob()}>刷新任务</Button></Typography.Paragraph>}
      {(!job || job.status === "cancelled") && <Button className="merge-new" disabled={!!busy} onClick={() => { setSource(null); setTarget(null); setParams({}); }}>重新选择 PN</Button>}
    </Card> : warehouse ? <Alert type="info" className="form-alert" showIcon message="已启用独立库房，暂停合并 PN，以免改变库存归属。可查看历史任务。" action={warehouse === "admin" && <Link to="/warehouse">库房管理</Link>} /> : <><div className="merge-picker-grid"><PnMergePicker label="来源 PN" value={source} excludeId={target?.id} disabled={!!busy || uncertain} onChange={(value) => choose("source", value)} /><PnMergePicker label="主 PN" value={target} excludeId={source?.id} disabled={!!busy || uncertain} onChange={(value) => choose("target", value)} /></div>
      <Space wrap className="merge-actions"><Button disabled={!source || !target || !!busy || uncertain} onClick={() => { const previous = source; choose("source", target); choose("target", previous); }}>交换来源与主 PN</Button><Button type="primary" loading={busy === "preview"} disabled={!source || !target || source.id === target.id || !!busy || uncertain} onClick={() => void makePreview()}>{preview ? "重新读取预览" : "预览合并"}</Button></Space>
      {preview && <><Preview value={preview} /><div className="merge-confirm"><Checkbox checked={accepted} disabled={!!busy || uncertain} onChange={(event) => setAccepted(event.target.checked)}>我已核对主 PN、好坏件数量、资料保留规则和图片处理，确认是同一型号。</Checkbox>{uncertain && <Alert className="form-alert" type="warning" message="上次请求结果尚未确认。请重试同一次确认，系统不会重复合并；也可在下方任务记录中查看。" />}<Button danger type="primary" loading={busy === "create"} disabled={!accepted || !!busy} onClick={() => void confirm()}>{uncertain ? "重试同一次确认" : `确认合并到 ${preview.target.pn}`}</Button></div></>}
    </>}
    <Card title="合并任务记录" className="merge-history" extra={<Button disabled={!!busy} onClick={() => setHistoryVersion((value) => value + 1)}>刷新记录</Button>}>
      {historyError && <Alert type="error" message={historyError} />}{history?.items.length ? <><ul className="merge-history-list">{history.items.map((item) => <li key={item.id}><div><strong>{item.source_pn || "来源 PN"} → {item.target_pn || "主 PN"}</strong><span>{date(item.created_at)}（北京时间）</span><span>{labels[item.status]} · 已复制 {item.copied} / {item.total} 张</span></div><Button disabled={!!busy} onClick={() => setParams({ job: item.id })}>查看任务</Button></li>)}</ul><Pagination current={historyPage} total={history.total} pageSize={20} showSizeChanger={false} onChange={setHistoryPage} /></> : !historyError && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={history ? "暂无合并任务" : "正在读取任务…"} />}
    </Card>
  </section>;
}
